"""Money without a paper, and what is worth a second look."""

import json
from decimal import Decimal
from statistics import median

import pytest
import sqlalchemy as sa

from app.edition import month as m, store
from app.edition.month import receipts, unusual
from tests.edition.month_books import NOV, TODAY, Shop, at_random
from tests.edition.schedule_books import sql
from tests.edition.tax_books import Workshop
from tests.edition.test_tax_season import as_role

PDF = b"%PDF-1.4\n%%EOF\n"


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(m, "today", lambda: TODAY)


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Shop(client, db_session)


def papers(shop, month="2026-11") -> dict:
    return shop.get(f"/api/edition/month/{month}/papers")


def missing(shop, month="2026-11") -> list:
    return [r["key"] for r in papers(shop, month)["rows"]]


def odd(shop, month="2026-11", client=None) -> dict:
    answer = (client or shop.client).get(f"/api/edition/month/{month}/unusual")
    assert answer.status_code == 200, answer.text
    return {r["key"]: r for r in answer.json()["rows"]}


def attach(shop, kind, i):
    answer = shop.client.post(f"/api/attachments/{kind}/{i}", files={"file": ("a.pdf", PDF, "application/pdf")})
    assert answer.status_code == 201, answer.text


def entry(shop, day, amount, payee="Bank Co", category=None):
    """Typed into the bank's register. Below zero: money out."""
    return shop.post("/api/banking/transactions", account_id=shop.bank, date=day, amount=str(amount), payee=payee, category_account_id=category or shop.fuel)["id"]


# -- without a receipt ---------------------------------------------------------


def test_money_that_went_out_and_has_no_paper(shop):
    shop.start("2026-10-01")
    big, small = (shop.expense("Shell", "2026-11-09", n, shop.fuel)["id"] for n in (75, "74.99"))
    charge = shop.post("/api/cc-charges", date="2026-11-10", payee="Costco", account_id=shop.tools, card_account_id=shop.card, amount="120")["transaction_id"]
    out, in_ = entry(shop, "2026-11-11", -90), entry(shop, "2026-11-11", 500)
    bill = shop.bill("City Power", "2026-11-08", 900, shop.power)["id"]
    void = shop.expense("Shell", "2026-11-12", 400, shop.fuel)["id"]
    shop.post(f"/api/expenses/{void}/void")
    shop.post("/api/transfers", date="2026-11-13", from_account_id=shop.bank, to_account_id=shop.card, amount="800")
    october = shop.expense("Shell", "2026-10-09", 88, shop.fuel)["id"]
    found = papers(shop)
    assert [(r["key"], r["payee"], r["amount"], r["account"], r["hash"]) for r in found["rows"]] == [
        (f"bill:{bill}", "City Power", "900.00", "Utilities", f"#/bills/{bill}"),
        (f"cc_charge:{charge}", "Costco", "120.00", "Small tools", f"#/cc-charges/{charge}"),
        (f"bank_entry:{out}", "Bank Co", "90.00", "Fuel", f"#/journal/{out}"),
        (f"expense:{big}", "Shell", "75.00", "Fuel", f"#/expenses/{big}"),
    ]
    assert (found["from"], found["more"], missing(shop, "2026-10")) == ("75.00", 0, [f"expense:{october}"])
    assert shop.items_of()["receipts"]["n"] == 4 and small and in_
    attach(shop, "bill", bill)
    attach(shop, "cc_charge", charge)
    attach(shop, "bank_entry", out)
    assert missing(shop) == [f"expense:{big}"]
    attach(shop, "expense", big)
    assert missing(shop) == [] and "receipts" not in shop.items_of()


def test_a_bills_paper_says_nothing_of_the_entry_with_the_same_number(shop):
    spent, billed = shop.expense("Shell", "2026-11-09", 100, shop.fuel)["id"], shop.bill("City Power", "2026-11-08", 900, shop.power)["id"]
    assert spent == billed
    attach(shop, "bill", billed)
    assert missing(shop) == [f"expense:{spent}"]


def test_a_card_paid_off_is_no_purchase(shop):
    shop.start("2026-10-01")
    shop.post("/api/expenses", date="2026-11-13", expense_account_id=shop.card, paid_from_account_id=shop.bank, amount="800", payee="Visa")
    assert missing(shop) == []


def test_an_entry_that_was_changed_keeps_its_receipt_and_what_was_said_of_it(shop):
    """Upstream leaves the file on the entry it voided."""
    with_file, without = (shop.expense(name, "2026-11-09", 100, shop.fuel)["id"] for name in ("Shell", "Costco"))
    attach(shop, "expense", with_file)
    shop.mark(f"expense:{without}", "none")
    assert missing(shop) == []
    for i, name in ((with_file, "Shell"), (without, "Costco")):
        for amount in ("110", "120"):  # changed twice
            i = shop.post(f"/api/expenses/{i}/replace", date="2026-11-10", expense_account_id=shop.fuel, paid_from_account_id=shop.bank, amount=amount, payee=name)["id"]
    assert sql("SELECT count(*) FROM attachments WHERE entity_id = :i", i=i) == [(0,)]
    assert missing(shop) == []
    shop.expense("Shell", "2026-11-11", 300, shop.fuel)
    assert len(missing(shop)) == 1


def test_one_of_our_own_papers_counts(shop):
    made = shop.expense("Shell", "2026-11-09", 100, shop.fuel)["id"]
    with store.write() as c:
        c.execute(sa.insert(store.documents).values(ref="AAA222", sha256="x", name="a.pdf", mime="application/pdf", received_bytes=1, kept_bytes=1, stored_file_id=1, origin="drop", received_at=store.now(), state="read", tries=1, record_type="expense", record_id=made))
    assert missing(shop) == []


def test_none_needed_and_never_for_this_payee(shop):
    one, two = (shop.expense("Shell", f"2026-11-{n}", 100, shop.fuel)["id"] for n in ("09", "10"))
    entry(shop, "2026-10-11", -90, "SHELL ")
    shop.mark(f"expense:{one}", "none")
    assert missing(shop) == [f"expense:{two}"]
    shop.mark(f"payee:{papers(shop)['rows'][0]['payee_key']}", "none", always=True, note="Shell")
    assert missing(shop) == missing(shop, "2026-10") == []  # every month, however it is written
    assert papers(shop)["never"] == [{"key": f"payee:{m.hashed('Shell')}", "name": "Shell"}]
    shop.mark(f"payee:{m.hashed('Shell')}", None, always=True)
    assert missing(shop) == [f"expense:{two}"] and papers(shop)["never"] == []


def test_the_amount_it_asks_from(shop):
    shop.expense("Shell", "2026-11-09", 20, shop.fuel)
    assert missing(shop) == []
    shop.put("/api/edition/month/settings", receipt_from="20")
    assert len(missing(shop)) == 1 and shop.items_of()["receipts"]["text"] == "1 payment or bill has no receipt, from $20.00 up."
    shop.put("/api/edition/month/settings", receipt_from="0")
    assert papers(shop)["from"] == "0.00" and shop.get("/api/edition/month/2026-11/papers")["rows"]
    assert shop.client.put("/api/edition/month/settings", json={"receipt_from": "-1"}).status_code == 422


def test_at_most_fifty_the_largest_first(shop, monkeypatch):
    monkeypatch.setattr(receipts, "MOST", 3)
    for n in range(5):
        shop.expense("Shell", "2026-11-09", 100 + n, shop.fuel)
    found = papers(shop)
    assert [r["amount"] for r in found["rows"]] == ["104.00", "103.00", "102.00"] and found["more"] == 2
    assert shop.items_of()["receipts"]["n"] == 5


# -- a second look -------------------------------------------------------------


def monthly(shop, payee="Shell", months=range(5, 11), amount=60, account=None):
    for n in months:
        shop.expense(payee, f"2026-{n:02d}-06", amount + n % 2, account or shop.fuel)


def test_an_amount_far_above_the_usual_one(shop):
    monthly(shop)
    made = shop.expense("Shell", "2026-11-09", 420, shop.fuel)["id"]
    row = odd(shop)[f"amount:expense:{made}"]
    assert row["text"] == "Shell: $420.00. Usually about $60.50 (6 times since May)." and row["hash"] == f"#/expenses/{made}"


@pytest.mark.parametrize("before, amount", [(range(7, 11), 420), (range(5, 11), 159), (range(5, 11), "160.49")])
def test_not_with_four_before_it_nor_below_a_hundred_more(shop, before, amount):
    monthly(shop, months=before)
    shop.expense("Shell", "2026-11-09", amount, shop.fuel)
    assert not [k for k in odd(shop) if k.startswith("amount:")]


def test_an_account_far_above_its_months(shop):
    monthly(shop, "City Power", amount=200, account=shop.power)
    shop.expense("Other", "2026-11-09", 402, shop.power)
    row = odd(shop)[f"account:{shop.power}"]
    assert row["text"] == "Utilities came to $402.00. In 6 earlier months it was $200.00 to $201.00." and row["amount"] == "402.00"
    assert row["hash"] == f"#/reports/account-transactions?account_id={shop.power}&start_date=2026-11-01&end_date=2026-11-30"


@pytest.mark.parametrize("before, amount", [(range(7, 11), 900), (range(5, 11), "401.99")])
def test_not_with_four_months_before_nor_below_twice(shop, before, amount):
    monthly(shop, "City Power", months=before, amount=200, account=shop.power)
    shop.expense("Other", "2026-11-09", amount, shop.power)
    assert f"account:{shop.power}" not in odd(shop)


def test_who_is_missing(shop):
    monthly(shop, "Elm Street Rentals", range(6, 11), 1800, shop.rent)
    key = f"gone:{m.hashed('Elm Street Rentals')}"
    assert odd(shop)[key]["text"] == "Nothing to Elm Street Rentals this month. It was there in each of the last 5 months, about $1,800.00."
    assert key not in odd(shop, "2026-12")  # it still runs
    shop.mark(key, "fine", seen="1800")
    assert key not in odd(shop)
    shop.mark(key, None)
    shop.mark(key, "gone", always=True, note="Elm Street Rentals")
    assert key not in odd(shop) and shop.get(f"{NOV}/unusual")["over"] == [{"key": key, "name": "Elm Street Rentals"}]
    shop.mark(key, None, always=True)
    shop.expense("Elm Street Rentals", "2026-11-28", 1800, shop.rent)
    assert key not in odd(shop)


def test_not_missed_after_four_months(shop):
    monthly(shop, "Elm Street Rentals", range(7, 11), 1800, shop.rent)
    assert not [k for k in odd(shop) if k.startswith("gone:")]


def test_the_same_amount_twice(shop):
    """Also over the month's edge, and not when somebody said on the report's page that it is none."""
    shop.start("2026-10-01")
    ids = [shop.expense("Shell", day, 45, shop.fuel)["id"] for day in ("2026-10-31", "2026-11-02")]
    key = f"twice:{ids[0]},{ids[1]}"
    row = odd(shop)[key]
    assert row["text"] == "Shell: $45.00 is there 2 times, on Oct 31 and Nov 2. Is it the same one?"
    assert row["hash"] == f"#/reports/possible-duplicates?account_id={shop.bank}&start_date=2026-10-29&end_date=2026-12-03"
    shop.mark(key, "fine", seen=row["amount"])
    assert key not in odd(shop)
    shop.mark(key, None)
    shop.post("/api/reports/possible-duplicates/dismiss", account_id=shop.bank, transaction_ids=ids)
    assert key not in odd(shop)


def test_a_bank_account_below_zero(shop):
    shop.expense("Shell", "2026-11-09", 312, shop.fuel)
    key = f"below_zero:{shop.bank}"
    assert odd(shop)[key] == {"key": key, "text": "Checking stood at -$312.00 on November 30.", "amount": "-312.00", "hash": f"#/banking/{shop.bank}", "always": False}
    shop.mark(key, "fine", seen="-312.00")
    assert key not in odd(shop)
    shop.expense("Shell", "2026-11-10", 1, shop.fuel)
    assert key in odd(shop)  # another amount: asked again


def test_this_is_right_until_the_amount_changes(shop):
    monthly(shop)
    made = shop.expense("Shell", "2026-11-09", 420, shop.fuel)["id"]
    key = f"account:{shop.fuel}"
    shop.mark(key, "fine", seen=odd(shop)[key]["amount"])
    assert key not in odd(shop) and made
    shop.expense("Other", "2026-11-10", 1, shop.fuel)
    assert key in odd(shop)


def test_at_most_ten_the_dearest_first(shop, monkeypatch):
    monkeypatch.setattr(unusual, "MOST", 2)
    for name, amount in (("A", 100), ("B", 300), ("C", 200)):
        monthly(shop, name, range(6, 11), amount)
    found = shop.get(f"{NOV}/unusual")
    assert [r["key"] for r in found["rows"]][-1] != found["rows"][0]["key"] and found["more"] >= 1
    amounts = [abs(Decimal(r["amount"])) for r in found["rows"]]
    assert amounts == sorted(amounts, reverse=True)


def test_what_a_pay_run_paid_is_no_bookkeepers_to_see(shop):
    shop.start("2025-12-31", 900000)
    work = Workshop.__new__(Workshop)
    work.client = shop.client
    work.payroll(months=range(5, 11), rate=60000)
    for person in work.people:  # November came to more than twice as much
        shop.put(f"/api/employees/{person}", pay_rate="190000")
    work.pay(11)
    run = shop.get("/api/payroll")[0]
    again = shop.post("/api/payroll", period_start="2026-11-01", period_end="2026-11-30", pay_date="2026-11-30", stubs=[{"employee_id": i} for i in work.people])
    shop.post(f"/api/payroll/{again['id']}/process")
    assert run
    mine = odd(shop)
    assert any(k.startswith("account:") for k in mine) and any(k.startswith("twice:") for k in mine)
    theirs = odd(shop, client=as_role(shop.client, "bookkeeper"))
    assert theirs == {}, json.dumps(theirs)


# -- a second way --------------------------------------------------------------


@pytest.mark.parametrize("seed", range(3))
def test_a_random_shop_a_second_way(shop, seed):
    """The rules once more, from the notebook."""
    at_random(shop, seed + 40, 50)
    rows = {(r["payee"], r["amount"], r["date"]) for r in papers(shop)["rows"]}
    bills = {("City Power", f"{amount:.2f}", day) for day, _, amount, _, _ in shop.owe.values() if day[:7] == "2026-11" and amount >= 75}
    paid = sql("SELECT v.name, l.debit, t.date FROM transactions t JOIN transaction_lines l ON l.transaction_id = t.id JOIN vendors v ON v.id = t.source_id WHERE t.source_type = 'expense' AND l.debit >= 75 AND t.date >= '2026-11-01'")
    assert rows == bills | {(name, f"{amount:.2f}", day) for name, amount, day in paid}
    found = {k: Decimal(r["amount"]) for k, r in odd(shop).items() if k.startswith("account:")}
    by_hand = {}
    for account in (shop.rent, shop.fuel, shop.power):
        months = {k: a for (k, i), a in shop.spent["accrual"].items() if i == account}
        now, before = months.pop("2026-11", 0), list(months.values())
        if len(before) >= 5 and now >= 2 * max(before) and now >= max(before) + 200:
            by_hand[f"account:{account}"] = now
    assert found == by_hand


def test_the_usual_amount_is_the_middle_one(shop):
    """One outlier before does not make the next one usual."""
    for n, amount in enumerate((10, 20, 900, 15, 25)):
        shop.expense("Shell", f"2026-{n + 6:02d}-06", amount, shop.fuel)
    shop.expense("Shell", "2026-11-09", 130, shop.fuel)
    assert median([10, 20, 900, 15, 25]) == 20
    assert "Shell: $130.00. Usually about $20.00 (5 times since June)." in [r["text"] for r in odd(shop).values()]


# -- customers -----------------------------------------------------------------


def test_a_customer_who_was_not_billed(shop):
    """In five of the six months before; a draft counts as begun."""
    for n in (5, 6, 7, 9, 10):
        shop.invoice("Quarry", f"2026-{n:02d}-28", 500 if n < 9 else 520)
    for n in (5, 7, 9, 10):
        shop.invoice("Miller", f"2026-{n:02d}-28", 80)
    who = shop.customer("Quarry")
    key = f"not_billed:{who}"
    rows = odd(shop)
    assert rows[key] == {"key": key, "text": "You bill Quarry every month, and not this month. It is about $500.00 each time.", "amount": "500.00", "hash": f"#/customers/{who}", "always": True, "payee": "Quarry"}
    assert [k for k in rows if k.startswith("not_billed:")] == [key]
    assert key not in odd(shop, "2026-12"), "that month still runs"
    shop.mark(key, "gone", always=True, note="Quarry")
    assert key not in odd(shop) and {"key": key, "name": "Quarry"} in shop.get(f"{NOV}/unusual")["over"]
    shop.mark(key, None, always=True)
    made = shop.invoice("Quarry", "2026-11-30", 500)["id"]
    assert key not in odd(shop)
    shop.db.execute(sa.text("UPDATE invoices SET status = 'DRAFT' WHERE id = :i"), {"i": made})
    shop.db.commit()
    assert key not in odd(shop)
    shop.db.execute(sa.text("UPDATE invoices SET status = 'VOID' WHERE id = :i"), {"i": made})
    shop.db.commit()
    assert key in odd(shop)
    shop.db.execute(sa.text("UPDATE customers SET is_active = 0 WHERE id = :i"), {"i": who})
    shop.db.commit()
    assert key not in odd(shop)


def from_the_bank(shop, day, amount, text, category=None):
    """A line of the bank, added to the books as "Add all" does it: (its id, the entry's)."""
    from datetime import date

    from app.models.banking import BankAccount, BankTransaction

    bank = shop.db.scalar(sa.select(BankAccount).where(BankAccount.account_id == shop.bank))
    if bank is None:
        bank = BankAccount(name="Checking", account_id=shop.bank)
        shop.db.add(bank)
        shop.db.flush()
    row = BankTransaction(bank_account_id=bank.id, date=date.fromisoformat(day), amount=Decimal(str(amount)), payee=text, match_status="unmatched")
    shop.db.add(row)
    shop.db.commit()
    i = row.id
    if category:
        shop.post(f"/api/banking/transactions/{i}/add", category_account_id=category)
        shop.db.expire_all()
    return i, shop.db.get(BankTransaction, i).transaction_id


def test_a_customers_payment_that_was_entered_as_income(shop):
    """A bank rule and "Add all": $1,250.00 counted twice, and the invoice
    stays open. What the sentence says to do is then done."""
    made = shop.invoice("Quarry Tools", "2026-11-03", 1250)
    shop.invoice("Miller", "2026-11-03", 80)
    line, entry_ = from_the_bank(shop, "2026-11-22", 1250, "ACH QUARRY TOOLS", shop.advice)
    from_the_bank(shop, "2026-11-22", 80, "CASH SALE", shop.advice)  # the amount, and nobody's name
    part = from_the_bank(shop, "2026-11-23", 75, "MILLER", shop.advice)[1]  # the name, and a part of it
    early = from_the_bank(shop, "2026-11-02", 80, "MILLER", shop.advice)[1]  # the day before the invoice
    from_the_bank(shop, "2026-11-23", 95, "MILLER", shop.advice)  # more than Miller owes
    key = f"income:{entry_}"
    for n in range(12):  # dearer things do not push it off the list
        for day in ("2026-11-09", "2026-11-10"):
            shop.expense(f"Shop {n}", day, 9000 + n, shop.fuel, vendor=False)
    first = shop.get(f"{NOV}/unusual")["rows"][0]
    assert (first["key"], first["hash"], first["amount"]) == (key, f"#/banking/{shop.bank}", "1250.00")
    assert first["text"].startswith(f"$1,250.00 from ACH QUARRY TOOLS went to Advice on Nov 22. Invoice {made['invoice_number']} to Quarry Tools is open for the same amount.")
    assert "Void the entry on the bank page." in first["text"] and {k for k in odd(shop) if k.startswith("income:")} == {key, f"income:{part}", f"income:{early}"}
    assert "went to Advice on Nov 23. Miller owes you $80.00 for Invoice" in odd(shop)[f"income:{part}"]["text"]
    assert not [k for k in odd(shop, "2026-12") if k.startswith("income:")]
    shop.mark(key, "fine", seen="1250.00")
    assert key not in odd(shop)
    shop.mark(key, None)
    answer = shop.client.post(f"/api/banking/entries/{entry_}/void")
    assert answer.status_code == 200, answer.text
    shop.post(f"/api/banking/transactions/{line}/receive-payment", customer_id=shop.customer("Quarry Tools"), allocations=[{"invoice_id": made["id"], "amount": 1250}])
    assert key not in odd(shop) and Decimal(str(shop.get(f"/api/invoices/{made['id']}")["balance_due"])) == 0


def texts(shop, kind, month="2026-11"):
    return {k: r["text"] for k, r in odd(shop, month).items() if k.startswith(f"{kind}:")}


def test_a_bills_payment_that_was_entered_as_a_cost(shop):
    """The bank's line of an open bill got a category: the cost is there
    twice, and the owner reads that the bill is still to be paid."""
    made = shop.bill("Summit Power & Light", "2026-11-05", 196.44, shop.rent, due="2026-11-15")
    line, entry_ = from_the_bank(shop, "2026-11-20", -196.44, "SUMMIT POWER AUTOPAY", shop.rent)
    from_the_bank(shop, "2026-11-20", -196.44, "CITY WATER", shop.rent)  # the amount, and another name
    from_the_bank(shop, "2026-11-21", -19, "SUMMIT POWER SHOP", shop.rent)  # another amount
    key = f"cost:{entry_}"
    assert list(texts(shop, "cost")) == [key]
    said = texts(shop, "cost")[key]
    assert said.startswith(f"$196.44 to SUMMIT POWER AUTOPAY went to Rent on Nov 20. Bill {made['bill_number']} of Summit Power & Light is open for the same amount. If this paid it, the cost counts twice.")
    assert shop.get(f"{NOV}/unusual")["rows"][0]["key"] == key and "press Match on it, and then Pay bills" in said
    # paid by another entry as well
    shop.pay("Summit Power & Light", "2026-11-28", made["id"])
    assert "is paid by another entry" in texts(shop, "cost")[key]
    shop.mark(key, "fine", seen="196.44")
    assert texts(shop, "cost") == {}
    shop.mark(key, None)
    assert shop.client.post(f"/api/banking/entries/{entry_}/void").status_code == 200
    assert texts(shop, "cost") == {}
    assert line


def test_a_slip_and_the_banks_line_of_days_later(shop):
    shop.expense("Paper House", "2026-11-05", 142.5, shop.fuel)
    _, entry_ = from_the_bank(shop, "2026-11-14", -142.5, "PAPER HOUSE 0044", shop.fuel)
    from_the_bank(shop, "2026-11-14", -142.5, "SOMEBODY ELSE", shop.fuel)
    assert texts(shop, "from_bank") == {f"from_bank:{entry_}": "Paper House: $142.50 is there on Nov 5, and again from your bank page on Nov 14. Is it the same one? If it is, void the entry on the bank page. The line then waits there again: press Match on it."}


def test_a_payment_typed_and_its_line_added_as_income(shop):
    made = shop.invoice("Quarry Tools", "2026-11-03", 1250)
    shop.paid("Quarry Tools", "2026-11-20", 1250, made["id"])
    _, entry_ = from_the_bank(shop, "2026-11-22", 1250, "ACH QUARRY TOOLS", shop.advice)
    assert "you entered a payment of Quarry Tools for the same amount on Nov 20" in texts(shop, "income")[f"income:{entry_}"]


def test_a_sale_typed_as_an_invoice_and_as_a_receipt(shop):
    shop.invoice("Vance Optical", "2026-11-03", 313)
    shop.post("/api/sales-receipts", customer_id=shop.customer("Vance Optical"), date="2026-11-12", lines=[{"description": "x", "quantity": 1, "rate": 313}])
    [(key, said)] = texts(shop, "income").items()
    assert key.startswith("income:receipt") and said.startswith("A sales receipt of $313.00 to Vance Optical is dated Nov 12")
    shop.mark(key, "fine", seen="313.00")


def test_two_bills_and_two_invoices_for_one_thing(shop):
    one, two = shop.bill("Oakview", "2026-10-28", 2000, shop.rent), shop.bill("Oakview", "2026-11-01", 2000, shop.rent)
    shop.bill("Oakview", "2026-11-28", 2000, shop.rent)  # the next month's
    assert list(texts(shop, "bills")) == [f"bills:{one['id']}:{two['id']}"]
    by_hand = shop.invoice("Miller", "2026-10-28", 500)
    rid = shop.post("/api/recurring", customer_id=shop.customer("Miller"), frequency="monthly", start_date="2026-11-05", lines=[{"description": "x", "quantity": 1, "rate": 500}])["id"]
    made = shop.post(f"/api/recurring/{rid}/generate")["invoice_ids"][0]
    said = texts(shop, "billed")
    assert list(said) == [f"billed:{by_hand['id']}:{made}"] and "Miller was billed $500.00 twice" in said[f"billed:{by_hand['id']}:{made}"]
    assert texts(shop, "billed", "2026-12") == {}
    shop.mark(f"billed:{by_hand['id']}:{made}", "fine", seen="500.00")
    assert texts(shop, "billed") == {}
