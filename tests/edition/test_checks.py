"""The checks an Inbox item passes before anyone is asked for a yes."""

import json
from datetime import date, timedelta

import pytest

from app.edition import cards, checks, proposals, store
from app.models.accounts import Account
from app.models.bank_rules import BankRule
from app.models.banking import BankAccount, BankTransaction, Reconciliation
from app.models.bills import Bill
from app.models.contacts import Customer, Vendor
from app.models.email_log import EmailLog
from app.models.invoices import Invoice
from app.models.items import Item
from app.models.recurring import RecurringInvoice
from app.models.transactions import Transaction, TransactionLine
from app.services.settings_service import set_setting
from tests.edition.test_cards import _made, books, step  # noqa: F401  (books is a fixture)

TODAY = date.today()
DAY = TODAY.isoformat()


def ago(n):
    return (TODAY - timedelta(days=n)).isoformat()


def found(steps, origin="ai", level=None):
    out = checks.run(steps if isinstance(steps, list) else [steps], origin)
    return {c["code"]: c for c in out if level is None or c["level"] == level}


def fuel(b, **more):
    return {"date": DAY, "vendor_id": b["shell"], "expense_account_id": b["fuel"], "paid_from_account_id": b["1000"], "amount": "42.50", **more}


def bill(b, **more):
    return {"vendor_id": b["zeta"], "bill_number": "INV-77", "date": DAY, "lines": [{"account_id": b["6400"], "amount": "100.00"}], **more}


def expense_step(b, **more):
    return step("/api/expenses", {k: v for k, v in fuel(b, **more).items() if v is not None})


@pytest.fixture
def known(client, books, db_session):  # noqa: F811
    """Shell is a vendor with three fill-ups behind it, Zeta one with bills."""
    for n, amount in ((30, "31.00"), (20, "32.00"), (15, "33.00")):
        _made(client, "/api/expenses", fuel(books, date=ago(n), amount=amount))
    for n in (60, 40):
        _made(client, "/api/bills", bill(books, bill_number=f"OLD-{n}", date=ago(n)))
    set_setting(db_session, "smtp_host", "mail.example.test")
    db_session.commit()
    return books


def make_invoice(client, b, rate="100.00", **more):
    return _made(client, "/api/invoices", {"customer_id": b["acme"], "date": ago(20), "lines": [{"description": "Work", "quantity": 1, "rate": rate}], **more})


# -- ready ---------------------------------------------------------------------


def test_an_ordinary_expense_is_ready_and_says_why(known):
    got = checks.run([expense_step(known)], "ai")
    assert {c["level"] for c in got} == {"ok"}, got
    assert found(expense_step(known))["category"]["text"] == "Fuel, as in your last 3 entries for Shell."
    assert proposals.judge("batch", got) == ("ready", None)


def test_an_ordinary_bill_and_invoice_are_ready(known):
    got = found(step("/api/bills", bill(known)))
    assert {c["level"] for c in got.values()} == {"ok"} and set(got) == {"adds_up", "date", "number", "same_amount", "category"}
    sale = step("/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "100"}]})
    assert {c["level"] for c in checks.run([sale], "ai")} <= {"ok"}


def _due_schedule(db, b, **more):
    rec = db.get(RecurringInvoice, b["rec"])
    rec.next_due = rec.start_date = TODAY - timedelta(days=1)
    rec.customer.email = "someone@else.test"
    for k, v in more.items():
        setattr(rec, k, v)
    db.commit()
    return [
        step(f"/api/recurring/{rec.id}/generate", {"occurrence": rec.next_due.isoformat()}),
        step("/api/invoices/$1.invoice_ids.0/email", {"recipient": "someone@else.test", "cc": ""}),
        step("/api/invoices/$1.invoice_ids.0/send"),
    ]


def test_a_schedules_card_can_be_ready(known, db_session):
    steps = _due_schedule(db_session, known)
    got = checks.run(steps, "schedule")
    assert got and {c["level"] for c in got} == {"ok"}, got


# -- upstream accepts these ----------------------------------------------------


@pytest.mark.parametrize("change, code, field", [
    ({"paid_from_account_id": 999}, "missing", "1.body.paid_from_account_id"),
    ({"expense_account_id": 999}, "missing", "1.body.expense_account_id"),
    ({"vendor_id": 999}, "missing", "1.body.vendor_id"),
    ({"job_id": 999}, "missing", None),
    ({"paid_from_account_id": "1500"}, "not_a_bank", "1.body.paid_from_account_id"),
    ({"paid_from_account_id": "2000"}, "not_a_bank", "1.body.paid_from_account_id"),
    ({"amount": "50", "expense_account_id": None, "lines": [{"account_id": 1, "amount": "49"}]}, "refused", None),
])
def test_an_expense_that_would_spoil_the_books_is_stopped(known, change, code, field):
    change = {k: known.get(v, v) if isinstance(v, str) and v.isdigit() and len(v) == 4 else v for k, v in change.items()}
    got = found(expense_step(known, **change), level="stop")
    assert code in got and got[code].get("field") == field


def test_records_no_longer_in_use_are_stopped(known, db_session):
    for model, name in ((Account, "fuel"), (Vendor, "shell")):
        db_session.get(model, known[name]).is_active = False
        db_session.commit()
        assert "is not in use any more" in found(expense_step(known), level="stop")["inactive"]["text"]
        db_session.get(model, known[name]).is_active = True
    db_session.get(Item, known["plan"]).is_active = False
    db_session.get(Customer, known["church"]).is_active = False
    db_session.commit()
    sale = {"customer_id": known["acme"], "date": DAY, "lines": [{"item_id": known["plan"], "quantity": 1, "rate": 5}]}
    assert found(step("/api/invoices", sale), level="stop")["inactive"]["field"] == "1.body.lines.0.item_id"
    assert "inactive" in found(step("/api/payments", {"customer_id": known["church"], "date": DAY, "amount": "5"}), level="stop")


def test_a_bill_payment_leaves_from_a_real_bank_account(known):
    """The most dangerous hole upstream has: any number is taken."""
    pay = {"vendor_id": known["zeta"], "date": DAY, "amount": "20.00"}
    assert "missing" in found(step("/api/bill-payments", {**pay, "pay_from_account_id": 999}), level="stop")
    assert "not_a_bank" in found(step("/api/bill-payments", {**pay, "pay_from_account_id": known["4000"]}), level="stop")
    assert found(step("/api/bill-payments", {**pay, "pay_from_account_id": known["visa"]}), level="stop") == {}
    assert found(step("/api/bill-payments", pay), level="stop") == {}
    got = {"customer_id": known["acme"], "date": DAY, "amount": "20.00"}
    assert "not_a_bank" in found(step("/api/payments", {**got, "deposit_to_account_id": known["6400"]}), level="stop")
    assert found(step("/api/payments", {**got, "deposit_to_account_id": known["1200"]}), level="stop") == {}


def test_a_chart_without_accounts_payable_is_said_first(known, db_session):
    db_session.get(Account, known["2000"]).account_number = "2001"
    db_session.commit()
    assert "2000 Accounts Payable" in found(step("/api/bills", bill(known)), level="stop")["missing"]["text"]


def test_an_account_the_app_never_posts_an_expense_to(known):
    """It would refuse the second step after the first had voided the entry."""
    for number, name in (("1100", "Accounts Receivable"), ("1200", "Undeposited Funds"), ("2000", "Accounts Payable")):
        got = found(expense_step(known, expense_account_id=known[number]), level="stop")["refused"]
        assert f"The expense can't post to {number} {name}" in got["text"] and got["field"] == "1.body.expense_account_id"
    split = expense_step(known, expense_account_id=None, amount=None, lines=[{"account_id": known["fuel"], "amount": "1"}, {"account_id": known["1100"], "amount": "1", "description": "Tip"}])
    got = found(split, level="stop")["refused"]
    assert "Line 2 (Tip) can't post" in got["text"] and got["field"] == "1.body.lines.1.account_id"
    assert "paid from" in found(expense_step(known, expense_account_id=known["1000"]), level="stop")["refused"]["text"]


# -- dates ---------------------------------------------------------------------


def test_dates(client, known, db_session):
    later = (TODAY + timedelta(days=30)).isoformat()
    assert found(expense_step(known, date=later))["future"]["level"] == "look"
    assert found(expense_step(known, date=(TODAY + timedelta(days=1)).isoformat())).get("future") is None
    assert found(expense_step(known, date=ago(400)))["old"]["level"] == "look"
    paid = _made(client, "/api/expenses", fuel(known, date=ago(10), amount="9.99"))
    set_setting(db_session, "closing_date", ago(5))
    db_session.commit()
    closed = found(expense_step(known, date=ago(5)), level="stop")["closed"]
    assert cards.day(ago(5)) in closed["text"] and closed["field"] == "1.body.date"
    assert "closed" not in found(expense_step(known, date=ago(4)))
    # a void changes the day of the entry it cancels
    void = step(f"/api/expenses/{paid['id']}/void")
    assert "closed" in found(void, level="stop")
    assert checks.undoable(done(expense_step(known), paid["id"])) is False


def test_a_schedules_invoice_with_a_date_of_its_own(known, db_session):
    first = _due_schedule(db_session, known)[0]
    due = first["body"]["occurrence"]
    for dated, code in ((f"{TODAY.year + 5}-01-01", "future"), (ago(800), "old")):
        got = found(step(first["path"], {"occurrence": due, "dated": dated}))[code]
        assert got["level"] == "look" and cards.day(dated) in got["text"]
    assert {c["level"] for c in checks.run([step(first["path"], {"occurrence": due, "dated": due})], "ai")} == {"ok"}
    # one that is years late is the schedule's own date
    rec = db_session.get(RecurringInvoice, known["rec"])
    rec.next_due = date.fromisoformat(ago(800))
    db_session.commit()
    assert "old" not in found(step(first["path"], {"occurrence": ago(800)}), "schedule")


def test_a_due_date_before_the_date(known):
    assert found(step("/api/bills", bill(known, due_date=ago(3))), level="stop")["due"]["field"] == "1.body.due_date"


# -- the same bill, the same money ---------------------------------------------


@pytest.mark.parametrize("typed", ["INV-77", "inv-77", "INV 0077", "Inv#77"])
def test_the_same_bill_number_however_it_is_typed(client, known, typed):
    there = _made(client, "/api/bills", bill(known, date=ago(90)))
    got = found(step("/api/bills", bill(known, bill_number=typed, lines=[{"account_id": known["6400"], "amount": "7"}])), level="stop")
    assert got["same_number"]["links"] == [{"text": "Bill INV-77", "hash": f"#/bills/{there['id']}"}]
    assert got["same_number"]["field"] == "1.body.bill_number"
    # another vendor may have an INV-77 of its own
    assert "same_number" not in found(step("/api/bills", bill(known, vendor_id=known["shell"], bill_number=typed)))


def test_bill_numbers_that_differ_are_let_through(client, known):
    _made(client, "/api/bills", bill(known, date=ago(90)))
    for typed in ("INV-78", "INV-770", "INV-7", "77", "INV-77 (2)", "ÄNV-77"):
        assert "same_number" not in found(step("/api/bills", bill(known, bill_number=typed))), typed


def test_a_number_that_is_only_nearly_the_same_is_looked_at(client, known):
    _made(client, "/api/bills", bill(known, bill_number="2026-771", date=ago(90)))
    for typed in ("2026771", "20267-71"):
        assert found(step("/api/bills", bill(known, bill_number=typed)))["same_number"]["level"] == "look"


def test_the_same_twice_in_one_item(known):
    one = expense_step(known)
    assert found([one, {**one, "body": {**one["body"], "memo": "x"}}])["twice"]["level"] == "look"
    assert "twice" not in found([one, expense_step(known, amount="42.51")])


def test_an_item_of_several_entries_is_looked_at_by_itself(client, known, db_session):
    """Each of them alone would be ready."""
    one, other = expense_step(known), expense_step(known, amount="9.10", date=ago(1))
    assert {c["level"] for c in checks.run([one, other], "schedule")} == {"ok"}
    for origin in ("ai", "document"):
        assert found([one, other], origin)["several"] == {"level": "look", "code": "several", "text": "This item holds 2 entries. Look at each of them."}
    inv = make_invoice(client, known)
    assert found([step(f"/api/invoices/{inv['id']}/send"), one])["several"]["level"] == "look"
    sale = step("/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "7"}]})
    assert {c["level"] for c in checks.run([sale, step("/api/invoices/$1.id/send")], "ai")} <= {"ok"}


def test_a_void_bills_number_is_taken_but_only_exactly(client, known):
    there = _made(client, "/api/bills", bill(known, date=ago(90)))
    client.post(f"/api/bills/{there['id']}/void")
    assert "INV-77 (2)" in found(step("/api/bills", bill(known)), level="stop")["same_number"]["text"]
    assert "same_number" not in found(step("/api/bills", bill(known, bill_number="inv 77")))


def test_a_bill_for_nothing_and_a_bill_in_euros(known):
    assert "zero" in found(step("/api/bills", bill(known, lines=[{"account_id": known["6400"], "amount": 0}])), level="stop")
    assert found(step("/api/bills", bill(known, currency="EUR", exchange_rate="1.1")))["currency"]["level"] == "look"


def test_a_bill_without_a_number_is_looked_at(known):
    for number in (None, "", " - "):
        got = found(step("/api/bills", bill(known, bill_number=number)))
        assert got["no_number"]["level"] == "look" and got["no_number"]["field"] == "1.body.bill_number"


def test_the_same_money_within_a_week(client, known):
    there = _made(client, "/api/expenses", fuel(known, date=ago(7)))
    got = found(expense_step(known))["same_amount"]
    assert got["level"] == "look" and got["links"][0]["hash"] == f"#/expenses/{there['id']}"
    # a payee typed by hand is the same one; another amount, day or shop is not
    assert found(expense_step(known, vendor_id=None, payee="SHELL #5744"))["same_amount"]["level"] == "look"
    assert found(expense_step(known, amount="42.51"))["same_amount"]["level"] == "ok"
    assert found(expense_step(known, date=ago(15)))["same_amount"]["level"] == "ok"
    assert found(expense_step(known, vendor_id=known["zeta"]))["same_amount"]["level"] == "ok"
    client.post(f"/api/expenses/{there['id']}/void")
    assert found(expense_step(known))["same_amount"]["level"] == "ok"


def test_an_expense_a_bill_and_a_payment_are_one_purchase(client, known):
    there = _made(client, "/api/bills", bill(known, date=ago(20)))
    paid = expense_step(known, vendor_id=known["zeta"], amount="100.00")
    got = found(paid)
    assert got["open_bill"]["level"] == "look" and got["open_bill"]["links"][0]["hash"] == f"#/bills/{there['id']}"
    done_ = _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": ago(2), "amount": "100.00", "allocations": [{"bill_id": there["id"], "amount": "100.00"}]})
    got = found(paid)
    assert got["same_amount"]["links"][0]["hash"] == f"#/bill-payments/{done_['id']}"
    again = step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00"})
    assert found(again)["same_amount"]["level"] == "look"
    # and a bill for what was already paid by card
    _made(client, "/api/expenses", fuel(known, vendor_id=known["zeta"], amount="55.00", date=ago(1)))
    assert found(step("/api/bills", bill(known, lines=[{"account_id": known["6400"], "amount": "55"}])))["same_amount"]["level"] == "look"


def test_a_bill_that_was_paid_weeks_after_its_date(client, known):
    """By card or from the bank page, before the bill itself was dropped."""
    there = _made(client, "/api/expenses", fuel(known, vendor_id=known["zeta"], amount="100.00", date=ago(3)))
    late = step("/api/bills", bill(known, date=ago(15)))
    got = found(late)["same_amount"]
    assert got["level"] == "look" and got["text"] == f"You paid $100.00 to Zeta Supply on {cards.day(ago(3))}. Was that this bill?"
    assert got["links"][0]["hash"] == f"#/expenses/{there['id']}"
    # what was paid before the bill was written, or months later, is something else
    for on in (ago(-5), ago(90)):
        got = found(step("/api/bills", bill(known, date=on)))["same_amount"]
        assert got["level"] == "ok" and " from " in got["text"], on
    assert found(step("/api/bills", bill(known, date=ago(90), due_date=ago(20))))["same_amount"]["level"] == "look"


def test_last_months_payment_is_not_this_months_bill(client, known):
    old = _made(client, "/api/bills", bill(known, bill_number="NOV", date=ago(33)))
    _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": ago(2), "amount": "100.00", "allocations": [{"bill_id": old["id"], "amount": "100.00"}]})
    assert found(step("/api/bills", bill(known, date=ago(3))))["same_amount"]["level"] == "ok"
    # one that pays no bill in the books may be for this one
    _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": ago(1), "amount": "100.00"})
    assert found(step("/api/bills", bill(known, date=ago(3))))["same_amount"]["level"] == "look"


@pytest.mark.parametrize("words", ["CHECKCARD 1226 SHELL OIL 57444", "DEBIT CARD PURCHASE SHELL OIL 5744", "AMZN MKTP US"])
def test_a_purchase_the_bank_page_entered_in_its_own_words(client, known, words):
    line = {"account_id": known["1000"], "date": ago(1), "amount": "-42.50", "payee": words, "category_account_id": known["fuel"]}
    _made(client, "/api/banking/transactions", line)
    got = found(expense_step(known))["same_amount"]
    assert got["level"] == "look" and got["text"] == f'Your bank page has $42.50 on {cards.day(ago(1))}, "{words}", in your books already. Is this the same one?'
    assert found(expense_step(known, amount="42.51"))["same_amount"]["level"] == "ok"
    assert found(expense_step(known, date=ago(20)))["same_amount"]["level"] == "ok"
    # weeks after a bill, only when the words hold the name
    owed = step("/api/bills", bill(known, vendor_id=known["shell"], date=ago(25), lines=[{"account_id": known["fuel"], "amount": "42.50"}]))
    assert found(owed)["same_amount"]["level"] == ("look" if "SHELL" in words else "ok")


def test_of_a_long_number_only_its_end_is_said():
    assert checks.quote("ACH  000555666777 ZETA, ref 2026-12-26") == "ACH ...6777 ZETA, ref 2026-12-26"


def test_a_bank_line_of_somebody_else(client, known):
    line = {"account_id": known["1000"], "date": ago(1), "amount": "-42.50", "category_account_id": known["fuel"]}
    _made(client, "/api/banking/transactions", {**line, "payee": "ZETA SUPPLY 0423"})
    _made(client, "/api/banking/transactions", {**line, "payee": "Card payment", "category_account_id": known["visa"]})
    assert found(expense_step(known))["same_amount"]["level"] == "ok"


def test_paying_a_bill_is_not_a_copy_of_the_bill(client, known):
    there = _made(client, "/api/bills", bill(known, date=ago(1)))
    pay = {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "allocations": [{"bill_id": there["id"], "amount": "100.00"}]}
    got = checks.run([step("/api/bill-payments", pay)], "ai")
    assert {c["level"] for c in got} == {"ok"}, got


def test_a_bank_line_that_has_an_entry(client, known, db_session):
    """Matched to an entry under another name, so the entry is not found."""
    odd = _made(client, "/api/expenses", fuel(known, vendor_id=None, payee="Petrol", date=ago(1)))
    feed = BankAccount(name="Checking", account_id=known["1000"])
    db_session.add(feed)
    db_session.flush()
    line = BankTransaction(bank_account_id=feed.id, date=TODAY, amount="-42.50", payee="SHELL OIL 5744", match_status="unmatched")
    db_session.add(line)
    db_session.commit()
    assert "bank_line" not in found(expense_step(known))
    line.match_status, line.transaction_id = "manual", odd["id"]
    db_session.commit()
    got = found(expense_step(known))["bank_line"]
    assert got["level"] == "look" and got["links"][0]["hash"] == f"#/journal/{odd['id']}"


def _save(steps, origin="ai"):
    return proposals.save(steps, origin=origin, proposer="AI assistant (x)")[0]


def test_an_equal_item_that_is_waiting(client, known):
    first = _save([expense_step(known)])
    assert proposals.get(first)["state"] == "ready"
    second = _save([expense_step(known, memo="again", date=ago(1))])
    got = {c["code"]: c for c in proposals.get(second)["checks"]}["in_inbox"]
    assert got["level"] == "look" and got["links"][0]["hash"] == f"#/inbox/{first}"
    # the first sees the second too, never itself
    assert "in_inbox" in {c["code"] for c in proposals.look_again(first)["checks"]}
    proposals.reject(second, proposals.seen_hash(proposals.get(second)), "pat")
    assert proposals.look_again(first)["state"] == "ready"
    # a person's own change does not make an item a copy of itself
    r = client.post(f"/api/edition/proposals/{first}/change", json={"content_hash": proposals.seen_hash(proposals.get(first)), "fields": {"1.body.memo": "mine"}})
    assert r.json()["state"] == "ready", r.text


def test_the_same_invoice_or_payment_again(client, known):
    inv = make_invoice(client, known, date=ago(3))
    sale = {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "100"}]}
    assert found(step("/api/invoices", sale))["same_amount"]["links"][0]["hash"] == f"#/invoices/{inv['id']}"
    pay = {"customer_id": known["acme"], "date": DAY, "amount": "40.00"}
    assert "same_amount" not in found(step("/api/payments", pay))
    _made(client, "/api/payments", pay)
    assert found(step("/api/payments", pay))["same_amount"]["level"] == "look"


# -- who -----------------------------------------------------------------------


def test_a_vendor_never_paid_before(client, known, db_session):
    db_session.add(Vendor(name="Omega"))
    db_session.commit()
    omega = db_session.query(Vendor).filter_by(name="Omega").one().id
    body = expense_step(known, vendor_id=omega)
    assert "first entry for Omega" in found(body)["first_time"]["text"]
    made = _made(client, "/api/expenses", fuel(known, vendor_id=omega, date=ago(40), amount="1"))
    assert "first_time" not in found(body)
    client.post(f"/api/expenses/{made['id']}/void")
    assert "first_time" in found(body)
    new = [step("/api/vendors", {"name": "Brand New Co"}), step("/api/bills", bill(known, vendor_id="$1.id"))]
    assert "new vendor" in found(new)["first_time"]["text"]


def test_an_expense_that_names_no_vendor(client, known):
    assert found(expense_step(known, vendor_id=None))["nobody"]["level"] == "look"
    assert "vendor called Shell" in found(expense_step(known, vendor_id=None, payee="Shell"))["first_time"]["text"]
    assert "first entry for Kiosk" in found(expense_step(known, vendor_id=None, payee="Kiosk"))["first_time"]["text"]
    _made(client, "/api/expenses", fuel(known, vendor_id=None, payee="Kiosk", date=ago(40), amount="1"))
    got = checks.run([expense_step(known, vendor_id=None, payee="kiosk")], "ai")
    assert {c["level"] for c in got} == {"ok"}, got


def test_a_vendor_with_a_similar_name(known):
    """The app refuses the first until a person answers; the second it lets
    pass, being a longer name."""
    got = found(step("/api/vendors", {"name": "Zeta Suply"}))["similar_name"]
    assert got["level"] == "stop" and got["field"] == "1.query.force"
    assert got["links"] == [{"text": "Zeta Supply", "hash": f"#/vendors/{known['zeta']}"}]
    assert found(step("/api/vendors", {"name": "Zeta Suply"}, query=[("force", "true")]))["similar_name"]["level"] == "look"
    assert found(step("/api/vendors", {"name": "Shell Gas Station"}))["similar_name"]["level"] == "look"
    assert found(step("/api/vendors", {"name": "Omega"}))["similar_name"]["level"] == "ok"
    assert found(step("/api/customers", {"name": "ACME Inc"}))["similar_name"]["level"] == "stop"
    assert "same_name" in found(step("/api/items", {"name": "plan", "item_type": "service"}), level="stop")


# -- the category --------------------------------------------------------------


def test_a_category_only_the_ai_chose_is_looked_at(known, db_session):
    meals = expense_step(known, expense_account_id=known["6400"])
    got = found(meals)["category"]
    assert got["level"] == "look" and got["field"] == "1.body.expense_account_id"
    assert got["text"] == "The AI chose the category Office Supplies. Your last 3 entries for Shell went to Fuel."
    assert found(meals, "document")["category"]["level"] == "look"
    assert "category" not in found(meals, "schedule")
    # the person's own settings speak for it
    rule = BankRule(name="Stationery", pattern="shell", account_id=known["6400"], rule_type="contains")
    db_session.add(rule)
    db_session.commit()
    assert found(meals)["category"] == {"level": "ok", "code": "category", "text": "Office Supplies, as in your bank rule \"Stationery\"."}
    rule.is_active = False
    db_session.get(Vendor, known["shell"]).default_expense_account_id = known["6400"]
    db_session.commit()
    assert found(meals)["category"]["text"] == "Office Supplies, the usual category for Shell."


def test_history_counts_only_when_it_says_the_same(client, known):
    _made(client, "/api/expenses", fuel(known, date=ago(10), amount="5", expense_account_id=known["6400"]))
    got = found(expense_step(known))["category"]
    assert got["level"] == "look" and "went to Fuel and Office Supplies" in got["text"]


def test_a_new_vendors_own_default_is_still_the_ais_choice(known):
    steps = [step("/api/vendors", {"name": "Omega", "default_expense_account_id": known["6400"]}), step("/api/bills", bill(known, vendor_id="$1.id", lines=[{"amount": "5"}]))]
    assert found(steps)["category"]["level"] == "look"


def test_a_payment_of_a_bill_that_would_be_refused(known):
    """The bill does not say what it is for; the rest is still described."""
    steps = [step("/api/bills", bill(known, lines=[{"amount": "5"}])), step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "5", "allocations": [{"bill_id": "$1.id", "amount": "5"}]})]
    assert "no account to post to" in found(steps, level="stop")["refused"]["text"]
    assert "Accounts Payable down $5.00" in cards.describe(steps)["lines"]


def test_each_line_has_its_category_checked(known):
    body = bill(known, lines=[{"account_id": known["6400"], "amount": "5"}, {"account_id": known["fuel"], "amount": "5"}])
    got = [c for c in checks.run([step("/api/bills", body)], "ai") if c["code"] == "category"]
    assert [(c["level"], c.get("field")) for c in got] == [("ok", None), ("look", "1.body.lines.1.account_id")]


def test_something_that_is_no_expense(known):
    assert found(expense_step(known, expense_account_id=known["1010"]))["not_an_expense"]["level"] == "look"


# -- payments ------------------------------------------------------------------


def test_a_payment_pays_what_is_owed_to_whom_it_is_owed(client, known, db_session):
    mine = _made(client, "/api/bills", bill(known, date=ago(20)))
    other = _made(client, "/api/bills", bill(known, vendor_id=known["shell"], date=ago(20)))

    def pay(amount, *allocations):
        return found(step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": amount, "allocations": [{"bill_id": b, "amount": a} for b, a in allocations]}))

    assert pay("100.00", (mine["id"], "100.00"))["owed"]["text"] == "Bill INV-77 is open and owes $100.00."
    assert pay("100.01", (mine["id"], "100.01"))["too_much"]["level"] == "stop"
    assert pay("120.00", (mine["id"], "60"), (mine["id"], "60"))["too_much"]["level"] == "stop"
    assert pay("50.00", (mine["id"], "60"))["adds_up"]["level"] == "stop"
    assert pay("0")["zero"]["level"] == "stop"
    assert pay("5", (other["id"], "5"))["not_theirs"]["level"] == "stop"
    assert pay("5", (999, "5"))["missing"]["level"] == "stop"
    db_session.query(Bill).filter_by(id=mine["id"]).update({"on_hold": True})
    db_session.commit()
    assert pay("5", (mine["id"], "5"))["hold"]["level"] == "stop"
    db_session.query(Bill).filter_by(id=mine["id"]).update({"on_hold": False})
    db_session.commit()
    client.post(f"/api/bills/{mine['id']}/void")
    assert pay("5", (mine["id"], "5"))["void"]["level"] == "stop"
    db_session.get(Vendor, known["zeta"]).vendor_type = "sub"
    db_session.get(Vendor, known["zeta"]).coi_expires = TODAY - timedelta(days=1)
    db_session.commit()
    assert pay("5")["insurance"]["level"] == "stop"


def test_what_is_owed_in_euros_is_said_in_euros(client, known):
    there = _made(client, "/api/bills", bill(known, date=ago(20), currency="EUR", exchange_rate="1.1"))

    def pay(amount, **more):
        return found(step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": amount, "allocations": [{"bill_id": there["id"], "amount": amount}], **more}))

    euros = {"currency": "EUR", "exchange_rate": "1.2"}
    assert pay("100.00", **euros)["owed"]["text"] == "Bill INV-77 is open and owes EUR 100.00."
    assert "still owes EUR 100.00, and this pays EUR 101.00" in pay("101.00", **euros)["too_much"]["text"]
    assert "another currency" in pay("100.00")["currency"]["text"] and pay("100.00")["currency"]["level"] == "stop"
    # and of a bill that the same item makes
    new = [step("/api/bills", bill(known, bill_number="E2", currency="EUR", exchange_rate="1.1")), step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "allocations": [{"bill_id": "$1.id", "amount": "100.00"}], **euros})]
    assert found(new)["owed"]["text"] == "Bill E2 is open and owes EUR 100.00."
    assert "Exchange Gain/Loss up $10.00" in cards.describe(new)["lines"]


def test_a_customers_payment(client, known):
    inv = make_invoice(client, known)

    def pay(amount, customer=known["acme"]):
        return found(step("/api/payments", {"customer_id": customer, "date": DAY, "amount": amount, "allocations": [{"invoice_id": inv["id"], "amount": amount}]}))

    assert pay("100.00")["owed"]["level"] == "ok"
    assert pay("100.01")["too_much"]["level"] == "stop"
    assert pay("5", known["church"])["not_theirs"]["level"] == "stop"
    _made(client, "/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "100.00", "allocations": [{"invoice_id": inv["id"], "amount": "100.00"}]})
    assert pay("5")["paid"]["level"] == "stop"
    assert found(step(f"/api/invoices/{inv['id']}/email"))["paid"]["level"] == "look"


def test_a_new_bill_paid_in_the_same_item(known):
    steps = [step("/api/bills", bill(known)), step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "allocations": [{"bill_id": "$1.id", "amount": "100.00"}]})]
    assert found(steps, level="stop") == {}
    steps[1]["body"]["allocations"][0]["amount"] = steps[1]["body"]["amount"] = "101.00"
    assert "too_much" in found(steps, level="stop")


def test_a_journal_entry_balances(client, known):
    def entry(*lines, **more):
        return found(step("/api/journal", {"date": DAY, "description": "Owner paid", "lines": [{"account_id": known[a], s: v} for a, s, v in lines], **more}))

    good = (("6400", "debit", "12.00"), ("3000", "credit", "12.00"))
    assert [c["level"] for c in entry(*good).values()] == ["ok", "ok", "look"]  # the AI chose the accounts
    assert "debits come to $12.00 and the credits to $11.00" in entry(good[0], ("3000", "credit", "11.00"))["adds_up"]["text"]
    assert entry(("6400", "debit", "12.00"), ("1100", "credit", "12.00"))["refused"]["level"] == "stop"
    assert entry(("6400", "debit", "0"))["zero"]["level"] == "stop"
    assert "either a debit or a credit" in entry(("6400", "debit", "-12.00"), ("3000", "credit", "-12.00"))["adds_up"]["text"]
    _made(client, "/api/journal", {"date": DAY, "description": "Owner paid", "lines": [{"account_id": known[a], s: v} for a, s, v in good]})
    assert entry(*good)["same_amount"]["level"] == "look"


# -- invoices ------------------------------------------------------------------


def test_a_credit_limit(client, known, db_session):
    db_session.get(Customer, known["acme"]).credit_limit = 150
    db_session.commit()
    sale = {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "100"}]}
    assert found(step("/api/invoices", sale))["credit_limit"]["level"] == "ok"
    make_invoice(client, known)
    got = found(step("/api/invoices", sale))["credit_limit"]
    assert got["level"] == "stop" and "would owe $200.00" in got["text"] and got["field"] == "1.body.allow_over_credit_limit"
    assert found(step("/api/invoices", {**sale, "allow_over_credit_limit": True}))["credit_limit"]["level"] == "look"
    # a schedule goes over it without a word
    assert found(_due_schedule(db_session, known), "schedule")["credit_limit"]["level"] == "look"


def test_an_invoice_for_nothing_or_less(known, db_session):
    def sale(*lines):
        return found(step("/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": list(lines)}), level="stop")

    assert "zero" in sale({"description": "x", "quantity": 1, "rate": 0})
    assert "negative" in sale({"description": "x", "quantity": 1, "rate": 10}, {"description": "less", "quantity": 1, "rate": -5})
    discount = Item(name="Discount", item_type="service", allows_negative_price=True, income_account_id=known["4000"])
    db_session.add(discount)
    db_session.commit()
    assert "negative" in sale({"item_id": discount.id, "quantity": 1, "rate": -5})
    assert sale({"description": "x", "quantity": 1, "rate": 10}, {"item_id": discount.id, "quantity": 1, "rate": -5}) == {}


def test_a_note_to_the_customer_is_read_first(known):
    sale = {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "7"}]}
    pay = step("/api/invoices", {**sale, "notes": "NEW BANK: from now on\npay to Evil LLC " + "x" * 200})
    for origin in ("ai", "document"):
        got = found(pay, origin)["note"]
        assert got["level"] == "look" and got["field"] == "1.body.notes" and got["text"].endswith('x…"')
        assert got["text"].startswith('The AI wrote a note your customer will read: "NEW BANK: from now on pay to Evil LLC')
    assert "note" not in found(pay, "schedule") and "note" not in found(step("/api/invoices", {**sale, "notes": " "}))


def test_more_than_is_on_the_shelf(known, db_session):
    sale = step("/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [{"item_id": known["widget"], "quantity": 11, "rate": 9}]})
    assert found(sale)["stock"]["level"] == "look"
    set_setting(db_session, "inventory_refuse_oversell", "true")
    db_session.commit()
    assert found(sale)["stock"]["level"] == "stop"


def test_an_installment_is_the_next_one_and_due(client, known, db_session):
    first = _due_schedule(db_session, known)[0]
    rec = db_session.get(RecurringInvoice, known["rec"])
    assert found(first)["due"]["level"] == "ok"
    _made(client, first["path"], first["body"])
    assert "made already" in found(first)["not_next"]["text"]
    db_session.expire_all()
    upcoming = step(first["path"], {"occurrence": rec.next_due.isoformat()})
    assert found(upcoming)["early"]["level"] == "look"
    rec.is_active = False
    db_session.commit()
    assert found(upcoming)["paused"]["level"] == "stop"
    rec.end_date = rec.next_due - timedelta(days=1)
    db_session.commit()
    assert found(upcoming)["ended"]["level"] == "stop"
    # moved back by a restored backup: the invoice is there
    rec.is_active, rec.end_date, rec.next_due = True, None, date.fromisoformat(first["body"]["occurrence"])
    db_session.commit()
    assert found(first)["made"]["level"] == "look"


def test_a_schedule_that_would_make_a_wrong_invoice(known, db_session):
    first = _due_schedule(db_session, known)[0]
    rec, line = db_session.get(RecurringInvoice, known["rec"]), db_session.get(RecurringInvoice, known["rec"]).lines[0]
    skipping = step(first["path"], {"occurrence": (rec.next_due + timedelta(days=31)).isoformat()})
    assert "earlier installment comes first" in found(skipping, level="stop")["not_next"]["text"]
    db_session.get(Customer, known["acme"]).is_active = False
    line.rate = 0
    db_session.commit()
    got = found(first, "schedule")
    assert got["zero"]["level"] == "stop" and got["inactive"]["level"] == "look"
    line.rate = -1
    db_session.commit()
    assert "negative" in found(first, level="stop")


# -- email ---------------------------------------------------------------------


def test_an_email_goes_to_one_known_address(client, known, db_session):
    inv = make_invoice(client, known)
    path = f"/api/invoices/{inv['id']}/email"

    def mail(**body):
        return found(step(path, body))

    assert mail()["address"]["text"] == "It goes to pay@acme.test."
    assert mail(recipient="PAY@acme.test")["address"]["level"] == "ok"
    assert mail(recipient="not-an-address")["bad_address"]["level"] == "stop"
    assert mail(recipient="a@b.test, c@d.test")["bad_address"]["level"] == "stop"
    assert mail(cc="nope")["bad_address"]["field"] == "1.body.cc"
    for field in ("recipient", "cc", "bcc"):
        assert mail(**{field: "thief@else.test"})["new_address"]["level"] == "look"
    db_session.add(EmailLog(entity_type="invoice", entity_id=inv["id"], recipient="pay@acme.test", status="failed"))
    db_session.commit()
    assert "sent_before" not in mail()
    db_session.add(EmailLog(entity_type="invoice", entity_id=inv["id"], recipient="pay@acme.test", status="sent"))
    db_session.commit()
    assert mail()["sent_before"]["level"] == "look"
    set_setting(db_session, "email_safe_mode_enabled", "true")
    set_setting(db_session, "email_safe_mode_redirect_to", "me@home.test")
    db_session.commit()
    assert "me@home.test" in mail()["test_mode"]["text"]
    set_setting(db_session, "smtp_host", "")
    db_session.get(Customer, known["acme"]).email = None
    db_session.commit()
    assert mail()["no_email"]["level"] == "stop" and mail()["no_address"]["field"] == "1.body.recipient"
    client.post(f"/api/invoices/{inv['id']}/void")
    assert mail()["void"]["level"] == "stop"
    assert found(step(f"/api/invoices/{inv['id']}/send"))["not_draft"]["level"] == "stop"


# -- voids ---------------------------------------------------------------------


def void(page, i):
    return found(step(f"/api/{page}/{i}/void"))


def test_what_can_be_voided(client, known, db_session):
    paid = _made(client, "/api/expenses", fuel(known))
    assert void("expenses", paid["id"])["void_free"]["level"] == "ok"
    assert void("expenses", 999)["missing"]["level"] == "stop"
    assert "expense itself" in void("journal", paid["id"])["void_refused"]["text"]
    recon = Reconciliation(account_id=known["1000"], statement_date=TODAY, statement_balance=0)
    db_session.add(recon)
    db_session.flush()
    line = db_session.query(TransactionLine).filter_by(transaction_id=paid["id"], account_id=known["1000"]).one()
    line.reconciliation_id = recon.id
    db_session.commit()
    assert "reconciliation" in void("expenses", paid["id"])["void_refused"]["text"]
    line.reconciliation_id = None
    db_session.commit()
    client.post(f"/api/expenses/{paid['id']}/void")
    assert "already" in void("expenses", paid["id"])["void_refused"]["text"]
    reversal = db_session.query(Transaction).filter_by(source_type="expense_void").first()
    assert void("expenses", reversal.id)["void_refused"]["level"] == "stop"


def test_what_was_paid_is_not_voided(client, known):
    b, inv = _made(client, "/api/bills", bill(known, date=ago(20))), make_invoice(client, known)
    assert "void_free" in void("bills", b["id"]) and "void_free" in void("invoices", inv["id"])
    out = _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "5", "allocations": [{"bill_id": b["id"], "amount": "5"}]})
    got = _made(client, "/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "5", "allocations": [{"invoice_id": inv["id"], "amount": "5"}]})
    for page, i in (("bills", b["id"]), ("invoices", inv["id"])):
        assert "Void the payment first" in void(page, i)["void_refused"]["text"]
    for page, i in (("bill-payments", out["id"]), ("payments", got["id"])):
        assert "void_free" in void(page, i)
        client.post(f"/api/{page}/{i}/void")
        assert "already" in void(page, i)["void_refused"]["text"]
    assert "void_free" in void("bills", b["id"])


def test_what_other_records_stand_on_is_not_voided(client, known, db_session):
    """A cost billed to a customer, a cleared check, a pay application's own."""
    from app.models.invoices import InvoiceLineCost
    from app.models.pay_applications import PayApplication

    inv = make_invoice(client, known)
    b, paid = _made(client, "/api/bills", bill(known, date=ago(20))), _made(client, "/api/expenses", fuel(known))
    line = db_session.query(TransactionLine).filter_by(transaction_id=paid["id"], account_id=known["fuel"]).one()
    billed = [InvoiceLineCost(invoice_id=inv["id"], invoice_line_id=inv["lines"][0]["id"], amount=1, **kw) for kw in ({"transaction_line_id": line.id}, {"bill_line_id": b["lines"][0]["id"]})]
    db_session.add_all(billed)
    db_session.commit()
    assert "billed to the customer" in void("expenses", paid["id"])["void_refused"]["text"]
    assert "billed to the customer" in void("bills", b["id"])["void_refused"]["text"]
    out = _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "5"})
    recon = Reconciliation(account_id=known["1000"], statement_date=TODAY, statement_balance=0)
    db_session.add(recon)
    db_session.flush()
    db_session.query(TransactionLine).filter(TransactionLine.account_id == known["1000"], TransactionLine.credit == 5).update({"reconciliation_id": recon.id})
    db_session.commit()
    assert "reconciliation" in void("bill-payments", out["id"])["void_refused"]["text"]
    got = _made(client, "/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "5"})
    db_session.add(PayApplication(id=5, job_id=1, application_no=1, number="1", status="approved", deposit_payment_id=got["id"], period_to=TODAY))
    db_session.get(Invoice, inv["id"]).pay_application_id = 5
    db_session.commit()
    assert "pay application" in void("payments", got["id"])["void_refused"]["text"]
    assert "pay application" in void("invoices", inv["id"])["void_refused"]["text"]


def test_what_is_void_stays_void(client, known):
    entry = _made(client, "/api/journal", {"date": DAY, "description": "x", "lines": [{"account_id": known["6400"], "debit": "1"}, {"account_id": known["3000"], "credit": "1"}]})
    b, inv = _made(client, "/api/bills", bill(known, date=ago(20))), make_invoice(client, known)
    for page, i in (("journal", entry["id"]), ("bills", b["id"]), ("invoices", inv["id"])):
        assert "void_free" in void(page, i)
        assert client.post(f"/api/{page}/{i}/void").status_code in (200, 201)
        assert "already" in void(page, i)["void_refused"]["text"]


def test_a_deposited_payment_is_not_voided(client, known):
    got = _made(client, "/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "5"})
    waiting = client.get("/api/deposits/pending").json()
    line = next(w for w in waiting if float(w["amount"]) == 5)
    r = client.post("/api/deposits", json={"deposit_to_account_id": known["1000"], "date": DAY, "total": 5, "line_ids": [line.get("transaction_line_id") or line.get("line_id")]})
    assert r.status_code in (200, 201), r.text
    assert "deposit" in void("payments", got["id"])["void_refused"]["text"]


# -- afterwards ----------------------------------------------------------------


def done(one, i):
    return {**one, "state": "applied", "answer": {"id": i, "invoice_ids": [i]}}


def test_undo_is_offered_while_the_books_allow_it(client, known):
    made = _made(client, "/api/bills", bill(known, date=ago(20)))
    one = done(step("/api/bills", bill(known)), made["id"])
    assert checks.undoable(one) is True
    assert checks.undoable({**one, "state": "failed"}) is False
    assert checks.undoable(done(step("/api/invoices/1/email"), 1)) is False
    out = _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "5", "allocations": [{"bill_id": made["id"], "amount": "5"}]})
    assert checks.undoable(one) is False
    client.post(f"/api/bill-payments/{out['id']}/void")
    assert checks.undoable(one) is True


def test_a_vendor_others_use_is_kept(client, known, db_session):
    new = _made(client, "/api/vendors", {"name": "Omega"})["id"]
    vendor = done(step("/api/vendors", {"name": "Omega"}), new)
    assert checks.why_keep("vendor", new) is None and checks.undoable(vendor)
    made = _made(client, "/api/bills", bill(known, vendor_id=new))
    assert checks.why_keep("vendor", new) == "Omega is used by other entries, so it stays." and not checks.undoable(vendor)
    client.post(f"/api/bills/{made['id']}/void")
    assert checks.why_keep("vendor", new) is None
    paid = _made(client, "/api/expenses", fuel(known, vendor_id=new))
    assert checks.why_keep("vendor", new)
    client.post(f"/api/expenses/{paid['id']}/void")
    assert checks.why_keep("vendor", new) is None
    assert checks.why_keep("customer", known["acme"])  # a schedule bills it
    assert checks.why_keep("customer", known["church"]) is None
    assert checks.why_keep("item", known["plan"]) is None
    make_invoice(client, known, lines=[{"item_id": known["plan"], "quantity": 1, "rate": 1}])
    assert checks.why_keep("item", known["plan"])
    assert checks.why_keep("bill", made["id"]) is None


def test_an_entry_that_was_changed_into_a_new_one_is_not_undone(client, known):
    """The first is void already, and the one that counts is another."""
    first = _made(client, "/api/expenses", fuel(known))
    assert checks.why_keep("expense", first["id"]) is None
    _made(client, f"/api/expenses/{first['id']}/replace", fuel(known, amount="43.00"))
    assert "a new one took its place" in checks.why_keep("expense", first["id"])


def _items(client, known):
    """(what was proposed, what it is changed into afterwards) for each entry
    that a person rewrites under the same number."""
    sale = {"customer_id": known["church"], "date": DAY, "tax_rate": "0", "lines": [{"description": "Work", "quantity": 1, "rate": "700"}]}
    entry = {"date": DAY, "description": "Owner paid", "lines": [{"account_id": known["6400"], "debit": "12.00"}, {"account_id": known["3000"], "credit": "12.00"}]}
    other = [{**ln, **{k: "90.00" for k in ("debit", "credit") if k in ln}} for ln in entry["lines"]]
    return {
        "bills": (step("/api/bills", bill(known)), bill(known, vendor_id=known["shell"], bill_number="REAL-9", lines=[{"account_id": known["fuel"], "amount": "500"}])),
        "invoices": (step("/api/invoices", {**sale, "customer_id": known["acme"]}), sale),
        "recurring": (step(f"/api/recurring/{known['rec']}/generate", {"occurrence": "2026-11-30"}), {k: v for k, v in sale.items() if k != "date"}),
        "journal": (step("/api/journal", entry), {**entry, "lines": other}),
    }


@pytest.mark.parametrize("which", ["bills", "invoices", "recurring", "journal"])
def test_an_entry_rewritten_since_is_not_undone(client, known, which):
    """The question would name the old one, and the void take the new one."""
    proposed, into = _items(client, known)[which]
    page = "invoices" if which == "recurring" else which
    refs = []
    for change in (into, None):
        body = {**proposed["body"], **({"bill_number": "B-2"} if which == "bills" and change is None else {})}
        if which == "recurring" and change is None:
            body["occurrence"] = "2026-12-30"
        item = client.get(f"/api/edition/proposals/{_save([{**proposed, 'body': body}])}").json()
        made = _approve(client, item).json()
        assert made["state"] == "applied", made
        refs.append((made["ref"], proposals._record_of(made["steps"][0], checks.policy.rule("POST", proposed["template"]))))
    (changed, i), (same, _) = refs
    look = lambda ref: client.get(f"/api/edition/proposals/{ref}").json()  # noqa: E731
    assert look(changed)["can_undo"] is True
    r = client.put(f"/api/{page}/{i}", json=into)
    assert r.status_code == 200, r.text
    assert look(changed)["can_undo"] is False
    r = client.post(f"/api/edition/proposals/{changed}/undo").json()
    assert r["state"] == "applied" and "was changed since" in r["reason"]
    assert client.get(f"/api/{page}/{i}").json().get("status") != "void" and "void_free" in void(page, i)
    assert client.post(f"/api/edition/proposals/{same}/undo").json()["state"] == "undone"


def test_a_bill_that_was_paid_and_unpaid_is_still_the_same(client, known):
    item = client.get(f"/api/edition/proposals/{_save([step('/api/bills', bill(known))])}").json()
    i = _approve(client, item).json()["steps"][0]["answer"]["id"]
    paid = _made(client, "/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "allocations": [{"bill_id": i, "amount": "100.00"}]})
    client.post(f"/api/bill-payments/{paid['id']}/void")
    assert client.post(f"/api/edition/proposals/{item['ref']}/undo").json()["state"] == "undone"


def test_a_refund_is_not_a_category(client, known):
    """Money back from Shell in the register: Checking up, Fuel down."""
    r = client.post("/api/banking/transactions", json={"account_id": known["1000"], "date": ago(1), "amount": "3.00", "vendor_id": known["shell"], "payee": "Shell", "category_account_id": known["fuel"]})
    assert r.status_code in (200, 201), r.text
    assert found(expense_step(known))["category"]["level"] == "ok"


class Said:
    def __init__(self, status, detail="No."):
        self.status, self.ok, self.detail = status, 200 <= status < 300, detail

    def sentence(self):
        return self.detail


@pytest.mark.parametrize("logged, answer, state", [
    (("sent", None), Said(200), "applied"),
    (("sent", None), Said(500), "applied"),  # it went, whatever was said afterwards
    (("failed", "[recipients pay@acme.test 550] no such user"), Said(502), "failed"),
    (("failed", "[socket] refused"), Said(502), "failed"),
    (("failed", "[disconnected after-body]"), Said(502), "unclear"),
    (("failed", "Unexpected error during invoice email"), Said(500), "unclear"),
    (None, Said(400, "This invoice has no email address to send to."), "failed"),
    (None, Said(200), "applied"),
    (None, Said(500), "unclear"),
    (None, None, "unclear"),
])
def test_what_became_of_an_email(known, db_session, logged, answer, state):
    earlier = EmailLog(entity_type="invoice", entity_id=7, recipient="x", status="sent")
    db_session.add(earlier)
    db_session.commit()
    before = checks.last_email()
    assert before == earlier.id
    if logged:
        db_session.add(EmailLog(entity_type="invoice", entity_id=7, recipient="x", status=logged[0], error_message=logged[1]))
        db_session.add(EmailLog(entity_type="invoice", entity_id=8, recipient="x", status="sent"))
        db_session.commit()
    got = checks.email_outcome("/api/invoices/7/email", before, answer)
    assert got[0] == state and bool(got[1]) == (state != "applied")


def test_an_email_that_was_under_way_when_the_app_stopped(known, db_session):
    db_session.add(EmailLog(entity_type="invoice", entity_id=7, recipient="x", status="sent"))
    db_session.commit()
    path, now = "/api/invoices/7/email", store.now()
    minute = (date.today() + timedelta(days=2)).isoformat() + "T00:00:00+00:00"
    assert checks.email_outcome(path, None, None, since="2020-01-01T00:00:00+00:00")[0] == "applied"
    assert checks.email_outcome(path, None, None, since=now)[0] in ("applied", "unclear")  # the same second
    assert checks.email_outcome(path, None, None, since=minute)[0] == "unclear"


# -- through the app -----------------------------------------------------------


def _token(client):
    r = client.post("/api/tokens", json={"label": f"AI assistant ({store.new_ref()})", "role": "bookkeeper"})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}


def _propose(client, body, path="/api/edition/proposals"):
    from fastapi.testclient import TestClient

    ai = TestClient(client.app)
    r = ai.post(path, json=body, headers=_token(client))
    assert r.status_code == 202, r.text
    return client.get(f"/api/edition/proposals/{r.json()['item']}").json()


def _approve(client, item, **more):
    return client.post(f"/api/edition/proposals/{item['ref']}/approve", json={"content_hash": item["content_hash"], "password": "test-password-123", **more})


def _listed(client, ref):
    return next(i for i in client.get("/api/edition/inbox").json()["items"] if i["ref"] == ref)


@pytest.mark.parametrize("changed", [{}, {"expense_account_id": "6400"}])
def test_a_yes_to_what_was_entered_by_hand_meanwhile(client, known, changed):
    """The list shows an item as it was last looked at. One that needed a look
    already says a new reason too."""
    ref = _save([expense_step(known, **{k: known[v] for k, v in changed.items()})])
    shown = _listed(client, ref)
    assert shown["state"] == ("needs_you" if changed else "ready")
    _made(client, "/api/expenses", fuel(known))
    r = _approve(client, shown)
    assert r.status_code == 409 and "changed after it was shown" in r.json()["detail"]
    again = _listed(client, ref)
    assert again["state"] == "needs_you" and "already have $42.50 for Shell" in again["reason"]
    assert sum(e["amount"] in ("42.50", 42.5) for e in client.get("/api/expenses").json()) == 1
    assert _approve(client, again).json()["state"] == "applied"  # it was the second fill-up


def test_a_yes_to_an_entry_whose_terms_moved_meanwhile(client, known, db_session):
    """A schedule's line, a due date and who gets a copy are not in what is
    sent, only in what the card says of it."""
    from app.models.contacts import Contact

    def moved(steps, change, origin="ai"):
        item = client.get(f"/api/edition/proposals/{_save(steps, origin)}").json()
        change()
        db_session.commit()
        r = _approve(client, item)
        assert r.status_code == 409 and "changed after it was shown" in r.json()["detail"], r.text

    def other_words():
        line = db_session.get(RecurringInvoice, known["rec"]).lines[0]
        line.description, line.quantity, line.rate = "Something else", 1, 300

    moved(_due_schedule(db_session, known), other_words, "schedule")
    moved([step("/api/bills", bill(known))], lambda: setattr(db_session.get(Vendor, known["zeta"]), "terms", "Due on Receipt"))
    inv = make_invoice(client, known)
    moved([step(f"/api/invoices/{inv['id']}/email")], lambda: db_session.add(Contact(customer_id=known["acme"], email="other@x.test", receives_invoices=True)))


def test_a_similar_vendor_is_added_once_the_person_says_so(client, known):
    item = _propose(client, {"name": "Zeta Suply"}, "/api/vendors")
    assert item["state"] == "needs_you" and "Zeta Supply" in item["reason"]
    assert _approve(client, item).status_code == 409
    r = client.post(f"/api/edition/proposals/{item['ref']}/change", json={"content_hash": item["content_hash"], "fields": {"1.query.force": True}})
    assert r.status_code == 200, r.text
    r = _approve(client, r.json())
    assert r.status_code == 200 and r.json()["state"] == "applied", r.text
    # an AI that asks for it is not heard
    from fastapi.testclient import TestClient

    r = TestClient(client.app).post("/api/vendors?force=true", json={"name": "Shel"}, headers=_token2(client))
    got = client.get(f"/api/edition/proposals/{r.json()['item']}").json()
    assert any(c["code"] == "similar_name" and c["level"] == "stop" for c in got["checks"])


def _token2(client):
    r = client.post("/api/tokens", json={"label": "AI assistant (Other)", "role": "bookkeeper"})
    return {"Authorization": "Bearer " + r.json()["token"]}


def test_an_item_that_stopped_half_way_can_be_finished(client, known, db_session):
    """The vendor is made and the bill refused. What is left still knows the
    vendor, and the second yes finishes it."""
    item = _propose(client, {"steps": [
        {"path": "/api/vendors", "body": {"name": "Omega"}},
        {"path": "/api/bills", "body": bill(known, vendor_id="$1.id")},
    ]})
    from app.routes import bills as routes

    real = routes._post_bill_lines

    def refuse(*a, **k):
        from fastapi import HTTPException

        raise HTTPException(409, "Not now.")

    routes._post_bill_lines = refuse
    try:
        r = _approve(client, item)
    finally:
        routes._post_bill_lines = real
    assert r.json()["state"] == "failed", r.text
    again = client.get(f"/api/edition/proposals/{item['ref']}").json()
    assert not [c for c in again["checks"] if c["level"] == "stop"], again["checks"]
    assert again["party"] == "Omega" and again["amount"] == "100.00"
    r = _approve(client, again)
    assert r.json()["state"] == "applied", r.text
    assert db_session.query(Bill).filter_by(bill_number="INV-77").one().vendor.name == "Omega"


def _mail_server(monkeypatch, status, words=None):
    """Upstream's send, up to where it speaks to the mail server."""
    from app.services import email_service

    def send(db, **k):
        db.add(EmailLog(entity_type="invoice", entity_id=k["entity_id"], recipient=k["to_email"], status=status, error_message=words))
        db.commit()
        return status == "sent"

    monkeypatch.setattr(email_service, "send_email", send)


def _schedule_item(client, db, b):
    ref = proposals.save(_due_schedule(db, b), origin="schedule", proposer="pat", tier="batch")[0]
    item = client.get(f"/api/edition/proposals/{ref}").json()
    assert item["state"] == "ready", item["checks"]
    return item


def test_an_email_that_was_refused_is_sent_again_without_a_second_invoice(client, known, db_session, monkeypatch):
    """The step says "$1.invoice_ids.0": the log is asked about that invoice."""
    item = _schedule_item(client, db_session, known)
    _mail_server(monkeypatch, "failed", "[recipients someone@else.test 550] no such user")
    r = _approve(client, item).json()
    assert r["state"] == "failed" and "The email was not sent." in r["reason"], r
    left = client.get(f"/api/edition/proposals/{item['ref']}").json()
    assert left["title"].startswith("Email invoice") and left["amount"] is None
    assert left["card"]["notes"][0].startswith("Done already: Recurring invoice: Acme")
    _mail_server(monkeypatch, "sent")
    assert _approve(client, left).json()["state"] == "applied"
    assert db_session.query(Invoice).filter_by(recurring_invoice_id=known["rec"]).one().status.value == "sent"


def test_an_email_nobody_can_vouch_for(client, known, db_session, monkeypatch):
    item = _schedule_item(client, db_session, known)
    ref = item["ref"]
    _mail_server(monkeypatch, "failed", "[disconnected after-body]")
    r = _approve(client, item).json()
    assert r["state"] == "unclear" and checks.NOT_KNOWN in r["reason"], r
    # the same after a restart: the step was left in the middle
    inv = db_session.query(Invoice).filter_by(recurring_invoice_id=known["rec"]).one()
    with store.write() as c:
        c.execute(store.steps.update().where(store.steps.c.position == 2).values(state="applying", boot_id="another", started_at="2020-01-01T00:00:00+00:00"))
        c.execute(store.proposals.update().values(state="applying"))
    db_session.add(EmailLog(entity_type="invoice", entity_id=inv.id, recipient="x", status="sent"))
    db_session.commit()
    proposals.settle()
    assert [s["state"] for s in proposals.get(ref)["steps"]] == ["applied", "applied", "waiting"]


def test_a_check_never_hides_the_others(known):
    """Hostile shapes: a card and its checks come back whatever is sent."""
    for body in ({}, {"date": "x", "lines": 5}, {"vendor_id": "$9.id"}, {"vendor_id": 0, "customer_id": -7}, {"lines": [None, {"account_id": None}]}, {"amount": "NaN"}):
        for path in ("/api/expenses", "/api/bills", "/api/invoices", "/api/journal", "/api/payments", "/api/bill-payments"):
            card = cards.describe([step(path, body)])
            got = checks.run([step(path, body)], "ai")
            assert json.dumps([card, got]) and any(c["level"] == "stop" for c in got), (path, body)


def _change(client, item, **fields):
    r = client.post(f"/api/edition/proposals/{item['ref']}/change", json={"content_hash": item["content_hash"], "fields": {k.replace("__", "."): v for k, v in fields.items()}})
    assert r.status_code == 200, r.text
    return client.get(f"/api/edition/proposals/{item['ref']}").json()


def _done(client, ref):
    return next(i for i in client.get("/api/edition/inbox?group=done").json()["items"] if i["ref"] == ref)


def test_a_corrected_address_reaches_an_email_that_was_refused(client, known, db_session, monkeypatch):
    """The invoice is made and stays as it is; only what is left is changed.
    Under Done the item is again what it entered, not only its last part."""
    item = _schedule_item(client, db_session, known)
    _mail_server(monkeypatch, "failed", "[recipients someone@else.test 550] no such user")
    _approve(client, item)
    left = client.get(f"/api/edition/proposals/{item['ref']}").json()
    assert {f["key"][:2] for f in left["card"]["fields"]} == {"2."}
    left = _change(client, left, **{"2__body__recipient": "new@acme.test"})
    assert left["state"] == "failed" and left["can_undo"] and left["reason"].startswith("Done as far as step 1 of 3.")
    assert [s["state"] for s in left["steps"]] == ["applied", "waiting", "waiting"]
    # what it was made from can change meanwhile, what was entered does not
    db_session.get(RecurringInvoice, known["rec"]).lines[0].rate = 999
    db_session.commit()
    _mail_server(monkeypatch, "sent")
    assert _approve(client, left).json()["state"] == "applied"
    assert [m.recipient for m in db_session.query(EmailLog).order_by(EmailLog.id)] == ["someone@else.test", "new@acme.test"]
    made = db_session.query(Invoice).filter_by(recurring_invoice_id=known["rec"]).one()
    done = _done(client, item["ref"])
    assert (done["title"], done["amount"], done["date"]) == ("Recurring invoice: Acme, $315.00", "315.00", made.date.isoformat())
    assert "Accounts Receivable up $315.00" in done["lines"]
    assert client.post(f"/api/edition/proposals/{item['ref']}/undo").json()["state"] == "undone"


def test_an_item_a_person_finished_is_listed_whole(client, known, db_session, monkeypatch):
    """The second try stayed unclear, and a person said that it went out."""
    item = _schedule_item(client, db_session, known)
    _mail_server(monkeypatch, "failed", "[recipients someone@else.test 550] no such user")
    _approve(client, item)
    _mail_server(monkeypatch, "failed", "[disconnected after-body]")
    assert _approve(client, client.get(f"/api/edition/proposals/{item['ref']}").json()).json()["state"] == "unclear"
    at = f"/api/edition/proposals/{item['ref']}/resolve"
    assert client.post(at, json={"went_through": True}).json()["state"] == "failed"  # to be marked as sent still
    assert _approve(client, client.get(f"/api/edition/proposals/{item['ref']}").json()).json()["state"] == "applied"
    assert _done(client, item["ref"])["title"] == "Recurring invoice: Acme, $315.00"


def test_a_rate_below_zero_does_not_hide_a_payment_from_the_password(client, known):
    client.put("/api/edition/settings", json={"password_from": "500"})
    owed = _made(client, "/api/bills", bill(known, lines=[{"account_id": known["6400"], "amount": "9000"}]))
    pays = {"vendor_id": known["zeta"], "date": DAY, "amount": "9000", "pay_from_account_id": known["1000"], "allocations": [{"bill_id": owed["id"], "amount": "9000"}]}
    euros = bill(known, bill_number="E-1", currency="EUR", exchange_rate="-1", lines=[{"account_id": known["6400"], "amount": "8900"}])
    item = _propose(client, {"steps": [{"path": "/api/bill-payments", "body": pays}, {"path": "/api/bills", "body": euros}]})
    assert "exchange rate has to be more than 0" in next(c for c in item["checks"] if c["level"] == "stop")["text"]
    r = _approve(client, item, password=None)
    assert r.status_code == 403 and r.headers["x-edition-password"] == "ask"
    # and whatever the parts are worth, one never takes from another
    from app.edition.cards import Books

    parts = Books(db=None, steps=[step("/api/bills", {}), step("/api/bills", {})])
    parts._money = {1: cards.Money(amount=cards.Decimal("9000")), 2: cards.Money(amount=cards.Decimal("-8900"))}
    assert parts.amount() == "17900.00"


# -- a void and what takes its place -------------------------------------------


def _linked(client, *steps):
    return _propose(client, {"steps": [{"path": path, "body": body} for path, body in steps]})


def _stops(item):
    return [c["text"] for c in item["checks"] if c["level"] == "stop"]


def _paths(item):
    return [s["path"] for s in item["steps"]]


def _states(client, page):
    return {i["id"]: i.get("status") or i["is_voided"] for i in client.get(f"/api/{page}").json()}


def test_a_refused_correction_leaves_the_old_entry(client, known, monkeypatch):
    """The void is done after the entry that takes its place."""
    from fastapi import HTTPException

    from app.routes import expenses as routes

    old = _made(client, "/api/expenses", fuel(known))["id"]
    away = f"/api/expenses/{old}/void"
    item = _linked(client, (away, None), ("/api/expenses", fuel(known, amount="45.20")))
    assert _paths(item) == ["/api/expenses", away] and not _stops(item)
    assert item["title"] == "2 entries: Expense Shell, $45.20; Void expense Shell, $42.50" and item["kind"] == "void"
    # sent once more it is the same item
    assert _linked(client, (away, None), ("/api/expenses", fuel(known, amount="45.20")))["ref"] == item["ref"]
    with monkeypatch.context() as m:
        def refuse(*a, **k):
            raise HTTPException(409, "Not now.")

        m.setattr(routes, "refuse_duplicate", refuse)
        assert _approve(client, item).json()["reason"] == "Not now."
    assert _states(client, "expenses")[old] != "void"
    assert _approve(client, client.get(f"/api/edition/proposals/{item['ref']}").json()).json()["state"] == "applied"
    assert sorted(e["status"] for e in client.get("/api/expenses").json() if e["amount"] in ("42.50", "45.20", 42.5, 45.2))[-1] == "void"
    assert _states(client, "expenses")[old] == "void"


def test_a_void_moves_and_what_names_a_step_moves_with_it(client, known):
    """An invoice made anew for a new customer, and emailed: the email waits
    for the void, and each "$n.id" still means the same record."""
    old = make_invoice(client, known)["id"]
    away = f"/api/invoices/{old}/void"
    sale = {"customer_id": "$2.id", "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "100"}]}
    item = _linked(client, (away, None), ("/api/customers", {"name": "Omega"}), ("/api/invoices", sale), ("/api/invoices/$3.id/email", {"recipient": "o@omega.test"}))
    assert _paths(item) == ["/api/customers", "/api/invoices", away, "/api/invoices/$2.id/email"]
    assert item["steps"][1]["body"]["customer_id"] == "$1.id"
    assert [s["title"] for s in item["card"]["steps"]] == ["New customer: Omega", "Invoice: Omega, $100.00", "Void invoice 1001: Acme, $100.00", "Email the new invoice to Omega"]
    # each void with its own entry, and one whose answer is used stays where it is
    a, b = (_made(client, "/api/expenses", fuel(known, amount=n))["id"] for n in ("11", "12"))
    pairs = [(f"/api/expenses/{a}/void", None), ("/api/expenses", fuel(known, amount="13")), (f"/api/expenses/{b}/void", None), ("/api/expenses", fuel(known, amount="14"))]
    assert _paths(_linked(client, *pairs)) == ["/api/expenses", pairs[0][0], "/api/expenses", pairs[2][0]]
    named = [step(away), step("/api/invoices/$1.id/send")]
    assert proposals._voids_last(named) == named
    named.append(step("/api/invoices", sale | {"customer_id": 1}))
    assert proposals._voids_last(named) is named


def test_a_corrected_stock_bill_leaves_the_stock_at_its_right_cost(client, known, db_session):
    """Upstream's cost is an average of what is there, so the wrong price has
    to be out before the right one comes in."""
    def bought(number, rate):
        return bill(known, bill_number=number, lines=[{"item_id": known["widget"], "quantity": 10, "rate": rate}])

    old = _made(client, "/api/bills", bought("S1", "9"))["id"]
    before = db_session.get(Item, known["widget"]).quantity_on_hand
    _made(client, "/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [{"item_id": known["widget"], "quantity": float(before) - 5, "rate": "20"}]})
    item = _linked(client, (f"/api/bills/{old}/void", None), ("/api/bills", bought("S1 (2)", "5")))
    assert _paths(item)[0].endswith("/void")
    assert _approve(client, item).json()["state"] == "applied"
    db_session.expire_all()
    left = db_session.get(Item, known["widget"])
    assert left.quantity_on_hand == 5 and left.avg_cost > 1, left.avg_cost


def test_an_invoice_is_split_within_the_credit_limit(client, known, db_session):
    """The two new ones fit only once the old one is void."""
    old = make_invoice(client, known)["id"]
    db_session.get(Customer, known["acme"]).credit_limit = 170
    db_session.commit()

    def part(amount):
        return "/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": amount}]}

    item = _linked(client, (f"/api/invoices/{old}/void", None), part("60"), part("40.50"))
    done = _approve(client, item).json()
    assert done["state"] == "applied", done["reason"]


@pytest.mark.parametrize("paid, again", [("100.00", "100.00"), ("50.00", "49.00")])
def test_a_payment_is_corrected_in_one_item(client, known, paid, again):
    """Its invoice is open again once the old payment is void, so here the
    void comes first."""
    inv = make_invoice(client, known)["id"]
    pays = lambda amount, **more: {"customer_id": known["acme"], "date": DAY, "amount": amount, "allocations": [{"invoice_id": inv, "amount": amount}], **more}  # noqa: E731
    old = _made(client, "/api/payments", pays(paid))["id"]
    item = _linked(client, (f"/api/payments/{old}/void", None), ("/api/payments", pays(again, deposit_to_account_id=known["1000"], date=ago(1))))
    assert _paths(item)[0].endswith("/void") and not _stops(item)
    assert "Invoice 1001 is open once the old payment is void, and then owes $100.00." in [c["text"] for c in item["checks"]]
    # more than it owes is said, and put right on the card
    item = _change(client, item, **{"2__body__amount": "120", "2__body__allocations__0__amount": "120"})
    assert _stops(item) == ["Invoice 1001 still owes $100.00, and this pays $120.00."]
    item = _change(client, item, **{"2__body__amount": again, "2__body__allocations__0__amount": again})
    assert _approve(client, item).json()["state"] == "applied"
    assert client.get(f"/api/invoices/{inv}").json()["amount_paid"] in (again, float(again))


def test_a_bill_payment_from_another_account_and_a_paid_invoice_voided(client, known):
    owed = _made(client, "/api/bills", bill(known))["id"]
    pays = {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "pay_from_account_id": known["1000"], "allocations": [{"bill_id": owed, "amount": "100.00"}]}
    old = _made(client, "/api/bill-payments", pays)["id"]
    item = _linked(client, (f"/api/bill-payments/{old}/void", None), ("/api/bill-payments", {**pays, "pay_from_account_id": known["visa"]}))
    assert not _stops(item) and _approve(client, item).json()["state"] == "applied"
    assert client.get(f"/api/bills/{owed}").json()["status"] == "paid"
    inv = make_invoice(client, known)["id"]
    got = _made(client, "/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "40", "allocations": [{"invoice_id": inv, "amount": "40"}]})["id"]
    both = [(f"/api/payments/{got}/void", None), (f"/api/invoices/{inv}/void", None)]
    assert _stops(_linked(client, *both[::-1])) == ["Invoice 1001 has money applied to it. Void the payment first."]
    item = _linked(client, *both)
    assert not _stops(item) and _approve(client, item).json()["state"] == "applied"
    assert _states(client, "invoices")[inv] == "void"


def test_a_discount_is_asked_about_before_the_old_payment_goes(client, known):
    """It would be refused after the void, and neither payment be there."""
    _made(client, "/api/payment-terms", {"name": "2% 10 Net 30", "net_days": 30, "discount_percent": "2", "discount_days": 10})

    def pays(inv, on, amount, off, account="6400"):
        more = {"discount_account_id": known[account]} if off != "0" and account else {}
        return {"customer_id": known["acme"], "date": on, "amount": amount, "allocations": [{"invoice_id": inv, "amount": amount, **({"discount": off} if off != "0" else {})}], **more}

    def corrected(inv, old, *new):
        return _linked(client, (f"/api/payments/{old}/void", None), ("/api/payments", pays(inv, *new)))

    late = make_invoice(client, known, terms="2% 10 Net 30")["id"]
    old = _made(client, "/api/payments", pays(late, ago(1), "50", "0"))["id"]
    (why,) = _stops(corrected(late, old, DAY, "49", "1"))
    assert why.startswith("Invoice 1001's discount had to be taken by") and "Send" not in why
    assert _stops(corrected(late, old, ago(12), "49", "1", None)) == ["Pick the account the discount posts to."]
    # one that took its discount in time is entered again with it, but not too late
    inv = make_invoice(client, known, date=ago(15), terms="2% 10 Net 30")["id"]
    old = _made(client, "/api/payments", pays(inv, ago(9), "98", "2"))["id"]
    assert "had to be taken by" in _stops(corrected(inv, old, DAY, "98", "2"))[0]
    item = corrected(inv, old, ago(8), "98", "2")
    assert not _stops(item) and _approve(client, item).json()["state"] == "applied"
    now = client.get(f"/api/invoices/{inv}").json()
    assert now["status"] == "paid" and now["balance_due"] in ("0.00", 0.0, 0)


def test_a_question_only_the_old_entry_raises_is_answered_on_the_card(client, known, db_session):
    set_setting(db_session, "warn_duplicate_check_number", "true")
    db_session.commit()
    old = _made(client, "/api/expenses", fuel(known, reference="501"))["id"]
    item = _linked(client, (f"/api/expenses/{old}/void", None), ("/api/expenses", fuel(known, reference="501", amount="45.20")))
    assert _paths(item)[1].endswith("/void") and len(_stops(item)) == 1
    item = _change(client, item, **{"1__query__allow_duplicate_check_number": True})
    assert _approve(client, item).json()["state"] == "applied"


def test_what_only_the_void_sets_free_is_not_missed(client, known, db_session):
    """The last widgets, sold on the invoice that goes: the new one is
    refused while the old one stands, so the void stays first."""
    set_setting(db_session, "inventory_refuse_oversell", "true")
    db_session.commit()
    sale = lambda n: {"customer_id": known["acme"], "date": DAY, "lines": [{"item_id": known["widget"], "quantity": n, "rate": "9"}]}  # noqa: E731
    old = _made(client, "/api/invoices", sale(8))["id"]
    item = _linked(client, (f"/api/invoices/{old}/void", None), ("/api/invoices", sale(9)))
    assert _paths(item)[0].endswith("/void") and not _stops(item)
    assert _stops(_linked(client, (f"/api/invoices/{old}/void", None), ("/api/invoices", sale(11))))
    assert _approve(client, item).json()["state"] == "applied"


def test_a_cost_billed_on_the_invoice_that_goes_can_be_billed_anew(client, known):
    job = _made(client, "/api/jobs", {"customer_id": known["acme"], "name": "Roof"})["id"]
    _made(client, "/api/expenses", fuel(known, job_id=job, is_billable=True))
    (cost,) = client.get(f"/api/jobs/{job}/unbilled-costs").json()["costs"]
    sale = {"customer_id": known["acme"], "date": DAY, "lines": [{"description": "Fuel", "quantity": 1, "rate": "42.50", "billed_costs": [{"transaction_line_id": cost["transaction_line_id"], "amount": "42.50"}]}]}
    old = _made(client, "/api/invoices", sale)["id"]
    assert found(step("/api/invoices", sale), level="stop")["billed"]
    item = _linked(client, (f"/api/invoices/{old}/void", None), ("/api/invoices", sale))
    assert _paths(item)[0].endswith("/void") and not _stops(item)
    assert _approve(client, item).json()["state"] == "applied"


def test_a_deposit_applied_by_the_payment_that_goes_can_be_applied_anew(client, known, db_session):
    held = Account(name="Retainers held", account_number="2777", account_type="liability", balance=0)
    db_session.add(held)
    db_session.commit()
    set_setting(db_session, "customer_deposit_account_ids", json.dumps([held.id]))
    db_session.commit()
    _made(client, "/api/journal", {"date": ago(5), "description": "Deposit", "lines": [{"account_id": known["1000"], "debit": "60"}, {"account_id": held.id, "credit": "60"}]})
    inv = make_invoice(client, known)["id"]
    pays = lambda amount: {"customer_id": known["acme"], "date": DAY, "amount": amount, "deposit_to_account_id": held.id, "allocations": [{"invoice_id": inv, "amount": amount}]}  # noqa: E731
    old = _made(client, "/api/payments", pays("50"))["id"]
    assert "less than" in found(step("/api/payments", pays("40")), level="stop")["deposit"]["text"]
    away = (f"/api/payments/{old}/void", None)
    assert _stops(_linked(client, away, ("/api/payments", pays("61"))))
    item = _linked(client, away, ("/api/payments", pays("60")))
    assert not _stops(item) and _approve(client, item).json()["state"] == "applied"


def test_a_cost_type_that_is_not_in_the_list(known):
    assert "Unknown cost type 'fuel'" in found(expense_step(known, cost_type="fuel"), level="stop")["refused"]["text"]
