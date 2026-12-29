"""The sign-off: never over figures that are others now, and never lapsed for
nothing. Each change is made through the app, after a sign-off."""

import json
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from app.edition import month as m, store
from app.edition.month import ledger, signoff
from tests.edition.month_books import TODAY, Shop, at_random
from tests.edition.schedule_books import sql
from tests.edition.tax_books import Workshop
from tests.edition.test_tax_season import as_role


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(m, "today", lambda: TODAY)
    signoff._kept.clear()
    signoff._cash.clear()


@pytest.fixture
def shop(client, seed_accounts, db_session):
    """A small November: an invoice, a bill, an expense, and an October before."""
    s = Shop(client, db_session).start("2026-10-01")
    s.sold = s.invoice("Ash", "2026-11-05", 500, due="2026-11-20")["id"]
    s.lamp = s.bill("City Power", "2026-11-08", 900, s.power, due="2026-12-20")["id"]
    s.gas = s.expense("Shell", "2026-11-09", 60, s.fuel)["id"]
    return s


def inbox(shop) -> dict | None:
    return shop.get("/api/edition/inbox")["more"].get("month")


def lapsed(shop, *names):
    """Not valid, on the page and in the Inbox, and it says which and who."""
    now = shop.signed()
    assert now["state"] == "changed" and "Not valid any more" in now["sentence"], now
    assert [a["name"] for a in now["changed"]["accounts"]][: len(names)] == list(names)
    assert inbox(shop) == {"n": 1, "text": "November changed after it was signed off.", "lines": [{"month": "2026-11", "text": "November changed after it was signed off.", "changed": True}]}
    assert shop.get("/api/edition/count")["more"] == 1
    return now


def holds(shop):
    now = shop.signed()
    assert (now["state"], now["changed"]) == ("signed", None), now["sentence"]
    assert inbox(shop) is None
    return now


def today_words():
    return m.day(datetime.now().astimezone().date())


# -- what makes it lapse -------------------------------------------------------


def test_a_bill_whose_account_and_amount_changed(shop):
    """No row of the change log says "transactions" here."""
    shop.sign()
    holds(shop)
    shop.put(f"/api/bills/{shop.lamp}", lines=[{"account_id": shop.rent, "description": "x", "quantity": 1, "rate": 800}])
    now = lapsed(shop, "Utilities", "Rent", "Accounts Payable")
    assert now["changed"]["accounts"][0] == {"name": "Utilities", "before": "900.00", "now": "0.00"}
    assert now["changed"]["accounts"][2] == {"name": "Accounts Payable", "before": "900.00", "now": "800.00"}
    assert [e["text"] for e in now["changed"]["entries"]] == [f"admin changed a bill (B1 - City Power) of Nov 8 on {today_words()}."]
    assert now["changed"]["entries"][0]["hash"] == f"#/bills/{shop.lamp}"
    assert now["sentence"] == f"Signed off by admin on {today_words()}. Not valid any more: Utilities was $900.00 and is $0.00. admin changed a bill (B1 - City Power) of Nov 8 on {today_words()}."


def test_a_void_an_entry_dated_back_and_one_of_an_earlier_month(shop):
    shop.sign()
    shop.post(f"/api/expenses/{shop.gas}/void")
    now = lapsed(shop, "Fuel", "Checking")
    assert now["changed"]["entries"][0]["text"] == f"admin voided an expense (Shell) of Nov 9 on {today_words()}."
    shop.sign()
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)
    now = lapsed(shop, "Fuel", "Checking")
    assert now["changed"]["entries"][0]["text"] == f"admin entered an expense (Shell) of Nov 28 on {today_words()}."
    shop.sign()
    shop.expense("Shell", "2026-10-28", 7, shop.fuel)  # what was in the bank on November 30 is another amount too
    now = lapsed(shop, "Checking", "Fuel (the months before)")
    assert now["changed"]["entries"][0]["text"] == f"admin entered an expense (Shell) of Oct 28 on {today_words()}."


def test_an_expense_that_was_changed_is_said_once(shop):
    shop.sign()
    shop.post(f"/api/expenses/{shop.gas}/replace", date="2026-11-09", expense_account_id=shop.fuel, paid_from_account_id=shop.bank, amount="90", payee="Shell")
    now = lapsed(shop, "Fuel", "Checking")
    assert [e["text"] for e in now["changed"]["entries"]] == [f"admin changed an expense (Shell) of Nov 9 on {today_words()}."]


def test_a_date_moved_out_of_the_month_and_into_it(shop):
    shop.sign()
    shop.put(f"/api/bills/{shop.lamp}", date="2026-12-02")
    now = lapsed(shop, "Utilities", "Accounts Payable")
    assert now["changed"]["entries"][0]["text"] == f"admin moved a bill (B1 - City Power) from Nov 8 to Dec 2 on {today_words()}."
    shop.sign()
    shop.put(f"/api/bills/{shop.lamp}", date="2026-11-30")
    assert lapsed(shop, "Utilities")["changed"]["entries"][0]["text"] == f"admin moved a bill (B1 - City Power) from Dec 2 to Nov 30 on {today_words()}."


def test_an_account_that_is_another_kind_now(shop):
    """Not one line of the ledger moves, and the page's figures do."""
    shop.sign()
    shop.put(f"/api/accounts/{shop.fuel}", account_type="cogs")
    now = lapsed(shop, "Fuel" + ledger.RETYPED)
    assert now["changed"]["entries"][0]["text"] == f"admin made Fuel another kind of account on {today_words()}."
    shop.put(f"/api/accounts/{shop.fuel}", account_type="expense")
    holds(shop)


def test_on_the_cash_basis_a_payment_put_on_another_invoice(shop):
    """Income moves, and no account of the ledger does."""
    shop.put("/api/settings", report_basis="cash")
    other = shop.invoice("Ash", "2026-11-05", 500, shop.advice)["id"]
    paid = shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-22", amount="500", deposit_to_account_id=shop.bank, allocations=[{"invoice_id": shop.sold, "amount": "500"}])["id"]
    assert shop.sign()["state"] == "signed"
    with_print = ledger.print_of(shop.db, "2026-11")
    shop.post(f"/api/payments/{paid}/void")
    shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-22", amount="500", deposit_to_account_id=shop.bank, allocations=[{"invoice_id": other, "amount": "500"}])
    shop.db.expire_all()
    assert ledger.print_of(shop.db, "2026-11") == with_print
    signoff._cash.clear()  # the Inbox reads the cash basis every 15 minutes
    now = lapsed(shop, "Plants", "Advice")
    assert {a["name"]: (a["before"], a["now"]) for a in now["changed"]["accounts"]} == {"Plants": ("500.00", "0.00"), "Advice": ("0.00", "500.00")}
    assert "a payment (from Ash) of Nov 22" in now["sentence"]


def test_another_way_to_count(shop):
    shop.sign()
    shop.put("/api/settings", report_basis="cash")
    now = shop.signed()
    assert now["state"] == "changed" and now["changed"]["accounts"] == []
    assert now["sentence"].endswith("Your reports now count when money comes in or goes out. Then they counted by the date of each invoice and bill.")
    assert inbox(shop)["n"] == 1
    shop.put("/api/settings", report_basis="accrual")
    holds(shop)


# -- what does not -------------------------------------------------------------


@pytest.mark.parametrize("basis", ["accrual", "cash"])
def test_what_moves_no_figure_of_november_leaves_it(shop, basis):
    """Each of these writes into the change log, most of them on rows of November."""
    shop.put("/api/settings", report_basis=basis)
    shop.paid("Ash", "2026-11-25", 200, shop.sold)
    shop.sign()
    before = sql("SELECT max(id) FROM audit_log")[0][0]
    shop.paid("Ash", "2026-12-03", 300, shop.sold)  # a December payment of a November invoice
    shop.pay("City Power", "2026-12-04", shop.lamp)
    shop.reconcile(shop.bank, "2026-11-30")
    shop.put(f"/api/invoices/{shop.sold}", notes="Thank you")
    shop.expense("Shell", "2026-12-05", 44, shop.fuel)
    wrong = shop.post("/api/expenses", date="2026-11-14", expense_account_id=shop.rent, paid_from_account_id=shop.bank, amount="80", payee="Mistake")["id"]
    shop.post(f"/api/expenses/{wrong}/void")
    assert sql("SELECT max(id) FROM audit_log")[0][0] > before + 10
    signoff._cash.clear()
    holds(shop)


@pytest.mark.parametrize("basis", ["accrual", "cash"])
def test_locking_the_month_afterwards(shop, basis):
    """Writes lines of the cash basis into the ledger."""
    shop.put("/api/settings", report_basis=basis)
    shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-22", amount="700", deposit_to_account_id=shop.bank, allocations=[{"invoice_id": shop.sold, "amount": "500"}])
    shop.sign()
    lines = sql("SELECT count(*) FROM transaction_lines")
    shop.put("/api/settings", closing_date="2026-11-30")
    assert sql("SELECT count(*) FROM transaction_lines") > lines
    signoff._cash.clear()
    holds(shop)


def test_a_due_date_moved_afterwards(shop):
    """Changes who is late, not what was earned or owed."""
    late = shop.page()["look"]["figures"]["late"]
    shop.sign()
    shop.put(f"/api/invoices/{shop.sold}", due_date="2026-12-31")
    assert late == "500.00" and "late" not in shop.page()["look"]["figures"]
    holds(shop)


def test_a_figure_put_back_makes_it_valid_again(shop):
    shop.sign()
    wrong = shop.expense("Shell", "2026-11-28", 75, shop.fuel)["id"]
    lapsed(shop, "Fuel")
    shop.post(f"/api/expenses/{wrong}/void")
    holds(shop)


# -- signing -------------------------------------------------------------------


def test_what_was_not_shown_is_not_signed(shop):
    seen = shop.signed()["seen"]
    shop.expense("Shell", "2026-11-28", 5, shop.fuel)
    assert "Something has changed since you opened this page" in shop.sign(seen=seen, status=409)["detail"]
    seen = shop.signed()["seen"]  # and what was left is a part of it
    shop.mark("bank:%d" % shop.bank, "fine", seen="1")
    shop.sign(seen=seen, status=409)
    assert shop.signed()["state"] == "none" and sql("SELECT count(*) FROM edition_month_signoffs") == [(0,)]


def test_with_something_left_a_reason_is_needed(shop):
    for nothing in (None, "", "   "):
        assert "Write a few words" in shop.sign(note=nothing, status=422)["detail"]
    signed = shop.sign(note="The bank is late with it")
    assert signed["note"] == "The bank is late with it" and "Checking" in signed["open"]
    for item in shop.page()["items"]:
        if item["state"] == "left":
            shop.mark(item["key"], "fine", seen=item["seen"])
    assert shop.sign(note=None)["open"] == []  # nothing is left: no word needed


def test_not_before_the_month_is_over(shop, monkeypatch):
    assert "December is not over yet" in shop.sign("2026-12", status=409)["detail"]
    monkeypatch.setattr(m, "today", lambda: TODAY.replace(month=11, day=30))
    assert not shop.page()["over"] and shop.signed()["may"] is False
    shop.sign(status=409)


def test_what_is_kept_of_a_sign_off(shop):
    shop.sign(note="All known")
    with store.read() as c:
        row = c.execute(sa.select(store.month_signoffs)).one()
        noted = c.execute(sa.select(store.evidence.c.actor, store.evidence.c.data).where(store.evidence.c.event == "month_signed")).one()
    kept = json.loads(row.print)
    assert (row.month, row.by, row.note, row.audit_id) == ("2026-11", "admin", "All known", sql("SELECT max(id) FROM audit_log")[0][0])
    assert kept["basis"] == "accrual" and kept["cash"] is None
    assert kept["ledger"][str(shop.power)] == ["expense", 0, 90000] and kept["ledger"][str(shop.bank)] == ["asset:bank", 1000000, -6000]
    assert json.loads(row.figures)["earned"] == "500.00" and noted.actor == "admin" and json.loads(noted.data)["month"] == "2026-11"


# -- why, when the log does not say it -----------------------------------------


def test_the_log_does_not_know(shop):
    shop.sign()
    sql(f"UPDATE transaction_lines SET debit = 61 WHERE account_id = {shop.fuel}")
    now = shop.signed()
    assert now["state"] == "changed" and now["changed"]["entries"] == []
    assert now["sentence"].endswith("Fuel was $60.00 and is $61.00. " + ledger.UNSAID)
    # a log that ends before the sign-off: from a backup
    sql(f"UPDATE transaction_lines SET debit = 60 WHERE account_id = {shop.fuel}")
    shop.sign()
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)
    assert shop.signed()["changed"]["entries"]
    sql("UPDATE edition_month_signoffs SET audit_id = 999999")
    assert shop.signed()["changed"]["entries"] == [] and shop.signed()["sentence"].endswith(ledger.UNSAID)


# -- payroll -------------------------------------------------------------------


def test_who_may_not_see_payroll_learns_that_it_changed_and_no_figure(shop):
    shop.post("/api/journal", date="2026-10-02", description="More", lines=[{"account_id": shop.bank, "debit": "90000"}, {"account_id": shop.ids["3000"], "credit": "90000"}])
    work = Workshop.__new__(Workshop)
    work.client = shop.client
    work.payroll(months=(11,))
    others = {role: as_role(shop.client, role) for role in ("bookkeeper", "accountant", "readonly")}
    shop.sign(client=others["bookkeeper"])
    shop.post(f"/api/payroll/{shop.get('/api/payroll')[0]['id']}/void")
    mine = shop.signed()
    assert "Wages & Salaries" in mine["sentence"] and "pay run" in mine["changed"]["entries"][0]["text"]
    pay = {a[k] for a in mine["changed"]["accounts"] for k in ("before", "now")} - {"0.00"}
    for role, client in others.items():
        now = shop.signed(client=client)
        assert now["state"] == "changed" and now["sentence"].startswith("Signed off by bookkeeper"), role
        assert now["changed"]["accounts"] == [{"name": "Payroll", "before": None, "now": None}, {"name": "Checking", "before": None, "now": None}], role
        assert not any(figure in json.dumps(now) for figure in pay), role
        said = [e["text"] for e in now["changed"]["entries"]]
        assert said == ([] if role == "readonly" else [f"admin changed payroll on {today_words()}."]), role


# -- the two ways to read the ledger -------------------------------------------


@pytest.mark.parametrize("seed", range(3))
def test_one_query_for_all_months_reads_what_a_month_by_itself_does(shop, seed):
    """And a third way, line by line."""
    at_random(shop, seed + 20, 30)
    months = ["2026-08", "2026-09", "2026-10", "2026-11"]
    all_, cash = ledger.prints(shop.db, months), ledger.cash_of(shop.db, months)
    for month in months:
        assert all_[month] == ledger.print_of(shop.db, month), month
        assert cash[month] == ledger.cash_of(shop.db, [month])[month], month
        first, last = (d.isoformat() for d in m.ends(month))
        by_hand: dict = {}
        for account, day, debit, credit in sql("SELECT l.account_id, t.date, l.debit, l.credit FROM transaction_lines l JOIN transactions t ON t.id = l.transaction_id WHERE l.basis <> 'cash'"):
            if day <= last:
                sums = by_hand.setdefault(str(account), [0, 0])
                sums[day >= first] += round(debit * 100) - round(credit * 100)
        assert {i: v[1:] for i, v in all_[month].items()} == {i: s for i, s in by_hand.items() if any(s)}, month


# -- the Inbox -----------------------------------------------------------------


def test_the_month_that_is_over_is_said_until_the_twentieth(shop, monkeypatch):
    over = {"n": 0, "text": "November is over. See what is left.", "lines": [{"month": "2026-11", "text": "November is over. See what is left.", "changed": False}]}
    for day, says in ((1, over), (20, over), (21, None)):
        monkeypatch.setattr(m, "today", lambda day=day: TODAY.replace(day=day))
        assert inbox(shop) == says, day
    monkeypatch.setattr(m, "today", lambda: TODAY)
    assert shop.get("/api/edition/count")["more"] == 0
    shop.sign()
    assert inbox(shop) is None
    monkeypatch.setattr(m, "today", lambda: datetime(2027, 1, 5).date())
    assert inbox(shop) is None  # nothing was entered for December


def test_not_for_me(shop):
    assert inbox(shop)["n"] == 0
    assert shop.put("/api/edition/month/settings", line=False) == {"receipt_from": "75.00", "line": False}
    assert inbox(shop) is None and shop.page()["line"] is False
    shop.sign()  # whoever signs off is told all the same
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)
    assert inbox(shop)["n"] == 1


def test_the_months_of_a_year_are_watched(shop, monkeypatch):
    shop.sign()
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)
    for on, n in ((datetime(2027, 11, 21).date(), 1), (datetime(2027, 12, 21).date(), 0)):
        monkeypatch.setattr(m, "today", lambda on=on: on)
        assert shop.get("/api/edition/count")["more"] == n, on


def test_nothing_is_worked_out_twice_while_nothing_changed(shop, monkeypatch):
    shop.sign()
    asked = []
    real = signoff._line
    monkeypatch.setattr(signoff, "_line", lambda db: asked.append(1) or real(db))
    for _ in range(3):
        inbox(shop)
    assert len(asked) == 1
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)  # an entry
    assert inbox(shop)["n"] == 1 and len(asked) == 2
    shop.sign()  # a sign-off
    assert inbox(shop) is None and len(asked) == 3
    sql("INSERT INTO email_log (entity_type, entity_id, recipient, status) VALUES ('invoice', 1, 'a@b.test', 'sent')")
    inbox(shop)
    assert len(asked) == 4
    monkeypatch.setattr(m, "today", lambda: TODAY + timedelta(days=1))  # a new day
    inbox(shop)
    assert len(asked) == 5


def test_the_cash_basis_is_read_again_after_a_sign_off_and_every_quarter_of_an_hour(shop, monkeypatch):
    shop.put("/api/settings", report_basis="cash")
    asked = []
    real = ledger.cash_of
    monkeypatch.setattr(ledger, "cash_of", lambda db, months: asked.append(months) or real(db, months))
    monkeypatch.setattr(signoff, "shown", lambda *a: {})
    signoff.sign(shop.db, "2026-11", "admin", "admin", signoff.seen_hash(signoff._print(shop.db, "2026-11", "cash"), signoff._open(signoff.checklist.items(shop.db, "2026-11", "admin"))), "x", {})
    asked.clear()
    assert inbox(shop) is None and len(asked) == 1
    shop.expense("Shell", "2026-12-08", 9, shop.fuel)
    assert inbox(shop) is None and len(asked) == 1
    clock = signoff.time.monotonic
    monkeypatch.setattr(signoff.time, "monotonic", lambda: clock() + signoff.CASH_EVERY)
    assert inbox(shop) is None and len(asked) == 2


def test_signed_again_on_the_cash_basis_it_is_valid_at_once(shop):
    """The Inbox still holds the cash basis of a moment ago."""
    shop.put("/api/settings", report_basis="cash")
    shop.sign()
    assert inbox(shop) is None
    shop.expense("Shell", "2026-11-28", 75, shop.fuel)
    assert inbox(shop)["n"] == 1
    shop.sign()
    assert inbox(shop) is None


def test_moments_are_kept_in_utc_and_said_on_this_clock():
    assert m.local("2026-11-30") == m.date(2026, 11, 30)
    there = datetime(2026, 12, 1, 3, tzinfo=timezone.utc)
    assert m.local(there.replace(tzinfo=None)) == m.local(there.isoformat()) == there.astimezone().date()
    assert m.local("soon") is None and m.local(None) is None

