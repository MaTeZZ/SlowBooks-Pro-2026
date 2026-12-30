"""An entry made after its line came to the bank page: the yes finds the line,
so that nobody adds it from there as a second payment. One clear line or none,
and never a new entry."""

from datetime import date, timedelta

import pytest

from app.edition import bank_lines, proposals, store
from app.models.banking import BankAccount, BankTransaction
from app.models.contacts import Customer
from app.models.transactions import Transaction
from app.services import bank_matching
from tests.edition.papers_fake import item, read, shell, yes
from tests.edition.test_bad_ai import PASSWORD
from tests.edition.test_cards import _made, books  # noqa: F401
from tests.edition.test_checks import DAY, ago, bill, known, make_invoice, step  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401


@pytest.fixture
def page(desk, db_session, known):  # noqa: F811
    """page(day, amount, words) puts a line on the bank page of Checking."""
    bank = db_session.query(BankAccount).filter_by(last_four="4417").one()

    def line(on, amount, payee, which=None, **more):
        bt = BankTransaction(bank_account_id=(which or bank).id, date=date.fromisoformat(on), amount=amount, payee=payee, description=payee, import_id=f"t{len(db_session.query(BankTransaction).all())}", import_source="ofx", match_status="unmatched", **more)
        db_session.add(bt)
        db_session.commit()
        return bt

    line.client, line.db, line.bank = desk, db_session, bank
    return line


def after(page, bt):
    page.db.expire_all()
    return (bt.match_status, bt.transaction_id)


def test_a_receipt_finds_the_line_that_was_there_before_it(page):
    bt = page(ago(1), "-42.50", "CHECKCARD 1226 SHELL OIL 0044")
    seen = read(page.client, shell(DAY))
    before = page.db.query(Transaction).count()
    assert yes(page.client, seen).json()["state"] == "applied"
    one = item(page.client, seen)
    made = one["steps"][-1]["records"]
    assert after(page, bt) == ("auto", next(i for t, i in made if t == "transactions"))
    assert page.db.query(Transaction).count() == before + 1, "one entry, and no second one from the bank page"
    assert [e["data"]["line"] for e in one["history"] if e["event"] == "bank_line"] == [f"{date.fromisoformat(ago(1)):%b} {date.fromisoformat(ago(1)).day}, {date.fromisoformat(ago(1)).year}, CHECKCARD 1226 SHELL OIL 0044"]
    # undone, the line waits again
    assert page.client.post(f"/api/edition/proposals/{one['ref']}/undo").json()["state"] == "undone"
    assert after(page, bt) == ("unmatched", None)


@pytest.mark.parametrize("why, lines, which", [
    ("two that it could be on the same day", [(0, "SHELL OIL"), (0, "SHELL OIL")], None),
    ("as far away on either side", [(1, "SHELL OIL"), (-1, "SHELL OIL")], None),
    ("the nearer of two of the shop's", [(3, "SHELL OIL"), (0, "SHELL OIL 77")], 1),
    ("another vendor's, though nearer", [(0, "POS ZETA SUPPLY 9"), (2, "SHELL OIL")], 1),
    ("another vendor's alone", [(0, "POS ZETA SUPPLY 9")], None),
    ("a customer's name", [(0, "BEE CO REFUND")], None),
    ("no name that says anything", [(1, "DEBIT CARD PURCHASE 0044")], 0),
    ("one without a name is nearer", [(0, "DEBIT CARD PURCHASE 0044"), (2, "SHELL OIL")], 1),
    ("weeks away", [(9, "SHELL OIL")], None),
])  # fmt: skip
def test_one_clear_line_or_none(page, why, lines, which):
    _customer(page, "Bee Co")
    rows = [page((date.fromisoformat(DAY) - timedelta(days=off)).isoformat(), "-42.50", words) for off, words in lines]
    assert yes(page.client, read(page.client, shell(DAY))).json()["state"] == "applied"
    assert [n for n, bt in enumerate(rows) if after(page, bt)[0] != "unmatched"] == ([] if which is None else [which]), why


def _customer(page, name):
    page.db.add(Customer(name=name))
    page.db.commit()


def test_not_of_another_account_or_amount_or_the_other_way(page, known):  # noqa: F811
    savings = BankAccount(name="Savings", account_id=known["1010"], last_four="7788")
    page.db.add(savings)
    page.db.commit()
    rows = [page(DAY, "-42.50", "SHELL OIL", which=savings), page(DAY, "-42.05", "SHELL OIL"), page(DAY, "42.50", "SHELL OIL")]
    yes(page.client, read(page.client, shell(DAY)))
    assert [after(page, bt)[0] for bt in rows] == ["unmatched"] * 3


def test_an_older_entry_that_fits_as_well_keeps_the_line(page, known):  # noqa: F811
    """It was entered by hand after the line came: the line can be either's."""
    bt = page(ago(1), "-42.50", "SHELL OIL")
    _made(page.client, "/api/expenses", {"date": ago(1), "payee": "Somebody", "expense_account_id": known["fuel"], "paid_from_account_id": known["1000"], "amount": "42.50"})
    seen = read(page.client, shell(DAY))
    yes(page.client, seen)
    assert after(page, bt) == ("unmatched", None)


def test_payments_of_bills_and_of_customers_find_theirs(page, known):  # noqa: F811
    """What the reminders' part prepares relies on this."""
    out, came = page(DAY, "-100.00", "ACH ZETA SUPPLY"), page(DAY, "250.00", "DEPOSIT ACME 1001")
    owed = _made(page.client, "/api/bills", bill(known, bill_number="NOV", date=ago(9)))
    sent = make_invoice(page.client, known, rate="250.00")
    pay = step("/api/bill-payments", {"vendor_id": known["zeta"], "date": DAY, "amount": "100.00", "pay_from_account_id": known["1000"], "allocations": [{"bill_id": owed["id"], "amount": "100.00"}]})
    got = step("/api/payments", {"customer_id": known["acme"], "date": DAY, "amount": "250.00", "deposit_to_account_id": known["1000"], "allocations": [{"invoice_id": sent["id"], "amount": "250.00"}]})
    for one in (pay, got):
        ref, _ = proposals.save([one], origin="ai", proposer="A test")
        done = page.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": item(page.client, ref)["content_hash"], "password": PASSWORD})
        assert done.json()["state"] == "applied", done.text
    assert [after(page, bt)[0] for bt in (out, came)] == ["auto", "auto"]


def test_the_yes_stands_when_the_look_at_the_bank_page_fails(page, monkeypatch):
    page(DAY, "-42.50", "SHELL OIL")
    monkeypatch.setattr(bank_matching, "auto_match", lambda *a: 1 / 0)
    assert yes(page.client, read(page.client, shell(DAY))).json()["state"] == "applied"


def test_after_a_crash_the_line_is_found_too(page, monkeypatch):
    """The entry was made, and the app was closed before it said so."""
    bt = page(DAY, "-42.50", "SHELL OIL")
    monkeypatch.setattr(proposals, "_find_on_the_bank_page", lambda item: None)
    seen = read(page.client, shell(DAY))
    yes(page.client, seen)
    monkeypatch.undo()
    from app.edition.store import proposals as P, steps as T

    with store.write() as c:
        c.execute(P.update().where(P.c.ref == seen["item"]["ref"]).values(state="applying"))
        c.execute(T.update().where(T.c.state == "applied").values(state="applying", boot_id="another start", answer=None))
    assert after(page, bt)[0] == "unmatched"
    page.client.get("/api/edition/count")
    assert item(page.client, seen)["state"] == "applied" and after(page, bt)[0] == "auto"


def test_upstreams_part_of_it_is_still_there():
    import inspect

    assert list(inspect.signature(bank_matching.auto_match).parameters) == ["db", "bank_account", "rows"]
    assert isinstance(bank_matching.AUTO_WINDOW_DAYS, int) and bank_lines.bank_matching is bank_matching


@pytest.mark.parametrize("state", ["applied", "applying"])
def test_closed_between_the_entry_and_its_line(page, monkeypatch, state):
    """The entry says that it is made, and nobody looked for its line: the
    next start of the app does, once."""
    from app.edition.store import proposals as P

    bt = page(DAY, "-42.50", "SHELL OIL")
    monkeypatch.setattr(proposals, "_find_on_the_bank_page", lambda item: None)
    seen = read(page.client, shell(DAY))
    yes(page.client, seen)
    monkeypatch.undo()
    with store.write() as c:
        c.execute(P.update().where(P.c.ref == seen["item"]["ref"]).values(state=state, decided_at=proposals._minutes_ago(30)))
    monkeypatch.setattr(proposals, "_STARTED", store.now())
    monkeypatch.setattr(proposals, "_looked_after", set())
    assert after(page, bt)[0] == "unmatched"
    page.client.get("/api/edition/count")
    assert item(page.client, seen)["state"] == "applied" and after(page, bt)[0] == "auto"
