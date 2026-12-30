"""What is left for a month: each line in a made-up company with its answer
known, and that a company is told of nothing it does not have."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa

from app.edition import month as m, proposals, schedules, store
from app.edition.month import checklist
from app.models.banking import BankAccount, BankTransaction
from app.models.email_log import EmailLog
from app.services import books_check
from app.services.settings_service import set_setting
from tests.edition.month_books import TODAY, Shop
from tests.edition.tax_books import Workshop
from tests.edition.test_tax_season import as_role


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(m, "today", lambda: TODAY)
    checklist._agreed.clear()


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Shop(client, db_session)


def line(shop, key, month="2026-11", **expected):
    found = shop.items_of(month).get(key)
    assert found is not None, key
    assert {k: found[k] for k in expected} == expected
    return found


def card(shop, day=None, made="2026-11-20T10:00:00+00:00", subject=None, state="ready"):
    with store.write() as c:
        ref = store.new_ref()
        c.execute(sa.insert(store.proposals).values(ref=ref, origin="ai", kind="expense", tier="batch", state=state, card=json.dumps({"date": day}), content_hash=ref, open_hash=ref, subject=subject, made_at=made))
    return ref


def paper(day=None, received="2026-11-20T10:00:00+00:00", state="stuck", **more):
    with store.write() as c:
        ref = store.new_ref()
        c.execute(sa.insert(store.documents).values(ref=ref, sha256=ref, name="a.pdf", mime="application/pdf", received_bytes=1, kept_bytes=1, stored_file_id=1, origin="drop", received_at=received, state=state, tries=1, dated=day, **more))
    return ref


# -- a company that has little -------------------------------------------------


def test_a_company_with_nothing_in_it(shop):
    page = shop.page()
    assert page["items"] == [] and page["over"] and page["signoff"]["state"] == "none"
    assert [x["month"] for x in page["months"]] == ["2026-12", "2026-11"]
    assert shop.get("/api/edition/month/2026-11/unusual")["rows"] == shop.get("/api/edition/month/2026-11/papers")["rows"] == []


def test_a_company_that_only_writes_invoices(shop):
    shop.post(f"/api/invoices/{shop.invoice('Ash', '2026-11-03', 100, due='2026-12-30')['id']}/send")
    assert shop.items_of() == {}  # no bank, no cards, no bills, no receipts: none of these is named


# -- the bank ------------------------------------------------------------------


def test_a_bank_account_until_its_statement_is_checked(shop):
    shop.start("2026-10-01").expense("Shell", "2026-11-09", 60, shop.fuel)
    key = f"bank:{shop.bank}"
    line(shop, key, title="Checking", state="left", text="Never checked against a bank statement. Press Reconcile on its page.", go={"hash": f"#/banking/{shop.bank}", "text": "Go"})
    shop.reconcile(shop.bank, "2026-11-24")
    line(shop, key, state="left", text="Last finished: Nov 24. Press Reconcile on its page.")
    shop.reconcile(shop.bank, "2026-11-30", finish=False)
    line(shop, key, state="left", text="Checking against the statement of Nov 30 is begun and not finished.")
    begun = shop.get("/api/banking/reconciliations")[0]["id"]
    shop.post(f"/api/banking/reconciliations/{begun}/mark-all")
    shop.post(f"/api/banking/reconciliations/{begun}/complete")
    line(shop, key, state="done", text="Checked against the statement of Nov 30.")
    assert key not in shop.items_of("2026-12")  # its statement comes when the month is over


def test_a_card_that_was_not_used_needs_none(shop):
    shop.start("2026-10-01").expense("Shell", "2026-10-09", 60, shop.fuel, by=shop.card)
    assert f"bank:{shop.card}" in shop.items_of("2026-10") and f"bank:{shop.card}" not in shop.items_of()


def test_statements_that_end_within_the_month(shop):
    """Said once, and then a statement of each month is needed all the same."""
    shop.start("2026-10-01").expense("Shell", "2026-11-09", 60, shop.fuel)
    key = f"bank:{shop.bank}"
    shop.reconcile(shop.bank, "2026-10-24")
    shop.mark(key, "fine", always=True)
    line(shop, key, state="left", text="Last finished: Oct 24. Press Reconcile on its page.", always=True)
    line(shop, key, "2026-10", state="done")
    shop.reconcile(shop.bank, "2026-11-24")
    line(shop, key, state="done", text="Checked against the statement of Nov 24.")
    shop.mark(key, None, always=True)
    line(shop, key, state="left", always=False)


def test_lines_from_the_bank_and_when_they_last_came(shop):
    feed = BankAccount(name="Checking", account_id=shop.bank)
    shop.db.add(feed)
    shop.db.flush()
    for day, state in (("2026-10-30", "unmatched"), ("2026-11-30", "unmatched"), ("2026-12-01", "unmatched"), ("2026-11-12", "added"), ("2026-11-12", "excluded")):
        shop.db.add(BankTransaction(bank_account_id=feed.id, date=date.fromisoformat(day), amount=-5, match_status=state))
    shop.db.commit()
    line(shop, "bank_lines", state="left", n=2, text="2 lines from the bank are not in your books yet.")
    set_setting(shop.db, "mercury_last_sync", "2026-12-08T10:00:00+00:00")
    set_setting(shop.db, "simplefin_feed_last_sync", json.dumps({"a": "2026-12-07", "b": "2026-11-20"}))  # the one furthest behind
    shop.db.commit()
    line(shop, "bank_lines", text="2 lines from the bank are not in your books yet. The bank feed last came in on Nov 20, so lines may be missing.")
    shop.db.query(BankTransaction).update({"match_status": "added"})
    shop.db.commit()
    line(shop, "bank_lines", state="left", n=0, text="The bank feed last came in on Nov 20, so lines may be missing.")
    set_setting(shop.db, "simplefin_feed_last_sync", json.dumps({"a": "2026-12-07", "b": "2026-12-08"}))
    shop.db.commit()
    line(shop, "bank_lines", state="done", n=0, text="Every line is in your books. The bank feed last came in on Dec 7.")


# -- the Inbox -----------------------------------------------------------------


def test_what_waits_in_the_inbox(shop):
    assert "inbox" not in shop.items_of()
    for day in ("2026-11-30", "2026-10-02", "2026-12-01"):
        card(shop, day)
    card(shop, None, "2026-12-02T10:00:00+00:00")  # it may be November's
    card(shop, None, "2026-10-02T10:00:00+00:00")
    card(shop, "2026-11-12", state="applied")
    line(shop, "inbox", state="left", n=3, text="3 entries wait in your Inbox. They are not in your books yet.")
    paper("2026-11-04")
    paper("2026-12-04")
    paper("2026-11-05", state="read")
    line(shop, "inbox", n=5)
    with store.write() as c:
        c.execute(sa.update(store.proposals).values(state="rejected"))
        c.execute(sa.update(store.documents).values(state="aside"))
    line(shop, "inbox", state="done", n=0, text="Nothing waits there.")


# -- not in the books, or not where they belong --------------------------------


def test_entries_without_a_real_category(shop):
    shop.start("2026-10-01")
    ask, none = shop.account("6990", "Ask My Accountant"), shop.account("6991", "Uncategorised Expense")
    assert "no_category" not in shop.items_of()
    shop.expense("Shell", "2026-11-09", 60, ask)
    shop.expense("Shell", "2026-11-10", 10, ask)
    shop.expense("Shell", "2026-11-11", 30, none)
    shop.expense("Shell", "2026-10-11", 30, none)
    wrong = shop.expense("Shell", "2026-11-12", 9, none)["id"]
    shop.post(f"/api/expenses/{wrong}/void")
    line(shop, "no_category", state="left", n=3, text="3 entries have no real category: Ask My Accountant and Uncategorised Expense.", go={"hash": f"#/reports/account-transactions?account_id={ask}&start_date=2026-11-01&end_date=2026-11-30", "text": "Go"})
    shop.post("/api/journal", date="2026-11-30", description="Sorted", lines=[{"account_id": shop.fuel, "debit": "70"}, {"account_id": ask, "credit": "70"}])
    line(shop, "no_category", n=1, text="1 entry has no real category: Uncategorised Expense.")


def test_drafts(shop):
    invoice = shop.post("/api/invoices", customer_id=shop.customer("Ash"), date="2026-11-03", status="draft", lines=[{"description": "x", "quantity": 1, "rate": 5}])
    assert invoice["status"] == "draft"
    line(shop, "drafts", state="left", n=1, text="1 invoice is a draft and is not in your books. Post it or delete it.", go={"hash": "#/invoices", "text": "Go"})
    assert "drafts" not in shop.items_of("2026-10")
    shop.db.execute(sa.text("UPDATE bills SET status = 'DRAFT' WHERE id = :i"), {"i": shop.bill("City Power", "2026-11-08", 900, shop.power)["id"]})
    shop.db.commit()
    line(shop, "drafts", n=2, text="1 invoice and 1 bill are drafts and are not in your books. Post them or delete them.")


def test_invoices_nobody_sent(shop):
    """Late or not. Emailed, marked as sent or paid: the customer has it."""
    late, soon, sent, mailed, paid = (
        shop.invoice(name, "2026-11-03", 100, due=due)["id"] for name, due in (("Ash", "2026-11-20"), ("Birch", "2026-12-20"), ("Cedar", "2026-11-20"), ("Dogwood", "2026-11-20"), ("Elder", "2026-11-20"))
    )  # fmt: skip
    shop.invoice("Fir", "2026-12-03", 100, due="2026-12-20")  # of the month after
    number = {i: shop.get(f"/api/invoices/{i}")["invoice_number"] for i in (late, soon)}
    shop.post(f"/api/invoices/{sent}/send")
    shop.paid("Elder", "2026-11-28", 100, paid)
    shop.db.add_all([EmailLog(entity_type="invoice", entity_id=mailed, recipient="a@b.test", status="sent"), EmailLog(entity_type="invoice", entity_id=late, recipient="a@b.test", status="failed")])
    shop.db.commit()
    line(shop, "not_sent", state="left", n=2, go={"hash": "#/invoices", "text": "Go"},
         text=f'2 invoices were never sent: {number[late]} to Ash and {number[soon]} to Birch. 1 of them is late already. Email them. If you gave one to the customer by hand, open it and press "Mark Sent".')  # fmt: skip
    shop.post(f"/api/invoices/{late}/send")  # what "Mark Sent" does
    line(shop, "not_sent", n=1, go={"hash": f"#/invoices/{soon}", "text": "Go"},
         text=f'1 invoice was never sent: {number[soon]} to Birch. Email it. If you gave it to the customer by hand, open it and press "Mark Sent".')  # fmt: skip
    shop.post(f"/api/invoices/{soon}/send")
    assert "not_sent" not in shop.items_of()


def test_bills_past_the_day_to_pay(shop):
    shop.start("2026-10-01")
    paid, late, held, soon = (shop.bill("City Power", "2026-11-08", n, shop.power, due=due)["id"] for n, due in ((10, "2026-11-20"), (900, "2026-11-20"), (70, "2026-11-20"), (5, "2026-12-05")))
    shop.pay("City Power", "2026-12-02", paid)
    shop.post(f"/api/bills/{held}/hold", reason="Wrong")
    line(shop, "bills_due", state="left", n=1, amount="900.00", text="1 bill is past the day to pay: $900.00. 1 more is on hold.")
    line(shop, "bills_due", "2026-12", n=2, amount="905.00")


def test_money_that_belongs_to_no_invoice_and_no_bill(shop):
    shop.start("2026-10-01")
    paid = shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-20", amount="300", deposit_to_account_id=shop.bank, allocations=[])["id"]
    line(shop, "not_applied", state="left", amount="300.00", text="$300.00 from customers is not applied to an invoice.", go={"hash": "#/payments", "text": "Go"})
    # it is said of this payment, and not of another one of the same amount
    shop.put("/api/edition/month/2026-11/marks", item="not_applied", state="fine", seen=shop.items_of()["not_applied"]["seen"])
    line(shop, "not_applied", state="fine")
    shop.post(f"/api/payments/{paid}/void")
    paid = shop.post("/api/payments", customer_id=shop.customer("Quarry"), date="2026-11-21", amount="300", deposit_to_account_id=shop.bank, allocations=[])["id"]
    line(shop, "not_applied", state="left", amount="300.00")
    shop.put("/api/settings", report_basis="cash")
    assert "Once the month is locked it stays there" in line(shop, "not_applied")["text"]
    sold = shop.invoice("Quarry", "2026-11-10", 300)["id"]
    shop.post(f"/api/payments/{paid}/apply", allocations=[{"invoice_id": sold, "amount": "300"}])
    asked = shop.get("/api/settings/closing-date/unapplied", through="2026-11-30")["received"]  # upstream's own answer, whatever day it counts from
    assert ("not_applied" in shop.items_of()) == (Decimal(asked) > 0)


def test_money_not_in_the_bank_yet(shop):
    """What was on its way at the end of the month and has arrived is as it should be."""
    drawer = shop.ids["1200"]
    one, two = (shop.invoice("Ash", "2026-11-03", n)["id"] for n in (100, 40))
    for i, n in ((one, 100), (two, 40)):
        shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-29", amount=str(n), deposit_to_account_id=drawer, allocations=[{"invoice_id": i, "amount": str(n)}])
    line(shop, "undeposited", state="left", n=2, amount="140.00", text="2 payments you received are not deposited yet: $140.00.")
    wait = shop.get("/api/deposits/pending")
    wait = wait if isinstance(wait, list) else wait["items"]
    shop.post("/api/deposits", deposit_to_account_id=shop.bank, date="2026-12-02", total="100", line_ids=[next(w["transaction_line_id"] for w in wait if float(w["amount"]) == 100)])
    line(shop, "undeposited", n=1, amount="40.00")
    assert "undeposited" not in shop.items_of("2026-10")


def test_what_repeats_and_was_not_entered(shop):
    made = shop.post("/api/recurring", customer_id=shop.customer("Ash"), frequency="monthly", start_date="2026-11-15", lines=[{"description": "Care", "quantity": 1, "rate": 80}])["id"]
    line(shop, "repeating", state="left", n=1, text="Due and not entered: Recurring invoice: Ash.")
    assert "repeating" not in shop.items_of("2026-10")
    card(shop, "2026-11-15", subject=schedules.key_of(made, "2026-11-15"))  # it waits in the Inbox: named once
    items = shop.items_of()
    assert "repeating" not in items and items["inbox"]["n"] == 1


# -- for information -----------------------------------------------------------


def test_sales_tax_is_said_and_never_left(shop):
    shop.post(f"/api/invoices/{shop.invoice('Ash', '2026-11-03', 1000, tax_rate='0.08', due='2026-12-30')['id']}/send")
    line(shop, "sales_tax", state="info", amount="80.00", text="You owed the state $80.00 on November 30.")
    owed = shop.get("/api/reports/sales-tax", start_date="2026-11-01", end_date="2026-11-30")["ledger"]["balance"]
    assert owed == 80.0
    assert shop.sign(note=None)["open"] == []


def test_payroll_taxes_for_an_administrator_alone(shop):
    shop.start("2026-09-30", 90000)
    work = Workshop.__new__(Workshop)
    work.client = shop.client
    work.payroll(months=(11,))
    ids = [a["id"] for a in shop.get("/api/accounts") if a["account_number"] and a["account_number"].startswith("23")]
    sheet = shop.get("/api/reports/balance-sheet", as_of_date="2026-11-30")["liabilities"]
    owed = round(sum(r["amount"] for r in sheet if r["account_id"] in ids), 2)
    assert owed > 0
    line(shop, "payroll_taxes", state="info", amount=f"{owed:.2f}", text=f"Your books show ${owed:,.2f} of payroll taxes and deductions not paid yet on November 30.")
    assert "payroll_taxes" not in shop.items_of(client=as_role(shop.client, "bookkeeper"))


# -- fine as it is -------------------------------------------------------------


def test_fine_as_it_is_until_it_grows(shop):
    shop.start("2026-10-01")
    shop.bill("City Power", "2026-11-08", 900, shop.power, due="2026-11-20")
    shop.mark("bills_due", "fine", seen=line(shop, "bills_due")["seen"], note="They sent a new one")
    assert line(shop, "bills_due", state="fine", note="They sent a new one", by="admin")["at"]
    assert shop.sign(note="Bank")["open"] == ["Receipts"]
    less = shop.bill("City Power", "2026-11-09", 5, shop.power, due="2026-11-21")["id"]
    line(shop, "bills_due", state="left", amount="905.00", note=None)  # it grew: asked again
    shop.post(f"/api/bills/{less}/void")
    line(shop, "bills_due", state="fine")
    shop.mark("bills_due", None)
    line(shop, "bills_due", state="left")
    assert "bills_due" not in shop.items_of("2026-10")


@pytest.mark.parametrize("item, state, more", [
    ("nonsense", "fine", {"seen": "1"}), ("bank:1; DROP", "fine", {"seen": "1"}), ("bank:1\n", "fine", {"seen": "1"}), ("sales_tax", "fine", {"seen": "1"}), ("bills_due", "gone", {}), ("bills_due", "fine", {}),
    ("bills_due", "fine", {"seen": "NaN"}), ("bills_due", "fine", {"seen": "lots"}), ("bills_due", "fine", {"always": True}), ("payee:" + "a" * 16, "none", {"note": "Shell"}), ("payee:" + "a" * 16, "none", {"always": True}),
    ("gone:" + "a" * 16, "gone", {"note": "Elm"}), ("expense:1", "fine", {"seen": "1"}),
])  # fmt: skip
def test_only_what_the_page_offers_can_be_said(shop, item, state, more):
    shop.mark(item, state, status=422, **more)
    with store.read() as c:
        assert c is None or c.execute(sa.select(store.month_marks)).all() == []


# -- whether the books agree with themselves -----------------------------------


def test_what_books_check_skipped_is_said(shop):
    shop.start("2026-10-01").invoice("Ash", "2026-11-03", 100)
    rows = {r["key"]: r["status"] for r in shop.get("/api/reports/books-check", as_of="2026-11-30")["rows"]}
    back = sum(s == "not_checked" for s in rows.values())
    assert back > 5  # upstream's own summary says nothing of these
    found = shop.get("/api/edition/month/2026-11/books-check")
    assert found == {"ok": True, "differences": 0, "not_checked": 0, "sentence": f"No difference was found. {back} of {len(rows)} checks cannot look back to November 30: they were made for today."}


@pytest.mark.parametrize("then, now, ok, differences, skipped, sentence", [
    ("pass pass", "pass pass", True, 0, 0, "All 2 checks agree."),
    ("pass not_checked", "pass not_checked", False, 0, 1, "No difference was found. 1 of 2 could not be made at all."),
    ("not_checked not_checked", "pass not_checked", False, 0, 1, "No difference was found. 1 of 2 checks cannot look back to November 30: they were made for today. 1 of 2 could not be made at all."),
    ("difference pass", "pass pass", False, 1, 0, "1 check found a difference: A (November 30)."),
    ("difference not_checked", "difference difference", False, 2, 0, "2 checks found a difference: A (November 30); B (today). 1 of 2 checks cannot look back to November 30: they were made for today."),
])  # fmt: skip
def test_never_everything_agrees_when_a_check_was_skipped(shop, monkeypatch, then, now, ok, differences, skipped, sentence):
    asked = []

    def made(db, as_of=None):
        asked.append(as_of)
        return {"rows": [{"key": k, "name": k.upper(), "status": s} for k, s in zip("ab", (now if as_of is None else then).split())], "summary": "Your books agree with themselves"}

    monkeypatch.setattr(books_check, "books_check", made)
    found = shop.get("/api/edition/month/2026-11/books-check")
    assert found == {"ok": ok, "differences": differences, "not_checked": skipped, "sentence": sentence}
    assert asked == [date(2026, 11, 30), None]
    shop.get("/api/edition/month/2026-11/books-check")
    assert len(asked) == 2  # seconds of work in a large company: not again while nothing changed
    shop.expense("Shell", "2026-11-09", 60, shop.fuel)
    shop.get("/api/edition/month/2026-11/books-check")
    assert len(asked) == 4


def test_a_month_that_still_runs_is_checked_for_today_alone(shop, monkeypatch):
    asked = []
    monkeypatch.setattr(books_check, "books_check", lambda db, as_of=None: asked.append(as_of) or {"rows": [{"key": "a", "name": "A", "status": "pass"}]})
    assert shop.get("/api/edition/month/2026-12/books-check")["sentence"] == "All 1 checks agree." and asked == [None]


def test_upstreams_names_are_there():
    """Private ones too: without one of them a part of this page is lost."""
    import inspect

    from app.routes.settings import closing_date_unapplied
    from app.services import cash_basis, closing_date_exceptions, memorized_service, possible_duplicates, undeposited_funds
    from app.services.audit_redaction import without_hr_rows

    for function, takes in (
        (books_check._payroll_liability_accounts, ["db"]), (books_check._balance, ["db", "account_ids", "as_of", "debit_normal"]), (books_check.books_check, ["db", "as_of"]),
        (closing_date_exceptions._label, ["values"]), (closing_date_exceptions.record_word, ["table_name"]), (without_hr_rows, ["query", "table_column"]),
        (cash_basis.reading, ["basis"]), (cash_basis.company_basis, ["db"]), (closing_date_unapplied, ["through", "db"]),
        (undeposited_funds.waiting_items, ["db", "uf_id", "as_of"]), (undeposited_funds.waiting_balance, ["db", "uf_id", "as_of"]),
        (memorized_service.schedule_rows, ["db", "as_of", "due_only", "kind"]), (possible_duplicates.possible_duplicates, ["db", "account", "start", "end", "include_dismissed"]),
    ):  # fmt: skip
        assert list(inspect.signature(function).parameters) == takes, function


def test_undated_things_count_for_the_month_they_came_in_and_the_one_before(shop):
    assert proposals  # the cards' own table
    card(shop, None, "2026-12-30T10:00:00+00:00")
    assert shop.items_of()["inbox"]["n"] == 1
    card(shop, None, (TODAY + timedelta(days=30)).isoformat() + "T10:00:00+00:00")
    assert shop.items_of()["inbox"]["n"] == 1


def test_fine_is_said_of_these_and_not_of_how_many(shop):
    """One unsent invoice was looked at. It is settled, and another one was
    forgotten: as many as before, and nobody has looked at that one."""
    first, second = (shop.invoice(name, "2026-11-25", amount) for name, amount in (("Ash Garden", 150), ("Elm Shop", 90)))
    seen = line(shop, "not_sent", n=2)["seen"]
    shop.mark("not_sent", "fine", seen=seen)
    assert line(shop, "not_sent")["state"] == "fine"
    shop.post(f"/api/invoices/{first['id']}/send")
    assert line(shop, "not_sent", n=1)["state"] == "fine", "fewer of the same"
    third = shop.invoice("Birch Cafe", "2026-11-25", 4000)
    assert line(shop, "not_sent", n=2)["state"] == "left" and third["invoice_number"] in line(shop, "not_sent")["text"]
    # what the page sent back is of a moment ago
    assert "has changed since" in shop.mark("not_sent", "fine", seen=seen, status=409)["detail"]
    shop.mark("not_sent", "fine", seen=line(shop, "not_sent")["seen"])
    assert line(shop, "not_sent")["state"] == "fine" and second


def test_the_inbox_and_the_banks_lines_by_which_they_are(shop):
    one = card(shop, "2026-11-20")
    shop.mark("inbox", "fine", seen=line(shop, "inbox", n=1)["seen"])
    with store.write() as c:
        c.execute(store.proposals.update().where(store.proposals.c.ref == one).values(state="applied"))
    card(shop, "2026-11-21")
    assert line(shop, "inbox", n=1)["state"] == "left"
    # a new recurring invoice enters nothing, whenever it is made
    ref = card(shop, None)
    with store.write() as c:
        c.execute(store.proposals.update().where(store.proposals.c.ref == ref).values(kind="schedule"))
    line(shop, "inbox", n=1)
    bank = BankAccount(name="Checking", account_id=shop.bank)
    shop.db.add(bank)
    shop.db.flush()
    rows = [BankTransaction(bank_account_id=bank.id, date=date(2026, 11, 20 + n), amount=5, payee=f"P{n}", match_status="unmatched") for n in range(2)]
    shop.db.add(rows[0])
    shop.db.commit()
    shop.mark("bank_lines", "fine", seen=line(shop, "bank_lines", n=1)["seen"])
    rows[0].match_status = "excluded"
    shop.db.add(rows[1])
    shop.db.commit()
    assert line(shop, "bank_lines", n=1)["state"] == "left"
