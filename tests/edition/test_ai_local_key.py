"""The key of an AI on this computer or network: it goes to its one address
with every request, and nowhere else, and nobody gets to read it."""

import io
import json
import sqlite3
from contextlib import closing

import pytest
from PIL import Image

from app import database
from app.edition import ai_local, page_ai, store
from app.routes import analytics
from app.services import ai_service, crypto
from app.services.ai_service import AIProviderError
from tests.edition.ai_server import LocalAI, far_away, good_model, ollamas, said
from tests.edition.page_server import BILL, bill, ollama, statement
from tests.edition.test_ai_use import EXTRA, sign_in_as, use
from tests.edition.test_ai_use import KEY as CLOUDS
from tests.edition.test_restore_and_copies import forks, office  # noqa: F401

SECRET = "lm-studio:Zq81-only-for-tests"
WANTED, REFUSED = "This AI wants a key.", "This AI did not accept the key."


@pytest.fixture(autouse=True)
def desk(monkeypatch, request):
    monkeypatch.setenv("SLOWBOOKS_DESKTOP", "1")
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE", raising=False)
    monkeypatch.setattr(ai_local, "_known", {})


@pytest.fixture
def ai():
    made = []

    def make(*a, **k):
        made.append(LocalAI(*a, **{"key": SECRET, **k}))
        return made[-1]

    yield make
    for one in made:
        one.close()


def put(client, **body):
    return client.put("/api/edition/ai", json=body)


def choose(client, server, key=None, model="vl:8b"):
    got = put(client, local_url=server.url, **({} if key is None else {"local_api_key": key}))
    assert got.status_code == 200, got.text
    use(client, "local", model)
    return got.json()["local"]


# -- it goes along -------------------------------------------------------------


def _page(kind):
    db = database.SessionLocal()
    try:
        return page_ai.read(analytics._read_ai_config(db), *(bill() if kind == "bill" else statement()[:2]), kind)
    finally:
        db.close()


def _ideas(ask):
    from app.edition import paper

    with database.SessionLocal() as db:
        ask(db, paper._spending(db))


WAYS = {
    "insights": lambda client: client.post("/api/analytics/ai-insights?force=true"),
    "models": lambda client: client.get("/api/analytics/ai-models"),
    "the box": lambda client: client.post("/api/edition/ask", json={"question": "Who owes us money?"}),
    "a bill": lambda client: _page("bill"),
    "a statement": lambda client: _page("statement"),
    "a category": lambda client: _ideas(lambda db, accounts: page_ai.suggest_category(db, "Harbor Fuel", None, accounts)),
    "a statement's shops": lambda client: _ideas(lambda db, accounts: page_ai.suggest_categories(db, ["Harbor Fuel", "Blue Kettle Cafe"], accounts)),
}


def _program(form, seen):
    """As LM Studio has it, or Ollama behind a proxy that asks for the key."""
    if form == "ollama":
        own = ollama(BILL, seen)
        pages, talks = own["/api/chat"], ollamas()
        return {"own": own | {"/api/chat": lambda body: talks(body) if body.get("tools") or body["messages"][-1]["role"] == "tool" else pages(body)}}

    def answer(body):
        if any(isinstance(m["content"], list) for m in body["messages"]):
            return said(json.dumps(BILL))
        return good_model(body)

    return {"answer": answer, "version": None, "own": {"/api/v1/models": {"models": [{"key": "vl:8b", "capabilities": {"vision": True}}]}}}


@pytest.mark.parametrize("form", ["openai", "ollama"])
@pytest.mark.parametrize("way", WAYS)
def test_every_way_out_brings_the_key(way, form, client, seed_accounts, ai, monkeypatch):
    monkeypatch.setattr(page_ai, "_draw", lambda data, page, password=None: Image.open(io.BytesIO(data)).convert("RGB"))
    store.save_setting("ai_pages", "1", "t")
    server = ai(**_program(form, []))
    choose(client, server, SECRET)
    server.seen.clear()
    try:
        got = WAYS[way](client)
        assert getattr(got, "status_code", 200) == 200, got.text
    except page_ai.Unread as exc:  # what was read of a statement is not what this is about
        assert way == "a statement" and exc.code not in ("off", "busy", "blind"), exc
    assert server.seen and set(server.keys()) == {f"Bearer {SECRET}"}, server.seen
    posted = {p for m, p, _, _ in server.seen if m == "POST" and p != "/api/show"}
    if way != "models":
        assert posted == ({"/v1/chat/completions"} if form == "openai" or way in ("insights", "a category", "a statement's shops") else {"/api/chat"})


@pytest.mark.parametrize("form", ["openai", "ollama"])
@pytest.mark.parametrize("key, words", [(None, WANTED), ("another", REFUSED)])
def test_none_and_a_wrong_one_are_said(form, key, words, client, seed_accounts, ai):
    server = ai(**_program(form, []))
    choose(client, server, key)
    for way in ("insights", "models", "the box"):
        got = WAYS[way](client)
        assert got.status_code == 502 and got.json()["detail"].startswith(f"{words} An administrator can enter it under Settings, Connections, AI."), (way, got.text)
        assert "not found" not in got.text.lower() and "another" not in got.text
    server.seen.clear()
    put(client, local_api_key=SECRET)
    assert WAYS["the box"](client).status_code == 200
    asked = {p for m, p, _, _ in server.seen if m == "POST"}
    assert asked == ({"/api/chat"} if form == "ollama" else {"/v1/chat/completions"}), "what the program said without it is not remembered"


@pytest.mark.parametrize("no", [(401, {"detail": "Not authenticated"}), (403, {"error": "no"})])
def test_find_look_and_try_ask_for_it(no, client, ai, monkeypatch):
    server, open_one = ai(no=no), ai(key=None, version=None)
    monkeypatch.setattr(ai_local, "KNOWN", {server.port: "LM Studio", open_one.port: "Jan"})

    def found():
        return {f["name"]: f for f in client.get("/api/edition/ai/local/find").json()}

    def look(**more):
        return client.post("/api/edition/ai/local/look", json={"url": server.url, **more}).json()

    def tried(**more):
        return client.post("/api/edition/ai/local/test", json={"url": server.url, "model": "m", "scope": "computer", **more}).json()

    asks = {"models": [], "wants_key": True, "sentence": f"{WANTED} Type it here."}
    assert found()["LM Studio"] == {"name": "LM Studio", "url": server.url, "version": None, **asks} and found()["Jan"]["models"]
    assert look() == tried() == asks
    assert look(local_api_key="wrong") == tried(local_api_key="wrong") == asks | {"sentence": REFUSED}
    assert look(local_api_key=f"  {SECRET}\n") == {"models": ["qwen3:14b"]}
    assert tried(local_api_key=SECRET)["prepare"] is True
    assert store.setting(ai_local.KEY_SETTING) is None and open_one.keys() == [None] * len(open_one.seen), "a look saves nothing"
    assert put(client, local_url=server.url, local_api_key=SECRET).json()["local"]["key"] is True
    assert found()["LM Studio"]["models"] == look()["models"] == ["qwen3:14b"], "the saved one goes to its own address"
    assert set(open_one.keys()) == {None}, "and not to the other ports"
    server.key = "changed there"
    assert found()["LM Studio"]["sentence"] == look()["sentence"] == REFUSED


def test_a_web_page_on_a_known_port_is_no_ai(client, ai, monkeypatch):
    server = ai(no=(403, b"<html>Forbidden</html>"))
    monkeypatch.setattr(ai_local, "KNOWN", {server.port: "llama.cpp"})
    assert client.get("/api/edition/ai/local/find").json() == []


def test_without_a_key_nothing_is_sent_along(client, seed_accounts, ai):
    """As before, and from a company file that knows nothing of a key."""
    server = ai(key=None)
    choose(client, server)
    assert WAYS["insights"](client).status_code == 200 and WAYS["the box"](client).status_code == 200
    assert set(server.keys()) == {None}


# -- and nowhere else ----------------------------------------------------------


def test_not_after_a_redirect(client, seed_accounts, ai):
    other = ai(key=None)
    server = ai(lambda body: (307, b"", {"Location": f"{other.url}/v1/chat/completions"}))
    choose(client, server, SECRET)
    assert WAYS["insights"](client).status_code == 502 and not other.seen


def test_a_key_typed_for_a_trial_is_that_addresss_alone(client):
    here, there = (ai_local.parse(f"http://localhost:{port}", "computer") for port in (4567, 4568))
    with ai_local._try_out(here, 5.0, SECRET):
        assert ai_local.key_for(here) == SECRET and ai_local.key_for(there) == ai_local.key_for(None) == ""


def test_a_new_address_forgets_it(client, ai):
    server, other = ai(), ai(key=None)
    assert choose(client, server, SECRET)["key"] is True
    kept = store.setting(ai_local.KEY_SETTING)
    # the same address, however it is written, keeps it
    assert put(client, local_url=server.url.upper() + "/v1", local_scope="network").json()["local"]["key"] is True
    # a look at the other one, and a trial, do not bring it along
    client.post("/api/edition/ai/local/look", json={"url": other.url})
    client.post("/api/edition/ai/local/test", json={"url": other.url, "model": "m", "scope": "computer"})
    assert store.setting(ai_local.KEY_SETTING) == kept
    for url in (other.url, server.url.replace("localhost", "127.0.0.1"), server.url.replace("http:", "https:"), ""):
        store.save_setting("ai_local_url", server.url, "t")
        store.save_setting(ai_local.KEY_SETTING, kept, "t")
        assert put(client, local_url=url).json()["local"]["key"] is False, url
        assert store.setting(ai_local.KEY_SETTING) is None, "it is not kept for later either"
        assert ai_local.saved_key(ai_local.parse(server.url, "computer")) == ""
    assert set(other.keys()) == {None}


def test_a_key_given_with_a_new_address_is_the_new_ones(client, ai):
    server, other = ai(), ai(key="second")
    choose(client, server, SECRET)
    choose(client, other, "second")
    assert WAYS["models"](client).status_code == 200 and set(other.keys()) == {"Bearer second"}


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "custom"])
def test_the_two_kinds_of_keys_do_not_meet(provider, client, seed_accounts, ai, monkeypatch):
    far = far_away(monkeypatch)
    server = ai()
    choose(client, server, SECRET)
    use(client, provider, "m-1")
    assert WAYS["insights"](client).status_code == 200
    assert far.seen and SECRET not in "".join(f"{r.url}{dict(r.headers)}{r.content!r}" for r in far.seen)
    # and the other way round, whatever a caller put on the request
    ai_local.send("GET", f"{server.url}/v1/models", {"Authorization": f"Bearer {CLOUDS}", "x-api-key": CLOUDS, "X-Goog-Api-Key": CLOUDS}, None)
    assert CLOUDS not in json.dumps([h for _, _, h, _ in server.seen]) and server.keys()[-1] == f"Bearer {SECRET}"
    assert EXTRA  # the addresses of the providers above


# -- nobody reads it -----------------------------------------------------------


def test_it_is_kept_as_upstream_keeps_its_own(client, ai, caplog):
    caplog.set_level("DEBUG")
    server = ai()
    shown = choose(client, server, SECRET)
    assert shown == {"url": server.url, "scope": "computer", "server": False, "allowed": True, "key": True}
    kept = json.loads(store.setting(ai_local.KEY_SETTING))
    assert kept["for"] == server.url and crypto.is_encrypted(kept["key"]) and crypto.decrypt_value(kept["key"]) == SECRET
    WAYS["models"](client)
    server.key = "other"
    WAYS["models"](client)
    with store.read() as c:
        everything = str(list(c.exec_driver_sql("SELECT * FROM edition_meta"))) + str(list(c.exec_driver_sql("SELECT * FROM edition_evidence")))
        assert SECRET not in everything and "saved for http" in everything
        assert SECRET not in str(list(c.exec_driver_sql("SELECT * FROM audit_log")))
    for path in ("/api/edition/ai", "/api/edition/settings", "/api/settings", "/api/analytics/ai-config", "/api/edition/inbox", "/api/system"):
        text = client.get(path).text
        assert SECRET not in text and kept["key"] not in text, path
    assert SECRET not in caplog.text


def test_a_program_that_repeats_the_key_in_its_error(client, seed_accounts, ai):
    server = ai(lambda body: (400, {"error": {"message": f"Bad request with {SECRET}"}}))
    choose(client, server, SECRET)
    said_no = WAYS["insights"](client).json()["detail"]
    assert "Bad request with (key)" in said_no and SECRET not in said_no


def test_who_may_and_what_an_ai_reads(client, unauthed_client, ai):
    server = ai()
    choose(client, server, SECRET)
    token = client.post("/api/tokens", json={"label": "AI assistant (Claude Code)", "role": "readonly"}).json()["token"]
    seen = unauthed_client.get("/api/edition/ai", headers={"Authorization": f"Bearer {token}"})
    assert seen.status_code == 200 and seen.json()["local"]["key"] is False and seen.json()["local"]["url"] == ""
    from app.edition import masking

    assert masking.hide({"local_api_key": SECRET, "ai_local_api_key": SECRET}) == {"local_api_key": masking.HIDDEN, "ai_local_api_key": masking.HIDDEN}
    sign_in_as(client, "bookkeeper")
    assert client.get("/api/edition/ai").json()["local"]["key"] is False
    for body in ({"local_api_key": "x"}, {"local_api_key": ""}, {"off": True, "local_api_key": ""}):
        assert put(client, **body).status_code == 403
    assert ai_local.saved_key(ai_local.address()) == SECRET


@pytest.mark.parametrize("key", ["two\nlines", "tab\there", "bell\x07", "b\u00fcro", "smart\u2019quote", "a\r\nX-Evil: 1"])
def test_a_key_no_header_can_hold(key, client, ai):
    server = ai()
    choose(client, server, SECRET)
    for got in (put(client, local_api_key=key), client.post("/api/edition/ai/local/look", json={"url": server.url, "local_api_key": key}),
                client.post("/api/edition/ai/local/test", json={"url": server.url, "model": "m", "local_api_key": key})):  # fmt: skip
        assert got.status_code == 422 and got.json()["detail"] == ai_local.ODD_KEY
    assert ai_local.saved_key(ai_local.address()) == SECRET, "the one before it stays"


def test_what_is_refused_does_not_repeat_it(client, ai):
    choose(client, ai())
    for body in ({"local_api_key": SECRET * 200}, {"local_api_key": [SECRET]}, {"local_api_key": SECRET, "surprise": 1}, {"local_api_key": SECRET, "month_limit": "-1"}):
        got = put(client, **body)
        assert got.status_code == 422 and SECRET not in got.text, got.text
    store.save_setting("ai_local_url", None, "t")
    got = put(client, local_api_key=SECRET)
    assert got.status_code == 422 and "Find your AI program first" in got.text and store.setting(ai_local.KEY_SETTING) is None


def test_taking_it_away(client, seed_accounts, ai):
    server = ai()
    choose(client, server, SECRET)
    assert put(client, local_api_key=None).json()["local"] | {"url": ""} == {"url": "", "scope": "computer", "server": False, "allowed": True, "key": False}
    assert store.setting(ai_local.KEY_SETTING) is None and WAYS["insights"](client).json()["detail"].startswith(WANTED)


def test_one_kept_under_another_computers_master_key_is_asked_for_again(client, seed_accounts, ai, monkeypatch):
    from cryptography.fernet import Fernet

    server = ai()
    choose(client, server, SECRET)
    monkeypatch.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    crypto.reset_cache_for_tests()
    try:
        assert client.get("/api/edition/ai").json()["local"]["key"] is False
        with pytest.raises(AIProviderError, match=WANTED):
            ai_service.call_provider("local", "", "m", "s", "q")
    finally:
        monkeypatch.undo()
        crypto.reset_cache_for_tests()


@forks
def test_a_backup_holds_it_encrypted(office):  # noqa: F811
    """An accountant's copy holds none of our tables: test_restore_and_copies."""
    person = office.start()
    got = person.put("/api/edition/ai", json={"local_on_server": True, "local_url": "http://localhost:4567", "local_api_key": SECRET})
    assert got.status_code == 200 and got.json()["local"]["key"] is True, got.text
    made = person.post("/api/backups", json={}).json()
    assert SECRET not in person.get("/api/backups").text + json.dumps(made)
    found = 0
    for path in office.folder.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path
            try:
                with closing(sqlite3.connect(path)) as c:
                    found += c.execute("SELECT count(*) FROM edition_meta WHERE key = 'set.ai_local_api_key' AND value LIKE '%fernet:%'").fetchone()[0]
            except sqlite3.DatabaseError:
                pass
    assert found >= 1, "it is where the books are, encrypted"
