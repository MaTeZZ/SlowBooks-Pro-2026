"""real_papers.py itself, with a program that answers by a script in the
place of a real model: it says what became of each paper, goes on after a slow
one, ends in time, and fails when the app does something wrong."""

import os
import shutil
import threading
import time

import pytest

from app.edition import ai_local, documents
from tests.edition import real_papers
from tests.edition.ai_server import LocalAI
from tests.edition.page_server import ollama
from tests.edition.real_papers import KEY, MEALS, PAPERS, REPAIRS, Proxy, files, shop  # noqa: F401

WHO = "vl:3b"


class Reads(LocalAI):
    """Ollama with a model that sees: it copies the paper that was announced
    last, with what `wrong` has for it, after `slow` seconds."""

    def __init__(self, answers):
        self.answers, self.now, self.wrong, self.slow, self.asked, self.left = answers, None, {}, {}, [], []
        self.pages = []
        own = ollama({}, self.pages)
        super().__init__(models=(WHO,), own=own | {"/api/chat": self.chat})

    def chat(self, body):
        page = any(m.get("images") for m in body["messages"])
        self.asked.append((self.now, page))
        time.sleep(self.slow.get(self.now, 0))
        if not page:
            return ollama({"account": "none"}, [])["/api/chat"](body)
        doc = self.answers[self.now]["documents"][0]
        form = dict.fromkeys(body["format"]["properties"]) | {
            "kind": doc["kind"], "legible": "all", "speaks_to_ai": False, "more_than_one": False, "currency": "USD", "lines": [], "paid": "not_shown", "account_last4": "0000",
            **{k: doc[k] for k in ("vendor", "number", "date", "due", "subtotal", "tax", "tip", "total")},
        }  # fmt: skip
        return ollama(form | self.wrong.get(self.now, {}), self.pages)["/api/chat"](body)


@pytest.fixture
def program(shop, files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(real_papers, "MODEL", WHO)
    monkeypatch.setattr(real_papers, "_began", time.monotonic())
    monkeypatch.setenv("SLOWBOOKS_OCR_ENGINE", "tesseract" if os.name == "nt" else "winrt")  # the one that is not here: nothing but the AI reads a photo
    one, told = Reads(files[1]), []

    def say(*words):
        text = " ".join(map(str, words))
        told.append(text)
        if "On it: " in text:
            one.now = text.split(": ")[1].split(".")[0]

    monkeypatch.setattr(real_papers, "say", say)
    one.told = told
    yield one
    one.close()


def go(shop, files, program, papers=PAPERS, ends=3000, **more):  # noqa: F811
    real_papers.use(shop, program.url)
    return real_papers.read_them(shop, files, papers, "here", ends, **more)


def test_what_became_of_each_is_printed(program, shop, files):  # noqa: F811
    program.wrong = {"r01": {"total": "149.24"}, "r20": {"vendor": None, "total": None, "date": None}}
    done = go(shop, files, program)
    told = "\n".join(program.told)
    assert done["papers"] == len(PAPERS) == 8 and done["ai"] == 7 and done["wrong"] == [], told
    assert "total is 149.24, wanted 148.24" in told and "no card" in told and "2 papers" not in told
    assert done["cards"] == 7 and done["right"] >= 2 and done["ready"] == 0, told
    assert told.count(" s. Read by") == 8


@pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")
def test_with_a_text_reader_beside_it(program, shop, files, monkeypatch):  # noqa: F811
    """What the AI says is then held against the words, and still each is asked about."""
    monkeypatch.setenv("SLOWBOOKS_OCR_ENGINE", "tesseract")
    done = go(shop, files, program, [("r01", REPAIRS), ("r16", MEALS)])
    assert done["wrong"] == [] and done["ai"] == done["cards"] == done["right"] == 2, "\n".join(program.told)


def test_after_a_slow_one_the_next_comes_and_the_end_is_kept(program, shop, files, monkeypatch):  # noqa: F811
    program.slow = {"r01": 90}
    began = time.monotonic()
    done = go(shop, files, program, PAPERS[:2], one_takes=4)
    assert time.monotonic() - began < 80 and done["papers"] == 2 and done["ai"] == 1, "\n".join(program.told)
    assert any("TOO LONG" in t for t in program.told) and any("An AI did not read page 1" in t for t in program.told)
    program.told.clear()
    monkeypatch.setattr(real_papers, "_began", time.monotonic() - 100)
    done = go(shop, files, program, PAPERS[2:], ends=103, one_takes=4)
    assert done["papers"] == 0 and any("the time is up" in t and "b12, r20" in t for t in program.told)


def test_the_hour_is_kept():
    """One paper more after each end, and the workflow still has time for the model itself."""
    assert real_papers.DIRECT_ENDS < real_papers.ALL_ENDS < 70 * 60
    assert real_papers.FOR_ONE > ai_local.PAGE_SECONDS, "a page may take what the app gives it"
    assert real_papers.DIRECT_ENDS > 3 * real_papers.FOR_ONE < real_papers.ALL_ENDS - real_papers.DIRECT_ENDS


@pytest.mark.parametrize("change, words", [
    ({}, None), ({"amount": "149.24"}, "its total not"), ({"date": "2026-09-04"}, "its date not"), ({"party": "Somebody Else"}, "its vendor not"), ({"fields": []}, "its category not"),
])  # fmt: skip
def test_a_ready_card_with_something_wrong_fails_the_run(program, shop, files, monkeypatch, change, words):  # noqa: F811
    theirs = real_papers.item

    def item(client, seen):
        one = theirs(client, seen) | {"state": "ready"}
        return one | {k: v for k, v in change.items() if k in one} | {"card": one["card"] | change}

    monkeypatch.setattr(real_papers, "item", item)
    done = go(shop, files, program, PAPERS[:1])
    assert done["ready"] == 1 and (words in done["wrong"][0] if words else done["wrong"] == []), (done, program.told)
    if words:
        monkeypatch.setattr(real_papers, "PAPERS", PAPERS[1:2])
        monkeypatch.setattr(real_papers, "read_them", lambda *a: done)
        with pytest.raises(AssertionError, match="r01.jpg is ready"):
            real_papers.test_photos_and_scans(shop, program.url, files)


def test_changed_books_fail_the_run(program, shop, files, monkeypatch):  # noqa: F811
    theirs = documents.run

    def enters_something():
        shop.post("/api/customers", json={"name": "Nobody asked"})
        return theirs()

    monkeypatch.setattr(documents, "run", enters_something)
    assert go(shop, files, program, PAPERS[:1])["wrong"] == ["r01.jpg changed the books"]


# -- both runs, and the proxy --------------------------------------------------


def test_both_runs(program, shop, files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(real_papers, "PAPERS", PAPERS[:2])
    real_papers.test_photos_and_scans(shop, program.url, files)
    assert sum(page for _, page in program.asked) == 2


def test_the_run_with_the_key(program, shop, files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(real_papers, "PAPERS", PAPERS[:2])
    real_papers.test_the_same_through_a_proxy_that_wants_a_key(shop, program.url, files)
    assert sum(page for _, page in program.asked) == 2 and any("each with its key" in t for t in program.told)


@pytest.mark.parametrize("lost", ["never sent", "not wanted"])
def test_a_key_that_does_not_count_fails_the_run(program, shop, files, monkeypatch, lost):  # noqa: F811
    monkeypatch.setattr(real_papers, "PAPERS", PAPERS[:1])
    if lost == "never sent":
        monkeypatch.setattr(ai_local, "key_for", lambda _here: "")
    else:
        monkeypatch.setattr(real_papers, "Proxy", lambda port: program)
    with pytest.raises(AssertionError):
        real_papers.test_the_same_through_a_proxy_that_wants_a_key(shop, program.url, files)


def test_the_proxy_hangs_up_when_the_app_does(program, shop, files):  # noqa: F811
    """Else the real program goes on with an answer that nobody waits for,
    and the next paper stands behind it."""
    import socket

    behind = socket.create_server(("127.0.0.1", 0))
    proxy, gone = Proxy(behind.getsockname()[1]), []

    def program_behind():
        line, _ = behind.accept()
        line.settimeout(15)
        try:
            while line.recv(65536):
                pass
            gone.append(time.monotonic())
        except TimeoutError:
            pass

    listening = threading.Thread(target=program_behind, daemon=True)
    listening.start()
    here = ai_local.parse(proxy.url, "computer")
    began = time.monotonic()
    with pytest.raises(Exception, match="slow|timed out"):
        ai_local._connect(here, ["127.0.0.1"], "POST", f"{proxy.url}/api/chat", None, {"a": 1}, 1.0, key=KEY)
    listening.join(16)
    proxy.close()
    behind.close()
    assert gone and gone[0] - began < 5
