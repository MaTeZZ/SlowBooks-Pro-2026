# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Invoices that go out by themselves: once, within what was allowed, and
never when something is in doubt. The app stopped at each point included."""

import os
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

import app.database as database
from app.edition import cards, daily, schedules, store
from tests.edition.schedule_books import (  # noqa: F401  (fixtures)
    A_PW, YESTERDAY, _sign_in, approve, books, choose, counts, inbox, ledger, rows, schedule, served, smtp, sql,
)

DAYS = {n: (date.today() - timedelta(days=n)).isoformat() for n in (3, 10, 40)}


def suspended():
    return [r["suspended"] for r in rows(sa.select(store.schedule_rules))]


def test_it_is_made_emailed_and_marked_once(books, smtp):
    rid = schedule(books, tax_rate=0.1)
    choose(books, rid, "auto")
    schedules.run()
    schedules.run()
    (invoice,) = books.get("/api/invoices").json()
    assert (invoice["status"], invoice["date"], float(invoice["total"])) == ("sent", YESTERDAY, 110)
    assert [to for to, _ in smtp.mail] == [["ap@acme.test"]]
    (row,) = ledger()
    assert (row["state"], row["origin"], row["invoice_id"], row["amount"], row["recipient"]) == ("sent", "auto", invoice["id"], "110.00", "ap@acme.test")
    assert inbox(books) == []
    assert sql("SELECT DISTINCT username FROM audit_log WHERE table_name = 'invoices'") == [("pat (schedule)",)]
    assert [e["actor"] for e in rows(sa.select(store.evidence).where(store.evidence.c.event == "sent_by_itself"))] == ["pat"]


@pytest.mark.parametrize("change, said", [
    (lambda c, r: choose(c, r, "auto", max_amount="99.99"), "$100.00, over your limit of $99.99"),
    (lambda c, r: sql("UPDATE recurring_invoice_lines SET rate = 101"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE recurring_invoice_lines SET description = 'other'"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE customers SET email = 'thief@evil.test'"), "changed from ap@acme.test to thief@evil.test after this was allowed"),
    (lambda c, r: sql("UPDATE recurring_invoices SET end_date = '2099-01-01'"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE users SET is_active = 0 WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE users SET role = 'readonly' WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE users SET expires_on = '2020-01-01' WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE edition_schedule_rules SET ends_on = '2020-01-01'"), "allowed until Jan 1, 2020"),
    (lambda c, r: sql("DELETE FROM settings WHERE key = 'smtp_host'"), "Email is not set up"),
    (lambda c, r: sql("INSERT INTO settings (key, value) VALUES ('email_safe_mode_enabled', 'true'), ('email_safe_mode_redirect_to', 'me@b.test')"), "test mode"),
    (lambda c, r: sql("INSERT INTO settings (key, value) VALUES ('sign_in_restore_mark', 'new')"), "restored from a backup"),
    (lambda c, r: sql("INSERT INTO settings (key, value) VALUES ('closing_date', :d)", d=date.today().isoformat()), "closing date"),
])
def test_any_doubt_makes_it_a_card(books, smtp, change, said):
    rid = schedule(books)
    choose(books, rid, "auto")
    change(books, rid)
    before = counts()
    schedules.run()
    found = rows(sa.select(store.proposals).where(store.proposals.c.state != "rejected"))
    assert [(p["state"], p["tier"], p["origin"]) for p in found] == [("needs_you", "single", "schedule")]
    assert said in found[0]["note"]
    assert counts() == before and smtp.mail == [] and ledger() == []


@pytest.mark.parametrize("start, frequency, said, cards", [
    (DAYS[10], "monthly", "due since", 1),
    (DAYS[40], "monthly", "2 invoices", 2),
    (DAYS[3], "daily", "4 invoices", 4),
])
def test_what_was_missed_waits_together(books, smtp, start, frequency, said, cards):
    rid = schedule(books, start=start, frequency=frequency)
    choose(books, rid, "auto")
    schedules.run()
    found = inbox(books)
    assert len(found) == cards and all(c["tier"] == "batch" and said in c["note"] for c in found)
    late = start == DAYS[40]  # due ten days ago
    assert found[-1]["state"] == ("needs_you" if late else "ready") and ("late already" in (found[-1]["reason"] or "")) == late, "nothing else about the oldest is unusual"
    assert smtp.mail == []


def test_it_waits_for_a_sign_in(books, smtp, monkeypatch):
    rid = schedule(books)
    choose(books, rid, "auto")
    monkeypatch.setattr(daily, "_signed_in", set())
    schedules.run()
    assert ledger() == [] and rows(sa.select(store.proposals)) == [] and smtp.mail == []
    books.get("/api/auth/status")  # the sign-in screen's own reading is not a sign-in
    books.get("/health")
    assert not daily.someone_signed_in()
    books.get("/api/settings")
    schedules.run()
    assert len(smtp.mail) == 1


def test_pause_restore_and_an_accountants_copy_stop_it(books, smtp, monkeypatch):
    from app.services import accountants_copy, auth
    from app.services.settings_service import set_setting

    choose(books, schedule(books), "auto")
    choose(books, schedule(books), "ask")
    assert books.put("/api/edition/settings", json={"paused": True}).status_code == 200
    schedules.run()
    books.put("/api/edition/settings", json={"paused": False})
    with monkeypatch.context() as m:
        m.setattr(auth, "restore_under_way", lambda: True)
        schedules.run()
    with database.SessionLocal() as db:
        set_setting(db, accountants_copy.KEY_ID, "copy")
        db.commit()
    schedules.run()
    assert ledger() == [] and smtp.mail == [] and rows(sa.select(store.proposals)) == []
    sql("DELETE FROM settings WHERE key = :k", k=accountants_copy.KEY_ID)
    schedules.run()
    assert len(smtp.mail) == 1 and len(rows(sa.select(store.proposals))) == 1


def test_a_pause_takes_hold_between_two(books, smtp, monkeypatch):
    for _ in range(3):
        choose(books, schedule(books), "auto")
    real = schedules._email

    def pause_after(*a):
        out = real(*a)
        store.save_setting("paused", "1", "pat")
        return out

    monkeypatch.setattr(schedules, "_email", pause_after)
    schedules.run()
    assert len(smtp.mail) == 1
    asked = iter([False, True])
    monkeypatch.setattr(schedules, "_email", real)
    store.save_setting("paused", "0", "pat")
    schedules.run(lambda: next(asked))  # stopping: _recover ran, nothing after it
    assert len(smtp.mail) == 1


def test_the_days_limit_is_kept_over_a_restart(books, smtp, monkeypatch):
    monkeypatch.setattr(schedules, "A_DAY", 2)
    ids = [schedule(books) for _ in range(4)]
    for rid in ids[:3]:
        choose(books, rid, "auto")
    schedules.run()
    assert len(smtp.mail) == 2
    choose(books, ids[3], "auto")
    schedules.run()  # counted from the ledger, not from memory
    assert len(smtp.mail) == 2
    assert [c["state"] for c in inbox(books)] == ["ready", "ready"] and "2 invoices went out" in inbox(books)[0]["note"]


@pytest.mark.parametrize("mode, state, said", [("refuse", "failed", "did not go out"), ("drop", "unclear", "may or may not have gone out")])
def test_an_email_that_does_not_go_stops_them_all(books, smtp, mode, state, said):
    first, second = schedule(books), schedule(books)
    choose(books, first, "auto")
    choose(books, second, "auto")
    smtp.mode = mode
    schedules.run()
    assert all(said in s for s in suspended())
    assert len(books.get("/api/invoices").json()) == 1, "the second was not even made"
    assert said in books.get("/api/edition/schedules").json()["rules"][str(second)]["suspended"]
    assert ledger()[0]["state"] == state
    unsent, waiting = sorted(inbox(books), key=lambda c: c["subject"])
    assert (unsent["kind"], unsent["state"]) == ("invoice_email", "needs_you") and said in unsent["note"]
    assert waiting["kind"] == "recurring" and said in waiting["note"]
    # again and again, a restart included: it is the person's now
    smtp.mode, sent = "ok", len(smtp.mail)
    schedules.run()
    assert len(smtp.mail) == sent and len(inbox(books)) == 2
    assert approve(books, unsent).json()["state"] == "applied"
    assert len(smtp.mail) == sent + 1 and ledger()[0]["state"] == "sent"
    assert books.get("/api/invoices").json()[0]["status"] == "sent"
    # and the choice, made again, starts them again
    choose(books, second, "auto")
    schedules.run()
    assert len(smtp.mail) == sent + 2 and inbox(books) == []


def test_the_unsent_card_can_be_left(books, smtp):
    choose(books, schedule(books), "auto")
    smtp.mode = "refuse"
    schedules.run()
    (card,) = inbox(books)
    books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]})
    smtp.mode = "ok"
    schedules.run()
    assert inbox(books) == [] and smtp.mail == []


def test_an_amount_that_moved_is_not_emailed(books, smtp, monkeypatch):
    choose(books, schedule(books), "auto")
    monkeypatch.setattr(schedules, "preview", lambda *_: {"total": "99.00"})
    schedules.run()
    (card,) = inbox(books)
    assert smtp.mail == [] and "came to $100.00, not the $99.00" in card["note"] and card["kind"] == "invoice_email"


def test_generate_pressed_at_the_same_moment_leaves_it_to_the_person(books, smtp, monkeypatch):
    rid = schedule(books)
    choose(books, rid, "auto")
    real = schedules.preview

    def and_someone_presses(*a):
        out = real(*a)
        assert books.post(f"/api/recurring/{rid}/generate", json={"occurrence": YESTERDAY}).status_code == 200
        return out

    monkeypatch.setattr(schedules, "preview", and_someone_presses)
    schedules.run()
    schedules.run()
    (card,) = inbox(books)  # made elsewhere: it is offered, as any other
    assert smtp.mail == [] and card["kind"] == "invoice_email" and len(books.get("/api/invoices").json()) == 1


def test_a_card_and_the_run_never_both_send(books, smtp):
    """The same installment, by a yes and by several runs at once."""
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    # the card is open while the choice is already "auto": as it is between two windows
    sql("UPDATE edition_schedule_rules SET mode = 'auto', max_amount = '500', content_hash = :h, agreed = :a",
        h=_content(rid), a='["ap@acme.test", ""]')
    ready = threading.Barrier(4)

    def go(work):
        ready.wait()
        work()

    work = [schedules.run, schedules.run, schedules.run, lambda: approve(books, card)]
    threads = [threading.Thread(target=go, args=(w,)) for w in work]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert len(smtp.mail) == 1 and len(books.get("/api/invoices").json()) == 1 and len(ledger()) == 1


def test_several_runs_at_once_send_once(books, smtp):
    choose(books, schedule(books), "auto")
    threads = [threading.Thread(target=schedules.run) for _ in range(4)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert len(smtp.mail) == 1 and [r["state"] for r in ledger()] == ["sent"]


def test_a_card_waits_while_the_run_has_the_installment(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    with store.write() as c:
        c.execute(sa.insert(store.sent_ledger).values(key=card["subject"], recurring_id=rid, occurrence=YESTERDAY, state="making", origin="auto", day=YESTERDAY, started_at=store.now()))
    answer = approve(books, card)
    assert answer.status_code == 409 and "just now" in answer.json()["detail"]
    sql("UPDATE edition_sent_ledger SET state = 'sent'")
    assert "emailed already" in approve(books, card).json()["detail"]
    assert smtp.mail == [] and books.get("/api/invoices").json() == []


def _content(rid):
    with database.SessionLocal() as db:
        return schedules.content_of(schedules._schedule(db, rid))


# -- where it goes ---------------------------------------------------------------


def as_the_dialog(client, rid, **typed):
    """Save "auto" with the addresses it showed, left as they are."""
    rule = client.get("/api/edition/schedules").json()["rules"][str(rid)]
    return choose(client, rid, "auto", **{"recipient": rule["sends_to"], "cc": rule["sends_cc"] or None, **typed})


def contact(client, rid, email):
    customer = client.get(f"/api/recurring/{rid}").json()["customer_id"]
    made = client.post(f"/api/customers/{customer}/contacts", json={"first_name": email.split("@")[0], "email": email, "receives_invoices": True})
    assert made.status_code == 201, made.text
    return f"/api/customers/{customer}/contacts/{made.json()['id']}"


def next_one():
    sql("UPDATE recurring_invoices SET next_due = :d", d=date.today().isoformat())


def test_a_new_address_is_asked_about_once(books, smtp):
    rid = schedule(books, email="old@acme.test")
    rule = as_the_dialog(books, rid)
    assert (rule["recipient"], rule["cc"], rule["own_to"]) == (None, None, "old@acme.test")
    sql("UPDATE customers SET email = 'new@acme.test'")
    assert "from old@acme.test to new@acme.test" in books.get("/api/edition/schedules").json()["rules"][str(rid)]["suspended"]
    schedules.run()
    schedules.run()
    (card,) = inbox(books)
    assert "from old@acme.test to new@acme.test" in card["note"] and "the next ones go there by themselves" in card["note"]
    assert smtp.mail == [] and card["state"] == "needs_you"
    assert approve(books, card).json()["state"] == "applied"
    next_one()
    schedules.run()
    assert [to for to, _ in smtp.mail] == [["new@acme.test"]] * 2 and inbox(books) == []
    sql("UPDATE customers SET email = 'third@acme.test'")
    sql("DELETE FROM invoices")
    sql("DELETE FROM edition_sent_ledger")
    next_one()
    schedules.run()
    assert "from new@acme.test to third@acme.test" in inbox(books)[0]["note"] and len(smtp.mail) == 2


@pytest.mark.parametrize("answer", ["not this", "another address", "not sent"])
def test_only_a_yes_to_the_new_address_counts(books, smtp, answer):
    rid = schedule(books)
    as_the_dialog(books, rid)
    sql("UPDATE customers SET email = 'new@acme.test'")
    schedules.run()
    (card,) = inbox(books)
    at = f"/api/edition/proposals/{card['ref']}"
    seen = books.get(at).json()
    if answer == "not this":
        assert books.post(f"{at}/reject", json={"content_hash": seen["content_hash"]}).status_code == 200
        assert books.post(f"/api/edition/schedules/{rid}/skip", json={"occurrence": YESTERDAY}).status_code == 200
    elif answer == "another address":
        changed = books.post(f"{at}/change", json={"content_hash": seen["content_hash"], "fields": {"2.body.recipient": "once@acme.test"}})
        assert changed.status_code == 200, changed.text
        assert approve(books, card).json()["state"] == "applied"
    else:
        smtp.mode = "refuse"
        assert approve(books, card).json()["state"] == "failed"
        smtp.mode = "ok"
    sent = len(smtp.mail)
    next_one()
    schedules.run()
    assert len(smtp.mail) == sent
    assert any("from ap@acme.test to new@acme.test" in (c["note"] or "") and date.today().isoformat() in c["subject"] for c in inbox(books))


def test_copies_follow_the_contacts_and_a_change_is_asked_about(books, smtp):
    rid = schedule(books)
    gone = contact(books, rid, "ex@acme.test")
    as_the_dialog(books, rid)
    assert books.delete(gone).status_code in (200, 204)
    schedules.run()
    (card,) = inbox(books)
    assert "copies went to ex@acme.test" in card["note"] and "nobody now" in card["note"] and smtp.mail == []
    assert approve(books, card).json()["state"] == "applied"
    assert smtp.mail[0][0] == ["ap@acme.test"]


def test_a_typed_address_and_no_copies_stay_whatever_the_customer_has(books, smtp):
    rid = schedule(books)
    contact(books, rid, "boss@acme.test")
    rule = as_the_dialog(books, rid, recipient="typed@acme.test", cc="")
    assert (rule["recipient"], rule["cc"]) == ("typed@acme.test", "")
    sql("UPDATE customers SET email = 'new@acme.test'")
    contact(books, rid, "more@acme.test")
    schedules.run()
    assert [to for to, _ in smtp.mail] == [["typed@acme.test"]] and inbox(books) == []


def test_the_card_for_an_unsent_email_adds_no_copy(books, smtp):
    rid = schedule(books)
    contact(books, rid, "ex@acme.test")
    as_the_dialog(books, rid, cc="")
    smtp.mode = "refuse"
    schedules.run()
    smtp.mode = "ok"
    (card,) = inbox(books)
    assert approve(books, card).json()["state"] == "applied"
    assert [to for to, _ in smtp.mail] == [["ap@acme.test"]]


def test_a_refused_copy_is_said_with_the_schedule(books, smtp):
    rid = schedule(books)
    choose(books, rid, "auto", cc="gone@acme.test")
    smtp.refuses = {"gone@acme.test"}
    schedules.run()
    rule = books.get("/api/edition/schedules").json()["rules"][str(rid)]
    assert [to for to, _ in smtp.mail] == [["ap@acme.test"]] and ledger()[0]["state"] == "sent"
    assert "refused a copy to: gone@acme.test" in rule["note"] and rule["suspended"] is None and inbox(books) == []
    assert books.get("/api/invoices").json()[0]["status"] == "sent"
    sql("UPDATE edition_sent_ledger SET started_at = '2020-01-01T00:00:00+00:00'")
    assert choose(books, rid, "auto")["note"] is None, "of the choice before this one"


# -- what makes it ask -----------------------------------------------------------


@pytest.mark.parametrize("change, said", [
    ("UPDATE customers SET is_active = 0", "not an active customer"),
    ("UPDATE customers SET credit_limit = 10", "credit limit"),
])
def test_it_asks_when_a_card_would_say_something(books, smtp, change, said):
    choose(books, schedule(books), "auto")
    sql(change)
    schedules.run()
    (card,) = inbox(books)
    assert said in card["note"] and (card["state"], card["tier"]) == ("needs_you", "single")
    assert smtp.mail == [] and ledger() == [] and books.get("/api/invoices").json() == []


def test_not_this_holds_the_next_day_too(books, smtp, monkeypatch):
    monkeypatch.setattr(schedules, "A_DAY", 1)
    first, second = schedule(books), schedule(books)
    choose(books, first, "auto")
    choose(books, second, "auto")
    schedules.run()
    (card,) = inbox(books)
    assert books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]}).status_code == 200
    sql("UPDATE edition_sent_ledger SET day = :d", d=YESTERDAY)
    schedules.run()
    assert len(smtp.mail) == 1 and len(ledger()) == 1 and inbox(books) == []
    choose(books, second, "auto")
    schedules.run()
    (again,) = inbox(books)  # saving the choice is no yes to the one that was refused
    assert len(smtp.mail) == 1 and (again["state"], again["tier"]) == ("needs_you", "single")
    assert f"not this to the one due {cards.day(YESTERDAY)}" in again["note"]
    assert approve(books, again).json()["state"] == "applied"
    sql("UPDATE recurring_invoices SET next_due = :d WHERE id = :i", d=date.today().isoformat(), i=second)
    schedules.run()
    assert len(smtp.mail) == 3 and inbox(books) == [], "the ones after it go by themselves"


@pytest.mark.parametrize("change", ["UPDATE customers SET email = NULL", "DELETE FROM settings WHERE key = 'smtp_host'"], ids=["address", "server"])
def test_what_waited_for_an_email_address_or_server_is_asked_again(books, smtp, change):
    (host,), = sql("SELECT value FROM settings WHERE key = 'smtp_host'")
    rid = schedule(books)
    choose(books, rid, "auto")
    sql(change)
    schedules.run()
    assert "not emailed" in inbox(books)[0]["note"]
    sql("UPDATE customers SET email = 'ap@acme.test'")
    sql("INSERT INTO settings (key, value) SELECT 'smtp_host', :h WHERE NOT EXISTS (SELECT 1 FROM settings WHERE key = 'smtp_host')", h=host)
    schedules.run()
    (card,) = inbox(books)
    assert smtp.mail == [] and "still waits for you" in card["note"] and card["state"] == "ready"
    assert approve(books, card).json()["state"] == "applied"
    assert [to for to, _ in smtp.mail] == [["ap@acme.test"]]


@pytest.fixture
def a_day_ahead(monkeypatch):
    """The computer's day is already tomorrow's in UTC."""
    if not hasattr(time, "tzset"):
        pytest.skip("this system has no time zone to set")
    monkeypatch.setenv("TZ", "AHEAD-23:59")
    time.tzset()
    yield date.today().isoformat()
    monkeypatch.undo()
    time.tzset()


def test_after_a_restore_it_asks_by_the_day_it_is_here(a_day_ahead, books, smtp):
    rid = schedule(books, start=a_day_ahead)
    choose(books, rid, "auto")
    sql("INSERT INTO settings (key, value) VALUES ('sign_in_restore_mark', 'new')")
    assert _sign_in(books, "pat", A_PW).status_code == 200
    choose(books, rid, "auto")
    schedules.run()
    (card,) = inbox(books)
    assert "may have this invoice already" in card["note"] and smtp.mail == []


def backup(client):
    made = client.post("/api/backups", json={})
    assert made.status_code in (200, 201), made.text
    database.engine.dispose()
    database.forget_company_engines()
    return made.json()["filename"]


def restore(client, name):
    done = client.post("/api/backups/restore", json={"filename": name})
    assert done.status_code == 200, done.text
    assert _sign_in(client, "pat", A_PW).status_code == 200
    client.get("/api/edition/count")


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("used", [False, True], ids=["before the Inbox", "with the Inbox"])
def test_a_restored_backup_sends_nothing_a_second_time(books, smtp, mode, used):
    rid = schedule(books)
    if used:
        choose(books, rid, "press")
    kept = backup(books)
    choose(books, rid, "auto")
    schedules.run()
    assert len(smtp.mail) == 1
    restore(books, kept)
    choose(books, rid, mode)
    schedules.run()
    (card,) = inbox(books)
    assert len(smtp.mail) == 1 and (card["state"], card["tier"], card["note"]) == ("needs_you", "single", store.MAY_HAVE_IT)


@pytest.mark.parametrize("what", ["ready", "new address", "made elsewhere", "over the limit", "email refused"])
def test_after_a_restore_every_waiting_card_says_so(books, smtp, what):
    rid = schedule(books)
    choose(books, rid, "auto" if what in ("new address", "made elsewhere") else "ask")
    if what == "new address":
        sql("UPDATE customers SET email = 'new@acme.test'")
    if what == "made elsewhere":
        books.post("/api/memorized/enter-due")
    if what == "over the limit":
        sql("UPDATE customers SET credit_limit = 10")
    schedules.run()
    (card,) = inbox(books)
    if what == "email refused":
        smtp.mode = "refuse"
        approve(books, card)
        smtp.mode = "ok"
    kept = backup(books)
    assert approve(books, card).json()["state"] == "applied" and len(smtp.mail) == 1
    restore(books, kept)
    schedules.run()
    sql("UPDATE customers SET credit_limit = NULL")  # what it waited for before is gone
    (again,) = inbox(books)
    seen = books.get(f"/api/edition/proposals/{again['ref']}").json()
    assert again["note"].count(store.MAY_HAVE_IT) == seen["note"].count(store.MAY_HAVE_IT) == 1
    assert seen["state"] in ("needs_you", "failed") and seen["tier"] == "single", "never one of a batch"


# -- made in another way ----------------------------------------------------------


def _cron():
    from app.services import scheduler

    with database.SessionLocal() as db:
        db.info["acting_username"] = scheduler.SCHEDULED_RUN
        scheduler.catch_up_recurring(db)


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("make", [
    lambda c, rid: c.post("/api/memorized/enter-due"),
    lambda c, rid: _cron(),
    lambda c, rid: c.post(f"/api/recurring/{rid}/generate", json={"dated": date.today().isoformat()}),
], ids=["enter all due", "cron", "by hand"])
def test_an_invoice_made_elsewhere_is_offered_once(books, smtp, mode, make):
    rid = schedule(books)
    choose(books, rid, mode)
    make(books, rid)
    schedules.run()
    schedules.run()
    (card,) = inbox(books)
    assert (card["kind"], card["tier"], card["state"]) == ("invoice_email", "single", "needs_you") and "made, but not emailed" in card["note"]
    assert smtp.mail == [] and len(ledger()) == 1
    assert approve(books, card).json()["state"] == "applied"
    schedules.run()
    assert [to for to, _ in smtp.mail] == [["ap@acme.test"]] and inbox(books) == [] and ledger()[0]["state"] == "sent"
    assert len(books.get("/api/invoices").json()) == 1


def test_an_invoice_made_elsewhere_that_is_left_or_seen_to_stays_so(books, smtp):
    before, left, marked, pressed = (schedule(books) for _ in range(4))
    made = {}
    for rid in (before, left, marked, pressed):
        if rid != before:
            choose(books, rid, "press" if rid == pressed else "auto")
        made[rid] = books.post(f"/api/recurring/{rid}/generate", json={}).json()["invoice_ids"][0]
    sql("UPDATE invoices SET created_at = '2020-01-01 00:00:00' WHERE id = :i", i=made[before])
    choose(books, before, "auto")
    assert books.post(f"/api/invoices/{made[marked]}/send").status_code == 200
    schedules.run()
    (card,) = inbox(books)
    assert card["subject"] == f"recurring:{left}:invoice-{made[left]}"
    books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]})
    schedules.run()
    assert inbox(books) == [] and smtp.mail == []


@pytest.mark.parametrize("paused", [False, True])
def test_a_choice_saved_again_does_not_lose_what_was_made_elsewhere(books, smtp, paused):
    rid = schedule(books)
    choose(books, rid, "auto")
    sql("UPDATE edition_schedule_rules SET set_at = '2020-01-01T00:00:00+00:00'")
    store.save_setting("paused", "1" if paused else "0", "pat")
    assert books.post("/api/memorized/enter-due").json()["invoices_created"] == 1
    sql("UPDATE invoices SET created_at = '2020-01-02 00:00:00'")
    choose(books, rid, "auto", max_amount="600")
    store.save_setting("paused", "0", "pat")
    schedules.run()
    schedules.run()
    (card,) = inbox(books)
    assert "made, but not emailed" in card["note"] and smtp.mail == []
    assert approve(books, card).json()["state"] == "applied" and len(smtp.mail) == 1


@pytest.mark.parametrize("to", ["test mode", "the owner", "the customer"])
def test_only_an_email_to_the_customer_closes_the_card(books, smtp, to):
    rid = schedule(books)
    choose(books, rid, "auto")
    books.post("/api/memorized/enter-due")
    schedules.run()
    invoice = books.get("/api/invoices").json()[0]["id"]
    if to == "test mode":
        sql("INSERT INTO settings (key, value) VALUES ('email_safe_mode_enabled', 'true'), ('email_safe_mode_redirect_to', 'me@b.test')")
    sent = books.post(f"/api/invoices/{invoice}/email", json={"recipient": "me@b.test", "cc": ""} if to == "the owner" else {})
    assert sent.status_code == 200, sent.text
    sql("UPDATE settings SET value = 'false' WHERE key = 'email_safe_mode_enabled'")
    schedules.run()
    schedules.run()
    if to == "the customer":
        assert inbox(books) == [] and ledger()[0]["state"] == "sent"
        return
    (card,) = inbox(books)
    seen = books.get(f"/api/edition/proposals/{card['ref']}").json()
    assert "already sent to me@b.test" in seen["reason"] and ledger()[0]["state"] == "made"
    assert approve(books, card).json()["state"] == "applied"
    assert [mail[0] for mail in smtp.mail] == [["me@b.test"], ["ap@acme.test"]]


def test_an_email_by_hand_counts_when_no_address_is_on_file(books, smtp):
    rid = schedule(books, email=None)
    choose(books, rid, "ask")
    books.post("/api/memorized/enter-due")
    schedules.run()
    assert "not emailed" in inbox(books)[0]["note"]
    invoice = books.get("/api/invoices").json()[0]["id"]
    assert books.post(f"/api/invoices/{invoice}/email", json={"recipient": "real@acme.test"}).status_code == 200
    schedules.run()
    assert inbox(books) == [] and ledger()[0]["state"] == "sent"


def test_a_refused_address_put_right_on_the_invoice_itself(books, smtp):
    """The person did what the card said, from the invoice's own page."""
    rid = schedule(books)
    choose(books, rid, "auto")
    smtp.mode = "refuse"
    schedules.run()
    schedules.run()
    assert len(inbox(books)) == 1
    smtp.mode = "ok"
    invoice = books.get("/api/invoices").json()[0]["id"]
    assert books.post(f"/api/invoices/{invoice}/email", json={"recipient": "real@acme.test"}).status_code == 200
    books.post(f"/api/invoices/{invoice}/send")
    schedules.run()
    assert inbox(books) == [] and len(smtp.mail) == 1


@pytest.mark.parametrize("saved_again", [False, True])
def test_the_days_limit_does_not_count_what_was_made_elsewhere(books, smtp, monkeypatch, saved_again):
    monkeypatch.setattr(schedules, "A_DAY", 1)
    first, second = schedule(books), schedule(books)
    choose(books, first, "auto")
    books.post(f"/api/recurring/{first}/generate", json={})
    if saved_again:
        choose(books, first, "auto")
    choose(books, second, "auto")
    schedules.run()
    assert len(smtp.mail) == 1


# -- the company file is busy -----------------------------------------------------


def _preview(db):
    """The session of dry_run: on a connection of its own."""
    return isinstance(db.get_bind(), sa.engine.Connection)


def _locked(*_a, **_k):
    raise sa.exc.OperationalError("UPDATE", {}, Exception("database is locked"))


def test_a_file_too_busy_to_make_it_is_tried_again(books, smtp, monkeypatch):
    import app.routes.recurring as recurring
    from app.services.recurring_service import InstallmentBusy

    rid = schedule(books)
    choose(books, rid, "auto")
    with monkeypatch.context() as m:
        def busy(rec_id, db, **_):
            m.setattr(store, "write", _locked)  # as is the row's own removal
            raise InstallmentBusy(schedules._schedule(db, rec_id))

        real = recurring.generate_one
        m.setattr(recurring, "generate_one", lambda rec_id, db, **k: real(rec_id, db=db, **k) if _preview(db) else busy(rec_id, db))
        schedules.run()
    assert [r["state"] for r in ledger()] == ["making"] and smtp.mail == []
    sql("UPDATE edition_sent_ledger SET started_at = '2020-01-01T00:00:00+00:00'")
    schedules.run()
    schedules.run()
    assert len(smtp.mail) == 1 and [r["state"] for r in ledger()] == ["sent"] and len(books.get("/api/invoices").json()) == 1


@pytest.mark.parametrize("at", ["made", "sending", "sent"])
def test_a_file_too_busy_to_write_down_what_was_done(books, smtp, monkeypatch, at):
    choose(books, schedule(books), "auto")
    with monkeypatch.context() as m:
        real = schedules._write_down
        m.setattr(schedules, "_write_down", lambda key, **v: _locked() if v.get("state") == at else real(key, **v))
        if at == "sent":
            m.setattr(schedules, "_emailed", _locked)
        schedules.run()
    sql("UPDATE edition_sent_ledger SET started_at = '2020-01-01T00:00:00+00:00'")
    schedules.run()
    schedules.run()
    if at == "sent":
        assert inbox(books) == [] and [r["state"] for r in ledger()] == ["sent"]
    else:
        (card,) = inbox(books)
        assert "made, but not emailed" in card["note"] and smtp.mail == []
        assert approve(books, card).json()["state"] == "applied"
    assert len(smtp.mail) == 1 and len(books.get("/api/invoices").json()) == 1


def test_a_run_that_was_taken_for_left_behind_does_not_send_as_well(books, smtp, monkeypatch):
    """A computer that slept in the middle: the other worker has offered the
    invoice, and a person has sent it."""
    import app.routes.recurring as recurring

    choose(books, schedule(books), "auto")
    real = recurring.generate_one

    def slowly(rec_id, db, **k):
        out = real(rec_id, db=db, **k)
        if not _preview(db):
            monkeypatch.setattr(recurring, "generate_one", real)
            sql("UPDATE edition_sent_ledger SET started_at = '2020-01-01T00:00:00+00:00'")
            schedules.run()
            (card,) = inbox(books)
            assert approve(books, card).json()["state"] == "applied"
        return out

    monkeypatch.setattr(recurring, "generate_one", slowly)
    schedules.run()
    assert len(smtp.mail) == 1 and [r["state"] for r in ledger()] == ["sent"] and inbox(books) == []


def test_a_pause_is_said_with_every_schedule(books, smtp, monkeypatch):
    woken = []
    monkeypatch.setattr(daily, "wake", lambda: woken.append(1))
    press, ask, auto = schedule(books), schedule(books), schedule(books)
    choose(books, ask, "ask")
    assert books.put("/api/edition/settings", json={"paused": True}).status_code == 200
    assert "All automation is paused" in choose(books, auto, "auto")["suspended"], "it can be chosen, and the answer says so"
    rules = books.get("/api/edition/schedules").json()["rules"]
    assert all(rules[str(r)]["suspended"] == schedules.PAUSED and rules[str(r)]["off"] for r in (ask, auto))
    assert rules[str(press)]["suspended"] is None
    woken.clear()
    books.put("/api/edition/settings", json={"paused": False})
    assert woken, "what waited is looked at now"
    rules = books.get("/api/edition/schedules").json()["rules"]
    assert all(rules[str(r)]["suspended"] is None and not rules[str(r)]["off"] for r in (ask, auto))
    schedules.run()
    assert len(smtp.mail) == 1


def test_the_servers_switch_is_said(books, smtp, monkeypatch):
    rid, asked = schedule(books), schedule(books)
    choose(books, rid, "auto")
    choose(books, asked, "ask")
    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "0")
    rules = books.get("/api/edition/schedules").json()["rules"]
    assert all("does nothing by itself on this server" in rules[str(r)]["suspended"] and rules[str(r)]["off"] for r in (rid, asked))
    for body in ({"mode": "ask"}, {"mode": "auto", "max_amount": "500", "password": A_PW}):
        answer = books.put(f"/api/edition/schedules/{rid}", json=body)
        assert answer.status_code == 409 and "SLOWBOOKS_AUTO_ENTER=0" in answer.json()["detail"]
    choose(books, rid, "press")


# -- the app is stopped in the middle -------------------------------------------

KILLED = """
import os, sys
sys.path.insert(0, {root!r})
import app.main
from app.edition import checks, daily, schedules
checks.last_email = lambda: 0
daily._signed_in.add(None)
def die(*a, **k): os._exit(9)
at = {at!r}
if at == "making":
    import app.routes.recurring as r
    schedules.preview = lambda *a: {{"total": "100.00"}}
    r.generate_one = die
if at == "made":
    w = schedules._write_down
    schedules._write_down = lambda key, **v: die() if v.get("state") == "made" else w(key, **v)
if at == "before the email": schedules._email = die
if at == "after the email": checks.email_outcome = die
schedules.run()
"""


@pytest.mark.parametrize("at, invoices, mails, state", [
    ("making", 0, 0, "sent"),
    ("made", 1, 0, "made"),
    ("before the email", 1, 0, "unclear"),
    ("after the email", 1, 1, "sent"),
])
def test_stopped_in_the_middle_nothing_goes_twice(books, smtp, at, invoices, mails, state):
    rid = schedule(books)
    choose(books, rid, "auto")
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "DATABASE_URL": str(database.engine.url)}
    done = subprocess.run([sys.executable, "-c", KILLED.format(root=str(root), at=at)], env=env, cwd=root, capture_output=True, text=True, timeout=80)
    assert done.returncode == 9, done.stderr[-2000:]
    assert (len(books.get("/api/invoices").json()), len(smtp.mail)) == (invoices, mails)
    (left,) = ledger()
    assert left["state"] in ("making", "sending")
    schedules.run()  # another process may still be at it: not touched yet
    assert ledger() == [left] and inbox(books) == [] and len(smtp.mail) == mails
    sql("UPDATE edition_sent_ledger SET started_at = '2020-01-01T00:00:00+00:00'")
    schedules.run()
    schedules.run()
    (row,) = ledger()
    assert row["state"] == state
    assert len(books.get("/api/invoices").json()) == 1
    assert len(smtp.mail) == (1 if state == "sent" else 0)
    if state == "sent":
        assert inbox(books) == [] and books.get("/api/invoices").json()[0]["status"] == "sent"
    else:
        (card,) = inbox(books)
        assert card["kind"] == "invoice_email" and row["origin"] == ("stopped" if state == "unclear" else "card")
        assert any(suspended()) == (state == "unclear")
        assert approve(books, card).json()["state"] == "applied" and len(smtp.mail) == 1
        assert not any(suspended()), "seen to"


# -- each company its own ------------------------------------------------------


def test_each_company_has_its_own_choices_and_mail(books, smtp):
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.edition.schedule_books import A_PW, _sign_in, set_up

    set_up("bravo.db", smtp.server_address[1])
    choose(books, schedule(books, email="a@alpha.test"), "auto")
    other = TestClient(app)
    assert _sign_in(other, "pat", A_PW, "bravo.db").status_code == 200
    choose(other, schedule(other, email="b@bravo.test"), "auto")
    daily.tick()
    assert sorted(to[0] for to, _ in smtp.mail) == ["a@alpha.test", "b@bravo.test"]
    assert len(books.get("/api/invoices").json()) == len(other.get("/api/invoices").json()) == 1
    assert [r["recipient"] for r in ledger()] == ["a@alpha.test"]


def test_the_internal_names_it_calls_are_still_there():
    """No sign-in to send a request with, so upstream's functions are called
    directly: an update that changes one stops here."""
    import inspect

    from app.models.email_log import EmailLog
    from app.routes.invoices.documents import _EmailInvoiceRequest, email_invoice
    from app.routes.invoices.lifecycle import mark_invoice_sent
    from app.routes.recurring import generate_one
    from app.services import recurring_service

    assert list(inspect.signature(generate_one).parameters) == ["rec_id", "dated", "occurrence", "data", "db"]
    assert list(inspect.signature(email_invoice).parameters) == ["invoice_id", "data", "request", "db"]
    assert list(inspect.signature(mark_invoice_sent).parameters) == ["invoice_id", "db"]
    assert set(_EmailInvoiceRequest.model_fields) == {"recipient", "subject", "message", "cc", "bcc"}
    assert list(inspect.signature(recurring_service._advance_next_due).parameters) == ["current", "frequency", "anchor_day"]
    assert EmailLog.__tablename__ == "email_log"
