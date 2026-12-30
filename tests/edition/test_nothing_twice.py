# ruff: noqa: F811  (the fixtures come from schedule_books and wish_books)
"""One company from the bank's line to Month end: what the bank brought, what
was on paper, what a schedule billed and what a person typed are the same
money seen twice. After each step the trial balance is read: nothing twice."""

from datetime import timedelta
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from app.edition import cards, month as m, proposals, reminders, schedules, statements, store
from tests.edition import papers_fake as paper
from tests.edition.schedule_books import books, choose, inbox, ledger, served, smtp, sql  # noqa: F401  (fixtures)
from tests.edition.statement_books import reading
from tests.edition.test_bank_money import Bank, ago, approve, asked, balance, more, number, offered, press
from tests.edition.test_new_schedule import DONE, wants
from tests.edition.test_reminders import TODAY, customer, invoice, late, letter, rules, run, why_left  # noqa: F401
from tests.edition.wish_books import helper  # noqa: F401  (a fixture)

DAY = TODAY.isoformat()


class Year:
    """The books, and what each account moved by since they were last read."""

    def __init__(self, client):
        self.client, self.was = client, {}
        self.was = self.now()

    def now(self) -> dict:
        report = self.client.get("/api/reports/trial-balance", params={"start_date": ago(400).isoformat(), "end_date": (TODAY + timedelta(days=60)).isoformat(), "basis": "accrual"})
        assert report.status_code == 200, report.text
        out = {r["account_number"]: D(str(r["net_balance"])).quantize(D("0.01")) for r in report.json()["items"]}
        assert sum(out.values()) == 0, "it balances"
        return out

    def moved(self) -> dict:
        was, self.was = self.was, self.now()
        return {k: v for k in sorted({*was, *self.was}) if (v := self.was.get(k, D(0)) - was.get(k, D(0)))}


@pytest.fixture
def bank(books):
    return Bank(books)


@pytest.fixture
def year(books):
    return Year(books)


def item(client, ref):
    return client.get(f"/api/edition/proposals/{ref}").json()


def why(one, code=None) -> list:
    return [c["text"] for c in one["checks"] if c["level"] != "ok" and code in (None, c["code"])]


def line_of(bank, i):
    bt = bank.line(i)
    return bt.match_status, bt.transaction_id


def made(client, ref):
    return next(i for s in item(client, ref)["steps"] for t, i in s["records"] if t == "transactions")


def vendor(client, name, category):
    answer = client.post("/api/vendors", json={"name": name, "default_expense_account_id": category})
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


# -- a customer's payment ------------------------------------------------------


def test_a_payment_made_from_its_bank_line_takes_the_line_with_it(books, bank, year):
    i = late(books, "Quarry Stone", 40, amount=1250)
    assert year.moved() == {"1100": D(1250), "4000": D(-1250)}
    line = bank.came(1250, "ACH CREDIT QUARRY STONE", days=5)
    assert letter(books, i)["picked"] is False and offered(books) == [line]
    ref = press(books, line)["item"]
    assert year.moved() == {}, "a press enters nothing"
    assert offered(books) == [] and line not in asked(books)
    done = approve(books, ref)
    assert done["state"] == "applied"
    assert line_of(bank, line) == ("auto", made(books, ref))
    assert year.moved() == {"1000": D(1250), "1100": D(-1250)}
    assert [e["data"]["line"] for e in item(books, ref)["history"] if e["event"] == "bank_line"] == [f"{cards.day(ago(5))}, ACH CREDIT QUARRY STONE"]
    # nothing is asked about it any more, anywhere
    assert more(books)["n"] == 0 and books.get("/api/edition/reminders").json()["letters"] == []
    assert "money" not in books.get("/api/edition/inbox").json()["more"]
    press(books, line, status=409)
    # taken back, the line waits again and the invoice is open: it can be made once more
    assert books.post(f"/api/edition/proposals/{ref}/undo").json()["state"] == "undone"
    assert line_of(bank, line) == ("unmatched", None) and balance(books, i) == 1250
    assert year.moved() == {"1000": D(-1250), "1100": D(1250)}
    assert offered(books) == [line]
    ref = press(books, line)["item"]
    assert approve(books, ref)["state"] == "applied" and line_of(bank, line) == ("auto", made(books, ref))
    assert year.moved() == {"1000": D(1250), "1100": D(-1250)}


def test_it_is_the_very_line_it_was_made_from(books, bank, year):
    """Two lines of one day and amount, neither with the customer's name, one
    with the number of the invoice: the matching alone could not tell them."""
    i = late(books, "Quarry Stone", 40, amount=1250)
    ours = bank.came(1250, f"DEPOSIT INV {number(books, i)}", days=5)
    other = bank.came(1250, "COUNTER DEPOSIT", days=5)
    assert offered(books) == [ours] and other in asked(books)
    year.moved()
    ref = press(books, ours)["item"]
    assert approve(books, ref)["state"] == "applied"
    assert line_of(bank, ours) == ("auto", made(books, ref)) and line_of(bank, other) == ("unmatched", None)
    assert year.moved() == {"1000": D(1250), "1100": D(-1250)}


def test_another_day_or_amount_leaves_the_line_alone(books, bank):
    """The card is the person's to change: then it is not that line's money
    any more, and the line waits as before."""
    late(books, "Quarry Stone", 40, amount=1250)
    line = bank.came(1250, "ACH CREDIT QUARRY STONE", days=5)
    ref = press(books, line)["item"]
    one = item(books, ref)
    changed = books.post(f"/api/edition/proposals/{ref}/change", json={"content_hash": one["content_hash"], "fields": {"1.body.amount": "1200.00", "1.body.allocations.0.amount": "1200.00"}})
    assert changed.status_code == 200, changed.text
    assert approve(books, ref)["state"] == "applied" and line_of(bank, line) == ("unmatched", None)


# -- papers --------------------------------------------------------------------


@pytest.fixture
def papers(books, bank, monkeypatch):
    paper.use(monkeypatch)
    fuel = books.post("/api/accounts", json={"name": "Fuel", "account_number": "6961", "account_type": "expense"}).json()["id"]
    vendor(books, "Shell", fuel)
    return Bank(books, "Business Card", "2990", account_type="liability", detail_type="credit_card", bank_kind="credit_card")


def said_on(day, total="42.50", word="Unleaded", ending="0008"):
    return paper.pdf(["SHELL", day, f"{word}   {total}", f"Total   {total}", f"Visa ending {ending}"])


def test_a_receipt_after_its_statement(books, bank, papers, year):
    """The line came with a feed or a statement first. Waiting there, it is
    found. Entered from there, the receipt asks, and is not a second one."""
    waits = bank.came(-42.50, "SHELL OIL 0044", days=3)
    seen = paper.read(books, said_on(ago(4).isoformat()))
    one = item(books, seen["item"]["ref"])
    assert not [c for c in one["checks"] if c["level"] == "stop"]
    assert approve(books, one["ref"])["state"] == "applied"
    assert line_of(bank, waits) == ("auto", made(books, one["ref"]))
    assert year.moved() == {"1000": D("-42.50"), "6961": D("42.50")}
    # the other way: somebody added the line from the bank page before the paper came
    fuel = next(a["id"] for a in books.get("/api/accounts").json() if a["account_number"] == "6961")
    added = bank.came(-31, "SHELL OIL 0044", days=8)
    assert books.post(f"/api/banking/transactions/{added}/add", json={"category_account_id": fuel}).status_code == 200
    year.moved()
    late_one = item(books, paper.read(books, said_on(ago(9).isoformat(), "31.00"))["item"]["ref"])
    assert late_one["state"] == "needs_you" and any("$31.00" in t for t in why(late_one, "same_amount")), late_one["checks"]
    assert year.moved() == {}


def test_a_receipt_after_the_yes_to_its_statement(books, bank, papers, year):
    """The statement itself, dropped first: its yes enters what has a
    category, and the receipt that turns up later is the same purchase."""
    fuel = next(a["id"] for a in books.get("/api/accounts").json() if a["account_number"] == "6961")
    at = ago(4).isoformat()
    ref = statements.propose("PAPER1", reading([(at, "-42.50", "SHELL OIL 0044")], last4="0008", days=(ago(20), ago(1))), None, "pat")
    seen = books.get(f"/api/edition/statements/{ref}").json()
    said = books.post(f"/api/edition/statements/{ref}/lines", json={"content_hash": seen["content_hash"], "changes": [{"n": 1, "account_id": fuel}]})
    assert said.status_code == 200, said.text
    assert approve(books, ref)["state"] == "applied"
    assert year.moved() == {"1000": D("-42.50"), "6961": D("42.50")}
    late_one = item(books, paper.read(books, said_on(at))["item"]["ref"])
    assert late_one["state"] == "needs_you" and why(late_one, "same_amount"), late_one["checks"]
    assert year.moved() == {}


def test_money_back_on_a_card_and_its_line(books, bank, papers, year):
    bought = paper.read(books, said_on(ago(12).isoformat(), "80.00", ending="0013"))
    assert approve(books, bought["item"]["ref"])["state"] == "applied"
    assert year.moved() == {"2990": D(-80), "6961": D(80)}
    came = papers.came(30, "SHELL OIL REFUND", days=1)
    seen = paper.read(books, paper.pdf(["SHELL", "REFUND", ago(2).isoformat(), "Total   30.00", "Visa ending 0013"]))
    one = item(books, seen["item"]["ref"])
    assert one["kind"] == "money_back" and one["state"] == "needs_you" and "so it comes off Fuel again" in why(one, "money_back")[0]
    done = approve(books, one["ref"])
    assert done["state"] == "applied" and line_of(papers, came) == ("auto", made(books, one["ref"]))
    assert year.moved() == {"2990": D(30), "6961": D(-30)}
    assert not any(a["line"] == came for a in more(books)["asks"]), "a shop's money back is no customer's payment"


# -- a recurring invoice from the box, to the end of the month -----------------


def from_the_box(books, helper, name="Miller", first=DAY):
    helper.asked = []
    helper.plays([wants(customer=name, first_date=first, text="Hosting")], DONE)
    said = books.post("/api/edition/ask", json={"question": f"Invoice {name} $500 for hosting every month from now on"})
    assert said.status_code == 200, said.text
    (shown,) = said.json()["cards"]
    return shown


def due_again(rid, days_ago=0):
    """The schedule stands at this day: a month has gone by."""
    sql("UPDATE recurring_invoices SET next_due = :d WHERE id = :i", d=ago(days_ago).isoformat(), i=rid)


def invoices(rid=None):
    if rid is None:
        return sql("SELECT id, total FROM invoices WHERE status != 'VOID' ORDER BY id")
    return sql("SELECT id, total FROM invoices WHERE recurring_invoice_id = :r AND status != 'VOID' ORDER BY id", r=rid)


def left(client, month) -> set:
    """What Month end still asks for."""
    return {i["key"] for i in client.get(f"/api/edition/month/{month}").json()["items"] if i["state"] != "done"}


def test_a_year_with_miller(books, bank, helper, smtp, year):
    miller = customer(books, "Miller")
    shown = from_the_box(books, helper)
    assert shown["title"] == "New recurring invoice: Miller, $500.00 every month"
    assert year.moved() == {}
    assert approve(books, shown["ref"])["state"] == "applied"
    [(rid,)] = sql("SELECT id FROM recurring_invoices")
    assert year.moved() == {} and smtp.mail == [], "the yes to it bills nobody"
    assert "due" not in books.get("/api/edition/inbox").json()["more"], "it has a choice from the start: it asks"

    # billed by hand meanwhile: the form asks first, and the card says it
    asks = books.get("/api/edition/schedules/same", params={"customer_id": miller, "amount": "500"}).json()["text"]
    assert asks == f"Miller has a recurring invoice of $500.00, next on {cards.day(TODAY)}. Do you want both?"
    by_hand = invoice(books, miller, 0, amount=500)
    assert year.moved() == {"1100": D(500), "4000": D(-500)}
    sql("UPDATE invoices SET date = :d WHERE id = :i", d=DAY, i=by_hand)
    schedules.run()
    (waits,) = inbox(books)
    assert waits["state"] == "needs_you" and number(books, by_hand) in waits["reason"], waits["reason"]
    assert year.moved() == {} and invoices() == [(by_hand, 500)]
    skipped = books.post(f"/api/edition/schedules/{rid}/skip", json={"occurrence": DAY})
    assert skipped.status_code == 200, skipped.text
    assert inbox(books) == []

    # the next month, on "send without asking": the same meeting stops it again
    choose(books, rid, "auto", max_amount="600")
    due_again(rid)
    schedules.run()
    (waits,) = inbox(books)
    assert waits["state"] == "needs_you" and invoices(rid) == [] and smtp.mail == []
    assert year.moved() == {}
    skipped = books.post(f"/api/edition/schedules/{rid}/skip", json={"occurrence": DAY})
    assert skipped.status_code == 200, skipped.text

    # the one after it, with nothing in the way, goes out by itself, once
    sql("UPDATE invoices SET date = :d, due_date = :u WHERE id = :i", d=ago(31).isoformat(), u=ago(1).isoformat(), i=by_hand)
    due_again(rid)
    schedules.run()
    schedules.run()
    assert inbox(books) == [] and [r["state"] for r in ledger()] == ["sent"] and len(smtp.mail) == 1
    [(own, total)] = invoices(rid)
    assert total == 500 and year.moved() == {"1100": D(500), "4000": D(-500)}
    assert books.get("/api/edition/inbox").json()["more"]["went_out"]["count"] == 1
    # an email that went out today is no reason for a reminder tomorrow
    sql("UPDATE invoices SET date = :d, due_date = :u WHERE id = :i", d=ago(40).isoformat(), u=ago(10).isoformat(), i=own)
    reminders._last.clear()
    assert "by email" in why_left(books, own)
    sql("UPDATE email_log SET sent_at = :d", d=f"{ago(40).isoformat()} 10:00:00")
    sql("UPDATE invoices SET due_date = :u WHERE id = :i", u=(TODAY + timedelta(days=9)).isoformat(), i=by_hand)
    reminders._last.clear()
    assert letter(books, own)["picked"] is True

    # their payment lies in the bank's lines: no reminder, not from upstream's run either
    line = bank.came(500, "ZELLE FROM MILLER", days=1)
    assert "bank_lines" in left(books, m.of(ago(1)))
    reminders._last.clear()
    shown = letter(books, own)
    assert shown["picked"] is False and "came into Checking" in shown["why"]
    out = run(books)
    assert out["sent"] == 0 and len(smtp.mail) == 1, out
    # two invoices of that amount are open: whose it pays is the person's to say
    assert offered(books) == [] and "are open for this amount" in asked(books)[line]
    assert year.moved() == {}
    assert books.post(f"/api/invoices/{by_hand}/void").status_code == 200
    assert year.moved() == {"1100": D(-500), "4000": D(500)}
    assert offered(books) == [line]
    ref = press(books, line)["item"]
    assert approve(books, ref)["state"] == "applied" and line_of(bank, line) == ("auto", made(books, ref))
    assert year.moved() == {"1000": D(500), "1100": D(-500)} and balance(books, own) == 0
    assert books.get("/api/edition/reminders").json()["letters"] == []

    # Month end after all of it: nothing of this is said to count twice, and nothing waits
    for month in {m.of(TODAY), m.of(ago(1)), m.of(ago(40))}:
        second_look = books.get(f"/api/edition/month/{month}/unusual").json()["rows"]
        assert not [r for r in second_look if r["key"].startswith(("income:", "twice:", "not_billed:"))], second_look
        assert not {"bank_lines", "not_sent"} & left(books, month), left(books, month)
    total = year.now()
    assert {k: v for k, v in total.items() if v} == {"1000": D(500), "4000": D(-500)}


def test_a_schedule_from_the_box_hears_of_a_new_tax_rate(books, helper):
    """Its first choice was made by the yes to its card, not on the page: the
    company's rate of that day is written down all the same."""
    assert books.put("/api/settings", json={"default_tax_rate": "8"}).status_code == 200
    customer(books, "Miller")
    assert approve(books, from_the_box(books, helper)["ref"])["state"] == "applied"
    [(rid, bills)] = sql("SELECT id, tax_rate FROM recurring_invoices")
    with store.read() as c:
        assert [D(r) for (r,) in c.execute(sa.select(store.schedule_rules.c.company_rate))] == [D("0.08")] and D(str(bills)) == D("0.08")
    schedules.run()
    (first,) = inbox(books)
    assert not why(item(books, first["ref"]), "tax_rate"), "its own rate is the company's"
    assert books.put("/api/settings", json={"default_tax_rate": "9.5"}).status_code == 200
    now = proposals.look_again(first["ref"])
    assert why(now, "tax_rate") == ["Your sales tax rate is 9.5% now. This schedule still bills 8%. Change the schedule, or save its choice again to keep 8%."]


def test_a_rate_that_was_said_for_this_customer_is_its_own(books, helper):
    """The company's rate of the day is kept beside it, so that nothing is
    asked when the company's changes."""
    assert books.put("/api/settings", json={"default_tax_rate": "8"}).status_code == 200
    who = customer(books, "Miller")
    steps = [{"method": "POST", "template": "/api/recurring", "path": "/api/recurring", "query": [], "body": {
        "customer_id": who, "frequency": "monthly", "start_date": DAY, "tax_rate": 0.05, "lines": [{"description": "Hosting", "quantity": 1, "rate": 500}]}}]
    ref, _ = proposals.save(steps, origin="ai", proposer="AI assistant (Claude Code)")
    assert approve(books, ref)["state"] == "applied"
    with store.read() as c:
        assert [D(r) for (r,) in c.execute(sa.select(store.schedule_rules.c.company_rate))] == [D("0.08")]
    schedules.run()
    (first,) = inbox(books)
    assert books.put("/api/settings", json={"default_tax_rate": "9.5"}).status_code == 200
    assert why(proposals.look_again(first["ref"]), "tax_rate") == []
