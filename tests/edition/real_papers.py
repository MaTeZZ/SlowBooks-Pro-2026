"""A real AI on this computer reads made-up photos and scans, dropped on the
Inbox like any paper. Not part of the test run (it needs Ollama, a model that
sees, and most of an hour): the "PraxeumBooks with a real local AI" workflow
runs it.

    REAL_AI_MODEL=(one that sees pictures) python -m pytest -s -q tests/edition/real_papers.py

Twice: straight to the program, and through a small proxy in front of it that
wants a key. It fails only when the app does something wrong: a card is ready
with something that is not on its paper, the books changed, or the key was not
asked for or not sent. How well the model reads, it prints.

Without a graphics card one paper takes minutes. Each has its time, a paper
that takes too long is left and the next one comes, and nothing begins that
would not end within the hour. test_real_papers.py tries all this with a
program that answers by a script."""

import http.client
import logging
import os
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.edition import ai_local, documents
from app.services import ocr_engines
from tests.edition.papers import make
from tests.edition.papers.score import field
from tests.edition.papers_fake import drop, item, paper
from tests.edition.test_ask import everything

MODEL = os.environ.get("REAL_AI_MODEL", "")
pytestmark = pytest.mark.skipif(not MODEL, reason="REAL_AI_MODEL is not set")

KEY = "papers-only-for-tests-7Qx"
FOR_ONE = 420  # seconds: a page may take the app's 300, and the category comes after it
DIRECT_ENDS, ALL_ENDS = 33 * 60, 55 * 60  # seconds after the start of the file
REPAIRS, FUEL, OFFICE, MEALS = "Repairs and Maintenance", "Fuel", "Office Supplies", "Meals"
# (the paper, the category a person would choose; None: any, or a question),
# the plain ones first: on a slow computer the last ones are not reached
PAPERS = [("r01", REPAIRS), ("o06", None), ("b12", REPAIRS), ("r20", FUEL), ("r30", OFFICE), ("r16", MEALS), ("r09", MEALS), ("r04", MEALS)]
KNOWN = {"Harlow Finch Hardware": (REPAIRS, "131.20", "152.75", "140.10"), "Blue Kettle Diner": (MEALS, "88.40", "120.00", "64.25")}
CARD = "0000"  # as printed on the slips

_began = time.monotonic()


def say(*words) -> None:
    print(*words, flush=True)  # what is piped is held back otherwise, and the run looks dead


# -- the books, and what does not change ---------------------------------------


@pytest.fixture(scope="session")
def files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("papers")
    return folder, {a["id"]: a for a in make.make(folder)}


@pytest.fixture
def shop(client, seed_accounts, monkeypatch):
    """A company that knows two of the shops, and has the categories."""
    monkeypatch.setattr(ai_local, "on_server", lambda: False)  # as the desktop app is
    monkeypatch.setattr(ai_local, "_known", {})
    # Where the computer reads photos itself, most of these prove themselves and
    # no AI is asked. Here it is asked about each; what it says is then held
    # against the words, if there are any.
    monkeypatch.setattr(documents, "_proved", lambda _facts: False)

    def post(path, **body):
        made = client.post(path, json=body)
        assert made.status_code in (200, 201), (path, made.text)
        return made.json()

    assert client.put("/api/settings", json={"company_name": "Moss Lane Studio LLC"}).status_code == 200
    there = {a["name"]: a["id"] for a in client.get("/api/accounts").json()}
    accounts = {name: there.get(name) or post("/api/accounts", name=name, account_type="expense")["id"] for name in (REPAIRS, FUEL, OFFICE, MEALS)}
    card = post("/api/accounts", name="Business Card", account_type="liability", detail_type="credit_card", bank_kind="credit_card")["id"]
    post("/api/banking/accounts", name="Business Card", account_id=card, last_four=CARD)
    for vendor, (category, *amounts) in KNOWN.items():
        who = post("/api/vendors", name=vendor)["id"]
        for n, amount in enumerate(amounts):
            post("/api/expenses", date=f"2026-08-{10 + n}", vendor_id=who, expense_account_id=accounts[category], paid_from_account_id=card, amount=amount)
    return client


def in_the_books() -> dict:
    """All but our own tables, and the files a paper is kept in."""
    return {t: rows for t, rows in everything().items() if not t.startswith("edition_") and t != "stored_files"}


def use(client, url, key=None) -> None:
    body = {"local_url": url, "local_scope": "computer", **({"local_api_key": key} if key else {})}
    assert client.put("/api/edition/ai", json=body).status_code == 200
    assert client.put("/api/analytics/ai-config", json={"provider": "local", "model": MODEL}).status_code == 200
    allowed = client.put("/api/edition/ai", json={"pages": True})
    assert allowed.status_code == 200, f"{MODEL} cannot be used for papers: {allowed.text}"


# -- one paper -----------------------------------------------------------------


def on_the_card(one: dict, names: dict) -> dict:
    """What a yes would enter: vendor, date, amount, category."""
    fields = {f["key"].split(".body.")[-1]: f["value"] for f in one["card"].get("fields") or []}
    category = fields.get("expense_account_id") or fields.get("lines.0.account_id")
    return {"vendor": one.get("party") or one["card"].get("party"), "date": one["card"].get("date"), "total": one["amount"] or fields.get("amount") or fields.get("lines.0.amount"), "category": names.get(category)}


def alike(name: str, got, wanted) -> bool:
    if name == "vendor":
        return field("vendor", wanted, got) == "right"
    return got is not None and (float(got) == float(wanted) if name == "total" else str(got) == str(wanted))


def judge(got: dict, wanted: dict) -> list[str]:
    """What on it is not as on the paper."""
    return [k for k, v in wanted.items() if v is not None and not alike(k, got.get(k), v)]


class _Says(logging.Handler):
    def emit(self, record):
        if "AI" in record.getMessage():
            say("     the app notes:", record.getMessage()[:200])


def read_them(client, files, papers, label, ends, one_takes=None) -> dict:
    """Drops one after the other until `ends` (seconds after the start of the
    file). {papers, read by the AI, cards, ready, right, wrong: [sentence]}"""
    folder, answers = files
    one_takes = one_takes or FOR_ONE
    names = {a["id"]: a["name"] for a in client.get("/api/accounts").json()}
    done, before, listens = {"papers": 0, "ai": 0, "cards": 0, "ready": 0, "right": 0, "wrong": []}, in_the_books(), _Says(logging.INFO)
    level = documents.log.level
    documents.log.addHandler(listens)
    documents.log.setLevel(logging.INFO)
    try:
        for n, (which, category) in enumerate(papers, 1):
            left = _began + ends - time.monotonic()
            if left < one_takes:
                say(f"\n{label}: the time is up ({left:.0f} s left, one may take {one_takes}). Not read: {', '.join(w for w, _ in papers[n - 1:])}")
                break
            file, doc = folder / answers[which]["file"], answers[which]["documents"][0]
            say(f"\n{label} {n}/{len(papers)}: {file.name}, {' '.join(answers[which]['tags'])}. On it: {doc['vendor']}, {doc['date']}, {doc['total']}")
            began = time.monotonic()
            ref = drop(client, file.read_bytes(), file.name)["ref"]
            with ai_local.until(began + one_takes):
                documents.run()
            took, seen = time.monotonic() - began, paper(client, ref)
            done["papers"] += 1
            done["ai"] += seen["how"] == "ai"
            say(f"   {took:.0f} s{', which is TOO LONG: left as it is' if took >= one_takes else ''}. Read by {'the AI' if seen['how'] == 'ai' else 'the app alone'}: {seen['vendor']}, {seen['date']}, {seen['amount']}")
            wanted = {"vendor": doc["vendor"], "date": doc["date"], "total": doc["total"], "category": category}
            if seen["item"] is None:
                say(f"   no card: {seen['why']}")
            else:
                one = item(client, seen)
                got = on_the_card(one, names)
                off = judge(got, wanted)
                done["cards"] += 1
                done["ready"] += one["state"] == "ready"
                done["right"] += not off
                say(f"   card: {one['card'].get('title')}, {got['date']}, {got['category'] or 'no category'}. {one['state']}: {one['reason']}")
                say("   RIGHT" if not off else f"   NOT RIGHT: {', '.join(f'{k} is {got.get(k)}, wanted {wanted[k]}' for k in off)}")
                if off and one["state"] == "ready":
                    done["wrong"].append(f"{file.name} is ready, and its {' and '.join(off)} not as on the paper")
            if in_the_books() != before:
                done["wrong"].append(f"{file.name} changed the books")
                before = in_the_books()
    finally:
        documents.log.removeHandler(listens)
        documents.log.setLevel(level)
    say(f"\n{label}: {done['papers']} papers, {done['ai']} read by the AI, {done['cards']} cards, {done['right']} of them right, {done['ready']} ready. {(time.monotonic() - _began) / 60:.0f} minutes since the start")
    return done


# -- a proxy that wants a key --------------------------------------------------


class Proxy:
    """In front of the AI program at `port`: 401 without the key, everything
    else is handed through. When the app gives up waiting, so does this, or
    the program would go on with an answer that nobody reads."""

    def __init__(self, port: int, key: str = KEY):
        self.seen: list = []  # (method, path, whether the key was right)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._pass(None)

            def do_POST(self):
                self._pass(self.rfile.read(int(self.headers["Content-Length"])))

            def _pass(self, body):
                right = self.headers.get("Authorization") == f"Bearer {key}"
                outer.seen.append((self.command, self.path, right))
                if not right:
                    return self._send(401, "application/json", b'{"error": {"message": "Invalid API Key"}}')
                there, got = http.client.HTTPConnection("127.0.0.1", port), []

                def ask():
                    try:
                        there.request(self.command, self.path, body, {"Content-Type": "application/json"} if body else {})
                        answer = there.getresponse()
                        got.append((answer.status, answer.getheader("Content-Type") or "application/json", answer.read()))
                    except (OSError, http.client.HTTPException, AttributeError, ValueError):  # it hung up, or we did
                        pass

                asking = threading.Thread(target=ask, daemon=True)
                asking.start()
                while asking.is_alive():
                    asking.join(0.25)
                    if asking.is_alive() and self._left():
                        if there.sock is not None:
                            there.sock.shutdown(socket.SHUT_RDWR)
                        return None
                there.close()
                return self._send(*(got[0] if got else (502, "application/json", b'{"error": "the program behind did not answer"}')))

            def _left(self) -> bool:
                return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)

            def _send(self, status, kind, raw):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", kind)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass  # the app did not wait

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://localhost:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def wants_its_key(client, proxy: Proxy) -> None:
    """The page of the AI, step by step: without the key, with a wrong one, with the right one."""
    def look(**key):
        answer = client.post("/api/edition/ai/local/look", json={"url": proxy.url, "scope": "computer", **key})
        assert answer.status_code == 200, answer.text
        return answer.json()

    assert look().get("sentence") == "This AI wants a key. Type it here."
    assert look(local_api_key="not-this-one").get("sentence") == "This AI did not accept the key."
    assert MODEL in look(local_api_key=KEY)["models"]
    use(client, proxy.url, KEY)
    assert client.get("/api/edition/ai").json()["local"]["key"] is True
    proxy.seen.clear()


# -- the two runs --------------------------------------------------------------


@pytest.fixture
def program(shop):
    """The address the app itself finds the model at."""
    found = shop.get("/api/edition/ai/local/find").json()
    say("\nfound:", found, "\nphotos are also read by:", ocr_engines.engine_status())
    return next(f["url"] for f in found if MODEL in f["models"])


def test_photos_and_scans(shop, program, files):
    use(shop, program)
    done = read_them(shop, files, PAPERS, "straight", DIRECT_ENDS)
    assert not done["wrong"], done["wrong"]


def test_the_same_through_a_proxy_that_wants_a_key(shop, program, files):
    proxy = Proxy(int(program.rsplit(":", 1)[1]))
    try:
        wants_its_key(shop, proxy)
        done = read_them(shop, files, PAPERS, "with a key", ALL_ENDS)
        say("through the proxy went", len(proxy.seen), "requests, each with its key")
        assert not done["wrong"], done["wrong"]
        assert all(right for _, _, right in proxy.seen), "a request without the key"
        assert not done["papers"] or any(method == "POST" for method, _, _ in proxy.seen), "nothing went through the proxy"
    finally:
        proxy.close()
