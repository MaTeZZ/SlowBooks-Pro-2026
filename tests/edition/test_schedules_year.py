# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Recurring invoices over a year whose days pass here: month ends, twice a
month, weeks with the app closed, a pause, a closed period. Each one made
once and only once, on its date, due when its terms say, for the right money.

After it what the year brought to light: billed by hand as well, late before
it is sent, a wrong address, a new sales tax rate. An "auto" schedule asks in
each of these, and goes on by itself afterwards."""

import sys
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic_core import core_schema

import app.database as database
from app.edition import proposals, schedules
from tests.edition.schedule_books import (  # noqa: F401  (fixtures)
    A_PW, approve, books, choose, inbox, ledger, schedule, served, smtp, sql,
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


def opened(books, card) -> dict:
    return books.get(f"/api/edition/proposals/{card['ref']}").json()


def said(books, card, level="look") -> str:
    return " ".join(c["text"] for c in opened(books, card)["checks"] if c["level"] == level)


def change(books, card, **fields):
    item = opened(books, card)
    return books.post(f"/api/edition/proposals/{card['ref']}/change", json={"content_hash": item["content_hash"], "fields": {f"1.body.{k}": v for k, v in fields.items()}})


def more(books, name):
    return books.get("/api/edition/inbox").json()["more"].get(name)


def rate(percent) -> None:
    from app.services.settings_service import set_setting

    with database.SessionLocal() as db:
        set_setting(db, "default_tax_rate", percent)
        db.commit()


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


# -- billed by hand, and by the schedule ---------------------------------------

FIVE_HUNDRED = [{"description": "January", "quantity": 1, "rate": 500}]


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_the_same_invoice_made_by_hand_is_not_billed_again_unasked(books, smtp, on, mode):
    on("2031-01-30")
    rid = schedule(books, start="2031-01-31", rate=500)
    choose(books, rid, mode)
    assert books.post("/api/invoices", json={"customer_id": 1, "date": "2031-01-30", "lines": FIVE_HUNDRED}).status_code == 201
    each_day(on, "2031-01-31")
    assert smtp.mail == [] and made(rid) == []
    (card,) = inbox(books)
    assert card["state"] == "needs_you" and "already has invoice" in card["reason"] and "$500.00, dated Jan 30, 2031" in card["reason"]
    assert change(books, card, dated="2031-02-20").status_code == 200
    assert "$500.00, dated Jan 30, 2031" in said(books, card), "another date does not make it another invoice"
    assert change(books, card, dated="2031-01-31").status_code == 200
    assert approve(books, card).json()["state"] == "applied", "a person may bill both"
    each_day(on, "2031-02-28")
    if mode == "auto":
        assert len(made(rid)) == 2 and inbox(books) == [], "the next month is its own"
    else:
        assert inbox(books)[0]["state"] == "ready"


def test_what_schedules_make_is_not_taken_for_billed_by_hand(books, smtp, on):
    on("2031-01-02")
    weekly = schedule(books, start="2031-01-03", frequency="weekly")
    second = books.post("/api/recurring", json={"customer_id": 1, "frequency": "weekly", "start_date": "2031-01-05", "lines": [{"description": "Second site", "quantity": 1, "rate": 100}]}).json()["id"]
    choose(books, weekly, "auto")
    choose(books, second, "auto")
    each_day(on, "2031-01-03", "2031-01-05", "2031-01-10", "2031-01-12")
    assert (len(made(weekly)), len(made(second)), inbox(books)) == (2, 2, [])
    sql("UPDATE invoices SET status = 'VOID', recurring_invoice_id = NULL")  # a void one bills nobody
    each_day(on, "2031-01-17")
    assert len(made(weekly)) == 1 and inbox(books) == []


def prepared(lines, customer=1, day="2031-01-30") -> dict:
    step = {"method": "POST", "template": "/api/invoices", "path": "/api/invoices", "query": [], "body": {"customer_id": customer, "date": day, "lines": lines}}
    return proposals.get(proposals.save([step], origin="ai", proposer="Claude")[0])


def test_an_invoice_that_waits_in_the_inbox_counts_too_both_ways(books, smtp, on):
    on("2031-01-30")
    rid = schedule(books, start="2031-01-31", rate=500, name="Miller")
    card = prepared(FIVE_HUNDRED)
    assert "Miller has a recurring invoice of $500.00, next on Jan 31, 2031." in said(books, card)
    assert "recurring" not in said(books, prepared([{"description": "Extra", "quantity": 1, "rate": 90}]))
    choose(books, rid, "auto")
    each_day(on, "2031-01-31")
    assert smtp.mail == [] and made(rid) == []
    (own,) = [c for c in inbox(books) if c["origin"] == "schedule"]
    assert own["state"] == "needs_you" and "Another item in the Inbox looks the same" in own["reason"]
    # paused, ended or another customer's: nothing is said
    books.put(f"/api/recurring/{rid}", json={"is_active": False})
    assert "recurring" not in said(books, card)
    books.put(f"/api/recurring/{rid}", json={"is_active": True})
    schedule(books, name="Swift")
    assert "recurring" not in said(books, prepared(FIVE_HUNDRED, customer=2))


def test_the_invoice_form_hears_of_the_schedule(books, smtp, on):
    on("2031-01-30")
    rid = schedule(books, start="2031-01-31", rate=500, name="Miller")
    same = lambda **q: books.get("/api/edition/schedules/same", params={"customer_id": 1, "amount": "500", **q}).json()["text"]  # noqa: E731
    assert same() == "Miller has a recurring invoice of $500.00, next on Jan 31, 2031. Do you want both?"
    assert same(amount="499.99") is None and same(customer_id=2) is None and same(amount="0") is None
    choose(books, rid, "auto")
    each_day(on, "2031-01-31")
    on("2031-02-02")
    assert same().startswith("Miller already has invoice ") and "dated Jan 31, 2031, from a recurring invoice" in same()
    for bad in ({"customer_id": 10**30}, {"amount": "NaN"}, {"amount": "-1"}):
        assert books.get("/api/edition/schedules/same", params={"customer_id": 1, "amount": "5", **bad}).status_code == 422


# -- late before the customer has it -------------------------------------------


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_an_invoice_that_is_late_already_says_so_and_takes_a_new_date(books, smtp, on, mode):
    on("2031-01-20")
    rid = schedule(books, start="2031-02-01", terms="Net 10")
    choose(books, rid, mode)
    each_day(on, *(["2031-02-01"] if mode == "ask" else []), "2031-02-20")
    assert smtp.mail == []
    (card,) = inbox(books)
    assert "dated Feb 1, 2031 and due Feb 11, 2031, so it is late already" in said(books, card) and opened(books, card)["state"] == "needs_you"
    (field,) = opened(books, card)["card"]["fields"][:1]
    assert (field["key"], field["label"], field["value"]) == ("1.body.dated", "Recurring invoice: invoice date", "2031-02-01")
    changed = change(books, card, dated="2031-02-20")
    assert changed.status_code == 200 and "late already" not in said(books, card)
    assert approve(books, card).json()["state"] == "applied"
    assert [r[:2] for r in made(rid)] == [("2031-02-20", "2031-03-02")]
    assert sql("SELECT next_due FROM recurring_invoices") == [("2031-03-01",)]
    each_day(on, "2031-03-01")
    assert len(made(rid)) == (2 if mode == "auto" else 1), "and it goes on as chosen"


def test_nothing_goes_out_by_itself_that_is_overdue_on_arrival(books, smtp, on):
    """Two days with the computer off are enough for "due on receipt"."""
    on("2031-01-20")
    receipt, thirty = (schedule(books, start="2031-01-31", name=n, email=f"{n}@acme.test", terms=t) for n, t in (("Quarry", "Due on receipt"), ("Oxford", "Net 30")))
    choose(books, receipt, "auto")
    choose(books, thirty, "auto")
    each_day(on, "2031-02-02")
    assert [to for to, _ in smtp.mail] == [["Oxford@acme.test"]] and made(receipt) == []
    (card,) = inbox(books)
    assert card["state"] == "needs_you" and "late already" in card["note"]
    each_day(on, "2031-02-02")
    assert approve(books, card).json()["state"] == "applied"
    each_day(on, "2031-02-28")
    assert len(made(receipt)) == 2 and inbox(books) == [], "on its day it goes by itself"


# -- one wrong address ---------------------------------------------------------


def three_that_send(books, smtp, on, *wrong):
    on("2031-01-20")
    ids = {}
    for who in ("Quarry", "Oxford", "Helm"):
        ids[who] = schedule(books, start="2031-01-31", name=who, email=f"{who}@acme.test")
        choose(books, ids[who], "auto")
    smtp.refuses |= {f"{who}@acme.test" for who in wrong}
    each_day(on, "2031-01-31")
    return ids


def standing(books) -> list:
    return [bool(r["suspended"]) for r in books.get("/api/edition/schedules").json()["rules"].values()]


def test_the_failed_email_sent_by_a_person_lets_the_others_go_on(books, smtp, on):
    ids = three_that_send(books, smtp, on, "Quarry")
    assert standing(books) == [True] * 3 and len(inbox(books)) == 3
    others = [c for c in inbox(books) if not c["subject"].startswith(f"recurring:{ids['Quarry']}:")]
    assert "Send it from its own card, or void the invoice, and the others go on by themselves." in others[0]["note"]
    for card in others:
        assert approve(books, card).json()["state"] == "applied"
    assert standing(books) == [True] * 3, "a yes to another one is none to this"
    (card,) = inbox(books)
    assert approve(books, card).json()["state"] == "failed" and standing(books) == [True] * 3, "it was refused again"
    smtp.refuses.clear()  # the mail server knows the address now
    assert approve(books, card).json()["state"] == "applied" and standing(books) == [False] * 3
    each_day(on, "2031-02-28")
    assert inbox(books) == [] and len(smtp.mail) == 6


@pytest.mark.parametrize("how", ["void", "emailed on its page", "void after not this"])
def test_an_invoice_voided_or_emailed_elsewhere_counts_as_seen_to(books, smtp, on, how):
    three_that_send(books, smtp, on, "Quarry")
    ((invoice, key),) = [(r["invoice_id"], r["key"]) for r in ledger() if r["state"] == "failed"]
    if how == "void after not this":
        (card,) = [c for c in inbox(books) if c["subject"] == key]
        assert books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]}).status_code == 200
        each_day(on, "2031-01-31")
        assert standing(books) == [True] * 3, "a \"not this\" alone says nothing about the others"
    if how.startswith("void"):
        assert books.post(f"/api/invoices/{invoice}/void").status_code == 200
    smtp.refuses.clear()
    if not how.startswith("void"):
        assert books.post(f"/api/invoices/{invoice}/email", json={}).status_code == 200
    schedules.run()
    assert standing(books) == [False] * 3
    assert not any("Stopped" in (c["note"] or "") for c in inbox(books)), "what still waits does not say so any more"
    each_day(on, "2031-02-28")
    assert [r["state"] for r in ledger() if r["key"] == key] == ["void" if how.startswith("void") else "sent"]
    assert {r["state"] for r in ledger() if r["occurrence"] == "2031-02-28"} == {"sent"}


def test_the_others_wait_while_a_second_email_is_open(books, smtp, on):
    ids = three_that_send(books, smtp, on, "Quarry", "Oxford")
    choose(books, ids["Oxford"], "auto")  # chosen again too early: it fails as well
    schedules.run()
    failed = {c["subject"].split(":")[1]: c for c in inbox(books) if c["kind"] == "invoice_email"}
    assert set(failed) == {str(ids["Quarry"]), str(ids["Oxford"])}
    smtp.refuses.clear()
    assert approve(books, failed[str(ids["Quarry"])]).json()["state"] == "applied"
    assert standing(books) == [True] * 3, "the other one is not seen to"
    assert approve(books, failed[str(ids["Oxford"])]).json()["state"] == "applied"
    assert standing(books) == [False] * 3


def test_a_failure_before_the_choice_was_saved_again_holds_nothing_up(books, smtp, on):
    ids = three_that_send(books, smtp, on, "Quarry")
    (card,) = [c for c in inbox(books) if c["kind"] == "invoice_email"]
    books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]})
    sql("UPDATE edition_sent_ledger SET finished_at = '2031-01-31T00:00:00+00:00' WHERE state = 'failed'")
    for rid in ids.values():  # "save this choice again" is the other way
        choose(books, rid, "auto")
    smtp.refuses |= {"Oxford@acme.test", "Helm@acme.test"}
    schedules.run()
    (second,) = [c for c in inbox(books) if c["kind"] == "invoice_email"]
    assert standing(books) == [True] * 3
    smtp.refuses.clear()
    assert approve(books, second).json()["state"] == "applied" and standing(books) == [False] * 3


# -- a new sales tax rate ------------------------------------------------------

NEW_RATE = "Your sales tax rate is 9.5% now. This schedule still bills 8%."


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_a_new_sales_tax_rate_is_asked_about(books, smtp, on, mode):
    on("2031-01-20")
    rate("8")
    rid = schedule(books, start="2031-01-31")  # no rate sent: the company's
    choose(books, rid, mode)
    each_day(on, "2031-01-31")
    if mode == "ask":
        assert inbox(books)[0]["state"] == "ready" and approve(books, inbox(books)[0]).json()["state"] == "applied"
    assert made(rid)[0][3] == 8
    rate("9.5")
    each_day(on, "2031-02-28")
    (card,) = inbox(books)
    assert len(made(rid)) == 1 and card["state"] == "needs_you" and NEW_RATE in said(books, card)
    if mode == "auto":
        assert books.get("/api/edition/schedules").json()["rules"][str(rid)]["suspended"].startswith(NEW_RATE)
    assert approve(books, card).json()["state"] == "applied"  # this one at 8%
    each_day(on, "2031-03-31")
    assert NEW_RATE in said(books, inbox(books)[0]), "a yes to one invoice is none to the rate"
    # the schedule is put right, and the choice saved again
    assert books.put(f"/api/recurring/{rid}", json={"tax_rate": 0.095}).status_code == 200
    choose(books, rid, mode)
    each_day(on, "2031-03-31")
    if mode == "ask":
        assert inbox(books)[0]["state"] == "ready" and approve(books, inbox(books)[0]).json()["state"] == "applied"
    assert made(rid)[-1][3] == 9.5 and inbox(books) == []


def test_a_rate_of_its_own_is_never_asked_about(books, smtp, on):
    on("2031-01-20")
    rate("8")
    own, untaxed, kept = (
        schedule(books, start="2031-01-31", name=n, email=f"{n}@acme.test", **more)
        for n, more in (("Quarry", {"tax_rate": 0.0825}), ("Oxford", {"lines": [{"description": "Hours", "quantity": 1, "rate": 100, "is_taxable": False}]}), ("Helm", {}))
    )
    for rid in (own, untaxed, kept):
        choose(books, rid, "auto")
    rate("9.5")
    choose(books, kept, "auto")  # whoever saves it again keeps 8%
    each_day(on, "2031-01-31", "2031-02-28")
    assert [[r[3] for r in made(rid)] for rid in (own, untaxed, kept)] == [[8.25, 8.25], [0, 0], [8, 8]] and inbox(books) == []


def test_a_schedule_that_follows_the_rate_is_asked_about_the_next_change_too(books, smtp, on):
    """The choice was saved at 8%. The schedule went to 9.5% with the company,
    and the choice was not saved again."""
    on("2031-01-20")
    rate("8")
    rid = schedule(books, start="2031-01-31")
    choose(books, rid, "ask")
    rate("9.5")
    books.put(f"/api/recurring/{rid}", json={"tax_rate": 0.095})
    each_day(on, "2031-01-31")
    assert inbox(books)[0]["state"] == "ready" and approve(books, inbox(books)[0]).json()["state"] == "applied"
    rate("10")
    each_day(on, "2031-02-28")
    assert "Your sales tax rate is 10% now. This schedule still bills 9.5%." in said(books, inbox(books)[0])


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_a_choice_of_an_older_version_is_asked_about_once(books, smtp, on, mode):
    on("2031-01-20")
    rate("8")
    same, other = schedule(books, start="2031-01-31", name="Quarry", email="q@acme.test"), schedule(books, start="2031-01-31", name="Oxford", email="o@acme.test", tax_rate=0.05)
    choose(books, same, mode)
    choose(books, other, mode)
    sql("UPDATE edition_schedule_rules SET company_rate = NULL")
    each_day(on, "2031-01-31")
    cards = {c["subject"].split(":")[1]: c for c in inbox(books)}
    assert set(cards) == ({str(other)} if mode == "auto" else {str(same), str(other)})
    assert "Your sales tax rate is 8% now. This schedule bills 5%. Is that right for this customer?" in said(books, cards[str(other)])
    for card in cards.values():
        assert approve(books, card).json()["state"] == "applied"
    each_day(on, "2031-02-28")
    if mode == "ask":
        assert {c["state"] for c in inbox(books)} == {"ready"}
    else:
        assert inbox(books) == [] and len(made(other)) == 2
    # what bills the company's rate was noted when it was seen, without a word
    rate("9")
    each_day(on, "2031-03-31")
    said_of = {c["subject"].split(":")[1]: said(books, c) for c in inbox(books) if c["subject"].endswith("03-31")}
    assert "still bills 8%" in said_of[str(same)] and "tax" not in said_of.get(str(other), "")


# -- what nobody was told of ---------------------------------------------------


def bill(books, name="Rent", mode="remind", start="2031-06-09", amount=1800):
    account = next(a["id"] for a in books.get("/api/accounts").json() if a["account_type"] == "expense")
    vendor = books.post("/api/vendors", json={"name": f"{name} vendor"}).json()["id"]
    answer = books.post("/api/memorized", json={
        "kind": "bill", "name": name, "mode": mode, "frequency": "monthly", "start_date": start, "vendor_id": vendor,
        "lines": [{"account_id": account, "description": name, "quantity": 1, "rate": amount}],
    })
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


def test_what_is_due_and_was_not_chosen_is_said(books, smtp, on):
    on("2031-06-01")
    helm, asks = schedule(books, start="2031-06-09", name="Helm"), schedule(books, start="2031-06-09", name="Swift")
    choose(books, asks, "ask")
    bill(books)
    assert more(books, "due") is None
    n = books.get("/api/edition/count").json()["needs_you"]
    on("2031-06-09")
    before = sql("SELECT (SELECT count(*) FROM invoices), (SELECT count(*) FROM bills), (SELECT count(*) FROM transactions), (SELECT group_concat(next_due) FROM recurring_invoices)")
    due = more(books, "due")
    assert (due["n"], due["count"]) == (1, 2)
    assert [(r["kind"], r["name"], r["amount"], r["date"]) for r in due["rows"]] == [("invoice", "Helm", "100.00", "2031-06-09"), ("bill", "Rent", "1800.00", "2031-06-09")]
    assert books.get("/api/edition/count").json()["needs_you"] == n + 1
    assert sql("SELECT (SELECT count(*) FROM invoices), (SELECT count(*) FROM bills), (SELECT count(*) FROM transactions), (SELECT group_concat(next_due) FROM recurring_invoices)") == before, "a look writes nothing"
    # chosen, or made: it is not named any more
    choose(books, helm, "ask")
    assert [r["name"] for r in more(books, "due")["rows"]] == ["Rent"]
    choose(books, helm, "press")
    assert books.post(f"/api/recurring/{helm}/generate", json={"occurrence": "2031-06-09"}).status_code == 200
    assert [r["name"] for r in more(books, "due")["rows"]] == ["Rent"]


def test_a_card_asked_for_is_not_named_twice(books, on):
    on("2031-06-09")
    rid = schedule(books, start="2031-06-09", name="Helm")
    assert more(books, "due")["count"] == 1
    schedules.make_one(rid, "2031-06-09", "pat", None)
    assert more(books, "due") is None


def test_a_bill_that_could_not_be_entered_says_why(books, on, monkeypatch):
    from app.services import scheduler

    on("2031-06-09")
    monkeypatch.setattr(scheduler, "_last_run", None)
    monkeypatch.setattr(scheduler, "_signed_in_as", "pat")
    bill(books, "Water", mode="auto")
    assert more(books, "due") is None, "the app has not tried yet"
    sql("INSERT INTO settings (key, value) VALUES ('closing_date', '2031-06-30')")
    scheduler.run_in_this_process(today=lambda: date.fromisoformat("2031-06-09"))
    (row,) = more(books, "due")["rows"]
    assert row["name"] == "Water" and "clos" in row["why"] and "was not entered" not in row["why"]
    sql("DELETE FROM settings WHERE key = 'closing_date'")
    scheduler.run_in_this_process(today=lambda: date.fromisoformat("2031-06-09"))
    assert more(books, "due") is None and len(books.get("/api/bills").json()) == 1


def test_another_company_does_not_hear_of_these(books, on, monkeypatch):
    """Upstream keeps one last run, of the company the app was started for."""
    from app.services import scheduler

    on("2031-06-09")
    rid = bill(books, "Water", mode="auto")
    monkeypatch.setattr(scheduler, "_last_run", {"as_of": "2031-06-09", "ran_at": "x", "skipped": [{"memorized_id": rid, "message": "Water (due x) was not entered: secret of the first"}]})
    assert more(books, "due")["rows"][0]["why"] == "secret of the first"
    monkeypatch.setattr(database, "started_company_file", lambda: "another.db")
    monkeypatch.setattr(schedules.database, "served_company", lambda: "this.db")
    schedules._kept.clear()
    with database.SessionLocal() as db:
        (row,) = schedules._waiting_for_you(db)["rows"]
    assert row["why"] is None, "where nothing runs by itself it is still due"


def test_these_say_nothing_to_those_who_do_not_decide(books, on):
    on("2031-06-09")
    schedule(books, start="2031-06-09")
    sql("UPDATE users SET role = 'readonly' WHERE username = 'pat'")
    assert books.get("/api/edition/inbox").json()["more"] == {}


def test_what_went_out_by_itself_is_listed_for_a_week(books, smtp, on):
    on("2031-01-20")
    ids = [schedule(books, start="2031-01-31", name=n, email=f"{n}@acme.test", rate=r) for n, r in (("Quarry", 1000), ("Oxford", 2500), ("Helm", 1000))]
    for rid in ids:
        choose(books, rid, "auto", max_amount="5000")
    on("2031-01-31")
    assert more(books, "went_out") is None
    n = books.get("/api/edition/count").json()["needs_you"]
    each_day(on, "2031-01-31")
    found = more(books, "went_out")
    assert (found["n"], found["count"], found["amount"]) == (0, 3, "4500.00") and books.get("/api/edition/count").json()["needs_you"] == n
    assert {(r["customer"], r["to"]) for r in found["rows"]} == {(w, f"{w}@acme.test") for w in ("Quarry", "Oxford", "Helm")}
    assert {r["id"] for r in found["rows"]} == {i for (i,) in sql("SELECT id FROM invoices")}
    on("2031-02-08")
    assert more(books, "went_out") is None


def test_what_a_person_sent_did_not_go_by_itself(books, smtp, on):
    on("2031-01-31")
    choose(books, schedule(books, start="2031-01-31"), "ask")
    schedules.run()
    assert approve(books, inbox(books)[0]).json()["state"] == "applied"
    assert len(smtp.mail) == 1 and more(books, "went_out") is None


# -- how far it goes, and what it costs now ------------------------------------


def test_fifteen_on_the_first_of_the_month_all_go(books, smtp, on):
    assert schedules.A_DAY == 50 and books.get("/api/edition/schedules").json()["a_day"] == 50
    on("2031-01-20")
    for n in range(15):
        choose(books, schedule(books, start="2031-02-01", name=chr(65 + n) * 6, email=f"s{n}@acme.test"), "auto")
    each_day(on, "2031-02-01")
    assert len(smtp.mail) == 15 and inbox(books) == []


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_an_items_new_price_is_said_and_stops_nothing(books, smtp, on, mode):
    on("2031-01-20")
    item = books.post("/api/items", json={"name": "Consulting", "item_type": "service", "rate": 100}).json()["id"]
    rid = schedule(books, start="2031-01-31", lines=[{"item_id": item, "description": "Advice", "quantity": 1, "rate": 100}])
    choose(books, rid, mode)
    each_day(on, "2031-01-31")
    if mode == "ask":
        (card,) = inbox(books)
        assert "costs" not in said(books, card, "ok")
    assert books.put(f"/api/items/{item}", json={"rate": 120}).status_code == 200
    if mode == "ask":
        assert "Consulting costs $120.00 now. This schedule bills $100.00." in said(books, card, "ok")
        assert books.post(f"/api/edition/proposals/{card['ref']}/approve", json={"content_hash": card["content_hash"]}).json()["state"] == "applied", "the yes to what the list showed still counts"
    else:
        each_day(on, "2031-02-28")
        assert len(made(rid)) == 2 and inbox(books) == []


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_a_later_one_is_not_ready_while_the_first_cannot_have_a_yes(books, smtp, on, mode):
    on("2031-01-10")
    rid = schedule(books, start="2031-01-31", frequency="weekly")
    choose(books, rid, mode)
    sql("INSERT INTO settings (key, value) VALUES ('closing_date', '2031-01-31')")
    each_day(on, "2031-02-08")
    first, second = sorted(inbox(books), key=lambda c: c["subject"])
    assert {first["state"], second["state"]} == {"needs_you"}
    assert "Jan 31, 2031 comes first, and it cannot be made as it is: Jan 31, 2031 is in a closed period" in second["reason"]
    assert approve(books, second).status_code == 409
    # another date is the way out of a closed period, beside skipping it
    assert change(books, first, dated="2031-02-08").status_code == 200
    assert approve(books, first).json()["state"] == "applied"
    assert opened(books, second)["state"] == "ready" and approve(books, second).json()["state"] == "applied"
    assert [r[0] for r in made(rid)] == ["2031-02-07", "2031-02-08"]
