"""Every AI request passes one place, which asks whether it may go, counts it,
and turns what comes back into an answer or a sentence."""

import ast
import inspect
import json
import os
import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

from app.edition import ai_local, ai_use, store
from app.routes import analytics
from app.services import ai_service, ai_tools
from app.services.ai_service import AIProviderError
from tests.edition.ai_server import LocalAI, far_away, provider_says, said
from tests.edition.real_app import at_once, shared_office
from tests.edition.test_ai_connection import _HELLO, _rpc, _token

APP = Path(ai_service.__file__).resolve().parents[1]
KEY = "sk-secret-0123456789"
EXTRA = {
    "cloudflare": {"cloudflare_account_id": "a" * 32},
    "cloudflare_worker": {"worker_url": "https://93.184.216.34/v1"},
    "custom": {"endpoint_url": "https://93.184.216.34/v1"},
}
# every address of upstream's that asks an AI something (the one for questions
# does not any more: test_analyses.py)
ASKS = {
    "insights": ("post", "/api/analytics/ai-insights?force=true"),
    "analysis": ("post", "/api/analytics/ai-actions/{action}"),
    "test button": ("post", "/api/analytics/ai-config/test"),
    "model list": ("get", "/api/analytics/ai-models"),
    "model list, not saved": ("post", "/api/analytics/ai-models"),
}


@pytest.fixture(autouse=True)
def desktop(monkeypatch):
    monkeypatch.setenv("SLOWBOOKS_DESKTOP", "1")
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE", raising=False)
    analytics._clear_ai_cache()


@pytest.fixture
def far(monkeypatch):
    return far_away(monkeypatch)


@pytest.fixture
def local(client):
    server = LocalAI(answer=lambda body: said("ok"))
    store.save_setting("ai_local_url", server.url, "t")
    yield server
    server.close()


def use(client, provider="anthropic", model="m-1"):
    body = {"provider": provider, "model": model, **EXTRA.get(provider, {})}
    if provider != "local":
        body["api_key"] = KEY
    saved = client.put("/api/analytics/ai-config", json=body)
    assert saved.status_code == 200, saved.text


def ask(client, what="test button", **k):
    method, path = ASKS[what]
    path = path.replace("{action}", next(iter(analytics.AI_ACTIONS)))
    body = {"json": {}} if what == "model list, not saved" else {}
    return getattr(client, method)(path, **body, **k)


def direct(provider="anthropic", model="m-1"):
    """As the routes do it, but with no session of a route open around it: the
    suite's one connection would take back with it what was counted. That a
    route's own question is counted, test_on_real_files shows."""
    more = EXTRA.get(provider, {})
    return ai_service.call_provider(
        provider, KEY, model, "s", "q", account_id=more.get("cloudflare_account_id"), worker_url=more.get("worker_url"), endpoint_url=more.get("endpoint_url")
    )


def spend_rows():
    with store.read() as c:
        return [] if c is None else [tuple(r) for r in c.execute(sa.select(store.ai_spend))]


# -- the one way out -----------------------------------------------------------


@pytest.mark.parametrize("provider", [p for p in ai_service.PROVIDERS])
@pytest.mark.parametrize("what", ASKS)
def test_every_ai_request_of_the_app_passes_here(what, provider, client, seed_accounts, far, local, monkeypatch):
    """On: it leaves, once, and is counted. Off: not one byte leaves. A
    request that went around would be seen below, off or on."""
    counted, note = [], ai_use._note
    monkeypatch.setattr(ai_use, "_note", lambda *a: counted.append(a[:3]) or note(*a))
    use(client, provider)
    sent = local.seen if provider == "local" else far.seen
    answer = ask(client, what)
    assert answer.status_code == 200, answer.text
    assert len(sent) == 1 and len(local.seen) + len(far.seen) == 1
    used = (120, 30) if provider == "local" else ai_use.usage(provider_says(far.seen[0]))
    mine = "custom" if provider == "cloudflare_worker" else provider
    assert counted == ([] if what.startswith("model list") else [(mine, "m-1", used)])
    store.save_setting("ai_off", "1", "t")
    refused = ask(client, what)
    assert refused.status_code == 502 and refused.json()["detail"] == ai_use.OFF
    assert len(local.seen) + len(far.seen) == 1


def test_upstream_has_no_second_way_out():
    """In ai_service one client is made, in the function we replace, and it is
    used by request() alone; nothing else in the app speaks to a provider."""
    source = (APP / "services/ai_service.py").read_text(encoding="utf-8")
    made = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and ast.unparse(n.func).startswith("httpx.") and "HTTPError" not in ast.unparse(n.func)]
    assert [ast.unparse(n.func) for n in made] == ["httpx.Client"]
    assert len(re.findall(r"with _hardened_client\(", source)) == 3 == len(re.findall(r"(?<!def )_hardened_client\(", source))
    assert source.count("resp = c.request(") == 3
    hosts = re.compile(r"api\.x\.ai|api\.groq\.com|api\.openai\.com|api\.anthropic\.com|generativelanguage|api\.cloudflare\.com|/chat/completions")
    others = [p.relative_to(APP).as_posix() for p in APP.rglob("*.py") if hosts.search(p.read_text(encoding="utf-8"))]
    # analytics only knows whose key begins how; ai_local is behind the one way out
    assert set(others) <= {"services/ai_service.py", "routes/analytics.py", "edition/ai_local.py"}
    assert "httpx" not in (APP / "routes/analytics.py").read_text(encoding="utf-8")


def test_the_client_has_no_other_way_to_send(db_engine):
    with ai_service._hardened_client(5) as c:
        for way in ("get", "post", "send", "stream", "put", "delete", "options", "head", "patch"):
            assert not hasattr(c, way)
    assert c._theirs.is_closed and c._theirs.follow_redirects is False


def test_the_functions_of_upstreams_that_ours_stand_for():
    """An update that renames one, or changes what it takes, stops here."""

    def takes(f):
        return list(inspect.signature(getattr(f, "__wrapped__", f)).parameters)

    more = ["account_id", "worker_url", "endpoint_url"]
    assert takes(ai_service._hardened_client.theirs) == ["timeout"]
    assert takes(ai_service.build_request) == ["provider_key", "api_key", "model", "system", "user", *more]
    assert takes(ai_service.build_models_request) == ["provider_key", "api_key", *more]
    assert takes(ai_service._check_outbound_url) == ["provider_key", "url"]
    assert takes(ai_service.parse_response) == ["provider_key", "body"]
    assert takes(analytics._read_ai_config) == ["db"]
    assert takes(analytics._list_models_for) == ["db", "overrides"]
    for name in ("build_request", "build_models_request", "_check_outbound_url", "parse_response"):
        assert hasattr(getattr(ai_service, name), "__wrapped__"), f"{name} is upstream's own again"
    # used as they are
    assert takes(ai_service._openai_style_request)[:5] == ["url", "api_key", "model", "system", "user"]
    assert takes(ai_service._extract_tool_calls) == ["wire_format", "body"]
    assert takes(ai_service._ran_out_of_tokens) == takes(ai_service._refused) == ["body"]
    assert set(ai_service._PROVIDER_URL_PREFIXES) == set(ai_service.PROVIDERS) - {"local", "custom", "cloudflare_worker"}
    before = ai_service._hardened_client, ai_service.build_request, analytics._read_ai_config
    ai_local.install(), ai_use.install()
    assert before == (ai_service._hardened_client, ai_service.build_request, analytics._read_ai_config), "once is enough"


def test_upstreams_rule_for_other_providers_stays(client):
    for url in ("http://127.0.0.1:11434/v1", "https://127.0.0.1:11434/v1", "https://192.168.1.20/v1"):
        assert client.put("/api/analytics/ai-config", json={"provider": "custom", "model": "m", "endpoint_url": url}).status_code == 400
    with pytest.raises(AIProviderError):
        ai_service._check_outbound_url("openai", "http://127.0.0.1/")


# -- may it go -----------------------------------------------------------------


def test_a_clients_books_need_the_clients_yes_for_an_outside_ai(client, far, local):
    store.save_setting("ai_books", "client", "t")
    use(client)
    for what in ("test button", "model list"):
        assert ask(client, what).json()["detail"] == ai_use.NO_CONSENT
    assert not far.seen and ai_use.state()["why"] == ai_use.NO_CONSENT
    use(client, "local")
    assert ask(client).status_code == 200 and ai_use.state()["ready"], "an AI of one's own is not an outside one"
    use(client)
    store.save_setting("ai_consent", json.dumps({"who": "Pat", "date": "2026-12-01"}), "t")
    assert ask(client).status_code == 200 and ai_use.state()["consent"]["who"] == "Pat"


def test_the_months_limit(client, far, local):
    use(client, model="claude-opus-5-6")
    store.save_setting("ai_month_limit", "0.01", "t")
    # 1500 in at $4 and 200 out at $20 a million: $0.010
    assert direct(model="claude-opus-5-6") == "ok"
    assert ai_use.spent()[:2] == (Decimal("0.010"), 1)
    refused = ask(client)
    assert refused.status_code == 502 and "month's limit of $0.01" in refused.json()["detail"]
    assert ask(client, "model list").status_code == 200, "a list costs nothing"
    use(client, "local")
    assert ask(client).status_code == 200, "nor does an AI of one's own"
    store.save_setting("ai_month_limit", "0", "t")
    use(client)
    assert "limit for AI is $0" in ask(client).json()["detail"]
    store.save_setting("ai_month_limit", "", "t")
    assert ai_use.state()["month"] == {"spent": "0.01", "limit": "25.00", "requests": 1, "estimated": False}
    with store.write() as c:  # last month's is not this month's
        c.execute(sa.update(store.ai_spend).values(month="2020-01"))
    ai_use._note("local", "qwen3:14b", (10**6, 10**6), 0, 0)  # counted, and free
    assert ai_use.spent() == (0, 0, False)


# -- what it costs -------------------------------------------------------------


def test_each_providers_own_way_of_counting(db_engine, far):
    for provider, model, counted in [("anthropic", "m-1", (1500, 200)), ("gemini", "m-1", (1000, 500)), ("openai", "m-1", (1000, 200)), ("custom", "m-1", (1000, 200))]:
        assert direct(provider, model) == "ok"
        assert (date.today().isoformat()[:7], provider, model, *counted, 1, 0) in spend_rows()
    direct("custom")
    assert any(r[1] == "custom" and r[3:] == (2000, 400, 2, 0) for r in spend_rows())


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 0, "completion_tokens": 0}, {"prompt_tokens": None}, {"prompt_tokens": "12"}, [1], {"prompt_tokens": float("nan")}, {"prompt_tokens": True, "completion_tokens": [2]}, {"prompt_tokens": -5}])
def test_an_answer_without_numbers_is_guessed_from_its_length(usage, client, far):
    text = "y" * 4000
    body = said(text, usage=None) | {"usage": usage}
    far.answer = lambda request: httpx.Response(200, content=json.dumps(body))
    assert direct("openai", "gpt-6-sol") == text
    (_, _, _, t_in, t_out, n, unknown) = spend_rows()[0]
    assert (n, unknown) == (1, 1) and t_in > 10 and 1000 <= t_out < 1200
    assert ai_use.state()["month"]["estimated"] is True


def test_thinking_that_only_the_total_shows_is_counted(db_engine, far):
    """xAI's completion_tokens leave it out."""
    used = {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 6200, "completion_tokens_details": {"reasoning_tokens": 5000}}
    far.answer = lambda request: httpx.Response(200, json=said("ok", usage=None) | {"usage": used})
    assert direct("grok", "grok-4.7") == "ok"
    assert spend_rows()[0][3:] == (1000, 5200, 1, 0) and ai_use.spent()[0] == Decimal("0.0332")
    assert ai_use.usage({"usage": used | {"total_tokens": 1200}}) == ai_use.usage({"usage": used | {"total_tokens": None}}) == (1000, 200)


def test_half_a_count_is_completed_with_a_guess(client, far):
    text = "y" * 4000
    far.answer = lambda request: httpx.Response(200, json=said(text, usage=None) | {"usage": {"prompt_tokens": 1000}})
    assert direct("custom") == text
    t_in, t_out, n, unknown = spend_rows()[0][3:]
    assert (t_in, n, unknown) == (1000, 1, 1) and 1000 <= t_out < 1200


@pytest.mark.parametrize("kind", ["hex", "zlib", "idna", "rot13", "utf-16", "nonsense"])
def test_an_odd_charset_changes_nothing(kind, client, far):
    odd = {"Content-Type": f"application/json; charset={kind}"}
    use(client)
    far.answer = lambda request: httpx.Response(200, content=json.dumps(provider_says(request)).encode(), headers=odd)
    assert ask(client).json()["reply"] == "ok" and direct() == "ok"
    assert (1500, 200) in [r[3:5] for r in spend_rows()]
    far.answer = lambda request: httpx.Response(200, content=b"<html>", headers=odd)
    assert "not an answer" in ask(client).json()["detail"]


def test_a_question_that_was_sent_and_not_answered_is_counted(db_engine, far):
    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    def away(request):
        raise httpx.ConnectError("no", request=request)

    far.answer = away
    with pytest.raises(AIProviderError, match="Check the internet connection"):
        direct()
    assert not spend_rows()
    far.answer = slow
    with pytest.raises(AIProviderError, match="took too long"):
        direct()
    assert spend_rows()[0][5:] == (1, 1)
    for provider in ("anthropic", "openai", "gemini", "custom"):  # a thinking model may have used all its room
        with pytest.raises(AIProviderError, match="took too long"):
            direct(provider, "m-2")
        sent = json.loads(far.seen[-1].content)
        room = sent.get("max_completion_tokens") or sent.get("max_tokens") or sent["generationConfig"]["maxOutputTokens"]
        assert next(r[4:] for r in spend_rows() if r[1:3] == (provider, "m-2")) == (room, 1, 1) and room > 1000


def test_an_answer_reaches_the_person_when_the_count_cannot_be_written(client, far, monkeypatch, caplog):
    use(client)

    def full():
        raise sa.exc.OperationalError("x", {}, Exception("disk full"))

    monkeypatch.setattr(store, "write", full)
    assert ask(client).status_code == 200 and "could not be added" in caplog.text


def test_two_at_once_make_one_row(client):
    """The other's row comes between our look and our own."""
    ai_use._note("grok", "a", (1, 1), 0, 0)
    real, first = store.write, [True]
    from contextlib import contextmanager

    @contextmanager
    def write():
        with real() as c:
            if first and first.pop():
                raise sa.exc.IntegrityError("x", {}, Exception("unique"))
            yield c

    store.write, kept = write, store.write
    try:
        ai_use._note("grok", "a", (2, 2), 0, 0)
    finally:
        store.write = kept
    assert [r[3:] for r in spend_rows()] == [(3, 3, 2, 0)]


@pytest.mark.parametrize("provider, model, want", [
    ("anthropic", "claude-opus-5-6", (4, 20, True)), ("anthropic", "claude-haiku-4-5-20251001", (1, 5, True)), ("anthropic", "claude-opus-5", (5, 25, True)),
    ("anthropic", "claude-opus-5-9", (15, 75, False)), ("openai", "gpt-5-mini", ("0.25", 2, True)), ("openai", "gpt-5-pro", (30, 180, False)), ("openai", "gpt-5.5-pro", (30, 180, False)),
    ("openai", "gpt-5-2025-08-07", ("1.25", 10, True)), ("groq", "openai/gpt-oss-120b", ("0.33", "0.71", True)),
    ("cloudflare", "@cf/openai/gpt-oss-20b", ("0.20", "0.30", True)), ("cloudflare", "@cf/meta/llama", (2, 6, False)),
    ("custom", "anthropic/claude-sonnet-5-6", (2, 10, True)), ("custom", "my-model", (10, 50, False)), ("custom", "", (10, 50, False)), ("custom", "openai/gpt-5.5-pro", (30, 180, False)),
    # a gateway writes the number with a dot, and has names of its own for a price
    ("custom", "anthropic/claude-sonnet-5.6", (2, 10, True)), ("custom", "anthropic/claude-haiku-4.5:free", (1, 5, True)), ("custom", "openai/gpt-5-nano", ("0.50", 4, False)),
    ("openai", "gpt-4.1-mini", ("0.50", 4, False)),
])  # fmt: skip
def test_what_a_model_is_counted_at(provider, model, want):
    assert ai_use.price(provider, model) == (Decimal(str(want[0])), Decimal(str(want[1])), want[2])


def test_a_guess_that_stops_the_ai_says_so():
    assert "estimate" in ai_use._over(Decimal(25), Decimal(26), guessed=True)
    assert "estimate" not in ai_use._over(Decimal(25), Decimal(26))


def test_the_price_list_is_whole_and_goes_with_the_installed_app():
    listed = ai_use.prices()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", listed["as_of"])
    assert set(listed["providers"]) == set(ai_service._PROVIDER_URL_PREFIXES)
    for p in listed["providers"].values():
        assert p["source"].startswith("https://") and p["models"]
        for price in p["models"].values():
            assert 0 < Decimal(price["in"]) <= Decimal(price["out"])
            assert all(Decimal(price[k]) <= Decimal(p["unknown"][k]) for k in ("in", "out"))
    # the Windows and Mac packages take app/static whole, and no other data of ours
    assert (APP / "static") in ai_use._PRICES.parents


def test_a_company_from_before_gets_the_table(client):
    store.save_setting("x", "1", "t")
    with store.write() as c:
        store.ai_spend.drop(c)
        c.execute(sa.update(store.meta).where(store.meta.c.key == "schema").values(value="2"))
    assert ai_use.spent() == (0, 0, False)
    ai_use._note("grok", "a", (1, 1), 0, 0)
    assert len(spend_rows()) == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is started by forking it")
def test_on_real_files_with_several_people_asking_at_once():
    """The app as it is installed: a question is counted while its own reading
    of the books is still open, and none is lost."""
    office = shared_office()
    office.new_company()
    person, server = office.start(), LocalAI(answer=lambda body: said("ok"))
    try:
        no = person.put("/api/edition/ai", json={"local_url": server.url})
        assert no.status_code == 422 and "server" in no.json()["detail"]
        assert person.put("/api/edition/ai", json={"local_url": server.url, "local_on_server": True}).status_code == 200
        assert person.put("/api/edition/ai", json={"local_url": office.at}).status_code == 422, "the app itself"
        assert person.put("/api/analytics/ai-config", json={"provider": "local", "model": "m"}).status_code == 200
        assert person.get("/api/edition/ai").json()["where_text"] == "Stays on the server"
        cookies = dict(person.cookies)

        def one():
            with office.browser() as c:
                c.cookies.update(cookies)
                return c.post("/api/analytics/ai-insights?force=true").status_code

        assert at_once(6, one) == [200] * 6 and len(server.seen) == 6
        with sqlite3.connect(office.file) as c:
            assert c.execute("SELECT provider, model, tokens_in, tokens_out, requests, unknown FROM edition_ai_spend").fetchall() == [("local", "m", 720, 180, 6, 0)]
    finally:
        server.close()
        office.stop()


# -- what comes back -----------------------------------------------------------


@pytest.mark.parametrize("status, body, words", [
    (401, {"error": {"message": f"invalid x-api-key {KEY}"}}, "did not accept the key"), (403, {}, "did not accept the key"),
    (404, {"error": {"message": "no such model"}}, "does not have the model m-1"), (429, {"error": {"message": "Rate limit"}}, "takes no more questions for now"),
    (402, {}, "takes no more questions"), (529, b"<html>", "problem of its own"), (302, b"", "not followed"), (200, b"<html>", "not an answer"),
    (200, {"content": "hi"}, "empty answer"), (200, {"content": [{"type": "text", "text": 5}]}, "empty answer"), (200, {"stop_reason": "refusal", "content": []}, "declined"),
    (200, {"stop_reason": "max_tokens", "content": []}, "used up its room"), (200, [], "not an answer"),
])  # fmt: skip
def test_a_providers_troubles_are_sentences_without_the_key(status, body, words, client, far):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    far.answer = lambda request: httpx.Response(status, content=raw, headers={"Location": "https://evil.example/"})
    use(client)
    detail = ask(client).json()["detail"]
    assert words in detail and detail.startswith("Anthropic Claude ") and KEY not in detail
    assert len(far.seen) == 1


def test_geminis_key_is_in_the_address_and_in_no_sentence(client, far):
    far.answer = lambda request: httpx.Response(400, json={"error": {"message": f"API key not valid: {KEY}"}})
    use(client, "gemini")
    detail = ask(client).json()["detail"]
    assert "(key)" in detail and KEY not in detail


def test_a_key_that_cannot_be_sent(client, far):
    assert client.put("/api/analytics/ai-config", json={"provider": "openai", "model": "m-1", "api_key": "sk-\u201cabc\u201d"}).status_code == 200
    assert "character that cannot be sent" in ask(client).json()["detail"] and not far.seen


@pytest.mark.parametrize("provider, body", [
    ("anthropic", {"content": [{"type": "tool_use", "id": "1", "name": "list_customers", "input": None}, None, 4]}),
    ("gemini", {"candidates": [{"content": {"parts": [{"functionCall": {"name": "list_customers", "args": None}}, "x"]}}]}),
    ("openai", {"choices": [{"message": {"tool_calls": [{"function": {"name": "list_customers", "arguments": "[1"}}, 3, {"function": None}]}}]}),
])  # fmt: skip
def test_a_strange_tool_call_does_not_stop_the_page(provider, body, client, far):
    far.answer = lambda request: httpx.Response(200, json=body)
    tools = {"list_customers": ai_tools.TOOLS["list_customers"]}
    got = ai_service.call_with_tools(provider, KEY, "m-1", "q", tools, lambda _name, **given: {"given": given}, max_calls=1)
    assert got["tool_calls"][0]["params"] == {}


def test_odd_characters_and_numbers_do_not_stop_the_page(client, far):
    far.answer = lambda request: httpx.Response(200, content=b'{"content": [{"type": "text", "text": "Fuel \\ud83d is up"}], "x": NaN, "usage": {"input_tokens": 1e999, "output_tokens": 1}}')
    use(client)
    got = ask(client)
    assert got.status_code == 200 and got.json()["reply"] == "Fuel ? is up"
    assert ai_use.usage({"usage": {"input_tokens": float("inf"), "output_tokens": float("nan")}}) == (10**9, 0)


# -- what the pages show -------------------------------------------------------


def test_state_names_the_assistant_that_is_connected(client):
    """The drop area says who may look at papers, to everyone who drops one."""
    name = lambda: ai_use.state()["assistant"]  # noqa: E731
    made = lambda label: client.post("/api/tokens", json={"label": label, "role": "readonly"}).json()["id"]  # noqa: E731
    made("Web shop")
    assert name() == ""
    other = made("AI assistant (Cursor)")
    assert name() == "Cursor"
    claude = made("AI assistant (Claude Code)")
    assert name() == "Claude Code"
    store.save_setting("ai_off", "1", "t")
    assert name() == "", "nothing is let in while AI is off"
    store.save_setting("ai_off", "0", "t")
    store.save_setting("ai_books", "client", "t")
    assert name() == "", "nor before the client agreed"
    store.save_setting("ai_books", "own", "t")
    for token in (other, claude):
        client.put(f"/api/tokens/{token}", json={"is_active": False})
    assert name() == ""
    made("AI assistant")
    assert name() == "Your AI assistant"


def test_state(client, far, local, monkeypatch):
    now = ai_use.state()
    assert (now["provider"], now["where"], now["where_text"], now["ready"]) == ("", "", "", False) and "No AI is chosen" in now["why"]
    use(client, "openai", "gpt-6-sol")
    now = ai_use.state()
    assert (now["where"], now["where_text"], now["label"], now["ready"], now["why"]) == ("provider", "Sent to OpenAI", "OpenAI", True, "")
    use(client, "custom")
    assert ai_use.state()["where_text"] == "Sent to 93.184.216.34", "whose it is, only the address says"
    use(client, "openai", "")
    assert "No model is chosen for OpenAI" in ai_use.state()["why"]
    client.put("/api/analytics/ai-config", json={"provider": "grok", "model": "x"})
    now = ai_use.state()  # the key is OpenAI's: there is no AI until Grok's own is entered
    assert (now["provider"], now["model"], now["label"], now["where_text"]) == ("", "", "", "") and "No AI is chosen" in now["why"]
    use(client, "local")
    now = ai_use.state()
    assert (now["where"], now["where_text"], now["ready"]) == ("computer", "Stays on this computer", True)
    use(client, "local", "kimi:cloud")
    assert ai_use.state()["why"] == ai_local.IN_THE_CLOUD
    use(client, "local")
    store.save_setting("ai_local_scope", "network", "t")
    assert ai_use.state()["where"] == "computer", "localhost stays localhost"
    store.save_setting("ai_local_url", "http://192.168.1.20:11434", "t")
    assert ai_use.state()["where_text"] == "Stays on your network"
    monkeypatch.setenv("SLOWBOOKS_SERVER_MODE", "1")
    assert ai_use.state()["why"] == ai_local.SERVER_OFF
    store.save_setting("ai_local_url", "", "t")
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE")
    assert "not set up yet" in ai_use.state()["why"]
    store.save_setting("ai_off", "1", "t")
    assert ai_use.state()["off"] and ai_use.state()["why"] == ai_use.OFF
    assert KEY not in json.dumps(ai_use.state())


# -- an AI assistant's connection ----------------------------------------------


@pytest.mark.parametrize("setting, value, words", [("ai_off", "1", "turned off all AI"), ("ai_books", "client", "has not agreed")])
def test_the_switch_closes_the_door_to_claude_code_too(setting, value, words, client, unauthed_client, seed_accounts):
    token, shop = _token(client), _token(client, label="Web shop")
    ours = {"Authorization": f"Bearer {token}"}
    opened = _rpc(unauthed_client, token, "initialize", _HELLO)
    sid = opened.headers["mcp-session-id"]
    store.save_setting(setting, value, "t")
    answers = [
        _rpc(unauthed_client, token, "initialize", _HELLO),
        _rpc(unauthed_client, token, "tools/list", sid=sid),
        _rpc(unauthed_client, token, "tools/call", {"name": "search", "arguments": {"query": "a"}}, sid=sid),
        unauthed_client.get("/api/customers", headers=ours),
        unauthed_client.post("/api/vendors", headers=ours, json={"name": "Zeta"}),
    ]
    for got in answers:
        assert got.status_code == 403 and words in got.json()["detail"], got.text
    assert unauthed_client.get("/api/customers", headers={"Authorization": f"Bearer {shop}"}).status_code == 200, "a program that is no AI goes on"
    assert client.get("/api/customers").status_code == 200
    store.save_setting(setting, "", "t")
    assert _rpc(unauthed_client, token, "tools/list", sid=sid).status_code == 200


# -- /api/edition/ai -----------------------------------------------------------


def put(client, **body):
    return client.put("/api/edition/ai", json=body)


def test_the_page_reads_and_saves(client, local):
    seen = client.get("/api/edition/ai").json()
    assert seen["admin"] and seen["local"] == {"url": local.url, "scope": "computer", "server": False, "allowed": True, "key": False}
    assert [p["key"] for p in seen["providers"]][-1] == "local"
    got = put(client, off=True, books="client", consent={"who": " Pat Doe ", "date": "2026-12-01"}, month_limit="40", local_url="HTTP://127.0.0.1:1234/v1", local_scope="network")
    assert got.status_code == 200, got.text
    got = got.json()
    assert got["off"] and got["books"] == "client" and got["consent"] == {"who": "Pat Doe", "date": "2026-12-01"}
    assert got["month"]["limit"] == "40.00" and got["local"]["url"] == "http://127.0.0.1:1234" and got["local"]["scope"] == "network"
    got = put(client, consent=None, month_limit=None, local_url="").json()
    assert got["consent"] is None and got["month"]["limit"] == "25.00" and got["local"]["url"] == "" and got["off"], "what is not named stays"


@pytest.mark.parametrize("body", [
    {"local_url": "http://169.254.169.254"}, {"local_url": "http://8.8.8.8:11434", "local_scope": "network"}, {"local_url": "http://192.168.1.20:11434"},
    {"local_url": "http://user:password@localhost:1"}, {"local_url": "http://localhost:3001"}, {"local_scope": "internet"}, {"month_limit": "-1"},
    {"month_limit": "NaN"}, {"consent": {"who": " ", "date": "2026-12-01"}}, {"consent": {"who": "Pat", "date": "2999-01-01"}}, {"consent": {"who": "Pat"}},
    {"books": "theirs"}, {"surprise": 1},
])  # fmt: skip
def test_what_the_page_may_not_save(body, client, local, monkeypatch):
    monkeypatch.setenv("APP_PORT", "3001")
    before = client.get("/api/edition/ai").json()
    assert put(client, **body, off=True).status_code == 422
    assert client.get("/api/edition/ai").json() == before


def test_choosing_the_network_again_looks_at_the_address(client):
    put(client, local_url="http://192.168.1.20:11434", local_scope="network")
    assert put(client, local_scope="computer").status_code == 422


def sign_in_as(client, role):
    client.post("/api/users", json={"username": f"{role}1", "password": "test-password-123", "role": role, "display_name": role})
    client.post("/api/auth/logout")
    got = client.post("/api/auth/login", json={"username": f"{role}1", "password": "test-password-123"})
    assert got.status_code == 200, got.text


def test_who_may(client, unauthed_client, local):
    token = client.post("/api/tokens", json={"label": "Web shop", "role": "bookkeeper"}).json()["token"]
    assert unauthed_client.put("/api/edition/ai", json={"off": True}, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    sign_in_as(client, "bookkeeper")
    seen = client.get("/api/edition/ai").json()
    assert not seen["admin"] and seen["local"]["url"] == ""
    for body in ({"off": False}, {"off": True, "month_limit": "100"}, {"books": "own"}, {"local_url": ""}):
        assert put(client, **body).status_code == 403
    assert client.get("/api/edition/ai/local/find").status_code == 403
    assert client.post("/api/edition/ai/local/test", json={"url": local.url, "model": "m"}).status_code == 403
    assert put(client, off=True).json()["off"] is True
    assert put(client, off=False).status_code == 403, "stopped by a bookkeeper, started by an administrator"


def test_a_kept_analysis_is_gone_when_ai_is_turned_off(client, seed_accounts, far):
    use(client)
    path = ASKS["insights"][1].split("?")[0]
    assert client.post(path).status_code == 200 and client.post(path).json()["cached"]
    put(client, off=True)
    assert client.post(path).status_code == 502


def test_find_and_try_from_the_page(client, monkeypatch):
    from tests.edition.ai_server import good_model

    server = LocalAI()
    try:
        monkeypatch.setattr(ai_local, "KNOWN", {server.port: "LM Studio"})
        found = client.get("/api/edition/ai/local/find").json()
        assert found == [{"name": "LM Studio", "url": server.url, "models": ["qwen3:14b"], "version": None}]
        tried = client.post("/api/edition/ai/local/test", json={"url": found[0]["url"], "model": "qwen3:14b"}).json()
        assert tried["ask"] and tried["insights"] and set(tried) == {"insights", "ask", "prepare", "pages", "seconds", "sentence"}
        assert client.post("/api/edition/ai/local/test", json={"url": "http://169.254.169.254", "model": "m"}).status_code == 422
        assert server.answer is good_model
        put(client, off=True)
        refused = client.post("/api/edition/ai/local/test", json={"url": found[0]["url"], "model": "qwen3:14b"})
        assert refused.status_code == 502 and refused.json()["detail"] == ai_use.OFF
        put(client, off=False)
        server.close()
        gone = client.post("/api/edition/ai/local/test", json={"url": found[0]["url"], "model": "qwen3:14b"})
        assert gone.status_code == 502 and "Start it" in gone.json()["detail"]
    finally:
        server.close()


def test_the_model_list_of_a_local_ai_before_it_is_chosen(client, local):
    got = client.post("/api/analytics/ai-models", json={"provider": "local"})
    assert got.status_code == 200 and got.json()["models"] == [{"id": "qwen3:14b", "label": "qwen3:14b"}]


def test_looking_at_another_address_changes_nothing(client, local, monkeypatch):
    use(client, "local")
    other = LocalAI(models=("llama3:8b", "x:cloud"))
    before = client.get("/api/edition/ai").json()

    def look(url, **more):
        return client.post("/api/edition/ai/local/look", json={"url": url, **more})

    try:
        assert look(other.url).json() == {"models": ["llama3:8b"]}
        assert look(other.url, scope="computer").status_code == 200
        monkeypatch.setenv("APP_PORT", "3001")
        for url in ("http://8.8.8.8:11434", "http://169.254.169.254", "http://localhost:3001", "no address"):
            assert look(url).status_code == 422, url
        assert look("http://192.168.1.20:11434", scope="computer").status_code == 422
    finally:
        other.close()
    gone = look(other.url)
    assert gone.status_code == 502 and "Start it" in gone.json()["detail"]
    assert client.get("/api/edition/ai").json() == before
    assert ask(client).status_code == 200 and local.seen[-1][0] == "POST", "the one in use answers still"
    put(client, off=True)
    assert look(local.url).json()["detail"] == ai_use.OFF
    sign_in_as(client, "bookkeeper")
    assert look(local.url).status_code == 403


def test_the_model_list_for_a_key_kept_while_a_local_ai_is_in_use(client, far, local):
    use(client)  # Anthropic's key
    use(client, "local")
    got = client.post("/api/analytics/ai-models", json={"provider": "anthropic"})
    assert got.status_code == 200 and got.json()["models"][0]["id"] == "m-1"
    assert far.seen[0].url.host == "api.anthropic.com" and far.seen[0].headers["x-api-key"] == KEY
    other = client.post("/api/analytics/ai-models", json={"provider": "openai"})
    assert other.status_code == 400 and "No API key saved for OpenAI" in other.json()["detail"] and len(far.seen) == 1


def test_no_key_in_the_log(client, far, caplog):
    """httpx notes every address it calls, and Gemini's has the key in it."""
    caplog.set_level("DEBUG")
    use(client, "gemini")
    caplog.clear()
    assert ask(client).status_code == 200
    assert KEY not in caplog.text


# -- papers --------------------------------------------------------------------


def test_the_choice_that_an_ai_reads_papers(client, unauthed_client, local):
    shown = client.get("/api/edition/ai").json()
    assert shown["pages"] is False and shown["page_cost"] == "" and shown["assistant_photos"] is False
    assert client.put("/api/edition/ai", json={"pages": True}).json()["pages"] is True
    assert ai_use.state()["pages"] and store.setting("ai_pages") == "1"
    assert client.put("/api/edition/ai", json={"month_limit": "5"}).json()["pages"] is True, "another choice leaves it"
    assert client.put("/api/edition/ai", json={"pages": False}).json()["pages"] is False
    assert unauthed_client.put("/api/edition/ai", json={"pages": True}).status_code == 401


def test_a_model_that_cannot_see_is_not_chosen_to_read_papers(client, local, monkeypatch):
    monkeypatch.setattr(ai_local, "_known", {})
    local.own["/api/show"] = {"capabilities": ["completion"]}
    use(client, "local", "qwen3:14b")
    refused = client.put("/api/edition/ai", json={"pages": True})
    assert refused.status_code == 422 and refused.json()["detail"] == ai_local.BLIND and not ai_use.state()["pages"]
    monkeypatch.setattr(ai_local, "_known", {})
    local.own["/api/show"] = {"capabilities": ["completion", "vision"]}
    assert client.put("/api/edition/ai", json={"pages": True}).status_code == 200


@pytest.mark.parametrize("provider, model, words", [
    ("anthropic", "claude-haiku-4-5", "A page costs about a cent."),
    ("anthropic", "claude-haiku-5-5", "A page costs less than a cent."),
    ("anthropic", "claude-sonnet-5-6", "A page costs about 2 cents."),
    ("anthropic", "claude-opus-5-6", "A page costs about 5 cents."),
    ("anthropic", "claude-new-9", "A page costs at most about 19 cents, by PraxeumBooks' estimate."),
    ("local", "qwen3-vl:8b", "It costs nothing: the AI is your own."),
    ("", "", ""),
    ("anthropic", "", ""),
])  # fmt: skip
def test_what_a_page_costs(provider, model, words):
    assert ai_use.page_cost(provider, model) == words


def test_a_picture_is_not_counted_by_its_letters(client, far):
    """An answer that does not say what it used, or none at all."""
    picture = "data:image/jpeg;base64," + "Ab3+" * 100_000
    body = {"model": "m-1", "messages": [{"role": "user", "content": [{"type": "text", "text": "word " * 800}, {"type": "image_url", "image_url": {"url": picture}}]}]}
    for answer in (httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}), httpx.ReadTimeout("slow")):

        def send(_request, answer=answer):
            if isinstance(answer, Exception):
                raise answer
            return answer

        far.answer = send
        with ai_service._hardened_client(5) as c:
            try:
                c.request("POST", "https://api.openai.com/v1/chat/completions", headers={}, json=body)
            except AIProviderError:
                pass
    [(_, _, _, into, _, requests, unknown)] = spend_rows()
    assert requests == unknown == 2 and 2 * 6000 <= into < 2 * 6200, into
    assert ai_use._weight("word " * 1000) == 5000, "words are counted by their letters"


def test_who_may_prepare_entries(client, far, local):
    """An AI company's may; one of the person's own once it has shown that it
    can, at the address and with the model in use."""
    def now():
        return ai_use.state()["prepares"], ai_use.state()["prepares_why"]

    use(client)
    assert now() == (True, "")
    store.save_setting("ai_off", "1", "t")
    assert now() == (False, ai_use.OFF)
    store.save_setting("ai_off", "0", "t")
    use(client, "local", "m-2")
    base = ai_local.address().base
    good = {"base": base, "model": "m-2", "ask": True, "prepare": True, "at": "2026-12-29"}
    bad = (good | {"prepare": False}, good | {"model": "m-1"}, good | {"base": "http://127.0.0.1:1/v1"}, good | {"prepare": "yes"})
    for kept in (None, "junk", "null", "7", "[3, null]", json.dumps(good), *(json.dumps([one]) for one in bad)):
        store.save_setting("ai_local_tested", kept, "t")
        assert now() == (False, ai_use.CANNOT_PREPARE), kept
        assert ai_use.state()["ready"], "it answers questions all the same"
    store.save_setting("ai_local_tested", json.dumps([*bad[1:3], good]), "t")
    assert now() == (True, "")


def test_what_a_model_showed_is_kept_for_it_alone(client, local, monkeypatch):
    use(client, "local", "m-2")

    def tries(model, prepares):
        monkeypatch.setattr(ai_local, "test", lambda *a: {"insights": True, "ask": True, "prepare": prepares, "sentence": "x"})
        assert client.post("/api/edition/ai/local/test", json={"url": local.url, "model": model, "scope": "computer"}).status_code == 200
        return client.get("/api/edition/ai").json()["prepares"]

    assert tries("m-1", True) is False
    assert tries("m-2", True) is True
    assert tries("m-1", False) is True, "another one that fails does not take the one in use its word"
    assert tries("m-2", False) is False, "the newest trial of a model counts"
    for n in range(20):
        tries(f"other-{n}", True)
    assert len(json.loads(store.setting("ai_local_tested"))) == 8


def test_what_closes_the_box_and_what_closes_the_connection(client, far, local):
    use(client)
    store.save_setting("ai_books", "client", "t")
    assert ai_use.closed_to_ours() == ai_use.closed_to_assistants() == ai_use.NO_CONSENT
    use(client, "local")
    assert ai_use.closed_to_ours() is None and ai_use.closed_to_assistants() == ai_use.NO_CONSENT
    store.save_setting("ai_off", "1", "t")
    assert ai_use.closed_to_ours() == ai_use.OFF
