"""Who may open Month end and who decides, and that reading it writes nothing."""

import pytest

from app.database import engine
from app.edition import month as m, policy, routes
from app.services import accountants_copy
from tests.edition.month_books import NOV, TODAY, Shop
from tests.edition.test_tax_season import as_role

GETS = (NOV, f"{NOV}/papers", f"{NOV}/unusual", f"{NOV}/books-check")
WRITES = (("PUT", f"{NOV}/marks", {"item": "bills_due", "state": "fine", "seen": "1"}), ("POST", f"{NOV}/sign", {"seen": "x" * 64, "note": "x"}), ("PUT", "/api/edition/month/settings", {"line": False}))


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(m, "today", lambda: TODAY)


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Shop(client, db_session).start("2026-11-01")


def test_every_role_reads_and_two_decide(shop):
    for role, may in (("admin", True), ("bookkeeper", True), ("accountant", False), ("readonly", False)):
        who = shop.client if role == "admin" else as_role(shop.client, role)
        for path in GETS:
            assert who.get(path).status_code == 200, (role, path)
        assert who.get(NOV).json()["signoff"]["may"] is may, role
        for method, path, body in WRITES:
            status = who.request(method, path, json=body).status_code
            assert (status == 403) is not may, (role, path, status)


@pytest.mark.parametrize("label", ["AI assistant (Claude Code)", "My own script"])
def test_no_token_reads_or_writes_any_of_it(shop, unauthed_client, label):
    token = shop.post("/api/tokens", label=label, role="bookkeeper")["token"]
    unauthed_client.headers["Authorization"] = f"Bearer {token}"
    for path in GETS:
        assert unauthed_client.get(path).status_code == 403, path
    for method, path, body in WRITES:
        assert unauthed_client.request(method, path, json=body).status_code == 403, path
    assert policy.refused("/api/edition/month/{month}/papers")


def test_nobody_signed_in(shop, unauthed_client):
    for path in GETS:
        assert unauthed_client.get(path).status_code == 401, path


def test_in_an_accountants_copy_it_is_read_and_nothing_decided(shop, monkeypatch):
    monkeypatch.setattr(accountants_copy, "mode", lambda: {"company": "x"})
    page = shop.page()
    assert page["signoff"]["may"] is False and page["signoff"]["state"] == "none"
    assert routes._more is not None and shop.get("/api/edition/inbox")["more"] == {}


@pytest.mark.parametrize("month, status, says", [("2026-13", 422, "written like"), ("nonsense", 422, "written like"), ("2026-1", 422, "written like"), ("0000-01", 422, "written like"), ("2027-01", 404, "January 2027 has not begun yet.")])
def test_which_months(shop, month, status, says):
    for what in ("", "/papers", "/unusual", "/books-check"):
        assert says in shop.get(f"/api/edition/month/{month}{what}", status=status)["detail"]
    assert shop.client.put(f"/api/edition/month/{month}/marks", json={"item": "bills_due", "state": None}).status_code == status


def test_reading_writes_nothing(shop, db_session):
    """Not into the books, and in a company that never used it not a table."""
    shop.expense("Shell", "2026-11-09", 100, shop.fuel)

    def all_of_it():
        with db_session.get_bind().connect() if hasattr(db_session.get_bind(), "connect") else engine.connect() as c:
            raw = c.connection.dbapi_connection
            return raw.total_changes, sorted(r[0] for r in raw.execute("SELECT name FROM sqlite_master"))

    before = all_of_it()
    for month in ("2026-11", "2026-12"):
        for what in ("", "/papers", "/unusual", "/books-check"):
            shop.get(f"/api/edition/month/{month}{what}")
    shop.get("/api/edition/inbox")
    after = all_of_it()
    assert after == before and not [n for n in after[1] if n.startswith("edition_month")]


def test_the_figures_and_the_yes_are_of_one_moment(shop, monkeypatch):
    """An entry saved while the page is worked out: it is worked out again."""
    from app.edition.month import look

    real, asked = look.look, []

    def look_then_save(db, month, **more):
        found = real(db, month, **more)
        asked.append(1)
        if len(asked) == 1:
            shop.expense("Shell", "2026-11-09", 100, shop.fuel)
        return found

    monkeypatch.setattr(look, "look", look_then_save)
    page = shop.page()
    assert len(asked) == 2 and page["look"]["figures"]["spent"] == "100.00"


def test_a_company_that_reports_in_weeks_reads_it(shop):
    assert shop.page()["weeks"] is None
    shop.put("/api/settings", fiscal_calendar="445")
    assert "calendar months" in shop.page()["weeks"]
