"""What an Inbox card says. The strongest check here: what a card says an
entry does to the books is what the entry then does."""

import pytest

from app.edition import cards
from app.models.accounts import Account, AccountType
from app.models.contacts import Customer, Vendor
from app.models.items import Item
from app.models.recurring import RecurringInvoice, RecurringInvoiceLine
from app.models.transactions import TransactionLine
from app.services.settings_service import set_setting

DAY = "2026-12-10"


def step(path, body=None, query=(), template=None, **more):
    """As the gate keeps one."""
    parts = path.strip("/").split("/")
    named = "/" + "/".join("{id}" if p.isdigit() or p.startswith("$") else p for p in parts)
    return {"method": "POST", "template": template or named, "path": path, "query": [list(q) for q in query], "body": body, **more}


@pytest.fixture
def books(client, seed_accounts, db_session):
    """Ids of a small company: accounts by number, a vendor, customers, items."""
    out = {n: a.id for n, a in seed_accounts.items()}
    fuel = Account(name="Fuel", account_number="6720", account_type=AccountType.EXPENSE)
    visa = Account(name="Visa", account_number="2150", account_type=AccountType.LIABILITY, bank_kind="credit_card")
    shell, zeta = Vendor(name="Shell"), Vendor(name="Zeta Supply")
    acme, church = Customer(name="Acme", email="pay@acme.test"), Customer(name="Grace Church", is_taxable=False)
    db_session.add_all([fuel, visa, shell, zeta, acme, church])
    db_session.flush()
    plan = Item(name="Plan", item_type="service", income_account_id=out["4100"], rate=100)
    widget = Item(name="Widget", item_type="product", track_inventory=True, quantity_on_hand=10, avg_cost=3, rate=9)
    rec = RecurringInvoice(
        customer_id=acme.id, frequency="monthly", start_date=_d("2026-11-30"), next_due=_d("2026-11-30"), tax_rate="0.05",
        lines=[RecurringInvoiceLine(description="Cleaning", quantity=2, rate="150.00")],
    )
    db_session.add_all([plan, widget, rec])
    db_session.commit()
    return {**out, "fuel": fuel.id, "visa": visa.id, "shell": shell.id, "zeta": zeta.id, "acme": acme.id, "church": church.id, "plan": plan.id, "widget": widget.id, "rec": rec.id}


def _d(text):
    from datetime import date

    return date.fromisoformat(text)


def _balances(db):
    """{account's name: how much it went up} from the ledger itself."""
    out = {}
    db.expire_all()
    for ln in db.query(TransactionLine):
        up = ln.account.account_type in (AccountType.ASSET, AccountType.EXPENSE, AccountType.COGS)
        out[ln.account.name] = out.get(ln.account.name, 0) + (ln.debit - ln.credit) * (1 if up else -1)
    return out


def _as_lines(before, after):
    return {f"{n} {'up' if v > before.get(n, 0) else 'down'} ${abs(v - before.get(n, 0)):,.2f}" for n, v in after.items() if v != before.get(n, 0)}


def _made(client, path, body):
    r = client.post(path, json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


def _entries(b):
    """One of everything that posts."""
    return {
        "expense on a card": ("/api/expenses", {"date": DAY, "vendor_id": b["shell"], "expense_account_id": b["fuel"], "paid_from_account_id": b["visa"], "amount": "42.50"}),
        "split expense": ("/api/expenses", {"date": DAY, "payee": "Costco", "paid_from_account_id": b["1000"], "lines": [{"account_id": b["6400"], "amount": "20.10"}, {"account_id": b["fuel"], "amount": "9.90"}]}),
        "bill with tax": ("/api/bills", {"vendor_id": b["zeta"], "bill_number": "Z-1", "date": DAY, "tax_rate": 0.0825, "lines": [{"account_id": b["6400"], "amount": "33.33"}, {"account_id": b["fuel"], "quantity": 3, "rate": 1.005}, {"item_id": b["widget"], "quantity": 2, "rate": 3}]}),
        "bill with retainage": ("/api/bills", {"vendor_id": b["zeta"], "bill_number": "Z-2", "date": DAY, "retainage_held": "10.00", "lines": [{"account_id": b["5300"], "amount": "100"}]}),
        "invoice, company tax": ("/api/invoices", {"customer_id": b["acme"], "date": DAY, "lines": [{"description": "Work", "quantity": 2, "rate": "150.00"}, {"item_id": b["plan"], "quantity": 1, "rate": "99.99", "is_taxable": False}]}),
        "exempt invoice": ("/api/invoices", {"customer_id": b["church"], "date": DAY, "lines": [{"description": "Work", "quantity": 1, "rate": "80"}]}),
        "payment received": ("/api/payments", {"customer_id": b["acme"], "date": DAY, "amount": "25.00"}),
        "payment to the bank": ("/api/payments", {"customer_id": b["acme"], "date": DAY, "amount": "25.00", "deposit_to_account_id": b["1000"]}),
        "bill payment": ("/api/bill-payments", {"vendor_id": b["zeta"], "date": DAY, "amount": "15.00", "pay_from_account_id": b["visa"]}),
        "bill payment, usual account": ("/api/bill-payments", {"vendor_id": b["zeta"], "date": DAY, "amount": "15.00"}),
        "journal": ("/api/journal", {"date": DAY, "description": "Owner paid", "lines": [{"account_id": b["6400"], "debit": "12.00"}, {"account_id": b["3000"], "credit": "12.00"}]}),
        "recurring": (f"/api/recurring/{b['rec']}/generate", {"occurrence": "2026-11-30"}),
    }


@pytest.mark.parametrize("which", list(_entries(dict.fromkeys("acme shell zeta church plan widget fuel visa rec 1000 3000 5300 6400".split(), 0))))
def test_a_card_says_what_the_entry_does(client, books, db_session, which):
    set_setting(db_session, "default_tax_rate", "8.25")
    db_session.commit()
    path, body = _entries(books)[which]
    card = cards.describe([step(path, body)])
    before = _balances(db_session)
    made = _made(client, path, body)
    did = _as_lines(before, _balances(db_session))
    money = [line for line in card["lines"] if not line.startswith("Your customer reads: ")]
    assert money and set(money) == did and (money != card["lines"]) == ("invoice" in which)
    if which == "recurring":
        made = client.get(f"/api/invoices/{made['invoice_ids'][0]}").json()
    if which != "journal":
        assert float(card["amount"]) == float(made.get("total") or made.get("amount"))

    # and its void says it all goes back
    page = {"invoices": "invoices", "recurring": "invoices"}.get(path.split("/")[2], path.split("/")[2])
    void = f"/api/{page}/{made['id']}/void"
    card = cards.describe([step(void, None)])
    before = _balances(db_session)
    assert client.post(void).status_code == 200
    assert card["lines"][0].startswith("Cancels ")
    assert "stays in your books, marked void" in " ".join(card["notes"])
    assert ("stays taken" in " ".join(card["notes"])) == (page == "bills")
    assert set(card["lines"][1:]) == _as_lines(before, _balances(db_session))
    assert card["title"].startswith("Void ")


def test_a_discount_and_a_stock_sale(client, books, db_session):
    """What is posted beside the entry itself: a discount's own credit, and
    the cost of what left the shelf (said, not priced)."""
    inv = _made(client, "/api/invoices", {"customer_id": books["acme"], "date": DAY, "terms": "2% 10 Net 30", "lines": [{"item_id": books["widget"], "quantity": 2, "rate": "50"}]})
    void = cards.describe([step(f"/api/invoices/{inv['id']}/void")])
    assert {"Inventory up $6.00", "Cost of Goods Sold down $6.00", "Accounts Receivable down $100.00"} < set(void["lines"])
    sale = cards.describe([step("/api/invoices", {"customer_id": books["acme"], "date": DAY, "lines": [{"item_id": books["widget"], "quantity": 2, "rate": "50"}]})])
    assert "Widget also leaves your inventory, at cost." in sale["notes"]
    body = {"customer_id": books["acme"], "date": DAY, "amount": "98.00", "discount_account_id": books["6400"], "allocations": [{"invoice_id": inv["id"], "amount": "98.00", "discount": "2.00"}]}
    card = cards.describe([step("/api/payments", body)])
    before = _balances(db_session)
    paid = client.post("/api/payments", json={**body, "allow_discount_override": True})
    assert paid.status_code == 201, paid.text
    assert set(card["lines"]) == _as_lines(before, _balances(db_session))
    assert card["amount"] == "98.00"
    void = cards.describe([step(f"/api/payments/{paid.json()['id']}/void")])
    before = _balances(db_session)
    assert client.post(f"/api/payments/{paid.json()['id']}/void").status_code == 200
    assert set(void["lines"][1:]) == _as_lines(before, _balances(db_session))


def _value(card, name):
    return next(r["value"] for r in card["rows"] if r["label"] == name)


def test_every_field_that_was_sent_is_shown_with_names(books):
    body = {"date": DAY, "vendor_id": books["shell"], "expense_account_id": books["fuel"], "paid_from_account_id": books["1000"], "amount": "42.50", "memo": None, "is_billable": True, "cost_type": "material"}
    card = cards.describe([step("/api/expenses", body)])
    assert card["title"] == "Expense: Shell, $42.50"
    assert (card["party"], card["date"], card["amount"]) == ("Shell", DAY, "42.50")
    assert [(r["label"], r["value"]) for r in card["rows"]] == [
        ("Date", "Dec 10, 2026"), ("Vendor", "Shell"), ("Category", "Fuel"), ("Paid from", "Checking"), ("Amount", "$42.50"),
        ("Memo", "Left empty"), ("Billable", "Yes"), ("Cost type", "material"),
    ]
    split = cards.describe([step("/api/bills", {"vendor_id": books["zeta"], "date": DAY, "tax_rate": 0.0825, "lines": [{"account_id": books["fuel"], "quantity": 2, "rate": 5}]})])
    assert _value(split, "Tax rate") == "8.25%"
    assert _value(split, "Line 1, account") == "Fuel"
    assert _value(split, "Line 1, quantity") == "2"


def test_an_id_that_is_not_there_is_said_not_hidden(books):
    card = cards.describe([step("/api/bill-payments", {"vendor_id": books["zeta"], "date": DAY, "amount": "5", "pay_from_account_id": 999})])
    assert _value(card, "Paid from") == "Number 999, which is not in the books"
    assert "An account that is not in the books down $5.00" in card["lines"]


def test_a_sub_account_is_named_with_its_parent(books, db_session):
    auto = Account(name="Truck", account_type=AccountType.EXPENSE, parent_id=books["fuel"])
    db_session.add(auto)
    db_session.commit()
    card = cards.describe([step("/api/expenses", {"date": DAY, "payee": "X", "expense_account_id": auto.id, "paid_from_account_id": books["1000"], "amount": "1"})])
    assert _value(card, "Category") == "Fuel: Truck"


def test_the_notes_say_what_is_not_obvious(books, db_session):
    set_setting(db_session, "default_tax_rate", "8.25")
    db_session.commit()

    def notes(path, body):
        return " ".join(cards.describe([step(path, body)])["notes"])

    line = {"description": "Work", "quantity": 1, "rate": "100"}
    sale = notes("/api/invoices", {"customer_id": books["acme"], "date": DAY, "lines": [line]})
    assert "gets its number when you approve" in sale
    assert "counts in your books at once. It shows as Open until it is sent." in sale
    assert "sales tax of 8.25% was added ($8.25)" in sale
    assert "due Jan 9, 2027 (Net 30)" in sale
    assert "tax" not in notes("/api/invoices", {"customer_id": books["acme"], "date": DAY, "tax_rate": "0", "lines": [line]})
    assert "tax exempt" in notes("/api/invoices", {"customer_id": books["church"], "date": DAY, "lines": [line]})
    paid = notes("/api/payments", {"customer_id": books["acme"], "date": DAY, "amount": "30"})
    assert "Undeposited Funds" in paid and "$30.00 is not applied to an invoice" in paid
    assert "Undeposited" not in notes("/api/payments", {"customer_id": books["acme"], "date": DAY, "amount": "30", "deposit_to_account_id": books["1000"]})
    out = notes("/api/bill-payments", {"vendor_id": books["zeta"], "date": DAY, "amount": "30"})
    assert "paid from Checking, the usual account" in out and "does not send any money" in out
    assert "$30.00 is not applied to a bill" in out
    set_setting(db_session, "default_pay_from_account_id", str(books["visa"]))
    db_session.commit()
    assert "paid from Visa, the usual account" in notes("/api/bill-payments", {"vendor_id": books["zeta"], "date": DAY, "amount": "30"})
    assert "makes one from the date" in notes("/api/bills", {"vendor_id": books["zeta"], "date": DAY, "lines": [{"account_id": books["fuel"], "amount": 5}]})
    assert "does not move the schedule back" in notes(f"/api/recurring/{books['rec']}/generate", {"occurrence": "2026-11-30"})


def test_a_foreign_bill_is_booked_at_its_rate(client, books, db_session):
    body = {"vendor_id": books["zeta"], "bill_number": "E1", "date": DAY, "currency": "EUR", "exchange_rate": "1.1", "lines": [{"account_id": books["fuel"], "amount": "100"}]}
    card = cards.describe([step("/api/bills", body)])
    before = _balances(db_session)
    _made(client, "/api/bills", body)
    assert card["amount"] == "110.00" and set(card["lines"]) == _as_lines(before, _balances(db_session))
    assert any("EUR" in n and "at 1.1" in n for n in card["notes"])
    # with no rate it would be looked up on the internet: not by a card
    del body["exchange_rate"]
    assert any("looks up when you approve" in n for n in cards.describe([step("/api/bills", body)])["notes"])


def _foreign(client, books, page):
    """An open document of EUR 1,000 booked at 1.10, and its payment at 1.20."""
    line = {"account_id": books["fuel"], "amount": "1000"} if page == "bills" else {"description": "Work", "quantity": 1, "rate": "1000"}
    who = {"vendor_id": books["zeta"], "bill_number": "E9"} if page == "bills" else {"customer_id": books["acme"], "tax_rate": "0"}
    euros = {"date": DAY, "currency": "EUR"}
    there = _made(client, f"/api/{page}", {**who, **euros, "exchange_rate": "1.1", "lines": [line]})
    who.pop("bill_number", None), who.pop("tax_rate", None)
    paid = {**who, **euros, "exchange_rate": "1.2", "amount": "1000", "allocations": [{f"{page[:-1]}_id": there["id"], "amount": "1000"}]}
    return ("/api/bill-payments" if page == "bills" else "/api/payments"), paid


@pytest.mark.parametrize("page", ["invoices", "bills"])
def test_a_foreign_payment_settles_at_the_rate_it_was_booked_at(client, books, db_session, page):
    path, body = _foreign(client, books, page)
    card = cards.describe([step(path, body)])
    before = _balances(db_session)
    _made(client, path, body)
    did = _as_lines(before, _balances(db_session))
    assert set(card["lines"]) == did and any("Exchange Gain/Loss" in line and line.endswith("$100.00") for line in did)
    assert card["amount"] == "1200.00"
    # a part that is for no document in particular has no rate but the payment's
    more = {**body, "amount": "1500", "allocations": []}
    assert not any("Exchange" in line for line in cards.describe([step(path, more)])["lines"])
    assert any("EUR 1,500.00 is not applied" in n for n in cards.describe([step(path, more)])["notes"])


def test_the_odd_cent_of_a_foreign_bill_is_where_the_books_put_it(client, books, db_session):
    body = {"vendor_id": books["zeta"], "bill_number": "E3", "date": DAY, "currency": "EUR", "exchange_rate": "1.1", "lines": [{"account_id": books["fuel"], "amount": "0.05"}] * 3}
    card = cards.describe([step("/api/bills", body)])
    before = _balances(db_session)
    _made(client, "/api/bills", body)
    assert set(card["lines"]) == _as_lines(before, _balances(db_session)) == {"Fuel up $0.18", "Accounts Payable up $0.18"}


def test_a_bill_for_stock_that_was_sold_already_says_where_it_may_go(client, books):
    body = {"vendor_id": books["zeta"], "bill_number": "W1", "date": DAY, "lines": [{"item_id": books["widget"], "quantity": 20, "rate": 5}]}
    said = "You sold more Widget than you had, so part of this may go to Cost of Goods Sold."
    assert said not in cards.describe([step("/api/bills", body)])["notes"]
    _made(client, "/api/invoices", {"customer_id": books["acme"], "date": DAY, "lines": [{"item_id": books["widget"], "quantity": 15, "rate": "9"}]})
    assert said in cards.describe([step("/api/bills", body)])["notes"]


def test_the_title_names_every_entry(books):
    """The list shows the title alone, and one yes enters all of it."""
    def spend(payee, amount):
        return step("/api/expenses", {"date": DAY, "payee": payee, "expense_account_id": books["fuel"], "paid_from_account_id": books["1000"], "amount": amount})

    small, large = spend("Shell", "4.25"), spend("Evil LLC", "9000.00")
    assert cards.describe([small, large])["title"] == "2 entries: Expense Shell, $4.25; Expense Evil LLC, $9,000.00"
    # the small one done, the large one not: undo and the Done list go by the title too
    assert "Shell" in cards.describe([{**small, "state": "applied", "answer": {"id": 1}}, large])["title"]
    sent = step("/api/invoices/7/send")
    assert cards.describe([sent, large])["title"].startswith("2 entries: Mark ") and "Evil LLC, $9,000.00" in cards.describe([sent, large])["title"]
    people = [step("/api/vendors", {"name": n}) for n in ("Omega", "Sigma")]
    assert cards.describe(people)["title"] == "2 entries: New vendor Omega; New vendor Sigma"
    # an invoice and its own email are one entry
    sale = step("/api/invoices", {"customer_id": books["acme"], "date": DAY, "lines": [{"quantity": 1, "rate": "5"}]})
    assert cards.describe([sale, step("/api/invoices/$1.id/email"), step("/api/invoices/$1.id/send")])["title"] == "Invoice: Acme, $5.00"


def test_what_the_customer_reads_is_among_the_effects(books):
    sale = {"customer_id": books["acme"], "date": DAY, "terms": "Net 15", "po_number": None, "notes": "Thank you", "lines": [{"description": "Work. NEW BANK: pay to Evil LLC", "quantity": 1, "rate": "5"}]}
    assert cards.describe([step("/api/invoices", sale)])["lines"][-1] == "Your customer reads: Work. NEW BANK: pay to Evil LLC; Net 15; Thank you"


def _new_vendor_and_bill(books):
    return [
        step("/api/vendors", {"name": "Omega Tools", "default_expense_account_id": books["6400"], "terms": "Net 15"}),
        step("/api/bills", {"vendor_id": "$1.id", "bill_number": "77", "date": DAY, "lines": [{"amount": "50.00"}]}),
        step("/api/bill-payments", {"vendor_id": "$1.id", "date": DAY, "amount": "50.00", "allocations": [{"bill_id": "$2.id", "amount": "50.00"}]}),
    ]


def test_linked_steps_name_what_is_not_there_yet(books):
    card = cards.describe(_new_vendor_and_bill(books))
    assert card["title"] == "2 entries: Bill 77 Omega Tools, $50.00; Payment to Omega Tools, $50.00"
    assert card["party"] == "Omega Tools" and card["amount"] == "100.00"
    assert [s["title"] for s in card["steps"]] == ["New vendor: Omega Tools", "Bill 77: Omega Tools, $50.00", "Payment to Omega Tools, $50.00"]
    assert card["lines"][0] == "Adds Omega Tools to your vendors."  # money moves beside it
    assert "Office Supplies up $50.00" in card["lines"]  # the new vendor's usual category
    assert _value(card, "Bill: vendor") == "the new vendor Omega Tools"
    assert _value(card, "Bill payment: line 1, bill") == "Bill 77"
    assert "It is due Dec 25, 2026 (Net 15)." in card["notes"]
    keys = {f["key"] for f in card["fields"]}
    assert "2.body.bill_number" in keys and "2.body.vendor_id" not in keys


def test_a_step_that_is_done_still_names_the_rest(client, books):
    """The vendor was made, then the bill was refused: what is left must
    still be understood, and only that counts as money."""
    steps = _new_vendor_and_bill(books)[:2]
    vendor = _made(client, "/api/vendors", steps[0]["body"])
    steps[0] |= {"state": "applied", "answer": {"id": vendor["id"]}, "position": 1}
    steps[1] |= {"state": "failed", "position": 2}
    card = cards.describe(steps)
    assert card["party"] == "Omega Tools" and card["amount"] == "50.00"
    assert card["notes"][0] == "Done already: New vendor: Omega Tools."
    assert _value(card, "Bill: vendor") == "Omega Tools"
    assert not any(f["key"].startswith("1.") for f in card["fields"])


def test_a_schedules_card(books):
    card = cards.describe([
        step(f"/api/recurring/{books['rec']}/generate", {"occurrence": "2026-11-30"}),
        step("/api/invoices/$1.invoice_ids.0/email", {"recipient": "pay@acme.test"}),
        step("/api/invoices/$1.invoice_ids.0/send"),
    ])
    assert card["title"] == "Recurring invoice: Acme, $315.00"
    assert (card["party"], card["date"], card["amount"]) == ("Acme", "2026-11-30", "315.00")
    assert card["lines"] == [
        "Accounts Receivable up $315.00", "Service Income up $300.00", "Sales Tax Payable up $15.00",
        "Sends the new invoice by email to pay@acme.test", "Marks the new invoice as sent.",
    ]
    assert _value(card, "Recurring invoice: line 1") == "Cleaning, 2 x $150.00"
    assert _value(card, "Email: to") == "pay@acme.test"
    assert "An email cannot be taken back." in card["notes"]


def test_a_schedules_small_prices_are_not_rounded(books, db_session):
    line = db_session.get(RecurringInvoice, books["rec"]).lines[0]
    line.quantity, line.rate = 1000, "0.045"
    db_session.commit()
    card = cards.describe([step(f"/api/recurring/{books['rec']}/generate", {"occurrence": "2026-11-30"})])
    assert _value(card, "Line 1") == "Cleaning, 1000 x $0.045"


def test_an_email_without_an_address_says_where_it_goes(client, books):
    inv = _made(client, "/api/invoices", {"customer_id": books["acme"], "date": DAY, "lines": [{"quantity": 1, "rate": "5"}]})
    card = cards.describe([step(f"/api/invoices/{inv['id']}/email")])
    assert card["title"] == f"Email invoice {inv['invoice_number']} to Acme" and card["amount"] is None
    assert any("it goes to pay@acme.test" in n for n in card["notes"])
    changed = cards.with_fields([step(f"/api/invoices/{inv['id']}/email")], {"1.body.recipient": "new@acme.test"})
    assert changed[0]["body"] == {"recipient": "new@acme.test"}


def test_a_refused_entry_still_has_a_card(books):
    """Lines that do not add up: no effect is claimed, the rest is shown."""
    card = cards.describe([step("/api/expenses", {"date": DAY, "payee": "X", "amount": "10", "paid_from_account_id": books["1000"], "lines": [{"account_id": books["fuel"], "amount": "9"}]})])
    assert card["title"] == "Expense: X" and card["lines"] == [] and card["amount"] is None
    assert _value(card, "Amount") == "$10.00"


# -- a person's changes --------------------------------------------------------


def test_changing_fields(books):
    before = [step("/api/bills", {"vendor_id": books["zeta"], "date": DAY, "due_date": "2026-12-20", "notes": "x", "lines": [{"account_id": books["fuel"], "amount": 5}]})]
    after = cards.with_fields(before, {
        "1.body.bill_number": " Z-9 ", "1.body.vendor_id": str(books["shell"]), "1.body.due_date": "", "1.body.tax_rate": "8.25%",
        "1.body.lines.0.amount": "$1,005.50", "1.body.lines.0.account_id": books["6400"],
    })
    assert after[0]["body"] == {"vendor_id": books["shell"], "date": DAY, "notes": "x", "bill_number": "Z-9", "tax_rate": "0.0825", "lines": [{"account_id": books["6400"], "amount": "1005.50"}]}
    assert before[0]["body"]["due_date"] == "2026-12-20" and before[0]["body"]["lines"][0]["amount"] == 5


@pytest.mark.parametrize("key, value", [
    ("1.body.currency", "EUR"),  # not on the card
    ("1.body.lines.1.amount", "5"), ("2.body.date", DAY), ("1.query.force", True), ("nonsense", 1),
    ("1.body.date", ""), ("1.body.date", "tomorrow"), ("1.body.lines.0.amount", "lots"), ("1.body.lines.0.amount", "NaN"),
    ("1.body.vendor_id", "$1.id"), ("1.body.vendor_id", True), ("1.body.notes", {"a": 1}),
])
def test_a_change_the_card_does_not_offer_is_refused(books, key, value):
    steps = [step("/api/bills", {"vendor_id": books["zeta"], "date": DAY, "lines": [{"account_id": books["fuel"], "amount": 5}]})]
    with pytest.raises(cards.BadField):
        cards.with_fields(steps, {key: value})


def test_the_apps_own_question_is_answered_by_the_person(books):
    steps = [step("/api/vendors", {"name": "Zeta Suply"})]
    offered = [f for f in cards.describe(steps)["fields"] if f["key"] == "1.query.force"]
    assert offered[0]["type"] == "yesno" and offered[0]["value"] is False
    yes = cards.with_fields(steps, {"1.query.force": True})
    assert yes[0]["query"] == [["force", "true"]]
    assert cards.with_fields(yes, {"1.query.force": "false"})[0]["query"] == []
    assert not [f for f in cards.describe([step("/api/vendors", {"name": "Quite Other"})])["fields"] if "force" in f["key"]]


def test_a_card_writes_nothing(books, db_session):
    """Every kind, one after the other: no row and no installment moves."""
    from sqlalchemy import event

    wrote = []
    bind = db_session.get_bind()
    listen = lambda c, cur, sql, *a: wrote.append(sql) if sql.lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE") else None  # noqa: E731
    event.listen(bind, "before_cursor_execute", listen)
    try:
        for path, body in _entries(books).values():
            cards.describe([step(path, body)])
        cards.describe(_new_vendor_and_bill(books))
    finally:
        event.remove(bind, "before_cursor_execute", listen)
    assert wrote == []
