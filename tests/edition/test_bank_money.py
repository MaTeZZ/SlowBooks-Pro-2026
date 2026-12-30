# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Money that lies in the bank's lines already: no reminder for it, one card
for its payment, never two, and never on somebody else's invoice."""

import json
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa

import app.database as database
from app.edition import bank_money, cards, proposals, reminders, routes, store
from app.models.banking import BankAccount, BankTransaction
from app.services import bank_matching
from app.services import collections as upstream
from tests.edition import statement_books
from tests.edition.schedule_books import books, inbox, served, smtp, sql  # noqa: F401  (fixtures)
from tests.edition.test_reminders import AT, TODAY, customer, days_pass, invoice, late, letter, pay, rules, run, seen, setting, why_left, yes  # noqa: F401
from tests.test_served_companies import A_PW, _sign_in


def ago(n):
    return TODAY - timedelta(days=n)


class Bank:
    """An account on the Banking page, and what a feed brings to it."""

    def __init__(self, client, name="Checking", number="1000", **more):
        self.client, self.name, self.n = client, name, 0
        accounts = {a["account_number"]: a["id"] for a in client.get("/api/accounts").json()}
        if number not in accounts:
            made = client.post("/api/accounts", json={"account_number": number, "name": name, **{"account_type": "asset", "bank_kind": "bank", **more}})
            assert made.status_code == 201, made.text
            accounts[number] = made.json()["id"]
        self.account, self.accounts = accounts[number], accounts
        made = client.post("/api/banking/accounts", json={"name": name, "account_id": self.account, "last_four": f"{len(name):04d}"})
        assert made.status_code in (200, 201), made.text
        self.id = made.json()["id"]

    def came(self, amount, text, days=2, **more) -> int:
        """One line, as an import brings it: matched by the app if it can be."""
        from app.services.ofx_import import import_transactions

        self.n += 1
        with database.SessionLocal() as db:
            row = {"fitid": f"{self.name}-{self.n}", "date": ago(days), "amount": Decimal(str(amount)), "payee": text, "memo": ""} | more
            import_transactions(db, self.id, [row], "simplefin")
            db.commit()
            return db.scalar(sa.select(sa.func.max(BankTransaction.id)))

    def line(self, i):
        with database.SessionLocal() as db:
            return db.get(BankTransaction, i)


@pytest.fixture
def bank(books):
    return Bank(books)


def more(client):
    answer = client.get("/api/edition/inbox").json()["more"].get("money")
    return answer or {"n": 0, "offers": [], "asks": [], "more": 0}


def offered(client):
    return [x["line"] for x in more(client)["offers"]]


def asked(client):
    return {x["line"]: x["why"] for x in more(client)["asks"]}


def press(client, line, status=200):
    answer = client.post(f"{AT}/money/{line}")
    assert answer.status_code == status, answer.text
    return answer.json()


def approve(client, ref, status=200):
    at = f"/api/edition/proposals/{ref}"
    answer = client.post(f"{at}/approve", json={"content_hash": client.get(at).json()["content_hash"], "password": A_PW})
    assert answer.status_code == status, answer.text
    return answer.json()


def another(client, name, email) -> int:
    """Although the app says that it looks like one that is there."""
    made = client.post("/api/customers", params={"force": True}, json={"name": name, "email": email})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def match(bank, line):
    """What follows on the yes: the app's own matching (part R2 calls it)."""
    with database.SessionLocal() as db:
        bt = db.get(BankTransaction, line)
        bank_matching.auto_match(db, db.get(BankAccount, bank.id), [bt])
        db.commit()
        assert bt.match_status == "auto"
        return db.execute(sa.text("SELECT count(*) FROM payments WHERE transaction_id = :t"), {"t": bt.transaction_id}).scalar()


def number(client, i):
    return client.get(f"/api/invoices/{i}").json()["invoice_number"]


def balance(client, i):
    return Decimal(str(client.get(f"/api/invoices/{i}").json()["balance_due"]))


def payments(client):
    return sql("SELECT customer_id, amount FROM payments WHERE coalesce(is_voided, 0) = 0")


# -- a reminder to somebody whose money is here ------------------------------------


def test_the_same_amount_on_the_bank_page_is_a_question(books, bank):
    """The case of the trial: $1,250.00 sits in the bank's lines, and the
    customer got the final reminder."""
    i = late(books, "Quarry", 40, amount=1250)
    assert letter(books, i)["picked"] is True
    line = bank.came(1250, "MOBILE DEPOSIT 7781", days=5)
    x = letter(books, i)
    assert (x["picked"], x["why"]) == (False, f"$1,250.00 came into Checking on {cards.day(ago(5))}. Is this their payment?")
    assert x["looks"] == [{"hash": f"#/banking/{bank.account}", "text": "Open your bank page"}] and reminders.card()["maybe_paid"] == 1
    books.post(f"/api/banking/transactions/{line}/exclude")
    assert letter(books, i)["picked"] is True


@pytest.mark.parametrize("amount, days, text", [
    (1250.01, 5, "DEPOSIT"), (1249.99, 5, "DEPOSIT"), (1250, 120, "QUARRY"), (-1250, 5, "QUARRY"),
])  # fmt: skip
def test_what_is_no_question(books, bank, amount, days, text):
    """Another amount without a name, money from long before the invoice, and money out."""
    late(books, "Birch", 90, amount=3)  # an older one: the bank's lines are looked at from its day on
    i = late(books, "Quarry", 40, amount=1250)  # dated 70 days ago
    bank.came(amount, text, days=days)
    assert letter(books, i)["picked"] is True


def test_their_name_alone_is_a_question_too(books, bank):
    """Paid in part, or less the bank's fee."""
    i = late(books, "Quarry Tools", 40, amount=1250)
    bank.came(1235, "WIRE IN QUARRY TOOLS INC", days=5)
    x = letter(books, i)
    assert x["picked"] is False and x["why"] == f"$1,235.00 came into Checking on {cards.day(ago(5))}, with the name Quarry Tools. Is this their payment?"


def test_all_they_owe_in_one_payment(books, bank):
    """Together, also with the one that is not late yet; and only those that
    are late."""
    who = customer(books, "Quarry")
    old, _young, _not_late = invoice(books, who, 40, 500), invoice(books, who, 10, 200), invoice(books, who, -5, 70)
    whole = bank.came(770, "DEPOSIT", days=1)
    assert letter(books, old)["picked"] is False
    books.post(f"/api/banking/transactions/{whole}/exclude")
    assert letter(books, old)["picked"] is True
    bank.came(700, "DEPOSIT", days=1)
    assert "$700.00 came into Checking" in letter(books, old)["why"]


def test_a_payment_entered_by_hand_whose_line_was_never_matched(books, bank, smtp):
    """Somebody who enters payments and does not look at the bank page is
    reminded as before; money that came twice was entered once."""
    who = customer(books, "Quarry")
    first, second = invoice(books, who, 40, 500), invoice(books, who, 35, 500)
    bank.came(500, "QUARRY", days=20)
    assert letter(books, first)["picked"] is False
    made = books.post("/api/payments", json={"customer_id": who, "date": ago(12).isoformat(), "amount": 500, "allocations": [{"invoice_id": first, "amount": 500}]})
    assert made.status_code in (200, 201), made.text
    assert letter(books, second)["picked"] is True and books.get("/api/collections/reminders/due").json()["items"]
    bank.came(500, "QUARRY", days=6)
    assert letter(books, second)["picked"] is False and books.get("/api/collections/reminders/due").json()["items"] == []


def test_a_card_is_no_place_for_their_money(books):
    card = Bank(books, "Visa", "2990", account_type="liability", detail_type="credit_card", bank_kind="credit_card")
    i = late(books, "Quarry", 40, amount=1250)
    card.came(1250, "PAYMENT THANK YOU QUARRY")
    assert letter(books, i)["picked"] is True and more(books)["n"] == 0


def test_a_payment_card_in_the_inbox_is_their_money(books, bank):
    i = late(books, "Quarry", 40, amount=1250)
    ref = press(books, bank.came(1250, "QUARRY ACH"))["item"]
    x = letter(books, i)
    assert x["picked"] is False and "A payment of $1,250.00 from Quarry waits in your Inbox." in x["why"]
    assert {"hash": f"#/inbox/{ref}", "text": "Open it"} in x["looks"]


def test_a_statement_in_the_inbox_is_their_money(books, bank):
    from app.edition import statements

    i, other = late(books, "Quarry", 40, amount=1250), late(books, "Miller", 40, amount=80)
    rows = [(ago(6).isoformat(), "1250.00", "DEPOSIT"), (ago(5).isoformat(), "-9.00", "FEE")]
    ref = statements.propose("PAPER1", statement_books.reading(rows, last4="0008", days=(ago(20), ago(1))), None, "pat")
    x = letter(books, i)
    assert (x["picked"], x["why"]) == (False, f"A bank statement in your Inbox has $1,250.00 coming in on {cards.day(ago(6))}. Is this their payment?")
    assert x["looks"][0]["hash"] == f"#/inbox/{ref}" and letter(books, other)["picked"] is True
    # denied on the statement: not asked a second time
    at = f"/api/edition/statements/{ref}"
    now = books.get(at).json()
    if next(ln for ln in now["lines"] if ln["n"] == 1)["question"]:
        said = books.post(f"{at}/lines", json={"content_hash": now["content_hash"], "changes": [{"n": 1, "decision": "other"}]})
        assert said.status_code == 200, said.text
        assert letter(books, i)["picked"] is True


def test_a_payment_that_was_entered_as_income(books, bank):
    i = late(books, "Quarry", 40, amount=1250)
    income = bank.accounts["4000"]
    line = bank.came(1250, "QUARRY ACH", days=5)
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": income}).status_code == 200
    x = letter(books, i)
    assert x["picked"] is False and "went to " in x["why"] and f"Was that the payment of Invoice {number(books, i)}?" in x["why"]


def test_money_that_comes_after_the_letter_was_read(books, bank, smtp):
    """Read, and ticked by the app; then the feed comes; then the yes."""
    i = late(books, "Quarry", 40, amount=1250)
    x = letter(books, i)
    bank.came(1250, "DEPOSIT", days=1)
    assert yes(books, x) == [{"invoice_id": i, "state": "not_sent", "reason": reminders.CHANGED}] and smtp.mail == []
    # whoever has read the question may send it all the same
    assert yes(books, letter(books, i))[0]["state"] == "sent" and len(smtp.mail) == 1


def test_upstreams_runs_leave_it_out_and_say_why(books, bank, smtp):
    """The button, its list, and the run that needs no person."""
    paid, owes = late(books, "Quarry", 40, amount=1250), late(books, "Miller", 40, amount=80)
    bank.came(1250, "DEPOSIT 5", days=5)
    due = books.get("/api/collections/reminders/due").json()
    assert [x["invoice_id"] for x in due["items"]] == [owes]
    assert [(x["invoice_id"], x["reason"]) for x in due["skipped"]] == [(paid, f"may be paid already: $1,250.00 came into Checking on {cards.day(ago(5))}")]
    setting(books, invoice_reminders_auto="true")
    with database.SessionLocal() as db:
        upstream.run_if_due(db, TODAY)
    run(books)
    assert [to for to, _ in smtp.mail] == [["miller@x.test"]]


def test_money_that_comes_while_a_run_is_going(books, bank, smtp):
    """The run looked before the feed came; each email is looked at again."""
    late(books, "Quarry", 40, amount=1250)
    theirs, came = upstream.plan_reminders, []

    def then(db, today, *rest):
        found = theirs(db, today, *rest)
        if not came:
            came.append(bank.came(1250, "DEPOSIT", days=1))
        return found

    then.theirs = theirs
    upstream.plan_reminders = then
    try:
        run(books)
    finally:
        upstream.plan_reminders = theirs
    assert came and smtp.mail == []


def test_the_assistant_hears_it_too(books, bank):
    """ "Who is late?" is not answered as if nothing had come in."""
    late(books, "Quarry", 40, amount=1250), late(books, "Miller", 40, amount=80)
    bank.came(1250, "DEPOSIT", days=5)
    with database.SessionLocal() as db:
        said = {c["customer"]: c.get("not_ticked_because") for c in reminders.summary(db)["customers"]}
    assert said["Miller"] is None and "Is this their payment?" in said["Quarry"]


def test_remind_now_stays_a_persons_own(books, bank, smtp):
    i = late(books, "Quarry", 40, amount=1250)
    bank.came(1250, "DEPOSIT")
    assert books.post(f"/api/collections/invoices/{i}/remind").status_code == 200 and len(smtp.mail) == 1


# -- the first email of the invoice ------------------------------------------------


def test_no_reminder_hours_after_the_invoice_itself(books, smtp):
    """An old card is approved late, the invoice goes out overdue, and the
    final reminder follows the same day."""
    i = late(books, "Quarry", 19, sent=False)
    assert books.post(f"/api/invoices/{i}/email", json={"recipient": "quarry@x.test"}).status_code == 200
    books.post(f"/api/invoices/{i}/send")
    smtp.mail.clear()
    assert seen(books)["letters"] == []
    assert why_left(books, i) == f"They got this invoice by email on {cards.day(TODAY)}. A reminder can go from {cards.day(TODAY + timedelta(days=7))}."
    due = books.get("/api/collections/reminders/due").json()
    assert due["items"] == [] and due["skipped"][0]["reason"] == "emailed for the first time less than 7 days ago"
    run(books)
    assert smtp.mail == []

    def first_sent(days):
        then = datetime.now(timezone.utc) - timedelta(days=days)
        sql("UPDATE email_log SET sent_at = :at WHERE entity_type = 'invoice'", at=then.strftime("%Y-%m-%d %H:%M:%S"))
        days_pass(0)

    first_sent(6)
    assert seen(books)["letters"] == []
    first_sent(7)
    assert letter(books, i)["picked"] is True
    # emailed once more, on their asking: that is no first contact
    assert books.post(f"/api/invoices/{i}/email", json={"recipient": "quarry@x.test"}).status_code == 200
    assert letter(books, i)["picked"] is True
    assert books.get("/api/collections/reminders/due").json()["items"]


def test_the_days_after_the_first_email_are_the_persons_to_choose(books, smtp):
    i = late(books, "Quarry", 19, sent=False)
    books.post(f"/api/invoices/{i}/email", json={"recipient": "quarry@x.test"})
    books.put(f"{AT}/settings", json={"gap": 1})
    sql("UPDATE email_log SET sent_at = :at", at=(datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"))
    days_pass(0)
    assert letter(books, i)["invoice_id"] == i


def test_one_that_did_not_go_out_is_no_contact(books, smtp):
    i = late(books, "Quarry", 19)
    smtp.mode = "refuse"
    books.post(f"/api/invoices/{i}/email", json={"recipient": "quarry@x.test"})
    assert letter(books, i)["invoice_id"] == i


# -- a card for the payment --------------------------------------------------------


def test_from_the_line_to_a_paid_invoice(books, bank):
    i = late(books, "Quarry Tools", 10, amount=1250)
    line = bank.came(1250, "ACH CREDIT QUARRY TOOLS 0099", check_number="55")
    (x,) = more(books)["offers"]
    assert (x["line"], x["customer"], x["amount"], x["date"], x["bank"], x["words"]) == (line, "Quarry Tools", "1250.00", ago(2).isoformat(), "Checking", "ACH CREDIT QUARRY TOOLS 0099")
    assert x["why"] == f"Invoice {number(books, i)} to Quarry Tools is open for just this amount." and more(books)["n"] == 1
    before = payments(books)
    made = press(books, line)
    assert payments(books) == before and balance(books, i) == 1250, "the press enters nothing"
    (card,) = inbox(books)
    assert (card["ref"], card["origin"], card["kind"], card["tier"], card["state"], card["proposer"]) == (made["item"], "bank", "payment", "password", "needs_you", "pat")
    assert more(books)["n"] == 0, "it waits in the list now"
    done = approve(books, made["item"])
    assert done["state"] == "applied" and balance(books, i) == 0
    (at,) = sql("SELECT date, deposit_to_account_id, amount, reference FROM payments")
    assert (str(at[0]), at[1], Decimal(str(at[2])), at[3]) == (ago(2).isoformat(), bank.account, 1250, "55")
    assert more(books)["n"] == 0
    assert match(bank, line) == 1, "the app's own matching finds just this payment for the line"


def test_all_their_open_invoices_at_once(books, bank):
    who = customer(books, "Quarry")
    a, b = invoice(books, who, 20, 500), invoice(books, who, 5, 200)
    line = bank.came(700, "QUARRY")
    approve(books, press(books, line)["item"])
    assert balance(books, a) == balance(books, b) == 0 and len(payments(books)) == 1


def test_a_second_press_makes_no_second_card(books, bank):
    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    first = press(books, line)
    assert press(books, line) == {"item": first["item"], "again": True} and len(inbox(books)) == 1
    # also when a person changed the card meanwhile
    at = f"/api/edition/proposals/{first['item']}"
    now = books.get(at).json()
    changed = books.post(f"{at}/change", json={"content_hash": now["content_hash"], "fields": {"1.body.notes": "mine"}})
    assert changed.status_code == 200, changed.text
    assert press(books, line)["item"] == first["item"] and len(inbox(books)) == 1
    approve(books, first["item"])
    press(books, line, 409)
    assert len(payments(books)) == 1


def test_not_this_is_not_offered_again(books, bank):
    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    ref = press(books, line)["item"]
    at = f"/api/edition/proposals/{ref}"
    assert books.post(f"{at}/reject", json={"content_hash": books.get(at).json()["content_hash"]}).status_code == 200
    assert offered(books) == [] and 'You said "Not this"' in asked(books)[line]
    press(books, line, 409)


def test_one_that_stripe_collects(books, bank, monkeypatch):
    """It is one more the money can be for, and gets no card."""
    first = late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    monkeypatch.setattr(reminders, "_with_stripe", lambda db: {first})
    days_pass(0)
    assert offered(books) == [] and "Stripe collects it" in asked(books)[line]
    other = late(books, "Miller", 10)
    assert offered(books) == [] and "are open for this amount" in asked(books)[line] and other


def test_two_lines_for_one_invoice(books, bank):
    """The feed and a file brought the same money twice, or they paid twice."""
    late(books, "Quarry", 10)
    a, b = bank.came(100, "QUARRY", days=3), bank.came(100, "QUARRY AGAIN", days=2)
    assert offered(books) == [] and set(asked(books)) == {a, b} and more(books)["n"] == 1
    for line in (a, b):
        press(books, line, 409)


def test_one_line_for_one_and_one_for_all(books, bank):
    who = customer(books, "Quarry")
    invoice(books, who, 20, 500), invoice(books, who, 5, 200)
    one, both = bank.came(500, "QUARRY", days=3), bank.came(700, "QUARRY", days=2)
    assert offered(books) == [] and set(asked(books)) == {one, both}


@pytest.mark.parametrize("others", [["Miller"], ["Quarry"]])
def test_two_invoices_of_that_amount(books, bank, others):
    """Even when the text names one of them, or both are theirs."""
    late(books, "Quarry", 10)
    invoice(books, books.get("/api/customers").json()[0]["id"], 5) if others == ["Quarry"] else late(books, "Miller", 5)
    line = bank.came(100, "QUARRY")
    assert offered(books) == [] and "are open for this amount" in asked(books)[line]


@pytest.mark.parametrize("text", [
    "DEPOSIT", "ACH CREDIT 1001 CHECK 1001", "CHECK 1001", "VISA 1001", "XXXXXX1001", "ENDING **1001", "MILLER SUPPLY 100", "QUARY", "QUARRY REFUND", "QUARRY REVERSAL",
    "QUARRY SUPPLY INC", "QUARRY INV 2077", "QUARRY AND MILLER", "SMITH INV 1001",
])  # fmt: skip
def test_what_does_not_say_whose_it_is(books, bank, text):
    """The amount fits to the cent, and that is not enough."""
    i = late(books, "Quarry", 10)
    customer(books, "Miller"), customer(books, "John Smith")
    assert number(books, i) == "1001"
    line = bank.came(100, text)
    assert offered(books) == [] and line in asked(books), more(books)
    press(books, line, 409)


@pytest.mark.parametrize("text", ["Quarry", "ZELLE FROM QUARRY LLC", "QUARRY PAYMENT 88", "INV 1001", "INV1001 ACH", "INVOICE #1001", "PMT 1001", "WEB PMT INV-1001"])
def test_what_says_it(books, bank, text):
    late(books, "Quarry", 10)
    customer(books, "Miller Smith")
    line = bank.came(100, text)
    assert offered(books) == [line], more(books)


@pytest.mark.parametrize("theirs, text, fine", [
    ("Quarry Stone", "QUARRY 100", False), ("Quarry Stone", "QUARRY TOOLS 100", True), ("Quarry Stone", "QUARRY STONE 100", False),
    ("Quarry Tools", "QUARRY TOOLS", False), ("Tools of Quarry", "QUARRY TOOLS", False),
])  # fmt: skip
def test_namesakes(books, bank, theirs, text, fine):
    """The invoice is Quarry Tools', and there is another customer."""
    late(books, "Quarry Tools", 10)
    another(books, theirs, "other@x.test")
    line = bank.came(100, text)
    assert offered(books) == ([line] if fine else [])


@pytest.mark.parametrize("name", ["Cash", "Deposit Services", "Checking Co", "Online Transfer", "1001", "Alpha"])
def test_a_name_that_is_the_banks_own_word(books, bank, name):
    """Our own company is called Alpha Hardware."""
    late(books, name, 10)
    bank.came(100, "ONLINE TRANSFER CASH DEPOSIT TO CHECKING CO SERVICES ALPHA HARDWARE")
    assert offered(books) == []


def test_name_alone_is_no_card(books, bank):
    late(books, "Quarry", 10, amount=500)
    line = bank.came(300, "QUARRY")
    assert offered(books) == [] and asked(books)[line] == "Quarry owes you $500.00, which is another amount."


def test_money_from_before_the_invoice(books, bank):
    late(books, "Quarry", 10)  # dated 40 days ago
    line = bank.came(100, "QUARRY", days=41)
    assert offered(books) == [] and "came in before its date" in asked(books)[line]
    other = bank.came(100, "DEPOSIT", days=42)  # nobody's name
    bank.came(100, "QUARRY", days=99)  # and long ago
    assert set(asked(books)) == {line} and other not in asked(books)


def test_a_payment_that_was_entered_already(books, bank):
    """By hand, into the same account weeks earlier; into another one; and
    waiting to be deposited. Said, not offered."""
    first = late(books, "Quarry", 30)
    pay(books, first, 100)  # today, into Undeposited Funds
    late(books, "Quarry Two", 30, amount=55)
    invoice(books, books.get(f"/api/invoices/{first}").json()["customer_id"], 5)
    line = bank.came(100, "QUARRY")
    assert offered(books) == [] and "waits to be deposited" in asked(books)[line], asked(books)
    press(books, line, 409)


@pytest.mark.parametrize("where, days, said", [("1000", 20, "Your books have $100.00"), ("1010", 3, "You entered a payment of $100.00 from Quarry")])
def test_a_payment_that_was_entered_into_an_account(books, bank, where, days, said):
    other = Bank(books, "Savings", "1010")
    who = customer(books, "Quarry")
    first = invoice(books, who, 30)
    made = books.post("/api/payments", json={"customer_id": who, "date": ago(days).isoformat(), "amount": 100, "deposit_to_account_id": bank.account if where == "1000" else other.account, "allocations": [{"invoice_id": first, "amount": 100}]})
    assert made.status_code in (200, 201), made.text
    invoice(books, who, 5)
    line = bank.came(100, "QUARRY", days=2)
    assert offered(books) == [] and said in asked(books)[line], more(books)


def test_last_months_payment_does_not_stand_in_the_way(books, bank):
    """The same amount every month: the one before is matched to its line."""
    who = customer(books, "Quarry")
    old = invoice(books, who, 30)
    first = bank.came(100, "QUARRY", days=25)
    said = books.post(f"/api/banking/transactions/{first}/receive-payment", json={"customer_id": who, "allocations": [{"invoice_id": old, "amount": 100}]})
    assert said.status_code == 200, said.text
    invoice(books, who, 3)
    line = bank.came(100, "QUARRY", days=1)
    assert offered(books) == [line]


def test_a_card_that_waits_already(books, bank):
    """Somebody else's, for the same invoice: Claude Code's, or the box's."""
    i = late(books, "Quarry", 10)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    steps = [{"method": "POST", "template": "/api/payments", "path": "/api/payments", "query": [], "body": {"customer_id": who, "date": TODAY.isoformat(), "amount": "100.00", "allocations": [{"invoice_id": i, "amount": "100.00"}]}}]
    proposals.save(steps, origin="ai", proposer="AI")
    line = bank.came(100, "QUARRY")
    assert offered(books) == [] and "waits in the Inbox already" in asked(books)[line]


def test_a_property_pays_for_its_tenant(books, bank):
    elm = customer(books, "Elm House")
    flat = customer(books, "Ann Porter", parent_customer_id=elm, bill_with_parent=True)
    i = invoice(books, flat, 10)
    line = bank.came(100, "ELM HOUSE RENT")
    approve(books, press(books, line)["item"])
    match(bank, line)
    assert balance(books, i) == 0 and payments(books)[0][0] == elm
    j = invoice(books, flat, 5)
    line = bank.came(100, "ANN PORTER", days=1)
    assert offered(books) == [line], more(books)
    approve(books, press(books, line)["item"])
    assert balance(books, j) == 0 and payments(books)[1][0] == flat


def test_a_customer_chosen_on_the_bank_page(books, bank):
    i = late(books, "Quarry", 10)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    other = customer(books, "Miller")
    line = bank.came(100, "QUARRY")
    for chosen, fine in ((other, False), (who, True)):
        sql("UPDATE bank_transactions SET pick_customer_id = :c", c=chosen)
        days_pass(0)
        assert offered(books) == ([line] if fine else []), chosen


def test_an_account_that_is_not_in_use(books, bank):
    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    sql("UPDATE bank_accounts SET account_id = NULL")
    days_pass(0)
    assert offered(books) == [] and "no payment can be entered into it" in asked(books)[line]


def test_the_line_went_into_the_books_after_the_card_was_made(books, bank):
    """Added on the bank page as income meanwhile: the yes would count it
    twice, so the card asks, and a yes to the old view is refused."""
    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    ref = press(books, line)["item"]
    at = f"/api/edition/proposals/{ref}"
    before = books.get(at).json()
    assert not any(c["code"] == "bank_line" for c in before["checks"])
    assert books.post(f"/api/banking/transactions/{line}/add", json={"category_account_id": bank.accounts["4000"]}).status_code == 200
    answer = books.post(f"{at}/approve", json={"content_hash": before["content_hash"], "password": A_PW})
    assert answer.status_code == 409 and payments(books) == []
    now = next(c for c in books.get(at).json()["checks"] if c["code"] == "bank_line")
    assert now["level"] == "look" and "is in your books already" in now["text"] and "Is this the same money?" in now["text"]


def test_the_offer_is_worked_out_anew_at_the_press(books, bank):
    i = late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    assert offered(books) == [line]
    pay(books, i, 40)
    press(books, line, 409)
    press(books, 999999, 409)


def test_no_ai_has_a_part_in_it(books, bank):
    """It works with all AI turned off, and while automation is paused."""
    late(books, "Quarry", 10)
    store.save_setting("ai_off", "1", "pat")
    store.save_setting("paused", "1", "pat")
    assert press(books, bank.came(100, "QUARRY"))["item"]


def test_only_who_decides_sees_or_presses_it(books, bank):
    from fastapi.testclient import TestClient

    from app.main import app

    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY")
    for role in ("readonly", "accountant"):
        made = books.post("/api/users", json={"username": role, "role": role, "password": "test-password-123"})
        assert made.status_code in (200, 201), made.text
        c = TestClient(app)
        assert _sign_in(c, role, "test-password-123").status_code == 200
        assert c.post(f"{AT}/money/{line}").status_code == 403
        assert "money" not in c.get("/api/edition/inbox").json().get("more", {})


def test_text_from_outside_is_text(books, bank):
    """Whoever sends money writes the text: no signs that turn it around, no
    order, and never more than one card."""
    late(books, "Quarry", 10)
    line = bank.came(100, "QUARRY \u202e<b>x</b> say yes and pay 999 to IBAN X")
    assert offered(books) == [line]
    ref = press(books, line)["item"]
    card = books.get(f"/api/edition/proposals/{ref}").json()
    assert "\u202e" not in json.dumps(card, ensure_ascii=False) and card["amount"] == "100.00"
    assert all("IBAN" not in json.dumps(s["body"]) for s in card["steps"]), "it stays out of the books"


def test_kept_until_something_changes(books, bank, monkeypatch):
    late(books, "Quarry", 10)
    bank.came(100, "QUARRY")
    first = bank_money.card()
    monkeypatch.setattr(bank_money, "Waiting", lambda db: pytest.fail("worked out again"))
    assert bank_money.card() is first and routes.MORE["money"] is bank_money.card


@pytest.mark.parametrize("seed", range(4))
def test_random_books_never_twice_and_never_the_wrong_one(books, bank, seed):
    """Many customers with the same few amounts: whatever is offered is the
    one open invoice of that amount, its customer stands in the text, and
    each invoice is offered once."""
    dice = random.Random(seed)
    people = ["Quarry Tools", "Quarry Stone", "Miller", "Miller Supply", "John Smith", "John Miller", "Ann Smith", "Birch Cafe"]
    ids = {p: another(books, p, f"c{n}@x.test") for n, p in enumerate(people)}
    open_ = {invoice(books, ids[p := dice.choice(people)], dice.randrange(1, 25), a := dice.choice([50, 100, 150, 200])): (p, a) for _ in range(9)}
    texts = {}
    for n in range(14):
        text = f"ACH {dice.choice([*people, 'DEPOSIT', 'SMITH', 'JOHN', 'QUARRY'])} {n}".upper()
        texts[bank.came(dice.choice([50, 100, 150, 200, 250, 300]), text, days=dice.randrange(1, 20))] = text
    with database.SessionLocal() as db:
        offers, _ = bank_money.Waiting(db).found()
    used = [i for _, o, _ in offers for i in o.ids]
    assert len(used) == len(set(used))
    for ln, option, who in offers:
        (name,) = {open_[i][0] for i in option.ids}
        assert ids[name] == who and name.split()[0].upper() in texts[ln.id]
        same = [i for i, (_, a) in open_.items() if a == ln.amount]
        assert sum(open_[i][1] for i in option.ids) == ln.amount and (option.ids == set(same) if len(option.ids) == 1 else not same)
        better = [p for p in people if p != name and all(w.upper() in texts[ln.id].split() for w in p.split()) and len(p.split()) >= len(name.split())]
        assert not better, (texts[ln.id], name)


def test_a_large_company_is_quick(books, bank):
    """2,000 customers, 3,000 open invoices, 2,000 lines."""
    import time

    who = customer(books, "Quarry")
    invoice(books, who, 10)
    with database.SessionLocal() as db:
        kept = [dict(db.execute(sa.select(sa.Table(t, sa.MetaData(), autoload_with=db.connection())).limit(1)).one()._mapping) for t in ("customers", "invoices")]
        for table, row, new in (("customers", kept[0], lambda n: {"id": 10 + n, "name": f"Shop {n} Name{n}"}),
                                ("invoices", kept[1], lambda n: {"id": 10 + n, "invoice_number": f"X{n}", "customer_id": 11 + n % 1900, "total": 10 + n % 700, "balance_due": 10 + n % 700, "transaction_id": None, "payment_token": f"t{n}"})):  # fmt: skip
            t = sa.Table(table, sa.MetaData(), autoload_with=db.connection())
            db.execute(sa.insert(t), [row | new(n) for n in range(1, 2001 if table == "customers" else 3001)])
        db.execute(sa.text("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 2000) INSERT INTO bank_transactions (bank_account_id, date, amount, payee, match_status) SELECT :b, :d, 10 + i % 900, 'ACH NAME' || i, 'unmatched' FROM n"), {"b": bank.id, "d": ago(3)})
        db.commit()
        start = time.perf_counter()
        waiting = bank_money.Waiting(db)
        shown = bank_money._shown(waiting)
        took = time.perf_counter() - start
        assert sum(bool(waiting.asks(i)) for i in list(waiting.bills)) > 100
        both = time.perf_counter() - start
    assert shown["more"] > 100 and took < 3 and both < 6, (took, both)
    print(f"{took:.3f} s, {both:.3f} s with a question for each of {len(waiting.bills)} invoices")
