# ruff: noqa: F811  (the fixtures come from schedule_books and test_bank_money)
"""One payment, one bill and one month's invoice are in the books once,
whichever comes first: the slip or the bank's line, the paper or the entry
that makes itself, the copy made by hand or the schedule."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

import app.database as database
from app.edition import bank_money, reminders, schedules
from app.services import scheduler
from app.services.settings_service import set_setting
from tests.edition.schedule_books import books, choose, inbox, schedule, served, smtp, sql  # noqa: F401  (fixtures)
from tests.edition.test_bank_money import AT, Bank, ago, approve, asked, bank, customer, invoice, late, letter, more, offered, pay, press  # noqa: F401
from tests.edition.test_reminders import TODAY, rules  # noqa: F401


def rule(client, pattern, account, **more):
    made = client.post("/api/bank-rules", json={"name": pattern, "pattern": pattern, "account_id": account, **more})
    assert made.status_code in (200, 201), made.text


def add_all(bank, **body):
    answer = bank.client.post(f"/api/banking/accounts/{bank.id}/feed/add-all", json=body or None)
    assert answer.status_code == 200, answer.text
    return answer.json()


def net(account_id) -> Decimal:
    [(value,)] = sql("SELECT coalesce(sum(debit - credit), 0) FROM transaction_lines WHERE account_id = :a", a=account_id)
    return Decimal(str(value)).quantize(Decimal("0.01"))


def vendor(client, name):
    made = client.post("/api/vendors", json={"name": name})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def bill(client, vendor_id, amount, account, days, **more):
    made = client.post("/api/bills", json={"vendor_id": vendor_id, "date": ago(days).isoformat(), "lines": [{"account_id": account, "amount": amount}], **more})
    assert made.status_code == 201, made.text
    return made.json()


# -- "Add all" -----------------------------------------------------------------


def test_add_all_leaves_what_a_bill_or_an_invoice_is_waiting_for(books, bank):
    """A rule gives its category to every line of a name, also to the payment
    of a bill or of an invoice, which would count a second time."""
    phone, income = bank.accounts["6000"], bank.accounts["4000"]
    owed = bill(books, vendor(books, "Verizon"), 89.5, phone, 9, bill_number="V-1")
    quarry = invoice(books, customer(books, "Quarry"), 20, amount=1250)
    rule(books, "VERIZON", phone)
    rule(books, "QUARRY", income)
    paid, part = bank.came(-89.5, "VERIZON WIRELESS AUTOPAY"), bank.came(600, "ACH CREDIT QUARRY")
    other = bank.came(-12, "VERIZON STORE 44")
    before = net(income)
    done = add_all(bank)
    why = {x["id"]: x["reason"] for x in done["skipped"]}
    assert done["added"] == 1 and set(why) == {paid, part} and bank.line(other).match_status == "added"
    assert why[paid] == f"Bill {owed['bill_number']} of Verizon is open for this amount. If this paid it, press Match on it and then Pay bills"
    assert why[part] == "Quarry owes you $1,250.00. If this is their payment, press Match on it and then Receive payment"
    assert net(income) == before and quarry
    # one line by itself is the person's word
    assert books.post(f"/api/banking/transactions/{paid}/add", json={"category_account_id": phone}).status_code == 200


def test_add_all_leaves_what_was_typed_by_hand(books, bank):
    """The payment typed after its line came, and a slip nine days older."""
    income, supplies = bank.accounts["4000"], bank.accounts["6000"]
    rule(books, "QUARRY", income)
    rule(books, "PAPER", supplies)
    came, slip = bank.came(1250, "ACH CREDIT QUARRY", days=1), bank.came(-142.5, "PAPER HOUSE 12", days=1)
    i = invoice(books, customer(books, "Quarry"), 20, amount=1250)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    made = books.post("/api/payments", json={"customer_id": who, "date": TODAY.isoformat(), "amount": 1250, "deposit_to_account_id": bank.account, "allocations": [{"invoice_id": i, "amount": 1250}]})
    assert made.status_code == 201, made.text
    made = books.post("/api/expenses", json={"payee": "Paper House", "date": ago(10).isoformat(), "amount": "142.50", "expense_account_id": supplies, "paid_from_account_id": bank.account})
    assert made.status_code in (200, 201), made.text
    before = net(income), net(supplies)
    why = {x["id"]: x["reason"] for x in add_all(bank)["skipped"]}
    assert set(why) == {came, slip} and all("If it is this one, press Match on it" in w for w in why.values()), why
    assert (net(income), net(supplies)) == before


def test_add_all_takes_what_nothing_speaks_against(books, bank):
    fuel = bank.accounts["6000"]
    rule(books, "SHELL", fuel)
    vendor(books, "Shell")
    lines = [bank.came(-42.5, "SHELL OIL 0044"), bank.came(-31, "SHELL OIL 0045", days=5)]
    done = add_all(bank)
    assert done["added"] == 2 and done["skipped"] == [] and all(bank.line(i).match_status == "added" for i in lines)


def test_one_payment_for_some_of_a_vendors_bills(books, bank):
    """$150.00 for two bills of three, and $50.00 on account: neither is a new cost."""
    phone = bank.accounts["6000"]
    who = vendor(books, "Verizon")
    for n, amount in enumerate((89.5, 60.5, 70)):
        bill(books, who, amount, phone, 9 + n, bill_number=f"V-{n}")
    rule(books, "VERIZON", phone)
    two, part = bank.came(-150, "VERIZON WIRELESS AUTOPAY"), bank.came(-50, "VERIZON WIRELESS PART")
    done = add_all(bank)
    said = "You owe Verizon $220.00. If this paid some of it, press Match on it and then Pay bills"
    assert done["added"] == 0 and {x["id"]: x["reason"] for x in done["skipped"]} == {two: said, part: said}
    # added all the same, one by one: Month end names both
    for line in (two, part):
        assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": phone}).status_code == 200
    rows = [r["text"] for month in {ago(2).strftime("%Y-%m")} for r in books.get(f"/api/edition/month/{month}/unusual").json()["rows"]]
    assert sum("You owe Verizon $220.00. If this paid some of it, the cost counts twice" in t for t in rows) == 2, rows


def test_several_ticked_lines_are_asked_about_like_all_of_them(books, bank):
    phone = bank.accounts["6000"]
    bill(books, vendor(books, "Verizon"), 89.5, phone, 9, bill_number="V-1")
    rule(books, "VERIZON", phone)
    rule(books, "SHELL", phone)
    paid, fuel = bank.came(-89.5, "VERIZON WIRELESS AUTOPAY"), bank.came(-31, "SHELL OIL 0045")
    done = add_all(bank, line_ids=[paid, fuel])
    assert done["added"] == 1 and [x["id"] for x in done["skipped"]] == [paid] and "Pay bills" in done["skipped"][0]["reason"]
    assert add_all(bank, line_ids=[paid])["added"] == 1, "one ticked alone is the person's word"


def test_a_deposit_of_two_checks_that_were_typed(books, bank):
    income = bank.accounts["4000"]
    rule(books, "DEPOSIT", income)
    for name, amount in (("Miller Signs", 500), ("Quarry", 300)):
        i = invoice(books, customer(books, name), 20, amount=amount)
        who = books.get(f"/api/invoices/{i}").json()["customer_id"]
        assert books.post("/api/payments", json={"customer_id": who, "date": ago(4).isoformat(), "amount": amount, "allocations": [{"invoice_id": i, "amount": amount}]}).status_code == 201
    line = bank.came(800, "MOBILE DEPOSIT")
    done = add_all(bank)
    assert done["added"] == 0 and done["skipped"][0]["id"] == line
    assert done["skipped"][0]["reason"] == "2 payments you entered, together $800.00, still wait to be deposited. If this is their deposit, enter the deposit instead"


def test_a_deposit_of_two_open_invoices_that_was_added_as_income(books, bank):
    for name, amount in (("Miller Signs", 500), ("Quarry", 300)):
        invoice(books, customer(books, name), 20, amount=amount)
    line = bank.came(800, "MOBILE DEPOSIT")
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": bank.accounts["4000"]}).status_code == 200
    rows = [r["text"] for r in books.get(f"/api/edition/month/{ago(2):%Y-%m}/unusual").json()["rows"]]
    assert any("to Miller Signs and Invoice" in t and "are open and come to the same amount" in t for t in rows), rows


def test_a_payment_of_somebody_else_does_not_stand_in_the_way(books, bank):
    """Miller's $340.00 of four weeks ago is none of Patel's."""
    old = invoice(books, customer(books, "Miller Signs"), 50, amount=340)
    who = books.get(f"/api/invoices/{old}").json()["customer_id"]
    assert books.post("/api/payments", json={"customer_id": who, "date": ago(27).isoformat(), "amount": 340, "deposit_to_account_id": bank.account, "allocations": [{"invoice_id": old, "amount": 340}]}).status_code == 201
    invoice(books, customer(books, "Patel Dental"), 20, amount=340)
    line = bank.came(340, "PATEL DENTAL ACH CREDIT")
    assert offered(books) == [line] and asked(books) == {}
    # an entry of theirs, or one without a name, is still pointed out
    other = invoice(books, customer(books, "Quarry"), 20, amount=77)
    who = books.get(f"/api/invoices/{other}").json()["customer_id"]
    assert books.post("/api/payments", json={"customer_id": who, "date": ago(20).isoformat(), "amount": 77, "deposit_to_account_id": bank.account, "allocations": []}).status_code == 201
    mine = bank.came(77, "ACH CREDIT QUARRY")
    assert mine not in offered(books) and "Your books have $77.00" in asked(books)[mine]


def test_the_slip_of_a_purchase_whose_bank_line_was_added_first(books, bank):
    from app.edition import proposals

    fuel, shell = bank.accounts["6000"], vendor(books, "Shell")
    line = bank.came(-142.5, "SHELL OIL 0044", days=1)
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": fuel}).status_code == 200

    def looks(days, amount="142.50"):
        body = {"vendor_id": shell, "date": ago(days).isoformat(), "amount": amount, "expense_account_id": fuel, "paid_from_account_id": bank.account}
        _, found = proposals.looked_at([{"method": "POST", "template": "/api/expenses", "path": "/api/expenses", "query": [], "body": body}], "document")
        return [c["text"] for c in found if c["level"] == "look" and "142.50" in c["text"]]

    assert looks(10) == [f"Your books have $142.50 from your bank page on {bank_money.day(ago(1))} already, \"SHELL OIL 0044\". Is this the same purchase?"]
    assert len(looks(1)) == 1 and looks(40) == [] and looks(10, "142.51") == []


# -- whose line it is ----------------------------------------------------------


@pytest.mark.parametrize("text, found", [
    ("AMAZON.COM*2K4", False), ("NETFLIX.COM", False), ("ACH DEBIT IRS USATAXPYMT", False), ("TRANSFER TO SAVINGS", False), ("ZELLE TO BOB SMITH", False),
    ("SHELL OIL 0044", True), ("DEBIT CARD PURCHASE 0044", True), ("CHECK 1052", True), ("POS PURCHASE 12/28", True),
])  # fmt: skip
def test_the_bank_line_of_somebody_who_is_not_in_the_books(books, bank, text, found):
    """The amount alone does not make AMAZON.COM the payment of Shell."""
    from app.edition import bank_lines

    line = bank.came(-50, text)
    made = books.post("/api/expenses", json={"vendor_id": vendor(books, "Shell"), "date": TODAY.isoformat(), "amount": "50.00", "expense_account_id": bank.accounts["6000"], "paid_from_account_id": bank.account})
    entry = made.json().get("transaction_id") or made.json()["id"]
    bank_lines.match_later("TEST22", {entry})
    assert (bank.line(line).match_status == "auto") is found


# -- a reminder to somebody who has paid ---------------------------------------


def test_money_that_came_before_the_invoices_date(books, bank):
    """The card says to change an invoice's date to today, and the payment of
    the weeks before is then older than the invoice."""
    i = late(books, "Miller Signs", 13, amount=500)  # dated 43 days ago
    assert letter(books, i)["picked"] is True
    line = bank.came(500, "ACH CREDIT MILLER SIGNS", days=60)
    x = letter(books, i)
    assert x["picked"] is False and "$500.00 came into Checking" in x["why"]
    assert offered(books) == [] and asked(books)[line].startswith("Invoice") and "came in before its date" in asked(books)[line]
    # another amount of theirs, before any invoice of theirs was there
    books.post(f"/api/banking/transactions/{line}/exclude")
    bank.came(120, "MILLER SIGNS", days=60)
    assert letter(books, i)["picked"] is False


def test_income_of_theirs_is_asked_about_before_a_letter(books, bank):
    """With the customer chosen on the bank page and not named by the bank; a
    part of what they owe; a sales receipt; and a rule that names them."""
    income = bank.accounts["4000"]
    one, two, three, four = (late(books, name, 10, amount=amount) for name, amount in (("Moreno Tile", 309), ("Miller Signs", 1250), ("Vance Optical", 313), ("Ocean Bay", 500)))
    who = {i: books.get(f"/api/invoices/{i}").json()["customer_id"] for i in (one, two, three, four)}
    assert all(letter(books, i)["picked"] for i in who)
    line = bank.came(309, "MOBILE DEPOSIT")
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": income, "customer_id": who[one]}).status_code == 200
    line = bank.came(600, "MILLER SIGNS")
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": income}).status_code == 200
    made = books.post("/api/sales-receipts", json={"customer_id": who[three], "date": ago(3).isoformat(), "lines": [{"description": "Work", "quantity": 1, "rate": 313}]})
    assert made.status_code == 201, made.text
    rule(books, "MOBILE DEP 9", income, customer_id=who[four])
    bank.came(200, "MOBILE DEP 9")
    whys = {i: letter(books, i)["why"] or "" for i in who}
    assert "$309.00 went to" in whys[one] and "$600.00 went to" in whys[two], whys
    assert "You entered a sales receipt of $313.00" in whys[three] and "$200.00 came into Checking" in whys[four], whys


def test_no_letter_is_ticked_while_the_banks_lines_are_weeks_old(books, bank):
    i = late(books, "Quarry", 40)
    for days in (33, 30, 27, 21):
        bank.came(-20 - days, "SHOP", days=days)
    x = letter(books, i)
    assert x["picked"] is False and x["why"].startswith("The newest line from your bank is of ")
    with database.SessionLocal() as db:
        from app.services import collections

        assert len(collections.plan_reminders(db, date.today())[0]) == 1, "a person who presses the button has their reasons"
        mark = reminders._by_itself.set(False)
        try:
            sends, skipped = collections.plan_reminders(db, date.today())
        finally:
            reminders._by_itself.reset(mark)
        assert sends == [] and "the newest line from your bank is of" in skipped[0]["reason"]
    bank.came(-3, "SHOP", days=1)
    assert letter(books, i)["picked"] is True


def test_the_banks_own_rhythm(books, bank):
    """An account that moves once a month is not weeks behind, nor is one whose
    feed came in today; one that nobody could bring up to date for ten weeks is."""
    i = late(books, "Quarry", 40)
    savings = Bank(books, "Savings", "1015")
    for days in (95, 64, 33):
        savings.came(1.23, "INTEREST PAID", days=days)
    assert letter(books, i)["picked"] is True
    for days in (3, 9, 12, 20):
        bank.came(-20 - days, "SHOP", days=days)
    assert letter(books, i)["picked"] is True


def test_a_quiet_account_with_todays_feed(books, bank):
    from datetime import datetime, timezone

    i = late(books, "Quarry", 40)
    for days in (33, 30, 27, 21):
        bank.came(-20 - days, "SHOP", days=days)
    assert letter(books, i)["picked"] is False
    with database.SessionLocal() as db:
        set_setting(db, "simplefin_last_sync", datetime.now(timezone.utc).isoformat())
        db.commit()
    assert letter(books, i)["picked"] is True


def test_ten_weeks_away(books, bank):
    i = late(books, "Quarry", 40)
    for days in (80, 77, 74, 70):
        bank.came(-20 - days, "SHOP", days=days)
    x = letter(books, i)
    assert x["picked"] is False and x["why"].startswith("The newest line from your bank is of ")
    # who worked in the books meanwhile brings no lines any more on purpose
    sql("UPDATE audit_log SET timestamp = :at WHERE id = (SELECT max(id) FROM audit_log)", at=f"{ago(9).isoformat()} 12:00:00")
    customer(books, "Somebody new")  # the answer is kept until something changes
    assert letter(books, i)["picked"] is True


def test_one_reminder_each_after_a_break(books):
    """The app was closed for weeks, and three invoices came due."""
    who = customer(books, "Quarry")
    for days in (70, 60, 50):
        invoice(books, who, days)
    with database.SessionLocal() as db:
        from app.services import collections

        def runs():
            return len(collections.plan_reminders(db, date.today())[0])

        assert runs() == 3, "as upstream does it"
        for closed, n in ((False, 3), (True, 1)):
            mark = reminders._by_itself.set(closed)
            try:
                assert runs() == n
            finally:
                reminders._by_itself.reset(mark)
        # as upstream starts it once a day
        said = []
        for last, wants in (("", False), (ago(1).isoformat(), False), (ago(21).isoformat(), True)):
            set_setting(db, collections.LAST_RUN_KEY, last)
            db.commit()
            reminders._run_if_due(lambda db, today: said.append(reminders._by_itself.get()), db, date.today())
            assert said[-1] is wants
        assert reminders._by_itself.get() is None


# -- billed twice --------------------------------------------------------------


def month_ago(n=0):
    day = TODAY.replace(day=1)
    for _ in range(n):
        day = (day - timedelta(days=1)).replace(day=1)
    return day


def checks_of(client, rid, on):
    from app.edition import proposals

    card, found = proposals.looked_at([schedules.generate(rid, on)], "schedule")
    return {c["code"]: c["text"] for c in found if c["level"] == "look"}


def test_a_copy_of_last_months_invoice_is_seen_by_the_schedule(books):
    """Pressed Duplicate twelve days ago, and then the date comes with "send
    without asking"."""
    rid = schedule(books, start=TODAY.isoformat(), rate=500, name="Miller")
    [(who,)] = sql("SELECT customer_id FROM recurring_invoices WHERE id = :i", i=rid)
    old = invoice(books, who, 12, amount=500)
    copy = books.post(f"/api/invoices/{old}/duplicate").json()
    sql("UPDATE invoices SET date = :d WHERE id = :i", d=ago(12).isoformat(), i=copy["id"])
    choose(books, rid, "auto")
    schedules.run()
    [card] = inbox(books)
    assert card["state"] == "needs_you" and card["reason"].startswith(f"This customer already has invoice {copy['invoice_number']} for $500.00")
    assert sql("SELECT count(*) FROM invoices") == [(2,)]


@pytest.mark.parametrize("often, start, on, before", [
    ("monthly", "2026-10-05", "2026-11-05", "2026-10-05"), ("monthly", "2026-08-15", "2026-11-15", "2026-10-15"), ("monthly", "2026-08-31", "2026-11-30", "2026-10-31"),
    ("monthly", "2026-11-05", "2026-11-05", "2026-10-06"), ("weekly", "2026-10-02", "2026-11-06", "2026-10-30"), ("quarterly", "2026-01-01", "2026-10-01", "2026-07-01"),
])  # fmt: skip
def test_since_the_installment_before(books, often, start, on, before):
    """Any day of October leads to November 5: it goes from the first one on,
    and in the first days of a month as at its end."""
    from app.models.recurring import RecurringInvoice

    rid = schedule(books, start=start, rate=500, name="Miller", frequency=often)
    with database.SessionLocal() as db:
        since = schedules.since_the_one_before(db.get(RecurringInvoice, rid), date.fromisoformat(on))
    assert since == min(date.fromisoformat(before) + timedelta(days=1), date.fromisoformat(on) - timedelta(days=7))


def test_an_invoice_of_before_the_last_installment_is_no_question(books):
    rid = schedule(books, start=TODAY.isoformat(), rate=500, name="Miller")
    [(who,)] = sql("SELECT customer_id FROM recurring_invoices WHERE id = :i", i=rid)
    invoice(books, who, 5, amount=500)  # dated 35 days ago
    assert "same_amount" not in checks_of(books, rid, TODAY.isoformat())


def test_billed_through_a_parent(books):
    parent = customer(books, "Miller Holding")
    made = books.post("/api/customers", params={"force": True}, json={"name": "Miller Store 1", "parent_customer_id": parent, "bill_with_parent": True})
    assert made.status_code == 201, made.text
    store_ = made.json()["id"]
    for of, other in ((store_, parent), (parent, store_)):
        made = books.post("/api/recurring", json={"customer_id": of, "frequency": "monthly", "start_date": TODAY.isoformat(), "lines": [{"description": "Rent", "quantity": 1, "rate": 500 + of}]}).json()["id"]
        amount = f"{500 + of}.00"
        assert "has a recurring invoice of" in (books.get("/api/edition/schedules/same", params={"customer_id": other, "amount": amount}).json()["text"] or "")
        invoice(books, other, -20, amount=amount)  # dated 10 days ago
        assert "already has invoice" in checks_of(books, made, TODAY.isoformat())["same_amount"]


def test_two_schedules_of_one_customer_ask_once(books, smtp):
    first = schedule(books, start=TODAY.isoformat(), rate=500, name="Miller")
    [(who,)] = sql("SELECT customer_id FROM recurring_invoices WHERE id = :i", i=first)
    second = books.post("/api/recurring", json={"customer_id": who, "frequency": "monthly", "start_date": TODAY.isoformat(), "lines": [{"description": "Service", "quantity": 1, "rate": 500}]}).json()["id"]
    said = books.get("/api/edition/schedules/same", params={"customer_id": who, "amount": "500.00", "besides": second}).json()["text"]
    assert said.startswith("Miller has a recurring invoice of $500.00")
    assert books.get("/api/edition/schedules/same", params={"customer_id": who, "amount": "600.00", "besides": second}).json()["text"] is None
    for rid in (first, second):
        choose(books, rid, "auto")
    schedules.run()
    [card] = inbox(books)
    assert len(smtp.mail) == 1 and card["reason"].startswith("Another recurring invoice of Miller made invoice"), card
    approve(books, card["ref"])
    assert len(smtp.mail) == 2
    with database.SessionLocal() as db:
        from app.models.recurring import RecurringInvoice

        assert schedules.other_one_sent(db.get(RecurringInvoice, second)) and not schedules.other_one_sent(db.get(RecurringInvoice, first))


def test_money_that_came_before_the_schedules_invoice(books, bank):
    rid = schedule(books, start=ago(3).isoformat(), rate=500, name="Miller Signs")
    bank.came(500, "ACH CREDIT MILLER SIGNS", days=2)
    assert checks_of(books, rid, ago(3).isoformat())["bank_line"].startswith("$500.00 came into Checking on ")


def test_the_payment_that_was_typed_for_last_months_invoice(books, bank):
    """Paid on the 29th each month, typed by hand and never matched: it is no
    payment of the invoice that comes on the 1st."""
    rid = schedule(books, start=TODAY.isoformat(), rate=500, name="Miller Signs")
    [(who,)] = sql("SELECT customer_id FROM recurring_invoices WHERE id = :i", i=rid)
    bank.came(500, "ACH CREDIT MILLER SIGNS", days=2)
    assert "bank_line" in checks_of(books, rid, TODAY.isoformat())
    old = invoice(books, who, 5, amount=500)  # dated 35 days ago
    assert books.post("/api/payments", json={"customer_id": who, "date": ago(2).isoformat(), "amount": 500, "allocations": [{"invoice_id": old, "amount": 500}]}).status_code == 201
    assert "bank_line" not in checks_of(books, rid, TODAY.isoformat())
    bank.came(500, "ACH CREDIT MILLER SIGNS 2", days=1)
    assert "bank_line" in checks_of(books, rid, TODAY.isoformat()), "a second one is"


# -- what enters itself --------------------------------------------------------


def rent(client, vendor_id, account, on, mode="auto"):
    made = client.post("/api/memorized", json={"kind": "bill", "name": "Rent", "mode": mode, "frequency": "monthly", "start_date": on.isoformat(), "vendor_id": vendor_id, "lines": [{"account_id": account, "quantity": 1, "rate": 2000}]})
    assert made.status_code in (200, 201), made.text
    return made.json()["id"]


def test_a_bill_from_its_paper_and_the_one_that_enters_itself(books, bank):
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    paper = bill(books, who, 2000, account, 4, bill_number="INV-11")
    with database.SessionLocal() as db:
        run = scheduler.run_due_schedules(db, TODAY, include_recurring=False)
    assert run["entered"] == [] and len(run["skipped"]) == 1
    said = run["skipped"][0]["message"]
    assert said.startswith("Rent (due") and "Oakview Realty has bill INV-11 for $2,000.00" in said and "press Enter now" in said
    assert net(account) == Decimal("2000.00") and paper
    # a person who wants both presses Enter now
    [row] = [r for r in books.get("/api/memorized").json() if r["name"] == "Rent"]
    made = books.post(f"/api/memorized/{row['id']}/enter", json={"occurrence": TODAY.isoformat()})
    assert made.status_code in (200, 201), made.text
    assert net(account) == Decimal("4000.00")


def test_the_card_of_a_bill_says_what_enters_itself_soon(books, bank):
    from app.edition import proposals

    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    coming = TODAY + timedelta(days=4)
    rent(books, who, account, coming)

    def looks(amount):
        body = {"vendor_id": who, "date": TODAY.isoformat(), "bill_number": "INV-11", "lines": [{"account_id": account, "amount": amount}]}
        _, found = proposals.looked_at([{"method": "POST", "template": "/api/bills", "path": "/api/bills", "query": [], "body": body}], "document")
        return [c["text"] for c in found if c["code"] == "memorized"]

    assert looks(2000) and looks(2000)[0].startswith("Rent, $2,000.00, is entered by itself on ") and looks(1999) == []


def test_a_memorized_rent_and_its_receipt(books, bank):
    """A journal entry, and the receipt of the day before."""
    account = bank.accounts["6000"]
    lines = [{"account_id": account, "debit": 900}, {"account_id": bank.account, "credit": 900}]
    made = books.post("/api/memorized", json={"kind": "journal", "name": "Rent", "description": "Rent", "mode": "auto", "frequency": "monthly", "start_date": TODAY.isoformat(), "lines": lines})
    assert made.status_code in (200, 201), made.text
    books.post("/api/expenses", json={"payee": "Oakview", "date": ago(1).isoformat(), "amount": "900.00", "expense_account_id": account, "paid_from_account_id": bank.account})
    with database.SessionLocal() as db:
        run = scheduler.run_due_schedules(db, TODAY, include_recurring=False)
    assert run["entered"] == [] and "Your books have $900.00 on" in run["skipped"][0]["message"], run
    assert net(account) == Decimal("900.00")


def run_now(on=None):
    with database.SessionLocal() as db:
        return scheduler.run_due_schedules(db, on or TODAY, include_recurring=False)


def journal(client, bank, name, account, amount, credit=None, on=None):
    lines = [{"account_id": account, "debit": amount}, {"account_id": credit or bank.account, "credit": amount}]
    made = client.post("/api/memorized", json={"kind": "journal", "name": name, "description": name, "mode": "auto", "frequency": "monthly", "start_date": (on or TODAY).isoformat(), "lines": lines})
    assert made.status_code in (200, 201), made.text
    return made.json()["id"]


def looks_of(template, body):
    from app.edition import proposals

    _, found = proposals.looked_at([{"method": "POST", "template": template, "path": template, "query": [], "body": body}], "document")
    return [c["text"] for c in found if c["level"] == "look"]


def test_the_landlords_bill_is_dated_weeks_before_the_day_it_is_due(books, bank):
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    body = {"vendor_id": who, "date": ago(17).isoformat(), "due_date": TODAY.isoformat(), "bill_number": "INV-11", "lines": [{"account_id": account, "amount": 2000}]}
    # its paper first: the card says it, and the run leaves the other alone
    assert any(t.startswith("Rent, $2,000.00, is entered by itself on ") for t in looks_of("/api/bills", body))
    bill(books, who, 2000, account, 17, bill_number="INV-11", due_date=TODAY.isoformat())
    assert run_now()["entered"] == [] and net(account) == Decimal("2000.00")


def test_last_months_bill_due_at_its_end_is_not_this_months(books, bank):
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    bill(books, who, 2000, account, 30, bill_number="INV-10", due_date=ago(1).isoformat())
    assert len(run_now()["entered"]) == 1


def test_the_paper_after_the_one_that_entered_itself(books, bank):
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    assert len(run_now()["entered"]) == 1
    body = {"vendor_id": who, "date": ago(12).isoformat(), "due_date": TODAY.isoformat(), "bill_number": "INV-11", "lines": [{"account_id": account, "amount": 2000}]}
    assert any("Memorized Transactions entered it. Is this the same one?" in t for t in looks_of("/api/bills", body)), looks_of("/api/bills", body)
    bill(books, who, 2000, account, 12, bill_number="INV-11", due_date=TODAY.isoformat())
    rows = [r["text"] for r in books.get(f"/api/edition/month/{TODAY:%Y-%m}/unusual").json()["rows"]]
    assert any(t.startswith("Oakview Realty has two bills of $2,000.00") for t in rows), rows


def test_the_receipt_of_a_rent_that_entered_itself(books, bank):
    """A journal entry names nobody."""
    account = bank.accounts["6000"]
    journal(books, bank, "Rent", account, 900, on=ago(2))
    assert len(run_now()["entered"]) == 1
    body = {"payee": "Oakview Realty", "date": ago(2).isoformat(), "amount": "900.00", "expense_account_id": account, "paid_from_account_id": bank.account}
    assert any(t.startswith("Your books have $900.00 on ") and "(Rent)" in t for t in looks_of("/api/expenses", body)), looks_of("/api/expenses", body)
    assert not any("already" in t for t in looks_of("/api/expenses", body | {"amount": "901.00"}))


def test_a_rent_that_was_paid_without_the_vendor_from_the_list(books, bank):
    """Typed with the name alone, or added from the bank's line by a rule."""
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    made = books.post("/api/expenses", json={"payee": "Oakview Realty", "date": ago(1).isoformat(), "amount": "2000.00", "expense_account_id": account, "paid_from_account_id": bank.account})
    assert made.status_code in (200, 201), made.text
    run = run_now()
    assert run["entered"] == [] and "Your books have $2,000.00 on" in run["skipped"][0]["message"], run


def test_the_banks_line_of_a_bill_that_enters_itself_soon(books, bank):
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY + timedelta(days=2))
    rule(books, "OAKVIEW", account)
    line = bank.came(-2000, "OAKVIEW REALTY ACH", days=1)
    done = add_all(bank)
    assert done["added"] == 0 and done["skipped"][0]["reason"].startswith("Rent, a bill for this amount, enters itself on "), done
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": account}).status_code == 200
    run = run_now(TODAY + timedelta(days=2))
    assert run["entered"] == [] and "OAKVIEW" in run["skipped"][0]["message"], run


def test_two_that_enter_themselves_with_one_amount(books, bank):
    """The truck's and the van's depreciation; and a small purchase in the
    category of the bank's fee."""
    account = bank.accounts["6000"]
    for name in ("Depreciation truck", "Depreciation van"):
        journal(books, bank, name, account, 100, on=ago(3))
    assert len(run_now()["entered"]) == 2
    books.post("/api/expenses", json={"payee": "Joe", "date": ago(7).isoformat(), "amount": "12.00", "expense_account_id": account, "paid_from_account_id": bank.account})
    journal(books, bank, "Bank fee", account, 12)
    assert [e["name"] for e in run_now()["entered"]] == ["Bank fee"]


def test_the_script_for_a_servers_cron(books, bank, capsys):
    import runpy
    from pathlib import Path

    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, TODAY)
    bill(books, who, 2000, account, 0, bill_number="INV-11")
    runpy.run_path(str(Path(__file__).parents[2] / "scripts" / "edition" / "run_recurring.py"), run_name="__main__")
    said = capsys.readouterr().out
    assert "Oakview Realty has bill INV-11 for $2,000.00" in said and net(account) == Decimal("2000.00"), said


def test_it_is_the_same_one(books, bank):
    """One press, and the next month goes on by itself."""
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rid = rent(books, who, account, TODAY)
    bill(books, who, 2000, account, 4, bill_number="INV-11")
    scheduler_run = run_now()
    assert "It is the same one" in scheduler_run["skipped"][0]["message"]
    from app.edition import memorized

    assert memorized.SAME in scheduler_run["skipped"][0]["message"].partition(" If that is the same one, press ")[2], "the Inbox leaves this advice out: the button is beside it"
    at = f"/api/edition/schedules/memorized/{rid}/same"
    assert books.post(at, json={"occurrence": ago(3).isoformat()}).status_code == 409
    answer = books.post(at, json={"occurrence": TODAY.isoformat()})
    assert answer.status_code == 200 and date.fromisoformat(answer.json()["next_date"]) > TODAY + timedelta(days=26)
    assert books.post(at, json={"occurrence": TODAY.isoformat()}).status_code == 409, "pressed twice"
    assert run_now()["skipped"] == [] and net(account) == Decimal("2000.00")
    following = date.fromisoformat(answer.json()["next_date"])
    assert len(run_now(following)["entered"]) == 1 and net(account) == Decimal("4000.00")


def test_what_enters_itself_goes_on_every_month(books, bank):
    """Its own entry of the month before is no second one, nor another amount."""
    who, account = vendor(books, "Oakview Realty"), bank.accounts["6000"]
    rent(books, who, account, month_ago(2))
    bill(books, who, 1999, account, 0, bill_number="OTHER")
    with database.SessionLocal() as db:
        run = scheduler.run_due_schedules(db, TODAY, include_recurring=False)
    assert len(run["entered"]) == 3 and run["skipped"] == []


# -- a payment that is on the bank page on another day -------------------------


def test_a_payment_of_today_and_the_banks_line_of_weeks_ago(books, bank):
    from app.edition import proposals

    who = vendor(books, "Elm Street Rentals")
    owed = bill(books, who, 1800, bank.accounts["6000"], 60, bill_number="R-11")
    bank.came(-1800, "ELM STREET RENTALS CHECK 1021", days=50)

    def looks(on):
        body = {"vendor_id": who, "date": on.isoformat(), "amount": "1800.00", "pay_from_account_id": bank.account, "allocations": [{"bill_id": owed["id"], "amount": "1800.00"}]}
        _, found = proposals.looked_at([{"method": "POST", "template": "/api/bill-payments", "path": "/api/bill-payments", "query": [], "body": body}], "ai")
        return [c["text"] for c in found if c["code"] == "bank_line"]

    [said] = looks(TODAY)
    assert said.startswith("Your bank page has $1,800.00 on ") and "ELM STREET RENTALS CHECK 1021. Is this the payment?" in said
    assert looks(ago(50)) == []


def test_upstreams_parts_of_it_are_still_there():
    import inspect

    from app.services import memorized_service

    from app.edition import memorized

    assert list(inspect.signature(memorized._enter_due).parameters) == ["db", "as_of", "skipped"]
    assert list(inspect.signature(memorized._enter).parameters) == ["db", "mem", "on", "occurrence"]
    assert memorized_service.enter_due_memorized is memorized._run and memorized_service.enter_memorized is memorized._one
    assert bank_money.EARLY > 30
