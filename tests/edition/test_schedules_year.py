# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Recurring invoices over a year whose days pass here: month ends, twice a
month, weeks with the app closed, a pause, a closed period. Each one made
once and only once, on its date, due when its terms say, for the right money.

The tests marked xfail are gaps that were found and not repaired yet. They
are strict: whoever repairs one takes its mark away."""

import sys
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic_core import core_schema

import app.database as database
from app.edition import schedules
from tests.edition.schedule_books import (  # noqa: F401  (fixtures)
    A_PW, approve, books, choose, inbox, schedule, served, smtp, sql,
)


class _Real(type):
    """isinstance() as before, for the dates that others made."""

    def __instancecheck__(cls, value):
        return isinstance(value, cls.real)


@pytest.fixture
def on(monkeypatch):
    """on("2032-02-29"): that day in the app, everywhere it asks for today.
    The time SQLite itself stamps on a row stays the computer's."""
    ahead = [timedelta(0)]

    class Date(date, metaclass=_Real):
        real = date

        def __new__(cls, *a):
            return date(*a)

        @classmethod
        def __get_pydantic_core_schema__(cls, _type, _handler):
            return core_schema.date_schema()  # a route that is first asked for here

        @classmethod
        def today(cls):
            return (datetime.now() + ahead[0]).date()

    class Time(datetime, metaclass=_Real):
        real = datetime

        def __new__(cls, *a, **k):
            return datetime(*a, **k)

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + ahead[0]

    for name, module in list(sys.modules.items()):
        if name.startswith("app."):
            for word, was, now in (("date", date, Date), ("datetime", datetime, Time)):
                if vars(module).get(word) is was:
                    monkeypatch.setattr(module, word, now)

    def go(day: str) -> None:
        ahead[0] = date.fromisoformat(day) - date.today()

    return go


def made(rid) -> list:
    """(date, due, total, tax, status) of the schedule's invoices."""
    return sql("SELECT date, due_date, total, tax_amount, status FROM invoices WHERE recurring_invoice_id = :r ORDER BY date, id", r=rid)


def each_day(on, *days) -> None:
    for day in days:
        on(day)
        schedules.run()
        schedules.run()


LINES = [
    {"description": "Service", "quantity": 3, "rate": 33.33, "is_taxable": True},
    {"description": "Hours", "quantity": 2.5, "rate": 10.01, "is_taxable": False},
]


def test_month_ends_twice_a_month_and_quarters(books, smtp, on):
    on("2031-12-20")
    want = {
        ("Quarry", "monthly", "2031-12-31", "Net 30", 30): ["2031-12-31", "2032-01-31", "2032-02-29", "2032-03-31"],
        ("Swift", "semimonthly", "2031-12-31", "Net 15", 15): ["2031-12-31", "2032-01-16", "2032-01-31", "2032-02-16", "2032-02-29", "2032-03-16", "2032-03-31"],
        ("Miller", "semimonthly", "2032-01-15", "Net 10", 10): ["2032-01-15", "2032-01-30", "2032-02-15", "2032-02-29", "2032-03-15", "2032-03-30"],
        ("Oxford", "quarterly", "2031-12-31", "Due on receipt", 0): ["2031-12-31", "2032-03-31"],
        ("Zeta", "yearly", "2032-02-29", "Net 30", 30): ["2032-02-29"],
    }  # fmt: skip
    ids = {}
    for who, often, start, terms, _ in want:
        ids[who] = schedule(books, start=start, name=who, email=f"{who}@acme.test", frequency=often, terms=terms, lines=LINES, tax_rate=0.0825)
        choose(books, ids[who], "auto")
    each_day(on, *sorted({d for days in want.values() for d in days} | {"2032-01-01", "2032-02-28", "2032-03-01"}))
    for (who, *_, days), dates in want.items():
        rows = made(ids[who])
        assert [r[0] for r in rows] == dates, who
        assert [r[1] for r in rows] == [(date.fromisoformat(d) + timedelta(days)).isoformat() for d in dates], who
        # 99.99 and 25.025, each to the cent, and 8.25 % of the first alone
        assert {(Decimal(str(r[2])), Decimal(str(r[3])), r[4]) for r in rows} == {(Decimal("133.27"), Decimal("8.25"), "SENT")}, who
        assert sum(to == [f"{who}@acme.test"] for to, _ in smtp.mail) == len(dates), who
    assert inbox(books) == []


def test_three_weeks_with_the_app_closed(books, smtp, on):
    on("2031-06-01")
    long_ago, just_now, weekly, never_chosen = (
        schedule(books, start=start, name=who, email=f"{who}@acme.test", frequency=often)
        for who, start, often in (("Quarry", "2031-06-05", "monthly"), ("Oxford", "2031-06-23", "monthly"), ("Swift", "2031-06-07", "weekly"), ("Helm", "2031-06-09", "monthly"))
    )
    for rid in (long_ago, just_now, weekly):
        choose(books, rid, "auto")
    each_day(on, "2031-06-25")
    assert [to for to, _ in smtp.mail] == [["Oxford@acme.test"]] and len(made(just_now)) == 1
    assert sorted(c["subject"][-10:] for c in inbox(books)) == ["2031-06-05", "2031-06-07", "2031-06-14", "2031-06-21"]
    for card in sorted(inbox(books), key=lambda c: c["subject"][-10:]):
        assert approve(books, card).json()["state"] == "applied"
    schedules.run()
    assert [r[0] for r in made(weekly)] == ["2031-06-07", "2031-06-14", "2031-06-21"] and [r[0] for r in made(long_ago)] == ["2031-06-05"]
    assert len(smtp.mail) == 5 and inbox(books) == [] and made(never_chosen) == []
    each_day(on, "2031-06-28", "2031-07-05")  # and it goes on by itself again
    assert len(made(weekly)) == 5 and len(made(long_ago)) == 2 and inbox(books) == []


def test_a_pause_bills_nothing_and_an_end_date_ends_it(books, smtp, on):
    on("2031-01-10")
    paused, ends = schedule(books, start="2031-01-31", name="Quarry"), schedule(books, start="2031-01-31", name="Oxford", end_date="2031-03-15")
    choose(books, paused, "auto")
    choose(books, ends, "auto")
    each_day(on, "2031-01-31", "2031-02-28")
    books.put(f"/api/recurring/{paused}", json={"is_active": False})
    each_day(on, "2031-03-31", "2031-04-30", "2031-05-10")
    assert books.put(f"/api/recurring/{paused}", json={"is_active": True}).json()["next_due"] == "2031-05-31"
    each_day(on, "2031-05-11", "2031-05-31")
    assert [r[0] for r in made(paused)] == ["2031-01-31", "2031-02-28", "2031-05-31"]
    assert [r[0] for r in made(ends)] == ["2031-01-31", "2031-02-28"]
    assert inbox(books) == [] and len(smtp.mail) == 5


def test_a_closed_period_waits_for_a_skip(books, smtp, on):
    on("2031-01-10")
    rid = schedule(books, start="2031-01-31")
    choose(books, rid, "auto")
    sql("INSERT INTO settings (key, value) VALUES ('closing_date', '2031-01-31')")
    each_day(on, "2031-02-03")
    (card,) = inbox(books)
    assert "closing date" in card["note"] and approve(books, card).status_code == 409
    assert books.post(f"/api/edition/schedules/{rid}/skip", json={"occurrence": "2031-01-31"}).json() == {"next_due": "2031-02-28"}
    each_day(on, "2031-02-28")
    assert [r[0] for r in made(rid)] == ["2031-02-28"] and inbox(books) == [] and len(smtp.mail) == 1


# -- found, and not repaired yet ----------------------------------------------


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="checks._recurring does not look for an invoice made by hand")
@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_the_same_invoice_made_by_hand_is_not_billed_again_unasked(books, smtp, on, mode):
    on("2031-01-30")
    rid = schedule(books, start="2031-01-31", rate=500)
    choose(books, rid, mode)
    by_hand = {"customer_id": 1, "date": "2031-01-30", "lines": [{"description": "January", "quantity": 1, "rate": 500}]}
    assert books.post("/api/invoices", json=by_hand).status_code == 201
    each_day(on, "2031-01-31")
    assert smtp.mail == [] and made(rid) == []
    (card,) = inbox(books)
    assert card["state"] == "needs_you"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="nothing says that the invoice is late before the customer has it, and its date cannot be changed")
def test_an_invoice_that_is_late_already_says_so_and_takes_a_new_date(books, smtp, on):
    on("2031-01-20")
    rid = schedule(books, start="2031-02-01", terms="Net 10")
    choose(books, rid, "ask")
    each_day(on, "2031-02-01", "2031-02-20")
    (card,) = inbox(books)
    at = f"/api/edition/proposals/{card['ref']}"
    item = books.get(at).json()
    assert any(c["level"] == "look" and "late" in c["text"] for c in item["checks"])
    changed = books.post(f"{at}/change", json={"content_hash": item["content_hash"], "fields": {"1.body.dated": "2031-02-20"}})
    assert changed.status_code == 200 and approve(books, card).json()["state"] == "applied"
    assert [r[:2] for r in made(rid)] == [("2031-02-20", "2031-03-02")]
    assert sql("SELECT next_due FROM recurring_invoices") == [("2031-03-01",)]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="one wrong address stops every schedule until each is chosen again with the password")
def test_the_failed_email_sent_by_a_person_lets_the_others_go_on(books, smtp, on):
    on("2031-01-20")
    for who in ("Quarry", "Oxford"):
        choose(books, schedule(books, start="2031-01-31", name=who, email=f"{who}@acme.test"), "auto")
    smtp.refuses.add("Quarry@acme.test")
    each_day(on, "2031-01-31")
    smtp.refuses.clear()  # the mail server knows the address now
    for card in inbox(books):
        assert approve(books, card).json()["state"] == "applied"
    each_day(on, "2031-02-28")
    assert inbox(books) == [] and len(smtp.mail) == 4


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="a schedule keeps the sales tax rate it was made with, and nobody is told")
def test_a_new_sales_tax_rate_is_asked_about(books, smtp, on):
    from app.services.settings_service import set_setting

    def rate(percent):
        with database.SessionLocal() as db:
            set_setting(db, "default_tax_rate", percent)
            db.commit()

    on("2031-01-20")
    rate("8")
    rid = schedule(books, start="2031-01-31")  # no rate sent: the company's
    choose(books, rid, "auto")
    each_day(on, "2031-01-31")
    assert made(rid)[0][3] == 8
    rate("9.5")
    each_day(on, "2031-02-28")
    assert len(made(rid)) == 1 and "tax" in inbox(books)[0]["note"]
