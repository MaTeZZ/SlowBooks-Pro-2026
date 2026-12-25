"""The Beeon.net edition's AI: AI Insights with the person's own provider and
key. The upstream project's relay connection is left out: nothing in Settings,
no route, and no contact with the relay when the app starts."""

import threading
from pathlib import Path

import pytest

from app.main import app
from app.services import ai_service, switchboard_link

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "status"),
        ("post", "connect"),
        ("post", "add"),
        ("post", "take-off"),
        ("post", "code"),
        ("post", "disconnect"),
        ("post", "dismiss"),
    ],
)
def test_every_relay_route_is_not_found(client, method, path):
    assert getattr(client, method)(f"/api/switchboard/{path}").status_code == 404


def test_the_api_description_does_not_list_the_relay():
    assert not [p for p in app.openapi()["paths"] if "switchboard" in p]


def test_starting_the_app_starts_no_relay_thread(monkeypatch):
    monkeypatch.setattr(
        threading, "Thread", lambda *a, **k: pytest.fail("a relay thread was started")
    )
    switchboard_link.start_in_background()


def test_settings_offers_ai_insights_and_no_relay():
    js = (ROOT / "app/static/js/settings.js").read_text(encoding="utf-8")
    assert 'id="settings-ai"' in js
    for gone in ('id="settings-switchboard"', 'id="switchboard-relay"', "sbplive"):
        assert gone not in js
    news = (ROOT / "app/static/whats-new.json").read_text(encoding="utf-8")
    assert "Connect to AI assistant" not in news


def test_your_own_provider_can_be_chosen():
    keys = set(ai_service.PROVIDERS)
    assert {"anthropic", "openai", "gemini", "grok", "groq", "custom"} <= keys


# -- the person's own Claude Code: /api/mcp ------------------------------------


def _token(client, role="bookkeeper", label="AI assistant (Claude Code)"):
    made = client.post("/api/tokens", json={"label": label, "role": role})
    assert made.status_code == 201, made.text
    return made.json()["token"]


def _rpc(client, token, method, params=None, sid=None):
    headers = {"Authorization": f"Bearer {token}"}
    if sid:
        headers["Mcp-Session-Id"] = sid
    return client.post(
        "/api/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


_HELLO = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
}


def test_the_door_takes_a_token_and_nothing_else(client, unauthed_client):
    hello = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": _HELLO}
    assert unauthed_client.post("/api/mcp", json=hello).status_code == 401
    # a signed-in browser is not a token
    assert client.post("/api/mcp", json=hello).status_code == 401


@pytest.mark.parametrize("role", ["bookkeeper", "readonly", "accountant"])
def test_a_token_of_any_role_opens_a_session(client, unauthed_client, role):
    token = _token(client, role)
    hello = _rpc(unauthed_client, token, "initialize", _HELLO)
    assert hello.status_code == 200, hello.text
    info = hello.json()["result"]["serverInfo"]
    assert info["name"] == "praxeumbooks" and "websiteUrl" not in info
    sid = hello.headers["mcp-session-id"]
    tools = _rpc(unauthed_client, token, "tools/list", sid=sid).json()["result"]
    assert {"context", "create_invoice", "api_get"} <= {
        t["name"] for t in tools["tools"]
    }
    # a session belongs to the token that opened it
    other = _token(client, role, "AI assistant (Claude Code) 2")
    assert _rpc(unauthed_client, other, "tools/list", sid=sid).status_code == 404
    gone = unauthed_client.delete(
        "/api/mcp",
        headers={"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid},
    )
    assert gone.status_code == 200
    assert _rpc(unauthed_client, token, "tools/list", sid=sid).status_code == 404


def test_a_revoked_token_is_shut_out(client, unauthed_client):
    token = _token(client)
    row = client.get("/api/tokens").json()[-1]
    client.put(f"/api/tokens/{row['id']}", json={"is_active": False})
    assert _rpc(unauthed_client, token, "initialize", _HELLO).status_code == 401


def test_waiting_calls_leave_the_servers_own_threads_free():
    """A tool's request needs one of the server's worker threads while the
    call waits: the calls must never be taken from the same workers."""
    import inspect

    from app.edition import mcp_door

    src = inspect.getsource(mcp_door._serve)
    assert "limiter=_limiter" in src
    assert "run_in_threadpool" not in inspect.getsource(mcp_door)


def test_tax_and_bank_numbers_are_hidden_from_an_ai():
    from app.edition.masking import HIDDEN, hide

    got = hide(
        {
            "name": "Acme",
            "tax_id": "12-3456789",
            "ssn_last_four": "6789",
            "notes": "W-9 says 12-3456789 and 123-45-6789; call 555-0100",
            "accounts": [{"account_number": "1000", "name": "Checking"}],
            "bank": {"routing_number": "021000021", "account_number": "4321"},
            "external": {"account_number": "000123456789"},
            "invoice_number": "INV-2026-0001",
            "has_tax_id": True,
            "empty": {"tax_id": None},
        }
    )
    assert got["tax_id"] == got["ssn_last_four"] == HIDDEN
    assert got["notes"] == f"W-9 says {HIDDEN} and {HIDDEN}; call 555-0100"
    assert got["accounts"] == [{"account_number": "1000", "name": "Checking"}]
    assert got["bank"] == {"routing_number": HIDDEN, "account_number": HIDDEN}
    assert got["external"]["account_number"] == HIDDEN
    assert got["invoice_number"] == "INV-2026-0001" and got["has_tax_id"] is True
    assert got["empty"] == {"tax_id": None}


def test_the_stand_in_is_never_written_back():
    from app.edition.masking import HIDDEN
    from app.edition.mcp_door import _never_sends_back

    sent = []
    transport = _never_sends_back(lambda *a: sent.append(a) or (200, {}, {}))
    status, answer, _ = transport("PUT", "/api/vendors/1", {}, {"tax_id": HIDDEN}, None)
    assert status == 400 and "Leave that field out" in answer["detail"] and not sent
    assert transport("GET", "/api/vendors/1", {}, None, None)[0] == 200


def test_every_tool_that_changes_the_books_asks_the_person_first(
    client, unauthed_client
):
    token = _token(client)
    sid = _rpc(unauthed_client, token, "initialize", _HELLO).headers["mcp-session-id"]
    tools = _rpc(unauthed_client, token, "tools/list", sid=sid).json()["result"][
        "tools"
    ]
    asks = {
        t["name"]
        for t in tools
        if t.get("_meta", {}).get("anthropic/requiresUserInteraction") is True
    }
    reads = {t["name"] for t in tools if t["annotations"].get("readOnlyHint") is True}
    assert {"create_invoice", "record_payment", "void_record", "post_operation"} <= asks
    assert asks | reads == {t["name"] for t in tools} and not asks & reads
