"""What the Inbox's page relies on in the server's own answers: the sentence
that makes it ask for the password, and an undo that has nothing to undo."""

import re
from pathlib import Path

from app.edition import proposals, routes

INBOX_JS = Path(__file__).resolve().parents[2] / "app/static/edition/inbox.js"


def _journal(accounts):
    lines = [{"account_id": accounts["6000"].id, "debit": "5.00"}, {"account_id": accounts["1000"].id, "credit": "5.00"}]
    return {"method": "POST", "template": "/api/journal", "path": "/api/journal", "query": [],
            "body": {"date": "2026-12-01", "description": "Parking", "lines": lines}}


def _saved(step):
    ref, _ = proposals.save([step], origin="ai", proposer="AI assistant (Claude Code)")
    return ref, proposals.seen_hash(proposals.get(ref))


def test_the_page_knows_the_servers_question_for_the_password(client, seed_accounts):
    ref, seen = _saved(_journal(seed_accounts))
    asks = re.compile(re.search(r"/(\\byour password\\b)/i", INBOX_JS.read_text(encoding="utf-8"))[1], re.I)
    said = []
    for password in (None, "wrong"):
        r = client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen, "password": password})
        assert r.status_code == 403 and r.headers["X-Edition-Password"] == "ask"
        assert asks.search(r.json()["detail"]), r.json()
        said.append(r.json()["detail"])
    assert len(set(said)) == 2
    r = client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen, "password": "test-password-123"})
    assert (r.status_code, r.json()["state"]) == (200, "applied"), r.text


def test_too_many_wrong_passwords_is_a_sentence_the_page_can_show(client, seed_accounts):
    """The page's request helper puts its own words in place of a 429's."""
    ref, seen = _saved(_journal(seed_accounts))
    routes._wrong.clear()
    try:
        for _ in range(routes._MAX_WRONG + 1):
            r = client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen, "password": "wrong"})
        assert (r.status_code, r.json()["detail"]) == (403, "Too many wrong passwords. Try again in ten minutes.")
    finally:
        routes._wrong.clear()


def test_what_has_no_way_back_is_never_called_undone(client, seed_accounts):
    made = client.post("/api/journal", json=_journal(seed_accounts)["body"])
    assert made.status_code == 201, made.text
    path = f"/api/journal/{made.json()['id']}/void"
    ref, seen = _saved({"method": "POST", "template": "/api/journal/{entry_id}/void", "path": path, "query": [], "body": None})
    r = client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen, "password": "test-password-123"})
    assert r.json()["state"] == "applied", r.text
    r = client.post(f"/api/edition/proposals/{ref}/undo")
    assert r.status_code == 409 and "cannot be undone" in r.json()["detail"]
    assert proposals.get(ref)["state"] == "applied"
