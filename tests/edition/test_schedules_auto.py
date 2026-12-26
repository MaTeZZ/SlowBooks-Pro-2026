# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Invoices that go out by themselves: once, within what was allowed, and
never when something is in doubt. The app stopped at each point included."""

import os
import subprocess
import sys
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa

import app.database as database
from app.edition import daily, schedules, store
from tests.edition.schedule_books import (  # noqa: F401  (fixtures)
    YESTERDAY, approve, books, choose, counts, inbox, ledger, rows, schedule, served, smtp, sql,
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
    (lambda c, r: choose(c, r, "auto", max_amount="99.99"), "over your limit of 99.99"),
    (lambda c, r: sql("UPDATE recurring_invoice_lines SET rate = 101"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE recurring_invoice_lines SET description = 'other'"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE customers SET email = 'thief@evil.test'"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE recurring_invoices SET end_date = '2099-01-01'"), "changed after this was allowed"),
    (lambda c, r: sql("UPDATE users SET is_active = 0 WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE users SET role = 'readonly' WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE users SET expires_on = '2020-01-01' WHERE username = 'pat'"), "can no longer approve"),
    (lambda c, r: sql("UPDATE edition_schedule_rules SET ends_on = '2020-01-01'"), "allowed until 2020-01-01"),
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
    assert found[-1]["state"] == "ready", "nothing about the oldest is unusual"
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
    assert smtp.mail == [] and "not the 99.00" in card["note"] and card["kind"] == "invoice_email"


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
    assert smtp.mail == [] and ledger() == [] and inbox(books) == [] and len(books.get("/api/invoices").json()) == 1


def test_a_card_and_the_run_never_both_send(books, smtp):
    """The same installment, by a yes and by several runs at once."""
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    # the card is open while the choice is already "auto": as it is between two windows
    sql("UPDATE edition_schedule_rules SET mode = 'auto', max_amount = '500', content_hash = :h", h=_content(rid))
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
        rec = schedules._schedule(db, rid)
        return schedules.content_of(rec, schedules.mail_for(db, type("R", (), {"recipient": None, "cc": None}), rec))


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
        assert card["kind"] == "invoice_email" and row["origin"] == "card"
        assert any(suspended()) == (state == "unclear")
        assert approve(books, card).json()["state"] == "applied" and len(smtp.mail) == 1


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
