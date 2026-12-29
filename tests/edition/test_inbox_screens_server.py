"""What the Inbox's page relies on in the server's own answers: the sentence
that makes it ask for the password, an undo that has nothing to undo, and what
the other parts add to it (routes.MORE)."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.edition import gatekeeper, policy, proposals, routes, store
from app.main import app
from tests.edition.test_tax_season import as_role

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


def test_the_screens_tests_play_the_servers_own_part(client, seed_accounts):
    """The browser tests run on stand-ins: what those say has the same names."""
    from tests.edition.ai_fake import AI
    from tests.edition.inbox_fake import item

    real, fake = client.get("/api/edition/ai").json(), AI("local", "m").state()
    assert set(real) == set(fake) and set(real["local"]) == set(fake["local"])
    ref, _ = _saved(_journal(seed_accounts))
    listed = next(i for i in client.get("/api/edition/inbox").json()["items"] if i["ref"] == ref)
    whole = client.get(f"/api/edition/proposals/{ref}").json()
    played = item(ref, "x", "5.00", [])
    assert set(listed) <= set(played) and set(whole) == set(played), set(whole) ^ set(played)


# -- what the other parts add (routes.MORE) ------------------------------------


@pytest.fixture
def more(monkeypatch):
    monkeypatch.setattr(routes, "MORE", {"reminders": lambda request: {"n": 1, "count": 5}, "month": lambda request: {"n": 0, "text": "November is over."}})
    return routes.MORE


def _shown(who):
    return who.get("/api/edition/count"), who.get("/api/edition/inbox").json()["more"]


def test_what_another_part_adds_is_shown_and_counted(client, more):
    more["nothing"] = lambda request: None
    count, shown = _shown(client)
    assert shown == {"reminders": {"n": 1, "count": 5}, "month": {"n": 0, "text": "November is over."}}
    assert count.json() == {"ready": 0, "needs_you": 1, "waiting": 1, "to_read": 0, "reminders": 0, "more": 1}
    assert client.get("/api/edition/inbox?group=needs_you").json()["more"] == shown
    assert client.get("/api/edition/inbox?group=ready").json()["more"] == client.get("/api/edition/inbox?group=done").json()["more"] == {}


def test_a_part_that_fails_is_left_out_and_the_inbox_opens(client, more, caplog):
    def broken(request):
        raise RuntimeError("no such column")

    more.update(broken=broken, without_a_number=lambda request: {"text": "?"})
    count, shown = _shown(client)
    assert (count.status_code, count.json()["more"], set(shown)) == (200, 1, {"reminders", "month"})
    assert "'broken'" in caplog.text and "'without_a_number'" in caplog.text


def test_a_newer_versions_file_is_said_not_left_out(client, more):
    def newer(request):
        raise store.NewerThanThisApp

    more["newer"] = newer
    for path in ("count", "inbox"):
        said = client.get(f"/api/edition/{path}")
        assert said.status_code == 503 and "newer version" in said.json()["detail"], path


def test_only_who_decides_is_asked(client, unauthed_client, more, monkeypatch):
    """Customers' names and a month's figures: not for a token, for a sign-in
    that decides nothing, or in the file an accountant was given."""
    asked = []
    more["asked"] = lambda request: asked.append(request)
    for role in ("readonly", "accountant"):
        count, shown = _shown(as_role(client, role))
        assert count.status_code == 403 and shown == {}, role
    for label in ("AI assistant (Claude Code)", "My own script"):
        token = client.post("/api/tokens", json={"label": label, "role": "bookkeeper"}).json()["token"]
        unauthed_client.headers["Authorization"] = f"Bearer {token}"
        assert unauthed_client.get("/api/edition/inbox").json()["more"] == {}, label
        assert unauthed_client.get("/api/edition/count").json().get("more", 0) == 0, label
    # whatever role its session may ever name
    assert routes._more(SimpleNamespace(state=SimpleNamespace(token_principal={"label": "x"}), session={"role": "admin"})) == {}
    with monkeypatch.context() as copy:
        copy.setattr("app.services.accountants_copy.mode", lambda: {"dividing_date": "2026-11-30"})
        count, shown = _shown(client)
        assert (count.json()["more"], shown) == (0, {})
    assert asked == []
    count, shown = _shown(as_role(client, "bookkeeper"))
    assert (count.json()["more"], set(shown)) == (1, {"reminders", "month"}) and len(asked) == 2


def test_no_ai_may_read_reminders_or_month_end():
    paths = {r[2] for r in gatekeeper._table(app) if str(r[2]).startswith(("/api/edition/reminders", "/api/edition/month"))}
    assert paths and all(policy.refused(p) for p in paths)
    assert all(policy.refused(f"/api/edition/{p}") for p in ("reminders", "reminders/{invoice_id}", "month/{month}", "month/{month}/papers"))
