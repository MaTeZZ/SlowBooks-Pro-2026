# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Recurring invoices that ask first: the choice, the cards, what a yes does,
and that nothing is made or emailed twice. On real company files."""

from datetime import date, timedelta

import pytest
import sqlalchemy as sa

import app.database as database
from app.edition import cards, checks, gatekeeper, proposals, schedules, store
from app.main import app
from tests.edition.schedule_books import (  # noqa: F401  (fixtures)
    YESTERDAY, approve, books, choose, counts, inbox, ledger, rows, schedule, served, smtp, sql,
)

TODAY = date.today()
THREE_MONTHS_AGO = (TODAY - timedelta(days=95)).isoformat()


# -- the preview ---------------------------------------------------------------


def test_a_preview_is_the_real_invoice_and_leaves_nothing(books):
    rid = schedule(books, tax_rate=0.08875, lines=[{"description": "a", "quantity": 1.5, "rate": 33.33, "is_taxable": True}])
    before = counts()
    seen = schedules.preview(rid, YESTERDAY)
    assert counts() == before
    made = books.post(f"/api/recurring/{rid}/generate", json={"occurrence": YESTERDAY}).json()["invoice_ids"][0]
    real = books.get(f"/api/invoices/{made}").json()
    assert (seen["number"], seen["date"], seen["due_date"]) == (real["invoice_number"], real["date"], real["due_date"])
    assert (float(seen["total"]), float(seen["tax"])) == (float(real["total"]), float(real["tax_amount"]))


def test_a_later_installment_is_previewed_after_the_ones_before_it(books):
    rid = schedule(books, start=THREE_MONTHS_AGO)
    with database.SessionLocal() as db:
        due = schedules.installments(schedules._schedule(db, rid))
    before = counts()
    first, third = schedules.preview(rid, due[0]), schedules.preview(rid, due[2])
    assert int(third["number"]) == int(first["number"]) + 2 and third["date"] == due[2]
    assert counts() == before
    with pytest.raises(Exception, match="earlier invoices"):
        daily = schedule(books, start=THREE_MONTHS_AGO, frequency="daily")
        schedules.preview(daily, "9999-12-31")


# -- the choice ----------------------------------------------------------------


def test_nothing_happens_unless_it_was_chosen(books, smtp):
    schedule(books)
    rid = schedule(books)
    choose(books, rid, "press")
    before = counts()
    schedules.run()
    assert inbox(books) == [] and counts() == before and smtp.mail == []


def test_auto_takes_a_password_an_amount_and_an_address(books):
    rid = schedule(books, email=None)
    url = f"/api/edition/schedules/{rid}"
    asked = books.put(url, json={"mode": "auto", "max_amount": "500"})
    assert asked.status_code == 403 and asked.headers["X-Edition-Password"] == "ask"
    assert books.put(url, json={"mode": "auto", "max_amount": "500", "password": "wrong"}).status_code == 403
    right = {"mode": "auto", "password": "alpha-password-1"}
    assert "most an invoice may come to" in books.put(url, json=right).json()["detail"]
    assert "no email address" in books.put(url, json={**right, "max_amount": "500"}).json()["detail"]
    assert "not an email address: nobody" in books.put(url, json={**right, "max_amount": "500", "recipient": "nobody"}).json()["detail"]
    assert "one address" in books.put(url, json={**right, "max_amount": "500", "recipient": "a@b.test, c@d.test"}).json()["detail"]
    assert books.get("/api/edition/schedules").json()["rules"][str(rid)]["mode"] == "press"
    saved = books.put(url, json={**right, "max_amount": "500", "recipient": "a@b.test"})
    assert saved.status_code == 200, saved.text
    rule = books.get("/api/edition/schedules").json()["rules"][str(rid)]
    assert rule == saved.json()
    assert (rule["mode"], rule["max_amount"], rule["sends_to"], rule["set_by"], rule["suspended"]) == ("auto", "500", "a@b.test", "pat", None)
    assert books.put("/api/edition/schedules/999", json={"mode": "ask"}).status_code == 404


def test_a_token_and_a_reader_choose_nothing(books):
    from fastapi.testclient import TestClient

    rid = schedule(books)
    token = books.post("/api/tokens", json={"label": "robot", "role": "bookkeeper"}).json()["token"]
    other = TestClient(app)
    for method, path, body in (("PUT", "", {"mode": "ask"}), ("POST", "/skip", {"occurrence": YESTERDAY})):
        answer = other.request(method, f"/api/edition/schedules/{rid}{path}", json=body, headers={"Authorization": f"Bearer {token}"})
        assert answer.status_code == 403 and "Only a person" in answer.text
    sql("UPDATE users SET role = 'readonly' WHERE username = 'pat'")
    assert books.put(f"/api/edition/schedules/{rid}", json={"mode": "ask"}).status_code == 403


# -- the cards -----------------------------------------------------------------


def test_the_cards_steps_are_what_the_gate_would_have_made(books):
    """Built here as dicts: they must be exactly what check_step returns."""
    import asyncio

    rid = schedule(books)
    choose(books, rid, "ask", cc="copy@acme.test")
    schedules.run()
    steps = proposals.get(inbox(books)[0]["ref"])["steps"]
    assert [s["method"] + " " + s["path"] for s in steps] == [
        f"POST /api/recurring/{rid}/generate", "POST /api/invoices/$1.invoice_ids.0/email", "POST /api/invoices/$1.invoice_ids.0/send",
    ]
    for n, s in enumerate(steps):
        checked, refusal = asyncio.run(gatekeeper.check_step(app, s["method"], s["path"], [], s["body"], None, before=n))
        assert refusal is None, refusal.body
        assert {k: checked[k] for k in ("method", "template", "path", "query", "body")} == {k: s[k] for k in ("method", "template", "path", "query", "body")}
        assert checked["asked"] == []


def test_a_due_invoice_waits_and_a_yes_makes_emails_and_marks_it(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask", cc="copy@acme.test")
    before = counts()
    schedules.run()
    schedules.run()
    assert counts() == before and smtp.mail == [], "a card changes nothing"
    (card,) = inbox(books)
    assert (card["origin"], card["subject"], card["tier"], card["state"], card["proposer"]) == ("schedule", f"recurring:{rid}:{YESTERDAY}", "batch", "ready", "pat")
    done = approve(books, card)
    assert done.status_code == 200 and done.json()["state"] == "applied", done.text
    assert [to for to, _ in smtp.mail] == [["ap@acme.test", "copy@acme.test"]]
    (invoice,) = books.get("/api/invoices").json()
    assert (invoice["status"], invoice["date"]) == ("sent", YESTERDAY)
    (row,) = ledger()
    assert (row["state"], row["origin"], row["invoice_id"], row["recipient"]) == ("sent", "card", invoice["id"], "ap@acme.test")
    schedules.run()
    assert inbox(books) == [] and len(smtp.mail) == 1


def test_what_was_missed_is_made_oldest_first(books, smtp):
    rid = schedule(books, start=THREE_MONTHS_AGO)
    choose(books, rid, "ask")
    schedules.run()
    cards = inbox(books)[::-1]  # the newest comes first in the list
    assert len(cards) == 4
    late = approve(books, cards[2])
    assert late.status_code == 409 and "comes first" in late.json()["detail"]
    assert ledger() == [] and len(inbox(books)) == 4
    for card in cards:
        assert approve(books, card).json()["state"] == "applied"
    assert len(smtp.mail) == 4 and [i["date"] for i in books.get("/api/invoices").json()][-1] == THREE_MONTHS_AGO


def test_a_batch_takes_them_in_order_whatever_the_checks_say(books, smtp, monkeypatch):
    monkeypatch.setattr(checks, "run", lambda *_: [])
    rid = schedule(books, start=THREE_MONTHS_AGO)
    choose(books, rid, "ask")
    schedules.run()
    cards = inbox(books)
    assert "comes first" in approve(books, cards[0]).json()["detail"], "the claim itself refuses it"
    items = [{"ref": c["ref"], "content_hash": c["content_hash"]} for c in cards[::-1]]
    total = str(sum((proposals.money(c["amount"]) or 0) for c in cards))
    answer = books.post("/api/edition/proposals/approve-batch", json={"items": items, "shown_total": total})
    assert answer.status_code == 200 and answer.json()["applied"] == 4, answer.text
    assert len(smtp.mail) == 4


def test_not_now_is_remembered_until_the_choice_is_saved_again(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    assert books.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]}).status_code == 200
    schedules.run()
    assert inbox(books) == []
    choose(books, rid, "ask", recipient="new@acme.test")
    schedules.run()
    (again,) = inbox(books)
    assert again["subject"] == card["subject"]
    assert approve(books, again).json()["state"] == "applied"
    assert smtp.mail[0][0] == ["new@acme.test"]


def test_not_this_to_one_says_so_on_the_ones_that_wait_for_it(books, smtp):
    """The schedule stands at the date that was turned down, so the later ones
    cannot be made: they must not lie under Ready."""
    rid = schedule(books, start=THREE_MONTHS_AGO)
    choose(books, rid, "ask")
    schedules.run()
    first, second = inbox(books)[::-1][:2]
    assert second["state"] == "needs_you" and "late already" in second["reason"], "two months late when it arrives"
    codes = [{c["code"] for c in books.get(f"/api/edition/proposals/{i['ref']}").json()["checks"]} for i in (first, second)]
    assert "later" not in codes[0] and "later" in codes[1], "the page offers to skip the first only"
    assert books.post(f"/api/edition/proposals/{first['ref']}/reject", json={"content_hash": first["content_hash"]}).status_code == 200
    left = inbox(books)
    assert len(left) == 3 and {c["state"] for c in left} == {"needs_you"}
    assert all(c["reason"].startswith("You said not this to the one of ") and "Skip this one" in c["reason"] for c in left)
    refused = approve(books, second)
    assert refused.status_code == 409 and refused.json()["detail"] == left[0]["reason"]
    assert books.post(f"/api/edition/schedules/{rid}/skip", json={"occurrence": THREE_MONTHS_AGO}).status_code == 200
    waiting = inbox(books)
    assert not any("not this" in (c["reason"] or "") for c in waiting) and waiting[0]["state"] == "ready", "they no longer wait for it"
    assert approve(books, second).json()["state"] == "applied" and len(smtp.mail) == 1


def test_saving_the_choice_makes_the_waiting_card_anew(books):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (old,) = inbox(books)
    choose(books, rid, "ask", recipient="new@acme.test")
    assert inbox(books) == []
    assert approve(books, old).status_code == 409
    schedules.run()
    (new,) = inbox(books)
    assert new["ref"] != old["ref"]
    choose(books, rid, "press")
    schedules.run()
    assert inbox(books) == []


def test_a_card_goes_when_the_invoice_was_made_by_hand_or_the_schedule_paused(books, smtp):
    made, paused = schedule(books), schedule(books)
    choose(books, made, "ask")
    choose(books, paused, "ask")
    schedules.run()
    old = {c["subject"].split(":")[1]: c for c in inbox(books)}
    assert books.post(f"/api/recurring/{made}/generate", json={"occurrence": YESTERDAY}).status_code == 200
    # pressed before the loop has noticed: upstream's claim refuses it, and nothing is emailed
    late = approve(books, old[str(made)])
    assert late.status_code == 409 or late.json()["state"] == "failed"
    assert ledger() == [] and smtp.mail == []
    books.put(f"/api/recurring/{paused}", json={"is_active": False})
    schedules.run()
    (email,) = inbox(books)  # the one made by hand can still be emailed from here
    assert email["kind"] == "invoice_email" and len(books.get("/api/invoices").json()) == 1
    books.post(f"/api/edition/proposals/{email['ref']}/reject", json={"content_hash": email["content_hash"]})
    # taken back by the app, not refused by a person: resumed, it is asked again
    sql("UPDATE recurring_invoices SET is_active = 1 WHERE id = :i", i=paused)
    schedules.run()
    assert [c["subject"] for c in inbox(books)] == [f"recurring:{paused}:{YESTERDAY}"]


def test_skip_moves_the_schedule_on_and_takes_the_card_back(books):
    start = (TODAY.replace(day=1) - timedelta(days=1)).isoformat()  # the last day of a month
    rid = schedule(books, start=start)
    choose(books, rid, "ask")
    schedules.run()
    assert len(inbox(books)) >= 1
    url = f"/api/edition/schedules/{rid}/skip"
    wrong = books.post(url, json={"occurrence": "2020-01-31"})
    assert wrong.status_code == 409 and cards.day(start) in wrong.json()["detail"]
    before = sql("SELECT next_due FROM recurring_invoices")
    skipped = books.post(url, json={"occurrence": start})
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["next_due"] > start and sql("SELECT next_due FROM recurring_invoices") != before
    assert all(start not in c["subject"] for c in inbox(books))
    assert books.get("/api/invoices").json() == []
    schedules.run()
    assert all(start not in c["subject"] for c in inbox(books))
    assert sql("SELECT username FROM audit_log WHERE table_name = 'recurring_invoices' ORDER BY id DESC LIMIT 1") == [("pat",)]
    # the next one can be made as if nothing had happened
    assert books.post(f"/api/recurring/{rid}/generate", json={"occurrence": skipped.json()["next_due"]}).status_code == 200


def test_without_an_address_the_card_makes_the_invoice_and_says_so(books, smtp):
    rid = schedule(books, email=None, name="Zed Ltd")
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    assert card["state"] == "needs_you" and "no email address for Zed Ltd" in card["note"] and "not emailed" in card["note"]
    assert approve(books, card).json()["state"] == "applied"
    assert smtp.mail == [] and ledger()[0]["state"] == "made"
    schedules.run()
    assert inbox(books) == [], "nobody asked for an email"


def test_a_card_made_without_an_email_is_made_anew_when_it_can_be_sent(books, smtp):
    """Both reasons, one after the other: the card always says the present one."""
    (host,), = sql("SELECT value FROM settings WHERE key = 'smtp_host'")
    sql("DELETE FROM settings WHERE key = 'smtp_host'")
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    assert inbox(books)[0]["note"].startswith("Email is not set up yet")
    sql("UPDATE customers SET email = NULL")
    schedules.run()
    schedules.run()
    (card,) = inbox(books)
    assert card["note"].startswith("There is no email address") and len(rows(sa.select(store.proposals))) == 2
    sql("INSERT INTO settings (key, value) VALUES ('smtp_host', :h)", h=host)
    sql("UPDATE customers SET email = 'now@acme.test'")
    schedules.run()
    (card,) = inbox(books)
    assert (card["state"], card["note"]) == ("ready", None)
    assert approve(books, card).json()["state"] == "applied" and [to for to, _ in smtp.mail] == [["now@acme.test"]]


def test_an_email_that_fails_is_tried_again_on_the_same_invoice(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    smtp.mode = "refuse"
    (card,) = inbox(books)
    failed = approve(books, card).json()
    assert failed["state"] == "failed" and failed["reason"].startswith("Done as far as step 1 of 3.")
    assert ledger()[0]["state"] == "failed"
    schedules.run()
    assert len(inbox(books)) == 1
    smtp.mode = "ok"
    assert approve(books, card).json()["state"] == "applied"
    assert len(smtp.mail) == 1 and len(books.get("/api/invoices").json()) == 1
    assert ledger()[0]["state"] == "sent"


def test_a_failed_email_sent_from_the_invoice_itself_closes_the_card(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    smtp.mode = "refuse"
    approve(books, inbox(books)[0])
    smtp.mode = "ok"
    invoice = books.get("/api/invoices").json()[0]["id"]
    assert books.post(f"/api/invoices/{invoice}/email", json={}).status_code == 200
    schedules.run()
    assert inbox(books) == [] and ledger()[0]["state"] == "sent" and len(smtp.mail) == 1


def test_an_email_that_may_have_gone_is_not_sent_again_by_the_card(books, smtp):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    smtp.mode = "drop"
    (card,) = inbox(books)
    assert approve(books, card).json()["state"] == "unclear"
    assert ledger()[0]["state"] == "unclear"
    assert approve(books, card).status_code == 409
    schedules.run()
    assert len(smtp.mail) == 1
    smtp.mode = "ok"
    said = books.post(f"/api/edition/proposals/{card['ref']}/resolve", json={"went_through": True}).json()
    assert ledger()[0]["state"] == "sent" and said["state"] == "failed"  # marking it as sent is left
    assert approve(books, card).json()["state"] == "applied"
    assert len(smtp.mail) == 1 and books.get("/api/invoices").json()[0]["status"] == "sent"


def test_a_step_that_cannot_be_sent_does_not_leave_the_card_in_the_middle(books, monkeypatch):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()

    def no(*_a):
        raise proposals.Refused("What $1.id stands for is not there.")

    monkeypatch.setattr(proposals, "fill_in", no)
    (card,) = inbox(books)
    assert approve(books, card).json()["state"] == "failed"
    assert inbox(books)[0]["state"] == "failed" and ledger() == []


def test_after_a_restore_an_earlier_date_says_what_to_look_for(books):
    rid = schedule(books)
    choose(books, rid, "ask")
    from app.services import auth
    from app.services.settings_service import set_setting

    with database.SessionLocal() as db:
        set_setting(db, auth.RESTORE_MARK_SETTING, "another")
        db.commit()
    schedules.run()
    with store.read() as c:
        found = c.execute(sa.select(store.proposals)).one()
    assert found.state == "needs_you" and "restored from a backup" in found.note


def test_a_waiting_card_says_when_its_address_is_no_longer_the_customers(books, smtp):
    rid, typed = schedule(books), schedule(books)
    choose(books, rid, "ask")
    choose(books, typed, "ask", recipient="typed@acme.test")
    schedules.run()
    assert [c["state"] for c in inbox(books)] == ["ready", "ready"]
    sql("UPDATE customers SET email = 'new@acme.test'")
    items = [{"ref": c["ref"], "content_hash": c["content_hash"]} for c in inbox(books)]
    assert books.post("/api/edition/proposals/approve-batch", json={"items": items, "shown_total": "200"}).status_code == 409
    found = {c["subject"].split(":")[1]: c for c in inbox(books)}
    old, kept = found[str(rid)], found[str(typed)]
    assert old["state"] == "needs_you" and "ap@acme.test is not an address you have on file" in old["reason"]
    assert kept["state"] == "ready", "typed with the choice, so it is known"
    assert approve(books, kept).json()["state"] == "applied" and [to for to, _ in smtp.mail] == [["typed@acme.test"]]


def test_a_waiting_card_names_its_copy_and_says_when_it_is_not_wanted_any_more(books, smtp):
    rid, typed = schedule(books), schedule(books)
    customer = books.get(f"/api/recurring/{rid}").json()["customer_id"]
    contact = books.post(f"/api/customers/{customer}/contacts", json={"first_name": "Ex", "email": "ex@acme.test", "receives_invoices": True}).json()
    choose(books, rid, "ask")
    choose(books, typed, "ask", cc="boss@acme.test")
    schedules.run()
    found = {c["subject"].split(":")[1]: c for c in inbox(books)}
    assert "Sends the new invoice by email to ap@acme.test, with a copy to ex@acme.test" in found[str(rid)]["lines"]
    assert {c["state"] for c in found.values()} == {"ready"}
    assert books.put(f"/api/customers/{customer}/contacts/{contact['id']}", json={"receives_invoices": False}).status_code == 200
    items = [{"ref": c["ref"], "content_hash": c["content_hash"]} for c in found.values()]
    assert books.post("/api/edition/proposals/approve-batch", json={"items": items, "shown_total": "200"}).status_code == 409
    found = {c["subject"].split(":")[1]: c for c in inbox(books)}
    assert found[str(typed)]["state"] == "ready", "typed with the choice"
    assert found[str(rid)]["state"] == "needs_you" and "ex@acme.test is on file, but does not get this customer's invoices" in found[str(rid)]["reason"]
    assert smtp.mail == []


def test_an_earlier_versions_records_are_brought_up_to_date(books):
    rid = schedule(books)
    choose(books, rid, "ask")
    for column in ("agreed", "asked", "company_rate"):
        sql(f"ALTER TABLE edition_schedule_rules DROP COLUMN {column}")
    sql("UPDATE edition_meta SET value = '1' WHERE key = 'schema'")
    assert books.get("/api/edition/schedules").json()["rules"][str(rid)]["mode"] == "ask"
    assert sql("SELECT value FROM edition_meta WHERE key = 'schema'") == [(str(store.SCHEMA),)]
    schedules.run()
    assert len(inbox(books)) == 1


def test_a_deleted_schedules_choice_goes_with_it(books):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    assert books.delete(f"/api/recurring/{rid}").status_code == 200
    schedules.run()
    assert rows(sa.select(store.schedule_rules)) == [] and inbox(books) == []


def test_an_app_closed_after_the_card_sent_its_email_knows_it_later(books, smtp, monkeypatch):
    rid = schedule(books)
    choose(books, rid, "ask")
    schedules.run()
    (card,) = inbox(books)
    real = proposals._record

    def lost(step, *a):
        return "unclear" if step["path"].endswith("/email") else real(step, *a)

    with monkeypatch.context() as m:
        m.setattr(proposals, "_record", lost)
        approve(books, card)
    sql("UPDATE edition_steps SET boot_id = 'an earlier start'")
    assert ledger()[0]["state"] == "unclear"
    assert inbox(books)[0]["state"] == "failed"  # marking it as sent is left
    assert ledger()[0]["state"] == "sent"
    assert approve(books, card).json()["state"] == "applied" and len(smtp.mail) == 1


def test_a_schedules_number_used_again_carries_no_permission(books, smtp):
    first = schedule(books, email="one@acme.test")
    choose(books, first, "auto", recipient="one@acme.test")
    customer = books.get(f"/api/recurring/{first}").json()["customer_id"]
    sql("UPDATE recurring_invoices SET created_at = '2020-01-01 00:00:00'")
    choose(books, first, "auto", recipient="one@acme.test")
    assert books.delete(f"/api/recurring/{first}").status_code == 200
    again = books.post("/api/recurring", json={
        "customer_id": customer, "frequency": "monthly", "start_date": YESTERDAY,
        "lines": [{"description": "Service", "quantity": 1, "rate": 100}],
    }).json()["id"]
    assert again == first, "SQLite gives the number out again"
    schedules.run()
    assert smtp.mail == [] and "changed after this was allowed" in inbox(books)[0]["note"]


# -- cards a person asked the assistant for ------------------------------------


def _in(days):
    return (date.today() + timedelta(days=days)).isoformat()


def test_a_card_asked_for_ahead_outlives_the_run(books):  # noqa: F811
    """The run every 15 minutes took back each card of a date to come, and
    a schedule without a choice had no address to send to."""
    from app.edition import wishes

    asks, press, now = schedule(books, start=_in(5)), schedule(books, start=_in(5)), schedule(books, start=date.today().isoformat())
    choose(books, asks, "ask")
    choose(books, now, "ask")
    wish = wishes.begin("pat", "Prepare next month's invoices")
    assert [r["recurring_id"] for r in schedules.ahead(date.fromisoformat(_in(5)))] == [now, asks, press]
    made = {rid: schedules.make_one(rid, on, "pat", wish)[0] for rid, on in ((asks, _in(5)), (press, _in(5)), (now, date.today().isoformat()))}
    second = schedules.make_one(asks, [r["occurrence"] for r in schedules.ahead(date.fromisoformat(_in(60))) if r["recurring_id"] == asks][1], "pat", wish)[0]
    for _ in range(2):
        schedules.run()
    items = {rid: proposals.get(ref) for rid, ref in made.items()}
    assert {i["state"] for i in items.values()} == {"needs_you", "ready"} and len(inbox(books)) == 4, "none is taken back, and none is made twice"
    assert (items[now]["state"], items[now]["tier"]) == ("ready", "batch")
    for item in (items[asks], items[press], proposals.get(second)):
        assert item["tier"] == "single" and item["state"] == "needs_you" and "early" in [c["code"] for c in item["checks"]], item["checks"]
        assert [s["template"].rsplit("/", 1)[1] for s in item["steps"]] == ["generate", "email", "send"], "with the customer's own address"
    # the schedule moved on, in whatever way: then it is over
    sql("UPDATE recurring_invoices SET next_due = :d WHERE id = :i", d=_in(20), i=asks)
    schedules.run()
    assert proposals.get(made[asks])["state"] == "rejected" and proposals.get(second)["state"] == "needs_you"
    # and the choice made anew takes the rest back, as before
    choose(books, asks, "press")
    assert proposals.get(second)["state"] == "rejected"


def test_what_is_named_and_not_made(books):  # noqa: F811
    by_itself, there = schedule(books, start=_in(1)), schedule(books, start=_in(1))
    choose(books, by_itself, "auto")
    ref = schedules.make_one(there, _in(1), "pat", None)[0]
    rows = {r["recurring_id"]: r for r in schedules.ahead(date.today() + timedelta(days=1))}
    assert rows[by_itself]["why"] == "It goes out by itself on that day." and rows[there]["ref"] == ref and "already" in rows[there]["why"]
    assert schedules.ahead(date.today()) == []
