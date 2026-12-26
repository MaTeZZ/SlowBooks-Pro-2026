"""The app stopped in the middle of a statement, at every point of its yes and
of its undo: the next start goes on, and no line is in the books twice."""

import os
import signal
import subprocess
import sys

import httpx
import pytest

from tests.edition.real_app import ROOT, shared_office

# made in a process of its own: the queue that reads papers does it in the app
PROPOSE = """
import sys
import app.main
from app.edition import statements
from tests.edition.statement_books import reading
from datetime import date
import calendar
for month in range(1, int(sys.argv[1]) + 1):
    year, m = 2024 + (month - 1) // 12, (month - 1) % 12 + 1
    d = f"{year}-{m:02d}"
    rows = (d + "-02", "-10.00", "HARBOR FUEL"), (d + "-03", "-300.00", "THE LANDLORD"), (d + "-04", "-10.00", "HARBOR FUEL"), (d + "-05", "-3.00", "WHO KNOWS")
    days = date(year, m, 1), date(year, m, calendar.monthrange(year, m)[1])
    print(statements.propose(d, reading(rows, days=days, opening=str(month)), None, "admin"))
"""


@pytest.fixture(scope="module")
def office():
    if not hasattr(os, "fork"):
        pytest.skip("the app is killed by forking it")
    one = shared_office()
    one.new_company()
    yield one
    one.stop()


def _balance(person, account) -> str:
    return f"{float(person.get('/api/banking/ledger-balance', params={'account_id': account}).json()['balance']):.2f}"


def _made(office, how_many: int) -> tuple:
    """(the bank's account, an item for each month). Each month has a rent
    entered by hand, two lines with a rule and one nobody knows."""
    office.new_company()
    office.start()
    p = office.person
    accounts = p.get("/api/accounts").json()
    bank = next(a["id"] for a in accounts if a["account_number"] == "1000")
    spend = next(a["id"] for a in accounts if a["account_type"] == "expense")
    assert p.post("/api/banking/accounts", json={"name": "Checking", "account_id": bank, "last_four": "4417"}).status_code == 201
    assert p.post("/api/bank-rules", json={"name": "Fuel", "pattern": "harbor fuel", "account_id": spend}).status_code == 201
    for month in range(1, how_many + 1):
        on = f"{2024 + (month - 1) // 12}-{(month - 1) % 12 + 1:02d}-03"
        body = {"date": on, "expense_account_id": spend, "paid_from_account_id": bank, "amount": "300.00", "payee": "Landlord"}
        assert p.post("/api/expenses", json=body).status_code == 201
    office.stop()
    made = subprocess.run([sys.executable, "-c", PROPOSE, str(how_many)], cwd=ROOT, env=office.env, text=True, capture_output=True, timeout=90)
    assert made.returncode == 0, made.stderr[-2000:]
    return bank, made.stdout.split()[-how_many:]


# the import commits its rows, the rules' categories and the matches one after
# the other; then come two lines, one commit each
POINTS = ["chosen", *(f"{at}#{n}" for at in ("started", "answered", "recorded") for n in (1, 2, 3)), *(f"{at}#{n}" for at in ("before the books", "in the books") for n in range(1, 6))]


def test_killed_at_every_point_of_a_yes(office):
    bank, refs = _made(office, len(POINTS))
    spent = 300.0 * len(POINTS)
    died = 0
    for point, ref in zip(POINTS, refs):
        office.start(point)
        try:
            office.approve(ref)
        except httpx.HTTPError:
            died += 1
            assert office.gone() == -signal.SIGKILL
        office.start()
        p = office.person
        p.get("/api/edition/count")
        item = office.item(ref)
        if item["state"] != "applied":
            assert item["state"] == "failed", (point, item["state"], item["reason"])
            shown = [(s["state"], s["error"]) for s in item["steps"]]
            again = office.approve(ref)
            assert again.status_code == 200 and again.json()["state"] == "applied", (point, again.text, item["reason"], shown)
        assert office.approve(ref).status_code == 409
        spent += 20
        assert _balance(p, bank) == f"{-spent:.2f}", (point, item["reason"])
        page = p.get("/api/banking/transactions", params={"bank_account_id": 1}).json()
        month = [ln["match_status"] for ln in page if ln["date"].startswith(p.get(f"/api/edition/statements/{ref}").json()["document"])]
        assert len(month) == 4 and month.count("added") == 2, (point, month)
        # killed before the app matched the rent, that line waits: it is not entered
        assert sorted(set(month) - {"added"}) in (["auto", "unmatched"], ["unmatched"]), point
    assert died >= len(POINTS) - 2
    office.stop()


def test_killed_at_every_point_of_an_undo(office):
    bank, refs = _made(office, 1)
    office.start()
    assert office.approve(refs[0]).json()["state"] == "applied" and _balance(office.person, bank) == "-320.00"
    for n in range(1, 6):
        office.start(f"undone in the books#{1 if n < 5 else 99}")
        try:
            office.person.post(f"/api/edition/proposals/{refs[0]}/undo")
        except httpx.HTTPError:
            assert office.gone() == -signal.SIGKILL
    p = office.person
    assert office.item(refs[0])["state"] == "undone" and _balance(p, bank) == "-300.00"
    assert {ln["match_status"] for ln in p.get("/api/banking/transactions", params={"bank_account_id": 1}).json()} == {"excluded"}
    office.stop()
