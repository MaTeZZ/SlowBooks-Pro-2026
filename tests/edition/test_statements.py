"""A bank statement into the books: every line once, whatever came first, and
nothing a person did not see."""

import json
import random
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.edition import policy, proposals, statements, store
from app.edition.reading import statement as paper
from app.models.banking import BankTransaction
from app.models.transactions import Transaction
from tests.edition.statement_books import Books, reading


@pytest.fixture
def books(client, seed_accounts, db_session):
    return Books(client, db_session)


def fates(seen) -> list:
    return [(ln["fate"], ln["how"]) for ln in seen["lines"]]


FUEL = "HARBOR FUEL 114 PORTLAND ME"
SEPTEMBER = (("2026-09-02", "-42.50", FUEL), ("2026-09-02", "-42.50", FUEL), ("2026-09-05", "1200.00", "ACH CREDIT PINE STREET DENTAL"), ("2026-09-15", "-12.00", "MONTHLY SERVICE FEE"))


def rules_for_all(books):
    for name, pattern, account in (("Fuel", "harbor fuel", 0), ("Fee", "service fee", 1), ("Dental", "pine street", 2), ("Bank", "acme bank", 1)):
        books.post("/api/bank-rules", name=name, pattern=pattern, account_id=books.spend[account])


# -- the plain way -------------------------------------------------------------


def test_from_the_paper_to_the_books_and_back(books):
    books.spent("2026-09-03", "310.00", "Landlord")
    before = books.balance()
    ref = books.statement(*SEPTEMBER, ("2026-09-05", "-310.00", "CHECK 1052", "1052"))
    seen = books.see(ref)
    assert seen["state"] == "needs_you" and seen["account"]["name"] == "Checking" and books.page() == []
    assert fates(seen) == [("ask", "no_category")] * 4 + [("there", "match")]
    seen = books.say(ref, {"n": 1, "account_id": books.spend[1]}, {"n": 2, "account_id": books.spend[1]}, {"n": 3, "account_id": books.ids["4000"]})
    assert "3 to enter, 1 needs you" in seen["title"] and books.page() == []

    done = books.yes(ref)
    assert done["state"] == "applied" and done["reason"] == "1 line waits on your bank page."
    assert Counter(ln["match_status"] for ln in books.page()) == {"added": 3, "auto": 1, "unmatched": 1}
    assert books.balance() == before - 85 + 1200
    seen = books.see(ref)
    assert seen["reconcile"] == {"account_id": books.bank, "statement_date": "2026-09-30", "statement_balance": "1793.00"}
    assert [ln.get("done") for ln in seen["lines"]] == ["applied"] * 3 + [None, None]

    assert seen["can_undo"] and books.undo(ref)["state"] == "undone"
    assert books.balance() == before and {ln["match_status"] for ln in books.page()} == {"excluded"}
    assert books.client.post(f"/api/edition/proposals/{ref}/undo").status_code == 409


def test_what_the_card_says_is_what_the_app_does(books, db_session):
    """300 lines of every sort, with words a stranger chose: entries near and
    far, two that could both be it, checks, rules, lines there already."""
    rng = random.Random(3)
    books.post("/api/bank-rules", name="Fuel", pattern="harbor fuel", account_id=books.spend[0], amount_direction="out")
    odd = ["\u2028", "\x85", "\r\n", '"', ",", "\u200b", "\ufeff", "é", "=SUM(A1)", "\x00", "\t", "\u202e", "'", "\ud83d\ude00"]
    rows, there = [], []
    for n in range(300):
        on, amount = date(2026, 9, 1) + timedelta(days=rng.randint(0, 29)), D(rng.randint(100, 60000)) / 100
        kind = rng.choice(["fuel", "book", "book two", "check", "plain", "plain", "there"])
        words = {"fuel": FUEL, "check": f"CHECK {2000 + n}"}.get(kind, f"SHOP {n}{rng.choice(odd)}x{rng.choice(odd)}")
        rows.append((str(on), f"-{amount}", words, str(2000 + n) if kind == "check" else None))
        for k in range({"book": 1, "check": 1, "book two": 2}.get(kind, 0)):
            near = str(on + timedelta(days=rng.randint(-7, 7)))
            number = {"reference": str(2000 + n + rng.choice([0, 0, 1]))} if kind == "check" else {}
            answer = books.client.post("/api/expenses", params={"allow_duplicate_check_number": "true"}, json={
                "date": near, "expense_account_id": books.spend[1], "paid_from_account_id": books.bank, "amount": str(amount), "payee": f"P {n} {k}", **number})  # fmt: skip
            assert answer.status_code == 201, answer.text
        if kind == "there":
            there.append(rows[-1])
    first = books.statement(*there)
    books.yes(first)

    ref = books.statement(*rows)
    seen = books.see(ref)
    assert len(seen["lines"]) == 300 and Counter(ln["fate"] for ln in seen["lines"])["there"] > 80
    before = {ln["id"] for ln in books.page()}
    ledger = db_session.query(Transaction).count()
    said = json.loads(statements._row(ref).data)["fates"]
    assert books.yes(ref)["state"] == "applied"

    db_session.expire_all()
    new = {b.import_id: b for b in db_session.query(BankTransaction) if b.id not in before}
    assert len(new) == sum("import_id" in f for f in said.values())
    became = {"match": "auto", "rule": "added"}
    for fate in said.values():
        if "import_id" in fate:
            line = new[fate["import_id"]]
            assert line.match_status == became.get(fate["how"], "unmatched"), fate
            assert fate["how"] != "match" or line.transaction_id == fate["entry_id"]
    # every entry it made is one the card announced
    assert db_session.query(Transaction).count() - ledger == sum(f["fate"] == "post" for f in said.values())


# -- never twice ---------------------------------------------------------------


def _by_feed(books):
    """As a feed says it: the day of the purchase, and names of its own."""
    books.feed(("2026-09-01", "-42.50", "Harbor Fuel"), ("2026-09-02", "-42.50", "Harbor Fuel"), ("2026-09-06", "1200.00", "Pine Street Dental"), ("2026-09-15", "-12.00", "Acme Bank"))


def _by_the_banks_csv(books):
    text = "Date,Description,Amount\n09/02/2026,HARBOR FUEL,-42.50\n09/02/2026,HARBOR FUEL,-42.50\n09/06/2026,PINE STREET DENTAL,1200.00\n09/15/2026,ACME BANK CHARGE,-12.00\n"
    answer = books.client.post(f"/api/bank-import/import-csv/{books.checking}", files={"file": ("bank.csv", text.encode(), "text/csv")})
    assert answer.status_code == 200 and answer.json()["total"] == 4, answer.text


def _by_ofx(books):
    books.feed(("2026-09-02", "-42.50", FUEL), ("2026-09-02", "-42.50", FUEL), ("2026-09-04", "1200.00", "PINE STREET"), ("2026-09-15", "-12.00", "MONTHLY SERVICE FEE"), source="ofx")


def _by_hand(books):
    books.spent("2026-09-01", "42.50", "Harbor Fuel")
    books.spent("2026-09-02", "42.50", "Harbor Fuel")
    books.spent("2026-09-14", "12.00", "The bank")
    data = {"account_id": books.bank, "date": "2026-09-05", "amount": "1200.00", "payee": "Pine Street", "category_account_id": books.ids["4000"]}
    books.post("/api/banking/transactions", **data)


def _by_statement(books):
    ref = books.statement(*SEPTEMBER)
    if any(ln["fate"] in ("post", "list", "ask") for ln in books.see(ref)["lines"]):
        assert books.yes(ref)["state"] == "applied"
    return ref


def _add_all(books):
    """Everything on the bank page with a category goes into the books, the
    way a person empties it with one click."""
    books.post(f"/api/banking/accounts/{books.checking}/feed/add-all")


@pytest.mark.parametrize("first", [_by_feed, _by_the_banks_csv, _by_ofx, _by_hand, _by_statement], ids=lambda f: f.__name__)
def test_never_twice_when_the_statement_comes_second(books, first):
    rules_for_all(books)
    first(books)
    _add_all(books)
    ref = books.statement(*SEPTEMBER)
    seen = books.see(ref)
    assert {ln["fate"] for ln in seen["lines"]} == {"there"}, fates(seen)
    if any(ln["how"] == "match" for ln in seen["lines"]):
        assert books.yes(ref)["state"] == "applied"  # the entries are ticked, nothing is entered
    else:
        assert seen["checks"][-1]["code"] == "nothing"
        assert books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen["content_hash"]}).status_code == 409
    _add_all(books)
    assert books.balance() == D("1103.00")


@pytest.mark.parametrize("second", [_by_feed, _by_the_banks_csv, _by_ofx, _by_statement], ids=lambda f: f.__name__)
def test_never_twice_when_the_statement_comes_first(books, second):
    rules_for_all(books)
    _by_statement(books)
    assert books.balance() == D("1103.00")
    for _ in range(2):  # a feed brings the same days again and again
        second(books)
        _add_all(books)
        assert books.client.post(f"/api/banking/accounts/{books.checking}/feed/auto-match").status_code == 200
        _add_all(books)
        assert books.balance() == D("1103.00")


def test_a_second_real_payment_is_no_copy(books):
    """One like it was set aside already, so this one is another payment: on
    the feed after the statement, and on the statement after the feed."""
    rules_for_all(books)
    books.yes(books.statement(("2026-09-02", "-42.50", FUEL)))
    books.feed(("2026-09-01", "-42.50", "Harbor Fuel"))
    assert [ln["match_status"] for ln in books.page() if ln["import_source"] == "simplefin"] == ["in_books"]
    books.feed(("2026-09-03", "-42.50", "Harbor Fuel"))
    assert sorted(ln["match_status"] for ln in books.page() if ln["import_source"] == "simplefin") == ["in_books", "unmatched"]
    books.feed(("2026-08-20", "-9.00", "Harbor Fuel"), ("2026-08-21", "-9.00", "Harbor Fuel"))
    ref = books.statement(*[("2026-08-21", "-9.00", FUEL)] * 3, days=(date(2026, 8, 1), date(2026, 8, 31)))
    assert Counter(ln["fate"] for ln in books.see(ref)["lines"]) == {"there": 2, "post": 1}


def test_a_feed_line_the_statement_need_not_hold(books):
    """Without balances nothing says that the statement was read whole, and a
    day after it says nothing at all: another name is then another payment."""
    lost = reading(SEPTEMBER)
    lost.closing = None
    books.yes(statements.propose("LOST", lost, None, "admin"))
    books.feed(("2026-09-15", "-12.00", "Blue Kettle Cafe"), ("2026-10-03", "1200.00", "Oak & Elm"))
    assert [ln["match_status"] for ln in books.page() if ln["import_source"] == "simplefin"] == ["unmatched"] * 2


def test_a_statement_without_its_days(books):
    """Between its first line and its last it still holds every line."""
    _by_the_banks_csv(books)
    account = reading(SEPTEMBER, days=(None, None))
    seen = books.see(statements.propose("DAYS", account, None, "admin"))
    assert fates(seen) == [("there", "near")] * 4 and "period" in [c["code"] for c in seen["checks"]]


def test_a_line_that_may_be_the_feeds_is_asked_about(books):
    """Alike in amount only, and more than one could be it: nothing goes in
    before a person has said."""
    books.feed(("2026-09-20", "-12.00", "Blue Kettle Cafe"))
    ref = books.statement(("2026-09-18", "-12.00", "MONTHLY FEE"), ("2026-09-22", "-12.00", "CITY PARKING"))
    seen = books.see(ref)
    assert fates(seen) == [("ask", "near"), ("ask", "no_category")] and seen["lines"][0]["question"]
    assert "Blue Kettle Cafe" in seen["lines"][0]["why"]
    refused = books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen["content_hash"]})
    assert refused.status_code == 409 and "answer" in refused.json()["detail"]
    assert fates(books.say(ref, {"n": 1, "decision": "same"}))[0] == ("there", "near")
    seen = books.say(ref, {"n": 1, "decision": "other", "account_id": books.spend[0]})
    assert fates(seen)[0] == ("post", "person")
    assert fates(seen)[1] == ("there", "near"), "then the feed's line can only be the other one"
    assert books.yes(ref)["state"] == "applied" and len(books.page()) == 2


def test_one_that_can_only_be_the_feeds_line_is_not_asked_about(books):
    """The statement holds every line of its days, so a line of the feed has
    to be on it, whatever the feed calls it."""
    books.feed(("2026-09-14", "-12.00", "Acme Bank"))
    ref = books.statement(*SEPTEMBER)
    assert fates(books.see(ref))[3] == ("there", "near")
    books.say(ref, opening="999.00")  # its sums do not agree any more: nothing says it is complete
    assert fates(books.see(ref))[3] == ("ask", "near")


@pytest.mark.parametrize("there", ["entry", "two entries", "bill", "invoice", "deposit", "inbox"])
def test_what_the_books_may_have_is_asked_first(books, there):
    """A rule knows the category. Entered with it, a paid bill or a check
    written weeks ago would be in the books twice."""
    rules_for_all(books)
    line = ("2026-09-20", "-42.50", FUEL)
    if there == "entry":
        books.spent("2026-09-02", "42.50", "Harbor Fuel")
    elif there == "two entries":
        books.spent("2026-09-19", "42.50", "One")
        books.spent("2026-09-21", "42.50", "Two")
    elif there == "bill":
        vendor = books.post("/api/vendors", name="Harbor Fuel Co")["id"]
        books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "42.50"}])
    elif there in ("invoice", "deposit"):
        line = ("2026-09-20", "1200.00", "PINE STREET DENTAL")
        customer = books.post("/api/customers", name="Pine Street")["id"]
        if there == "invoice":
            books.post("/api/invoices", customer_id=customer, date="2026-09-01", tax_rate=0, lines=[{"description": "Work", "quantity": 1, "rate": "1200.00"}])
        else:
            books.post("/api/payments", customer_id=customer, date="2026-09-18", amount="1200.00")
    else:
        body = {"date": "2026-09-19", "expense_account_id": books.spend[0], "paid_from_account_id": books.bank, "amount": "42.50", "payee": "Harbor"}
        proposals.save([{"method": "POST", "template": "/api/expenses", "path": "/api/expenses", "query": [], "body": body}], origin="document", proposer="x")
    before, ref = books.balance(), books.statement(line)
    seen = books.see(ref)
    assert fates(seen) == [("ask", "double")] and seen["lines"][0]["question"], seen["lines"][0]
    books.yes(ref)
    assert books.balance() == before and [ln["match_status"] for ln in books.page()] == ["unmatched"]
    books.undo(ref)

    ref = books.statement(line)
    seen = books.say(ref, {"n": 1, "decision": "same"})
    known = there == "entry"  # of two entries nobody knows which one was meant
    assert fates(seen) == [("there", "match") if known else ("list", "chosen")]
    assert ("more than one it could be" in seen["lines"][0]["why"]) == (there == "two entries")
    books.yes(ref)
    assert books.balance() == before and [ln["match_status"] for ln in books.page()] == ["manual" if known else "unmatched"]
    books.undo(ref)

    ref = books.statement(line)
    assert fates(books.say(ref, {"n": 1, "decision": "other"})) == [("post", "rule")]
    assert books.yes(ref)["state"] == "applied" and books.balance() == before + D(line[1])


def test_two_statements_never_share_a_line(books):
    """The bank put each line on one of them: a coffee on August 31 and one on
    September 2 are two. One that reads the same to the letter cannot go on the
    bank page twice, and that is said."""
    rules_for_all(books)
    august = date(2026, 8, 1), date(2026, 8, 31)
    books.yes(books.statement(("2026-08-31", "-4.50", FUEL), days=august))
    ref = books.statement(("2026-09-02", "-4.50", FUEL), opening="995.50")
    assert fates(books.see(ref)) == [("post", "rule")]
    seen = books.see(books.statement(("2026-08-31", "-4.50", FUEL), ("2026-09-02", "-4.50", FUEL), opening="995.50"))
    assert fates(seen) == [("there", "on_page"), ("post", "rule")]
    assert "1 line reads exactly like one of an earlier statement" in next(c["text"] for c in seen["checks"] if c["code"] == "earlier")


def test_a_match_that_is_none(books):
    """The app matches by amount and day alone. A person who knows better says
    "another payment", and both are in the books."""
    rules_for_all(books)
    books.spent("2026-09-03", "42.50", "A lamp")
    ref = books.statement(("2026-09-02", "-42.50", FUEL))
    assert fates(books.see(ref)) == [("there", "match")]
    assert fates(books.say(ref, {"n": 1, "decision": "other"})) == [("post", "rule")]
    assert books.yes(ref)["state"] == "applied" and books.balance() == D("-85.00")
    assert [ln["match_status"] for ln in books.page()] == ["added"]
    assert books.undo(ref)["state"] == "undone" and books.balance() == D("-42.50")


def test_another_payment_of_the_same_day_and_amount(books):
    """The app sets the second one aside by itself, as in the books already."""
    books.feed(("2026-09-20", "-12.00", "Blue Kettle Cafe"))
    books.post(f"/api/banking/transactions/{books.page()[0]['id']}/add", category_account_id=books.spend[0])
    ref = books.statement(("2026-09-20", "-12.00", "MONTHLY FEE"), ("2026-09-22", "-12.00", "CITY PARKING"))
    assert fates(books.see(ref))[0] == ("ask", "near")
    seen = books.say(ref, {"n": 1, "decision": "other", "account_id": books.spend[1]})
    assert fates(seen) == [("post", "person"), ("there", "near")]
    done = books.yes(ref)
    assert done["state"] == "applied" and done["reason"] is None and books.balance() == D("-24.00")


def test_one_entry_is_one_lines(books):
    books.spent("2026-09-10", "12.00", "The bank")
    books.spent("2026-09-12", "12.00", "The bank")
    ref = books.statement(("2026-09-11", "-12.00", "FEE ONE"), ("2026-09-11", "-12.00", "FEE TWO"))
    assert fates(books.see(ref)) == [("ask", "double")] * 2, "each is a day away from both"
    assert fates(books.say(ref, {"n": 1, "decision": "same"}, {"n": 2, "decision": "same"})) == [("there", "match")] * 2
    books.yes(ref)
    assert books.balance() == D("-24.00") and [ln["match_status"] for ln in books.page()] == ["manual"] * 2


def test_what_the_opening_balance_counts_is_not_entered_again(books):
    rules_for_all(books)
    savings = books.post("/api/accounts", account_number="1005", name="Savings", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
    held = books.post("/api/banking/accounts", name="Savings", account_id=savings, last_four="8890", opening_balance="957.50", opening_date="2026-09-10")
    rows = ("2026-09-02", "-42.50", FUEL), ("2026-09-20", "-42.50", FUEL)
    ref = books.statement(*rows, last4="8890")
    assert fates(books.see(ref)) == [("there", "opening"), ("post", "rule")]
    books.yes(ref)
    assert books.balance(savings) == D("915.00") and len(books.page(held["id"])) == 1
    assert fates(books.say(books.statement(*rows, last4="8890", opening="999.00"), {"n": 1, "decision": "other"}))[0][0] == "post"


def test_a_balance_entered_from_this_very_statement_counts_no_line(books):
    rules_for_all(books)
    savings = books.post("/api/accounts", account_number="1005", name="Savings", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
    books.post("/api/banking/accounts", name="Savings", account_id=savings, last_four="8890", opening_balance="1000.00", opening_date="2026-09-02")
    ref = books.statement(("2026-09-02", "-42.50", FUEL), last4="8890")
    assert fates(books.see(ref)) == [("post", "rule")]


def test_the_same_statement_again_after_an_undo(books):
    """The bank page has no way to take a line off, so undo sets them aside.
    The next try has them back; what a person set aside stays so."""
    rules_for_all(books)
    books.spent("2026-09-14", "12.00", "The bank")
    ref = books.statement(*SEPTEMBER)
    books.yes(ref)
    books.undo(ref)
    before = books.balance()
    again = books.statement(*SEPTEMBER)
    assert again != ref and fates(books.see(again)) == [("post", "rule")] * 3 + [("there", "match")]
    assert books.yes(again)["reason"] is None
    assert books.balance() == before - 85 + 1200
    assert Counter(ln["match_status"] for ln in books.page()) == {"added": 3, "manual": 1}
    books.undo(again)
    assert books.balance() == before

    other = books.statement(("2026-09-28", "-7.00", "CITY PARKING"))
    books.yes(other)
    line = next(ln for ln in books.page() if ln["match_status"] == "unmatched")
    books.post(f"/api/banking/transactions/{line['id']}/exclude")
    third = books.statement(("2026-09-28", "-7.00", "CITY PARKING"), opening="5.00")
    assert fates(books.see(third)) == [("there", "set_aside")]
    assert fates(books.say(third, {"n": 1, "decision": "other", "account_id": books.spend[0]})) == [("post", "person")]
    assert books.yes(third)["state"] == "applied" and next(ln for ln in books.page() if ln["id"] == line["id"])["match_status"] == "added"


def test_what_changed_since_the_look_is_looked_at_again(books):
    """The feed came in between: the yes was to something else."""
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    shown = books.see(ref)["content_hash"]
    _by_feed(books)
    refused = books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": shown})
    assert refused.status_code == 409 and books.balance() == 0
    assert {ln["fate"] for ln in books.see(ref)["lines"]} == {"there"}


def test_an_entry_made_in_the_last_moment(books, monkeypatch):
    """Entered by hand while the lines go in: that line stays on the bank page."""
    rules_for_all(books)
    ref, real = books.statement(*SEPTEMBER), statements.at_last

    def late(ref_, step):
        if not late.done:
            late.done = True
            books.spent("2026-09-14", "12.00", "The bank")
        return real(ref_, step)

    late.done = False
    monkeypatch.setattr(statements, "at_last", late)
    done = books.yes(ref)
    assert done["state"] == "applied" and "1 line waits on your bank page. 1 line could not be entered: Your books have an entry for $12.00" in done["reason"]
    assert books.balance() == D("1103.00")


# -- a line at a time ----------------------------------------------------------


def test_one_refused_line_does_not_stop_the_others(books, monkeypatch):
    rules_for_all(books)
    ref, real = books.statement(*SEPTEMBER), statements.at_last

    def wrong(ref_, step):
        ready, why = real(ref_, step)
        if step["path"].endswith("/line-2/add"):
            ready["body"] = {"category_account_id": 99999}
        return ready, why

    monkeypatch.setattr(statements, "at_last", wrong)
    done = books.yes(ref)
    assert [s["state"] for s in done["steps"]] == ["applied", "applied", "refused", "applied", "applied"]
    assert done["state"] == "applied" and "Category account not found" in done["reason"]
    assert books.balance() == D("1145.50") and proposals.can_undo(proposals.get(ref))


def test_signed_out_in_the_middle_goes_on_later(books, monkeypatch):
    """That is no word on one line: the item waits, and the next yes does the
    rest without entering anything a second time."""
    rules_for_all(books)
    from app.edition import replay

    ref, real = books.statement(*SEPTEMBER), replay.send

    async def once(request, step, mark, jar, on_answer, closing=False):
        if step["path"].endswith("/add") and len(once.sent) == 2:
            answer = replay.Answer(401, [], b'{"detail": "Not signed in"}')
            await on_answer(answer)
            return answer
        once.sent.append(step["path"])
        return await real(request, step, mark, jar, on_answer, closing)

    once.sent = []
    monkeypatch.setattr(replay, "send", once)
    item = books.yes(ref)
    assert item["state"] == "failed" and "Done as far as step 2 of 5" in item["reason"]
    assert books.client.post(f"/api/edition/statements/{ref}/lines", json={"content_hash": books.see(ref)["content_hash"], "remove": [1]}).status_code == 409
    monkeypatch.setattr(replay, "send", real)
    assert books.yes(ref)["state"] == "applied" and books.balance() == D("1103.00")


def test_an_import_that_took_nothing_is_no_success(books, monkeypatch):
    """The app answers 200 and says inside that it could not read the file."""
    rules_for_all(books)
    ref, real = books.statement(*SEPTEMBER), proposals.replay._body

    def torn(value):
        return real({**value, "_file": {"name": "x.csv", "text": "Date\n"}} if value and "_file" in value else value)

    monkeypatch.setattr(proposals.replay, "_body", torn)
    item = books.yes(ref)
    assert item["state"] == "failed" and "No transactions could be read" in item["reason"]
    assert [s["state"] for s in item["steps"]] == ["failed"] + ["waiting"] * 4
    monkeypatch.undo()
    assert books.yes(ref)["state"] == "applied" and books.balance() == D("1103.00")


def test_a_begun_statement_can_be_put_away_or_taken_back(books, monkeypatch):
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    monkeypatch.setattr(statements, "at_last", lambda ref_, step: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        books.yes(ref)
    monkeypatch.undo()
    item = books.client.get(f"/api/edition/proposals/{ref}").json()
    assert item["state"] == "failed" and item["can_undo"]
    assert books.client.post(f"/api/edition/proposals/{ref}/reject", json={"content_hash": item["content_hash"]}).status_code == 200
    assert proposals.get(ref)["reason"] == statements.WHAT_STAYS
    assert books.undo(ref)["state"] == "undone" and {ln["match_status"] for ln in books.page()} == {"excluded"}


def test_a_closed_month_only_goes_to_the_bank_page(books):
    rules_for_all(books)
    assert books.client.put("/api/settings", json={"closing_date": "2026-09-05"}).status_code == 200
    ref = books.statement(*SEPTEMBER)
    assert fates(books.see(ref)) == [("list", "closed")] * 3 + [("post", "rule")]
    assert books.yes(ref)["reason"] == "3 lines wait on your bank page." and books.balance() == D("-12.00")


def test_nothing_proved_enters_nothing(books):
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER, opening="1000.00")
    lost = reading(SEPTEMBER)
    lost.closing = None
    ref = statements.propose("OTHER", lost, None, "admin")
    seen = books.see(ref)
    assert {ln["fate"] for ln in seen["lines"]} == {"list"} and seen["reason"].startswith("The opening or the closing balance was not found")
    seen = books.say(ref, closing="2103.00")  # typed in from the paper
    assert {ln["fate"] for ln in seen["lines"]} == {"post"}
    books.say(ref, closing="2103.10")
    refused = books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": books.see(ref)["content_hash"]})
    assert refused.status_code == 409 and "$0.10 of money in is missing" in refused.json()["detail"]


def test_what_somebody_else_read_is_not_entered_by_itself(books):
    """An amount an AI read and nobody found on the page."""
    rules_for_all(books)
    account = reading(SEPTEMBER)
    account.lines[0].doubt = "This amount could not be found on the page."
    ref = statements.propose("AI", account, None, "admin")
    assert fates(books.see(ref))[0] == ("ask", "doubt")
    assert fates(books.say(ref, {"n": 1, "amount": "-42.50"}))[0] == ("post", "rule")


# -- where a category comes from -----------------------------------------------


def test_the_last_entries_for_a_name_say_the_category(books):
    vendor = books.post("/api/vendors", name="Riverbend Hardware")["id"]
    old = ("2026-07-03", "-88.10", "DEBIT CARD PURCHASE RIVERBEND HARDWARE #22 PORTLAND ME"), ("2026-07-09", "-55.00", "LUMEN PHONE CO AUTOPAY 0709"), ("2026-07-19", "-55.00", "LUMEN PHONE CO AUTOPAY 0719"), ("2026-07-20", "-20.00", "CHECK 1031", "1031")
    july = date(2026, 7, 1), date(2026, 7, 31)
    ref = books.statement(*old, days=july)
    a, b, c = books.spend[:3]
    books.say(ref, {"n": 1, "account_id": a, "vendor_id": vendor}, {"n": 2, "account_id": b}, {"n": 3, "account_id": c}, {"n": 4, "account_id": a})
    books.yes(ref)
    ref = books.statement(
        ("2026-09-03", "-31.00", "RIVERBEND HARDWARE #19 REF 99821"), ("2026-09-09", "-55.00", "LUMEN PHONE CO AUTOPAY 0909"),
        ("2026-09-12", "-20.00", "CHECK 1060", "1060"), ("2026-09-13", "31.00", "RIVERBEND HARDWARE #22"),
    )  # fmt: skip
    seen = books.see(ref)
    # one account for the name; two different ones; a check says nobody's name; money the other way
    assert fates(seen) == [("post", "history")] + [("ask", "no_category")] * 3
    assert seen["lines"][0]["account_id"] == a and seen["lines"][0]["vendor"] == "Riverbend Hardware"
    books.yes(ref)
    entry = next(ln for ln in books.page() if ln["match_status"] == "added" and ln["date"] == "2026-09-03")
    assert books.db.get(Transaction, entry["transaction_id"]).vendor_id == vendor


def test_a_payment_between_own_accounts(books):
    """The checking line names the card: an idea, never entered by itself. The
    card's own statement then finds the transfer there."""
    ref = books.statement(("2026-09-10", "-900.00", "BIRCHWOOD CARD ONLINE PMT 5521"))
    line = books.see(ref)["lines"][0]
    assert line["fate"] == "ask" and line["idea"] == {"account_id": books.card_ledger, "account": line["idea"]["account"]} and "Business Card" in line["why"]
    books.say(ref, {"n": 1, "account_id": books.card_ledger})
    books.yes(ref)
    card = books.statement(("2026-09-12", "900.00", "ONLINE PAYMENT THANK YOU"), ("2026-09-13", "-20.00", "BLUE KETTLE CAFE"), last4="5521", card=True, opening="900.00")
    seen = books.say(card, {"n": 2, "account_id": books.spend[0]})
    assert fates(seen) == [("there", "match"), ("post", "person")] and seen["account"]["closing"] == "20.00"
    books.yes(card)
    assert books.balance() == D("-900.00") and abs(books.balance(books.card_ledger)) == D("880.00")
    # the transfer is void on both sides, and the card's line stays set aside with its own undo
    assert books.undo(card)["state"] == "undone" and books.undo(ref)["state"] == "undone"
    assert books.balance() == 0 and books.balance(books.card_ledger) == 0


def test_always_do_this(books):
    ref = books.statement(("2026-09-02", "-70.00", "SQ *JOES TRUCK WASH 0902"), ("2026-09-09", "-70.00", "SQ *JOES TRUCK WASH 0909"), ("2026-09-11", "-500.00", "ZELLE TO DANA REED"))
    at = f"/api/edition/statements/{ref}/always"
    assert books.client.post(at, json={"n": 1}).status_code == 422, "nobody chose a category yet"
    books.say(ref, {"n": 1, "account_id": books.spend[0]}, {"n": 3, "account_id": books.spend[1]})
    made = books.client.post(at, json={"n": 1}).json()
    assert made["rule"]["pattern"] == "joes truck" and "JOES TRUCK" in made["sentence"]
    assert fates(books.see(ref)) == [("post", "person"), ("post", "rule"), ("post", "person")]
    no = books.client.post(at, json={"n": 3}).json()
    assert no["no"] and "who it was" in no["sentence"]
    assert books.client.post(at, json={"n": 1}).json()["no"], "the rule is there already"
    assert len(books.client.get("/api/bank-rules").json()) == 1


def test_no_rule_that_an_earlier_entry_speaks_against(books):
    first = books.statement(("2026-08-02", "-70.00", "RIVERBEND HARDWARE #1"), days=(date(2026, 8, 1), date(2026, 8, 31)))
    books.say(first, {"n": 1, "account_id": books.spend[0]})
    books.yes(first)
    ref = books.statement(("2026-09-02", "-71.00", "RIVERBEND HARDWARE #1"))
    books.say(ref, {"n": 1, "account_id": books.spend[1]})
    assert books.client.post(f"/api/edition/statements/{ref}/always", json={"n": 1}).json()["no"]
    books.say(ref, {"n": 1, "account_id": books.spend[0]})
    assert "1 line you entered before" in books.client.post(f"/api/edition/statements/{ref}/always", json={"n": 1}).json()["sentence"]


# -- a person's word on it -----------------------------------------------------


def test_lines_put_right_by_hand(books):
    """Whatever is changed, the statement's sums are asked again."""
    account = reading(SEPTEMBER)
    account.lines[1].amount = account.lines[1].printed = D("-24.50")
    ref = statements.propose("WRONG", account, None, "admin")
    seen = books.see(ref)
    assert seen["checks"][1]["code"] == "sum" and seen["checks"][1]["level"] == "stop"
    seen = books.say(ref, {"n": 2, "amount": "-42.50", "payee": "Harbor Fuel", "date": "2026-09-03"})
    assert not [c for c in seen["checks"] if c["level"] == "stop"]
    assert seen["lines"][1]["was"] == {"date": "2026-09-02", "payee": FUEL, "amount": "-24.50"}
    seen = books.say(ref, {"n": 2, "date": None, "payee": None}, remove=[4])
    assert seen["lines"][1]["date"] == "2026-09-02" and [r["n"] for r in seen["removed"]] == [4]
    assert seen["checks"][1]["level"] == "stop"
    seen = books.say(ref, add=[{"date": "2026-09-15", "payee": "Fee\u2028 of the bank", "amount": "-12.00"}])
    assert [ln["n"] for ln in seen["lines"]] == [1, 2, 3, 5] and seen["lines"][3]["added"]
    assert not [c for c in seen["checks"] if c["level"] == "stop"]
    seen = books.say(ref, {"n": 4, "removed": None}, remove=[5])
    assert [ln["n"] for ln in seen["lines"]] == [1, 2, 3, 4] and seen["removed"] == []
    for wrong in ({"n": 9}, {"n": 1, "account_id": 9999}, {"n": 1, "account_id": books.bank}, {"n": 1, "vendor_id": 77}, {"n": 1, "date": "soon"}, {"n": 1, "amount": "0"}, {"n": 1, "amount": "1.005"}, {"n": 1, "decision": "maybe"}):
        books.say(ref, wrong, ok=422)
    assert books.client.post(f"/api/edition/statements/{ref}/lines", json={"content_hash": "0" * 64, "remove": [1]}).status_code == 409
    assert books.yes(ref)["state"] == "applied"


def test_an_account_nobody_knows_is_asked_for(books):
    ref = books.statement(*SEPTEMBER, last4="0932")
    seen = books.see(ref)
    assert seen["checks"][0]["code"] == "which_account" and seen["account"]["bank_account_id"] is None
    assert books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen["content_hash"]}).status_code == 409
    chosen = books.client.post(f"/api/edition/statements/{ref}/account", json={"bank_account_id": books.checking}).json()
    assert ("stop", "account") in [(c["level"], c["code"]) for c in chosen["checks"]], "its digits say another account"
    assert books.client.post(f"/api/edition/statements/{ref}/account", json={"bank_account_id": 999}).status_code == 422
    unknown = books.statement(*SEPTEMBER, last4=None)
    chosen = books.client.post(f"/api/edition/statements/{unknown}/account", json={"bank_account_id": books.checking}).json()
    assert [c["code"] for c in chosen["checks"] if c["level"] == "look"] == ["account", "same_days"] and books.yes(unknown)["state"] == "applied"


def test_a_card_statement_is_stopped_on_a_bank_account(books):
    account = reading([("2026-09-13", "-20.00", "BLUE KETTLE CAFE")], last4=None, card=True, opening="10.00")
    ref = statements.propose("CARD", account, books.checking, "admin")
    assert ("stop", "kind") in [(c["level"], c["code"]) for c in books.see(ref)["checks"]]
    seen = books.client.post(f"/api/edition/statements/{ref}/account", json={"bank_account_id": books.card}).json()
    assert not [c for c in seen["checks"] if c["level"] == "stop"] and seen["lines"][0]["amount"] == "-20.00"


def test_next_to_the_other_statements(books):
    """The same reading makes one item. A month that is missing is said."""
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    assert books.statement(*SEPTEMBER) == ref and statements.of_document("PAPER1") == [ref]
    other = books.statement(*SEPTEMBER[:3])
    assert "same_days" in [c["code"] for c in books.see(other)["checks"]]
    books.yes(ref)
    october = date(2026, 10, 1), date(2026, 10, 31)
    fits = books.statement(("2026-10-02", "-1.00", FUEL), days=october, opening="2103.00")
    assert "gap" not in [c["code"] for c in books.see(fits)["checks"]]
    gap = books.statement(("2026-10-02", "-1.00", FUEL), days=october, opening="1900.00")
    assert "gap" in [c["code"] for c in books.see(gap)["checks"]]


# -- taken back ----------------------------------------------------------------


def test_undo_leaves_what_a_person_did_since(books):
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER, ("2026-09-20", "-5.00", "CITY PARKING"))
    books.yes(ref)
    by_hand = next(ln for ln in books.page() if ln["match_status"] == "unmatched")
    books.post(f"/api/banking/transactions/{by_hand['id']}/add", category_account_id=books.spend[0])
    item = books.undo(ref)
    assert item["state"] == "applied" and "1 line stays. It was entered or changed on the bank page since." in item["reason"]
    assert books.balance() == D("-5.00")


def test_undo_with_a_reconciled_line(books):
    """What the app refuses stays, and is said; the other lines go."""
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    books.yes(ref)
    begun = books.post("/api/banking/reconciliations", account_id=books.bank, statement_date="2026-09-02", statement_balance="-85.00")
    books.post(f"/api/banking/reconciliations/{begun['id']}/complete")
    item = books.undo(ref)
    assert item["state"] == "applied" and "2 lines stay" in item["reason"] and "reconciliation" in item["reason"]
    assert books.balance() == D("-85.00")
    assert Counter(ln["match_status"] for ln in books.page()) == {"added": 2, "excluded": 2}


def test_undo_leaves_the_tick_a_person_had_set(books):
    """A match ticks the entry as cleared, and taking it back unticks it, also
    when it was ticked before."""
    from app.models.transactions import TransactionLine

    ticks = lambda: sorted(bool(ln.cleared) for ln in books.db.query(TransactionLine).filter(TransactionLine.account_id == books.bank))  # noqa: E731
    first = books.spent("2026-09-14", "12.00", "The bank")
    books.spent("2026-09-20", "7.00", "Parking")
    line = books.db.query(TransactionLine).filter(TransactionLine.account_id == books.bank, TransactionLine.transaction_id == first["id"]).one()
    books.post(f"/api/banking/registers/{books.bank}/lines/{line.id}/cleared", cleared=True)
    ref = books.statement(SEPTEMBER[3], ("2026-09-20", "-7.00", "CITY PARKING"))
    books.yes(ref)
    books.db.expire_all()
    assert ticks() == [True, True]
    books.undo(ref)
    books.db.expire_all()
    assert ticks() == [False, True]


# -- who may ---------------------------------------------------------------------


def test_no_ai_connection_and_no_token_gets_near_it(books, unauthed_client):
    ref = books.statement(*SEPTEMBER)
    looked = books.see(ref)["content_hash"]
    for label, role in (("AI assistant (x)", "bookkeeper"), ("Night job", "bookkeeper")):
        token = books.client.post("/api/tokens", json={"label": label, "role": role}).json()["token"]
        head = {"Authorization": f"Bearer {token}"}
        for path, body in (("", None), ("/lines", {"content_hash": looked, "remove": [1]}), ("/account", {"bank_account_id": books.card}), ("/always", {"n": 1})):
            at = f"/api/edition/statements/{ref}{path}"
            answer = unauthed_client.post(at, json=body, headers=head) if body else unauthed_client.get(at, headers=head)
            assert answer.status_code == 403, (label, path, answer.text)
        assert unauthed_client.get(f"/api/edition/proposals/{ref}", headers=head).status_code == 403
        assert unauthed_client.get("/api/edition/inbox", headers=head).json()["items"] == []
    assert not policy.may_read("/api/edition/statements/{ref}")
    assert all(policy.rule(method, path) is None for method, path in policy.OF_A_STATEMENT)
    head = {"Authorization": "Bearer " + books.client.post("/api/tokens", json={"label": "AI assistant (y)", "role": "bookkeeper"}).json()["token"]}
    sent = unauthed_client.post(f"/api/bank-import/import-csv/{books.checking}", files={"file": ("a.csv", b"Date,Description,Amount\n09/02/2026,X,-1\n")}, headers=head)
    assert sent.status_code == 403 and books.page() == []


def test_the_items_own_change_page_does_not_take_a_statement(books):
    ref = books.statement(*SEPTEMBER)
    item = books.client.get(f"/api/edition/proposals/{ref}").json()
    answer = books.client.post(f"/api/edition/proposals/{ref}/change", json={"content_hash": item["content_hash"], "fields": {}})
    assert answer.status_code == 409 and "on the statement itself" in answer.json()["detail"]


def test_a_paper_with_two_accounts_makes_two_items(books):
    from tests.edition import statement_pages as made

    pages, _ = made.two_accounts(random.Random(1))
    refs = statements.from_pages("TWO", pages, "admin")
    assert len(refs) == 2 == len({books.see(r)["account"]["last4"] for r in refs}) and statements.of_document("TWO") == refs
    assert statements.from_pages("TWO", pages, "admin") == refs, "read again after a stop in the middle"
    waiting = [ln for r in refs for ln in books.see(r)["lines"] if ln["how"] == "left_out"]
    assert len(waiting) == 1 and "not booked it yet" in waiting[0]["why"]
    with pytest.raises(proposals.Refused, match="too long"):
        statements.from_pages("LONG", pages * 61, "admin")


def test_what_an_ai_copied_off_the_pages(books):
    """page_ai.StatementPage: no more is believed than its sums and the page say."""
    from types import SimpleNamespace as NS

    rules_for_all(books)
    v = lambda value: NS(value=value, printed=str(value))  # noqa: E731
    line = lambda page, on, words, amount, balance, found="on_page": NS(n=1, page=page, y=50.0, date=v(date(2026, 9, on)), words=v(words), amount=amount and v(D(amount)), balance=balance and v(D(balance)), states={"date": "on_page", "words": "on_page", "amount": found})  # noqa: E731
    none = dict.fromkeys(("last4", "card", "start", "end", "opening", "closing"))
    pages = [
        NS(**{**none, "last4": v("4417"), "card": False, "start": v(date(2026, 9, 1)), "end": v(date(2026, 9, 30)), "opening": v(D("100"))}, lines=[line(1, 2, FUEL, "-42.50", "57.50"), line(1, 5, "MONTHLY SERVICE FEE", "-12.00", None, "near")]),
        NS(**{**none, "closing": v(D("245.50"))}, lines=[line(2, 6, "PINE STREET DENTAL", "200.00", "245.50")]),
    ]  # fmt: skip
    (ref,) = statements.from_ai("AI", pages, "admin")
    seen = books.see(ref)
    assert fates(seen) == [("post", "rule"), ("ask", "doubt"), ("post", "rule")] and "amount could not be found on the page" in seen["lines"][1]["why"]
    assert not [c for c in seen["checks"] if c["level"] == "stop"]
    pages[1].lines.append(line(2, 7, "CITY PARKING", None, None))
    pages[1].closing = v(D("240.50"))
    (ref,) = statements.from_ai("AI 2", pages, "admin")
    assert {"sum", "unread"} <= {c["code"] for c in books.see(ref)["checks"] if c["level"] != "ok"}


def test_an_older_company_file_gets_the_table(books):
    with store.write() as c:
        statements.table.drop(c)
        store._set(c, "schema", "3")
    ref = books.statement(*SEPTEMBER)
    assert books.see(ref)["state"] == "needs_you"


def test_the_reading_is_kept_as_it_was(books):
    """What a person puts right is beside it, and the whole goes through JSON."""
    account = reading(SEPTEMBER)
    ref = statements.propose("KEEP", account, None, "admin")
    books.say(ref, {"n": 1, "amount": "-1.00"})
    assert paper.Account.of(json.loads(statements._row(ref).data)["account"]) == account


# -- mistaken for another ------------------------------------------------------


def test_a_purchase_on_a_card_in_credit(books):
    """From the paper to the books: the purchase makes the credit smaller."""
    from tests.edition.test_statement_read import _between, _line, _page

    books.post("/api/bank-rules", name="Fuel", pattern="harbor fuel", account_id=books.spend[0])
    pages = _page(_between("$100.00 CR", "$40.00 CR", [(50, "PURCHASES")], _line("08/20", "HARBOR FUEL", "60.00")))
    (ref,) = statements.from_pages("CREDIT", pages, "admin")
    assert fates(books.see(ref)) == [("post", "rule")] and books.see(ref)["lines"][0]["amount"] == "-60.00"
    before = books.balance(books.card_ledger)
    books.yes(ref)
    spent = books.db.query(Transaction).order_by(Transaction.id.desc()).first()
    assert {ln.account_id: ln.debit - ln.credit for ln in spent.lines} == {books.spend[0]: D("60.00"), books.card_ledger: D("-60.00")}
    assert abs(books.balance(books.card_ledger) - before) == 60
    assert books.see(ref)["reconcile"]["statement_balance"] == "-40.00"
    # what a person types for a balance is what counts, whatever was printed beside it
    (ref,) = statements.from_pages("CREDIT 2", pages, "admin")
    assert books.say(ref, opening="90.00")["account"]["opening"] == "90.00"


def test_two_statements_that_share_a_day(books):
    """Both print the closing day. A purchase after it is on the second alone."""
    rules_for_all(books)
    books.yes(books.statement(("2026-09-15", "-4.50", FUEL), days=(date(2026, 8, 15), date(2026, 9, 15))))
    ref = books.statement(("2026-09-17", "-4.50", FUEL), ("2026-09-20", "-9.00", FUEL), opening="995.50", days=(date(2026, 9, 15), date(2026, 10, 15)))
    assert fates(books.see(ref)) == [("post", "rule")] * 2
    books.yes(ref)
    assert books.balance() == D("-18.00")


def test_the_same_month_read_again_in_other_words(books):
    """A photo after the file: the same day is the same line, another day asks."""
    rules_for_all(books)
    books.yes(books.statement(("2026-09-02", "-4.50", FUEL), ("2026-09-06", "-4.50", FUEL), ("2026-09-20", "-9.00", FUEL)))
    ref = books.statement(("2026-09-06", "-4.50", "HARBOR FUEL 1l4"), ("2026-09-21", "-9.00", "HARBOR FUEL 1l4"))
    seen = books.see(ref)
    assert fates(seen) == [("there", "near"), ("ask", "near")] and "Sep 6" in seen["lines"][0]["why"]


def test_undo_gives_the_feeds_own_lines_back(books):
    """They were set aside as in the books. Nothing is in the books any more,
    so they wait again, and the same statement once more finds them there."""
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    books.yes(ref)
    _by_feed(books)
    assert Counter(ln["match_status"] for ln in books.page()) == {"added": 4, "in_books": 4}
    undone = books.undo(ref)
    assert undone["state"] == "undone" and "Show excluded" in undone["reason"] and books.balance() == 0
    assert Counter((ln["match_status"], ln["import_source"]) for ln in books.page()) == {("excluded", "csv_generic"): 4, ("unmatched", "simplefin"): 4}
    again = books.statement(*SEPTEMBER)
    assert fates(books.see(again)) == [("there", "near")] * 4
    _add_all(books)
    assert books.balance() == D("1103.00")


def test_undo_gives_back_only_what_it_took_out(books):
    """A line that is reconciled stays in the books, and so its copy stays
    aside. One the feed calls something else on another day comes back too."""
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    books.yes(ref)
    books.feed(("2026-09-01", "-42.50", "Harbor Fuel"), ("2026-09-02", "-42.50", "Harbor Fuel"), ("2026-09-14", "-12.00", "Acme Bank"))
    begun = books.post("/api/banking/reconciliations", account_id=books.bank, statement_date="2026-09-02", statement_balance="-85.00")
    books.post(f"/api/banking/reconciliations/{begun['id']}/complete")
    assert books.undo(ref)["state"] == "applied"
    assert [(ln["payee"], ln["match_status"]) for ln in sorted(books.page(), key=lambda ln: ln["id"]) if ln["import_source"] == "simplefin"] == [("Harbor Fuel", "in_books")] * 2 + [("Acme Bank", "unmatched")]


def test_an_undo_that_stopped_gives_them_back_the_next_time(books, monkeypatch):
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER)
    books.yes(ref)
    _by_feed(books)
    from app.edition import replay

    real = replay.send

    async def stopped(request, step, *more, **kw):
        if step["path"].endswith("/restore"):
            raise RuntimeError
        return await real(request, step, *more, **kw)

    monkeypatch.setattr(replay, "send", stopped)
    with pytest.raises(RuntimeError):
        books.undo(ref)
    monkeypatch.undo()
    assert books.see(ref)["can_undo"] and books.undo(ref)["state"] == "undone"
    assert Counter(ln["match_status"] for ln in books.page()) == {"excluded": 4, "unmatched": 4}


@pytest.mark.parametrize("on, line, more", [
    ("2026-07-28", ("2026-09-03", "-450.00", "CHECK 1052", "1052"), {"reference": "001052"}),  # a check may take long
    ("2026-09-17", ("2026-09-10", "-450.00", FUEL), {}),  # typed in late, with the day of typing
])  # fmt: skip
def test_an_entry_of_another_day_is_asked_about(books, on, line, more):
    rules_for_all(books)
    entry = books.spent(on, "450.00", "Landlord", **more)
    ref = books.statement(line)
    seen = books.see(ref)
    assert fates(seen) == [("ask", "double")] and "Landlord" in seen["lines"][0]["why"]
    assert fates(books.say(ref, {"n": 1, "decision": "same"})) == [("there", "match")]
    assert books.yes(ref)["state"] == "applied" and books.balance() == D("-450.00")
    assert books.page()[0]["transaction_id"] == entry["id"]


def test_a_check_is_asked_about_by_its_number_first(books):
    """The rent of each month is the same amount."""
    books.spent("2026-07-28", "450.00", "July", reference="1052")
    books.spent("2026-08-28", "450.00", "August", reference="1060")
    assert "July" in books.see(books.statement(("2026-09-03", "-450.00", "CHECK 1052", "1052")))["lines"][0]["why"]


@pytest.mark.parametrize("rule", [True, False])
def test_a_deposit_of_several_payments_is_asked_about(books, rule):
    customer = books.post("/api/customers", name="Pine Street")["id"]
    for amount in ("100.00", "200.00"):
        books.post("/api/payments", customer_id=customer, date="2026-09-10", amount=amount)
    if rule:
        books.post("/api/bank-rules", name="Deposits", pattern="mobile deposit", account_id=books.ids["4000"])
    seen = books.see(books.statement(("2026-09-11", "300.00", "MOBILE DEPOSIT"), ("2026-09-12", "295.00", "MOBILE DEPOSIT"), ("2026-09-13", "300.01", "MOBILE DEPOSIT")))
    assert fates(seen) == [("ask", "double")] * 2 + [("post", "rule") if rule else ("ask", "no_category")]
    assert "2 customer payments, together $300.00, wait in Undeposited Funds" in seen["lines"][0]["why"]


def test_the_feeds_line_is_the_one_of_the_same_shop(books):
    """"CHECKCARD" is the bank's word, and no name two lines have in common."""
    rules_for_all(books)
    books.post("/api/bank-rules", name="Food", pattern="kettle", account_id=books.spend[1])
    books.feed(("2026-09-08", "-25.00", "CHECKCARD 0908 HARBOR FUEL"))
    _add_all(books)
    ref = books.statement(("2026-09-07", "-25.00", "CHECKCARD 0907 BLUE KETTLE CAFE"), ("2026-09-09", "-25.00", "CHECKCARD 0908 HARBOR FUEL"))
    assert fates(books.see(ref)) == [("post", "rule"), ("there", "near")]
    books.feed(("2026-09-20", "-31.00", "CITY OF AUSTIN"))
    assert fates(books.see(books.statement(("2026-09-21", "-31.00", "BANK OF OREGON"), ("2026-09-22", "-31.00", "ELM PARKING"))))[0] == ("ask", "near")


def test_names_that_begin_alike_are_not_one(books):
    books.feed(("2026-08-02", "-20.00", "NEW YORK TIMES DIGITAL"), ("2026-08-03", "-20.00", FUEL))
    for line in books.page():
        books.post(f"/api/banking/transactions/{line['id']}/add", category_account_id=books.spend[0])
    ref = books.statement(
        ("2026-09-02", "-310.00", "NEW YORK LIFE INSURANCE PREM"), ("2026-09-04", "-88.00", "CITY OF AUSTIN UTILITIES"), ("2026-09-06", "-15.00", "CITY OF DALLAS PARKING"),
        ("2026-09-07", "-31.00", "HARBOR FUEL 220 SALEM OR"), ("2026-09-08", "-21.00", "NEW YORK TIMES DIGITAL"), ("2026-09-09", "-5.00", "FIRST NATIONAL BANK"),
    )  # fmt: skip
    none = ("ask", "no_category")
    assert fates(books.see(ref)) == [none] * 3 + [("post", "history")] * 2 + [none]
    books.say(ref, {"n": 2, "account_id": books.spend[2]}, {"n": 6, "account_id": books.spend[2]})
    at = f"/api/edition/statements/{ref}/always"
    assert books.client.post(at, json={"n": 2}).json()["rule"]["pattern"] == "city of austin"
    assert fates(books.see(ref))[2] == none
    assert "who it was" in books.client.post(at, json={"n": 6}).json()["sentence"]


# -- left open -----------------------------------------------------------------


@pytest.mark.parametrize("word", [None, "same", "list"])
def test_a_line_left_open_is_not_entered_by_add_all(books, word):
    """The import gives it the category of a rule, and one press on the bank
    page enters whatever has one."""
    rules_for_all(books)
    vendor = books.post("/api/vendors", name="Harbor Fuel Co")["id"]
    books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "42.50"}])
    ref = books.statement(("2026-09-20", "-42.50", FUEL), ("2026-09-21", "-9.00", "CITY PARKING"))
    if word:
        assert 'gets the category of your rule "Fuel", and is not entered' in books.say(ref, {"n": 1, "decision": word})["lines"][0]["why"]
    assert books.see(ref)["does"] == ["2 lines only go to your bank page.", "1 of these gets the category of a rule there, and is not entered."] + ["To pay bill 7 of Harbor Fuel Co, press Match on its line there."] * (word == "same")
    books.yes(ref)
    books.feed(("2026-10-02", "-8.00", FUEL))
    said = books.client.post(f"/api/banking/accounts/{books.checking}/feed/add-all").json()
    assert said["added"] == 1 and books.balance() == D("-8.00")
    assert [(ln["amount"], ln["payee"]) for ln in said["skipped"]] == [("-42.50", FUEL)] and "left open" in said["skipped"][0]["reason"]
    # a category a person gives there is their word on it
    line = next(ln for ln in books.page() if ln["amount"] in (-42.5, "-42.50"))
    assert books.client.patch(f"/api/banking/transactions/{line['id']}", json={"category_account_id": books.spend[1]}).status_code == 200
    assert books.client.post(f"/api/banking/accounts/{books.checking}/feed/add-all").json()["added"] == 1


def test_what_is_doubted_is_said_without_a_rule_too(books):
    account = reading(SEPTEMBER)
    account.lines[0].doubt = "This line stands on the statement twice."
    seen = books.see(statements.propose("TWICE", account, None, "admin"))
    assert fates(seen)[0] == ("ask", "doubt") and "twice" in seen["lines"][0]["why"]


def test_how_much_of_a_paper_is_in_the_books(books):
    rules_for_all(books)
    ref = books.statement(*SEPTEMBER, ("2026-09-20", "-5.00", "CITY PARKING"), ("2026-09-21", "-6.00", "CITY PARKING"))
    assert statements.waiting("PAPER1") == (0, 0) == statements.waiting("NOBODY")
    books.yes(ref)
    assert statements.waiting("PAPER1") == (4, 2)
    line = next(ln for ln in books.page() if ln["match_status"] == "unmatched")
    books.post(f"/api/banking/transactions/{line['id']}/add", category_account_id=books.spend[0])
    assert statements.waiting("PAPER1") == (5, 1)
    other = books.statement(("2026-09-20", "-5.00", "CITY PARKING"), ("2026-09-21", "-6.00", "CITY PARKING"), ("2026-09-22", "-7.00", "ELM"))
    books.say(other, {"n": 3, "decision": "list"})
    books.yes(other)
    assert statements.waiting("PAPER2") == (1, 2), "what was there already counts as it stands there"


# -- the account ---------------------------------------------------------------


def test_the_first_statement_without_a_bank_account(client, seed_accounts, db_session):
    """It says what to add and where, and finds the account afterwards."""
    ref = statements.propose("FIRST", reading(SEPTEMBER, last4="0274"), None, "admin")
    see = lambda: client.get(f"/api/edition/statements/{ref}").json()  # noqa: E731
    first = see()["checks"][0]
    assert first["level"] == "stop" and first["text"] == "The account ending in 0274 is not on your Banking page yet. Add it there with these last four digits, then come back to this statement."
    assert first["links"] == [{"text": "Open Banking", "hash": "#/banking"}]
    ledger = {a["account_number"]: a["id"] for a in client.get("/api/accounts").json()}
    client.post("/api/banking/accounts", json={"name": "Old", "account_id": ledger["1000"], "last_four": "1111"})
    assert see()["checks"][0]["text"].startswith("No account on your Banking page ends in 0274. Choose the one")
    savings = client.post("/api/accounts", json={"account_number": "1005", "name": "Savings", "account_type": "asset", "detail_type": "bank", "bank_kind": "bank"}).json()["id"]
    made = client.post("/api/banking/accounts", json={"name": "Checking", "account_id": savings, "last_four": "0274"}).json()["id"]
    seen = see()
    assert seen["account"]["bank_account_id"] == made and not [c for c in seen["checks"] if c["level"] == "stop"]


def test_an_account_or_a_category_that_went_out_of_use(books):
    ref = books.statement(*SEPTEMBER)
    books.say(ref, {"n": 1, "account_id": books.spend[1]})
    assert books.client.put(f"/api/accounts/{books.spend[1]}", json={"is_active": False}).status_code == 200
    line = books.see(ref)["lines"][0]
    assert (line["fate"], line["how"]) == ("ask", "not_in_use") and "not in use any more" in line["why"]
    assert books.client.put(f"/api/banking/accounts/{books.checking}", json={"is_active": False}).status_code == 200
    seen = books.see(ref)
    assert seen["checks"][0]["code"] == "inactive" and seen["checks"][0]["text"].startswith("Checking is not in use any more") and seen["reason"] == seen["checks"][0]["text"]
    assert books.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": seen["content_hash"]}).status_code == 409
    assert books.checking not in [b["id"] for b in seen["banks"]]


# -- the closing check ---------------------------------------------------------


def _open_papers(books, kind):
    """Two of one amount: one for the line's own name, and somebody else's, newer."""
    for name in ("Maria Lopez", "Juan Ortiz"):
        if kind == "entry":
            books.spent("2026-09-04", "500.00", name)
        elif kind == "bill":
            vendor = books.post("/api/vendors", name=name)["id"]
            books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number=name, lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "500.00"}])
        else:
            customer = books.post("/api/customers", name=name)["id"]
            books.post("/api/invoices", customer_id=customer, date="2026-09-01", tax_rate=0, lines=[{"description": "Work", "quantity": 1, "rate": "500.00"}])


@pytest.mark.parametrize("kind", ["entry", "bill", "invoice"])
@pytest.mark.parametrize("name, other", [("Maria Lopez", "Juan Ortiz"), ("Juan Ortiz", "Maria Lopez")])
def test_all_of_one_amount_are_named_the_lines_own_first(books, kind, name, other):
    """A truthful "no" to somebody else's would enter this one a second time."""
    _open_papers(books, kind)
    line = ("2026-09-04", "500.00", f"ZELLE FROM {name.upper()}") if kind == "invoice" else ("2026-09-04", "-500.00", f"ZELLE TO {name.upper()}")
    ref = books.statement(line)
    said = books.see(ref)["lines"][0]
    assert said["question"] and 0 < said["why"].index(name) < said["why"].index(other), said["why"]
    if kind == "entry":
        books.say(ref, {"n": 1, "decision": "same"})
        books.yes(ref)
        held = next(t for t in books.client.get("/api/expenses").json() if name in str(t))
        assert books.balance() == D("-1000.00") and books.page()[0]["transaction_id"] == held["id"]


@pytest.mark.parametrize("kind", ["bill", "invoice"])
def test_a_yes_to_an_open_bill_or_invoice_says_that_it_stays_open(books, kind):
    """It said "It only goes to your bank page, as you chose", and the owner took the bill for paid."""
    _open_papers(books, kind)
    sign, press = ("", "Receive payment") if kind == "invoice" else ("-", "Pay bills")
    ref = books.statement(("2026-09-04", f"{sign}500.00", "ZELLE MARIA LOPEZ"), ("2026-09-20", f"{sign}12.00", "SOMETHING ELSE"))
    seen = books.say(ref, {"n": 1, "decision": "same"})
    line, said = seen["lines"][0], seen["does"]
    what = next(w for w in line["why"].split(". ") if "Maria" in w).removeprefix("You said that this pays ")
    assert line["to_do"] and f'It stays open until you press Match on this line on your bank page, and then "{press}".' in line["why"]
    assert what.startswith(kind) and f"To pay {what}, press Match on its line there." in said
    assert books.yes(ref)["reason"] == f"2 lines wait on your bank page. To pay {what}, press Match on its line there."
    assert books.see(ref)["lines"][0]["to_do"] and not books.see(ref)["lines"][1]["to_do"]
    assert not books.say(books.statement(("2026-10-04", "-77.00", "OTHER"), days=(date(2026, 10, 1), date(2026, 10, 31))), {"n": 1, "decision": "list"})["lines"][0]["to_do"]


def test_a_yes_that_could_mean_several_picks_none(books):
    """An entry and a bill, neither with the line's name."""
    books.spent("2026-09-04", "500.00", "One")
    vendor = books.post("/api/vendors", name="Two")["id"]
    books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "500.00"}])
    ref = books.statement(("2026-09-14", "-500.00", "CHECK 1071"))
    assert "Your books have 2 for this amount" in books.see(ref)["lines"][0]["why"]
    seen = books.say(ref, {"n": 1, "decision": "same"})
    assert fates(seen) == [("list", "chosen")] and "Nothing is matched to it until you press Match" in seen["lines"][0]["why"]


def test_a_no_to_the_bank_page_is_none_to_the_books(books):
    """Not the feed's payment to Juan; but the one to Maria typed in by hand."""
    books.post("/api/bank-rules", name="Helpers", pattern="maria", account_id=books.spend[1])
    books.feed(("2026-09-08", "-500.00", "Juan Ortiz"))
    books.post(f"/api/banking/transactions/{books.page()[0]['id']}/add", category_account_id=books.spend[1])
    books.spent("2026-09-06", "500.00", "Maria Lopez")
    ref = books.statement(("2026-09-07", "-500.00", "MARIA LOPEZ"), ("2026-09-11", "-500.00", "J O CONSTRUCTION"))
    assert fates(books.see(ref))[0] == ("ask", "near")
    assert fates(books.say(ref, {"n": 1, "decision": "other"})) == [("there", "match"), ("there", "near")]
    books.yes(ref)
    assert books.balance() == D("-1000.00")


def test_a_wrong_match_put_right_asks_about_the_right_one(books):
    """The app's match goes by amount and day alone. Nothing of the line's name
    is in it, and another line has it: so it is asked, and each has its own."""
    rules_for_all(books)
    books.spent("2026-09-17", "25.00", "City Water")
    books.spent("2026-09-01", "25.00", "Harbor Fuel")
    ref = books.statement(("2026-09-09", "-25.00", "CITY WATER DEPT"), ("2026-09-20", "-25.00", FUEL))
    seen = books.see(ref)
    assert fates(seen) == [("ask", "double")] * 2
    assert "City Water" in seen["lines"][0]["why"].split(";")[0] and "Harbor Fuel" in seen["lines"][1]["why"].split(";")[0]
    seen = books.say(ref, {"n": 1, "decision": "same"}, {"n": 2, "decision": "same"})
    assert fates(seen) == [("there", "match")] * 2
    assert seen["lines"][1]["why"] == "You said it is the entry of Sep 1, 2026 (Harbor Fuel)."
    done = books.yes(ref)
    assert done["state"] == "applied" and done["reason"] is None and books.balance() == D("-50.00")
    assert sorted(ln["match_status"] for ln in books.page()) == ["manual"] * 2
    assert books.undo(ref)["state"] == "undone" and books.balance() == D("-50.00")


@pytest.mark.parametrize("words", [FUEL, "BLUE KETTLE CAFE"])
def test_two_of_one_day_and_amount_one_typed_in(books, words):
    """The app's import sets the second aside, for the first one's match."""
    rules_for_all(books)
    books.spent("2026-09-10", "25.00", "Harbor Fuel")
    ref = books.statement(("2026-09-10", "-25.00", FUEL), ("2026-09-10", "-25.00", words))
    known = words == FUEL
    assert fates(books.see(ref)) == [("there", "match"), ("post", "rule") if known else ("ask", "no_category")]
    done = books.yes(ref)
    assert sorted(ln["match_status"] for ln in books.page()) == ["added" if known else "auto", "auto" if known else "unmatched"]
    assert books.balance() == D("-50.00" if known else "-25.00") and done["reason"] == (None if known else "1 line waits on your bank page.")


def test_a_balance_of_the_first_statement_dated_later(books):
    """The form fills in today. The balance counts what came before that
    statement, and nothing after it."""
    rules_for_all(books)
    savings = books.post("/api/accounts", account_number="1005", name="Savings", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
    books.post("/api/banking/accounts", name="Savings", account_id=savings, last_four="8890", opening_balance="1000.00", opening_date="2026-12-10")
    first = books.statement(("2026-11-01", "-100.00", FUEL), last4="8890", days=(date(2026, 11, 1), date(2026, 11, 30)))
    books.yes(first)
    ref = books.statement(("2026-12-05", "-50.00", FUEL), ("2026-12-15", "-12.00", FUEL), last4="8890", opening="900.00", days=(date(2026, 12, 1), date(2026, 12, 31)))
    assert fates(books.see(ref)) == [("post", "rule")] * 2
    books.yes(ref)
    assert books.balance(savings) == D("838.00")
    october = books.statement(("2026-10-05", "-30.00", FUEL), last4="8890", opening="1030.00", days=(date(2026, 10, 1), date(2026, 10, 31)))
    assert fates(books.see(october)) == [("there", "opening")]


def test_undone_twice_with_an_entry_of_ones_own(books):
    books.spent("2026-09-14", "25.00", "Harbor Fuel")
    for _ in range(3):
        ref = books.statement(("2026-09-15", "-25.00", FUEL))
        assert fates(books.see(ref)) == [("there", "match")]
        books.yes(ref)
        assert books.undo(ref)["state"] == "undone" and books.balance() == D("-25.00")


def test_another_shop_on_the_day_two_statements_share(books):
    rules_for_all(books)
    books.yes(books.statement(("2026-09-15", "-25.00", FUEL), days=(date(2026, 8, 15), date(2026, 9, 15))))
    ref = books.statement(("2026-09-15", "-25.00", "BLUE KETTLE CAFE"), opening="975.00", days=(date(2026, 9, 15), date(2026, 10, 15)))
    assert fates(books.see(ref)) == [("ask", "near")]


def test_how_it_was_paid_is_no_name(books):
    books.feed(("2026-09-08", "-500.00", "Zelle Juan Ortiz"))
    books.post(f"/api/banking/transactions/{books.page()[0]['id']}/add", category_account_id=books.spend[1])
    ref = books.statement(("2026-09-07", "-500.00", "ZELLE TO MARIA LOPEZ"), ("2026-09-08", "-500.00", "ZELLE TO JUAN ORTIZ"))
    assert fates(books.see(ref)) == [("ask", "no_category"), ("there", "near")]


SEP, OCT, NOV = ((date(2026, m, 1), date(2026, m, d)) for m, d in ((9, 30), (10, 31), (11, 30)))


def _add_line(books, category):
    """The line that waits on the bank page is added there."""
    line = next(ln for ln in books.page() if ln["match_status"] == "unmatched")
    books.post(f"/api/banking/transactions/{line['id']}/add", category_account_id=category)


@pytest.mark.parametrize("added", [True, False], ids=["added", "waiting"])
def test_a_feeds_line_the_day_before_the_statement_begins(books, added):
    """Bought on October 31, booked on November 1, under another name."""
    books.post("/api/bank-rules", name="Amazon", pattern="amzn", account_id=books.spend[1])
    books.feed(("2026-10-31", "-46.18", "Amazon"))
    if added:
        _add_line(books, books.spend[1])
    ref = books.statement(("2026-11-01", "-46.18", "AMZN MKTP US*2K4 WA"), ("2026-11-09", "-7.00", "AMZN DIGITAL"), days=NOV)
    seen = books.see(ref)
    assert fates(seen) == [("ask", "near"), ("post", "rule")] and "Oct 31, 2026, \"Amazon\"" in seen["lines"][0]["why"]
    assert fates(books.say(ref, {"n": 1, "decision": "same"}))[0] == ("there", "near")
    assert books.yes(ref)["state"] == "applied" and books.balance() == D("-53.18" if added else "-7.00")


def test_the_last_line_of_the_statement_before_is_not_asked_about(books):
    """What a statement brought stood on that one: only a feed's day can differ."""
    rules_for_all(books)
    books.yes(books.statement(("2026-10-31", "-4.50", FUEL), days=OCT))
    assert fates(books.see(books.statement(("2026-11-01", "-4.50", "MONTHLY SERVICE FEE"), opening="995.50", days=NOV))) == [("post", "rule")]


def test_a_match_that_may_be_anothers_is_asked(books):
    """Two helpers and one entry: the app gives it to the first line of that
    amount, and the other's payment would be entered a second time."""
    books.post("/api/bank-rules", name="Helpers", pattern="zelle to", account_id=books.spend[2])
    books.spent("2026-09-11", "500.00", "Juan Ortiz")
    ref = books.statement(("2026-09-11", "-500.00", "ZELLE TO MARIA LOPEZ"), ("2026-09-12", "-500.00", "ZELLE TO JUAN ORTIZ"))
    seen = books.see(ref)
    assert fates(seen) == [("ask", "double")] * 2 and "Juan Ortiz" in seen["lines"][0]["why"]
    seen = books.say(ref, {"n": 1, "decision": "other"}, {"n": 2, "decision": "same"})
    assert fates(seen) == [("post", "rule"), ("there", "match")]
    done = books.yes(ref)
    assert done["reason"] is None and books.balance() == D("-1000.00")
    assert [ln["match_status"] for ln in sorted(books.page(), key=lambda ln: ln["date"])] == ["added", "manual"]


def test_half_a_name_is_not_the_name(books):
    """Two shops that begin alike: the nearest entry is the other one's."""
    books.spent("2026-09-21", "25.00", "Northgate Hardware")
    books.spent("2026-09-29", "25.00", "Northgate Office Supply")
    ref = books.statement(("2026-09-14", "-25.00", "CHECKCARD 0912 NORTHGATE HARDWARE"), ("2026-09-18", "-25.00", "NORTHGATE OFFICE SUPPLY"))
    seen = books.see(ref)
    assert fates(seen) == [("ask", "double")] * 2 and "Office Supply" in seen["lines"][1]["why"].split(";")[0]
    books.say(ref, {"n": 1, "decision": "same"}, {"n": 2, "decision": "same"})
    assert books.yes(ref)["reason"] is None and books.balance() == D("-50.00")
    assert {ln["payee"][:9]: ln["match_status"] for ln in books.page()} == {"CHECKCARD": "manual", "NORTHGATE": "manual"}


def test_an_entry_of_which_another_line_has_the_whole_name(books):
    books.post("/api/bank-rules", name="Water", pattern="city water", account_id=books.spend[1])
    books.spent("2026-09-17", "88.10", "City Water")
    ref = books.statement(("2026-09-16", "-88.10", "POS PURCHASE CITY PARKING"), ("2026-09-20", "-88.10", "CITY WATER DEPT ONLINE PMT"))
    assert fates(books.see(ref)) == [("ask", "double")] * 2


def test_a_match_is_not_asked_about_when_nothing_else_is_meant(books):
    """A name of the bank's own, and next to it one of that amount whose entry
    has its name: only one entry is left. Nor one with its check's number."""
    books.spent("2026-09-14", "12.00", "The bank")
    books.spent("2026-09-17", "12.00", "City Parking")
    books.spent("2026-09-20", "60.00", "Elm Street Rentals", reference="1071")
    books.spent("2026-09-22", "60.00", "Lumen Phone")
    ref = books.statement(("2026-09-15", "-12.00", "MONTHLY SERVICE FEE"), ("2026-09-17", "-12.00", "CITY PARKING"), ("2026-09-22", "-60.00", "CHECK 1071", "1071"))
    assert fates(books.see(ref)) == [("there", "match")] * 3


def test_a_match_that_may_be_a_bills_is_asked(books):
    """A transfer typed in, and an open bill of that amount whose payment the line is."""
    vendor = books.post("/api/vendors", name="Stone Leasing")["id"]
    books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "250.00"}])
    books.post("/api/transfers", date="2026-09-15", from_account_id=books.bank, to_account_id=books.card_ledger, amount="250.00")
    said = books.see(books.statement(("2026-09-14", "-250.00", "ONLINE PMT STONE LEASING")))["lines"][0]
    assert said["question"] and said["why"].index("bill from Stone Leasing") < said["why"].index("Transfer")


def test_to_is_nobodys_name(books):
    books.post("/api/bank-rules", name="Maria", pattern="maria lopez", account_id=books.spend[2])
    books.feed(("2026-09-23", "-500.00", "Business Card"), ("2026-09-28", "-500.00", "Zelle to Maria Lopez"))
    ref = books.statement(("2026-09-23", "-500.00", "ONLINE TRANSFER TO CARD 5521"), ("2026-09-30", "-500.00", "ZELLE TO MARIA LOPEZ"))
    seen = books.see(ref)
    assert fates(seen) == [("there", "near")] * 2 and "Business Card" in seen["lines"][0]["why"] and "Maria" in seen["lines"][1]["why"]


def test_a_yes_to_a_bill_is_none_to_last_months_payment(books):
    """The rent of October is an open bill, November's was paid."""
    vendor, bills = books.post("/api/vendors", name="Elm Street Rentals")["id"], {}
    for m in (10, 11):
        bills[m] = books.post("/api/bills", vendor_id=vendor, date=f"2026-{m}-01", bill_number=f"R{m}", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "1200.00"}])["id"]
    books.post("/api/bill-payments", vendor_id=vendor, date="2026-11-02", amount="1200.00", pay_from_account_id=books.bank, allocations=[{"bill_id": bills[11], "amount": "1200.00"}])
    ref = books.statement(("2026-10-05", "-1200.00", "ACH DEBIT ELM STREET RENTALS"), days=OCT)
    seen = books.say(ref, {"n": 1, "decision": "same"})
    assert fates(seen) == [("list", "chosen")] and "more than one it could be" in seen["lines"][0]["why"]
    books.yes(ref)
    ref = books.statement(("2026-11-03", "-1200.00", "ACH DEBIT ELM STREET RENTALS"), days=NOV, opening="-200.00")
    assert fates(books.see(ref)) == [("there", "match")]


def test_a_waiting_payment_is_named_by_its_customer(books):
    for name in ("Oak Elm", "Alice Pine"):
        books.post("/api/payments", customer_id=books.post("/api/customers", name=name)["id"], date="2026-09-05", amount="300.00")
    said = books.see(books.statement(("2026-09-07", "300.00", "ZELLE FROM ALICE PINE")))["lines"][0]
    assert said["why"].index("from Alice Pine in Undeposited Funds") < said["why"].index("from Oak Elm")


def test_three_statements_at_once_and_a_balance_dated_today(books):
    """The list says of none of them that everything is there: the balance is
    the first one's, although that one still waits. Whichever is read first."""
    savings = books.post("/api/accounts", account_number="1005", name="Savings", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
    books.post("/api/banking/accounts", name="Savings", account_id=savings, last_four="8890", opening_balance="1000.00", opening_date="2026-12-26")
    refs = [books.statement((f"2026-{days[0]:%m}-12", paid, FUEL), last4="8890", opening=opening, days=days) for days, opening, paid in ((NOV, "850.00", "-30.00"), (OCT, "900.00", "-50.00"), (SEP, "1000.00", "-100.00"))]
    said = {i["ref"]: i["reason"] for i in books.client.get("/api/edition/inbox").json()["items"]}
    assert len(said) == 3 and not any("already" in reason for reason in said.values()), said
    assert [fates(books.see(ref)) for ref in refs] == [[("ask", "no_category")]] * 3


@pytest.mark.parametrize("second", ["the transfer", "a parking line"])
def test_what_waits_for_a_person_is_not_matched_by_the_next_statement(books, second):
    """"Yes, it is the bill's payment" left it on the bank page. The import of
    another month would give it any entry of that amount."""
    vendor = books.post("/api/vendors", name="Tallpine Insurance")["id"]
    books.post("/api/bills", vendor_id=vendor, date="2026-10-10", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "500.00"}])
    ref = books.statement(("2026-10-29", "-500.00", "ACH DEBIT TALLPINE INSURANCE"), days=OCT)
    books.say(ref, {"n": 1, "decision": "same"})
    books.yes(ref)
    books.post("/api/transfers", date="2026-11-01", from_account_id=books.bank, to_account_id=books.card_ledger, amount="500.00")
    transfer = second == "the transfer"
    ref = books.statement(("2026-11-02", "-500.00", "ONLINE TRANSFER TO CARD 5521") if transfer else ("2026-11-08", "-7.00", "PARKING"), days=NOV, opening="500.00")
    said = books.see(ref)["lines"][0]
    if transfer:
        assert said["how"] == "double" and said["why"].index("Transfer: Checking") < said["why"].index("Tallpine")
        books.say(ref, {"n": 1, "decision": "same"})
    done = books.yes(ref)
    assert done["state"] == "applied" and "could not" not in (done["reason"] or "")
    assert {ln["payee"][:9]: ln["match_status"] for ln in books.page()} == {"ACH DEBIT": "unmatched", "ONLINE TR" if transfer else "PARKING": "unmatched"}
    assert books.balance() == D("-500.00")


@pytest.mark.parametrize("name, words, status", [("Amazon", "AMAZON MKTPL", "unmatched"), ("Northgate Office", "NORTHGATE OFFICE SUPPLY", "in_books")])
def test_a_feeds_line_of_a_statements_last_days(books, name, words, status):
    """Bought on September 29, booked on October 1: it is not on September's
    statement, and must not go missing as a copy of what is."""
    books.post("/api/bank-rules", name="Office", pattern="northgate", account_id=books.spend[1])
    books.yes(books.statement(("2026-09-26", "-25.00", "NORTHGATE OFFICE SUPPLY"), days=SEP))
    books.feed(("2026-09-29", "-25.00", name))
    assert [ln["match_status"] for ln in books.page() if ln["import_source"] == "simplefin"] == [status]
    ref = books.statement(("2026-10-01", "-25.00", words), days=OCT, opening="975.00")
    assert fates(books.see(ref)) == [("ask", "near")]
    seen = books.say(ref, {"n": 1, "decision": "same"})
    if status == "in_books":  # then it was no copy, and comes back
        assert fates(seen) == [("list", "chosen")]
        assert books.yes(ref)["reason"] == "1 line waits on your bank page."
    else:
        assert fates(seen) == [("there", "near")]
    _add_line(books, books.spend[1])
    assert books.balance() == D("-50.00")


def test_two_shops_of_one_day_and_amount(books):
    """The bank page has the first one: the second is not in the books through it."""
    rows = ("2026-09-08", "-25.00", FUEL), ("2026-09-08", "-25.00", "BLUE KETTLE CAFE")
    books.feed(("2026-09-08", "-25.00", FUEL))
    _add_line(books, books.spend[1])
    ref = books.statement(*rows)
    assert fates(books.see(ref)) == [("there", "on_page"), ("ask", "no_category")]
    books.say(ref, {"n": 2, "account_id": books.spend[2]})
    assert books.yes(ref)["reason"] is None and books.balance() == D("-50.00")


def test_another_shop_beside_a_waiting_line_with_an_entry(books):
    """The import matches the feed's line, and would set the other shop's aside for it."""
    books.feed(("2026-09-29", "-88.10", "Joes Truck Wash"))
    books.spent("2026-09-30", "88.10", "Joes Truck Wash")
    ref = books.statement(("2026-09-29", "-88.10", "NORTHGATE HARDWARE"), ("2026-09-30", "-88.10", "SQ *JOES TRUCK WASH"))
    assert fates(books.see(ref)) == [("ask", "no_category"), ("there", "near")]
    assert books.yes(ref)["reason"] == "1 line waits on your bank page."
    assert {ln["payee"]: ln["match_status"] for ln in books.page()} == {"Joes Truck Wash": "auto", "NORTHGATE HARDWARE": "unmatched"}


def test_done_says_what_still_waits_and_not_what_did(books):
    vendor = books.post("/api/vendors", name="Harbor Fuel Co")["id"]
    books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number="7", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": "500.00"}])
    ref = books.statement(("2026-09-14", "-500.00", "HARBOR FUEL"), ("2026-09-15", "-9.00", "SOMETHING NEW"))
    books.say(ref, {"n": 1, "decision": "same"})
    first = "To pay bill 7 of Harbor Fuel Co, press Match on its line there."
    assert first in books.yes(ref)["reason"]

    def done():
        return next(i for i in books.client.get("/api/edition/inbox", params={"group": "done"}).json()["items"] if i["ref"] == ref)["reason"]

    paid, other = sorted(books.page(), key=lambda ln: float(ln["amount"]))
    books.post(f"/api/banking/transactions/{paid['id']}/add", category_account_id=books.spend[0])
    assert done() == books.see(ref)["reason"] == "1 line waits on your bank page."
    books.post(f"/api/banking/transactions/{other['id']}/add", category_account_id=books.spend[0])
    assert not done() and not books.see(ref)["reason"]


def test_one_payment_for_some_of_a_vendors_bills(books):
    """A rule knows the category, and the bank's one payment is for two bills."""
    vendor = books.post("/api/vendors", name="Harbor Fuel Co")["id"]
    for n, rate in enumerate(("89.50", "60.50", "70.00")):
        books.post("/api/bills", vendor_id=vendor, date="2026-09-01", bill_number=f"7{n}", lines=[{"account_id": books.spend[0], "quantity": 1, "rate": rate}])
    books.post("/api/bank-rules", name="FUEL", pattern="HARBOR FUEL", account_id=books.spend[0])
    ref = books.statement(("2026-09-20", "-150.00", "HARBOR FUEL AUTOPAY"), ("2026-09-21", "-50.00", "HARBOR FUEL"))
    for n in (1, 2):
        assert books.line(ref, n)["fate"] == "ask" and books.line(ref, n)["why"] == "You owe Harbor Fuel Co $220.00. Is this a payment for some of it?"
    books.say(ref, {"n": 1, "decision": "same"}, {"n": 2, "decision": "other"})
    assert books.line(ref, 1)["fate"] == "list" and "a part of what you owe Harbor Fuel Co" in books.line(ref, 1)["why"]
    assert books.line(ref, 2)["fate"] == "post"


def test_a_customers_payment_beside_somebody_elses(books):
    """Miller's payment of weeks ago is no answer to Patel's line."""
    miller, patel = (books.post("/api/customers", name=name)["id"] for name in ("Miller Signs", "Patel Dental"))
    books.post("/api/payments", customer_id=miller, date="2026-09-01", amount="340.00", deposit_to_account_id=books.bank, allocations=[])
    number = books.post("/api/invoices", customer_id=patel, date="2026-09-01", lines=[{"description": "Work", "quantity": 1, "rate": "340.00"}])["invoice_number"]
    ref = books.statement(("2026-09-20", "340.00", "PATEL DENTAL ACH CREDIT"))
    assert books.line(ref, 1)["why"] == f"Invoice {number} to Patel Dental is open for this amount. Is this its payment?"
