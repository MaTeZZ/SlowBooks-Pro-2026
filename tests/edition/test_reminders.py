# ruff: noqa: F811  (the fixtures come from schedule_books)
"""Payment reminders on real company files, with a mail program that notes
what it was given. What must never happen: a reminder without a yes, two to
one customer within the days between, one for an invoice that is paid, voided
or left out, and the same text twice, from here or from upstream's own runs."""

import functools
import inspect
import json
import os
import random
import signal
import threading
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import app.database as database
from app.edition import cards, gatekeeper, policy, reminders, routes, store
from app.main import app
from app.models.collections import InvoiceReminder
from app.services import collections as upstream
from tests.edition.schedule_books import books, rows, served, smtp, sql  # noqa: F401  (fixtures)

AT = "/api/edition/reminders"
R = store.reminder_letters
TODAY = date.today()


@pytest.fixture(autouse=True)
def rules(books):
    with database.SessionLocal() as db:
        upstream.seed_default_rules(db)


def customer(client, name, email=None, **more):
    made = client.post("/api/customers", json={"name": name, "email": f"{name.split()[0].lower()}@x.test" if email is None else email or None, **more})
    assert made.status_code == 201, made.text
    return made.json()["id"]


def invoice(client, who, days, amount=100, sent=True, **more):
    """An invoice due `days` ago."""
    due = TODAY - timedelta(days=days)
    made = client.post("/api/invoices", json={"customer_id": who, "date": (due - timedelta(days=30)).isoformat(), "due_date": due.isoformat(),
                                              "lines": [{"description": "Work", "quantity": 1, "rate": amount}], **more})  # fmt: skip
    assert made.status_code == 201, made.text
    if sent:
        assert client.post(f"/api/invoices/{made.json()['id']}/send").status_code == 200
    return made.json()["id"]


def late(client, name, days, **more):
    return invoice(client, customer(client, name), days, **more)


def seen(client):
    answer = client.get(AT)
    assert answer.status_code == 200, answer.text
    return answer.json()


def letter(client, invoice_id):
    return next(x for x in seen(client)["letters"] if x["invoice_id"] == invoice_id)


def why_left(client, invoice_id):
    return next(x["why"] for x in seen(client)["left"] if x["invoice_id"] == invoice_id)


def yes(client, *letters):
    if not letters:
        return []
    answer = client.post(f"{AT}/send", json={"letters": [{"invoice_id": x["invoice_id"], "hash": x["hash"]} for x in letters]})
    assert answer.status_code == 200, answer.text
    return answer.json()["results"]


def run(client):
    """Upstream's button "Send due reminders"."""
    return client.post("/api/collections/reminders/run", json={}).json()


def setting(client, **values):
    answer = client.put("/api/settings", json=values)
    assert answer.status_code == 200, answer.text


def pay(client, invoice_id, amount):
    who = client.get(f"/api/invoices/{invoice_id}").json()["customer_id"]
    made = client.post("/api/payments", json={"customer_id": who, "date": TODAY.isoformat(), "amount": amount, "method": "check", "allocations": [{"invoice_id": invoice_id, "amount": amount}]})
    assert made.status_code in (200, 201), made.text


def days_pass(n):
    """Everything that went out went out `n` days earlier."""
    ours = [("edition_reminder_letters", "at")] if sql("SELECT 1 FROM sqlite_master WHERE name = 'edition_reminder_letters'") else []
    for table, column in (*ours, ("invoice_reminders", "sent_at")):
        for key, at in sql(f"SELECT rowid, {column} FROM {table}"):
            then = datetime.fromisoformat(at) - timedelta(days=n)
            sql(f"UPDATE {table} SET {column} = :at WHERE rowid = :key", at=then.isoformat() if column == "at" else then.strftime("%Y-%m-%d %H:%M:%S.%f"), key=key)
    with store.write() as c:  # what the app itself would have noted
        store.note(c, "test", None, "test")


def letters_kept():
    return [(r["invoice_id"], r["rule_id"], r["state"]) for r in rows(sa.select(R).order_by(R.c.invoice_id, R.c.rule_id))]


# -- which text, and to whom -----------------------------------------------------


def test_the_softest_text_goes_first_however_late(books):
    for name, days in {"Anna": 3, "Ben": 7, "Cleo": 19, "Dora": 40, "Emil": 400}.items():
        x = letter(books, late(books, name, days))
        assert x["subject"].startswith("Friendly reminder: Invoice") and (x["nth"], x["days"]) == ("1st", days)
        assert "Final" not in x["subject"] + x["body"]


def test_nobody_is_written_to_before_the_first_text_is_due(books):
    late(books, "Early", 2), late(books, "Tomorrow", -1), late(books, "Before", -3)
    now = seen(books)
    assert (now["letters"], now["left"], now["off"]) == ([], [], None)
    assert reminders.card() is None


def test_which_invoices(books):
    """Sent, partly paid and open; not a draft, a void one, a paid one or a
    sales receipt."""
    who = {n: customer(books, n) for n in ("Sent", "Open", "Part", "Void", "Paid", "Draft", "Receipt")}
    sent, opened, part, void, paid = (invoice(books, who[n], 10, sent=n != "Open") for n in ("Sent", "Open", "Part", "Void", "Paid"))
    pay(books, part, 40)
    pay(books, paid, 100)
    assert books.post(f"/api/invoices/{void}/void").status_code == 200
    draft, receipt = invoice(books, who["Draft"], 10, sent=False), invoice(books, who["Receipt"], 10)
    sql("UPDATE invoices SET status = 'DRAFT' WHERE id = :i", i=draft)
    sql("UPDATE invoices SET is_sales_receipt = 1 WHERE id = :i", i=receipt)
    now = seen(books)
    assert {x["invoice_id"] for x in now["letters"]} == {sent, opened, part} and now["left"] == []
    assert letter(books, part)["balance"] == "60.00" and "$60.00" in letter(books, part)["body"]


def test_one_that_stripe_collects_is_left_out(books):
    from app.models.stripe_invoices import StripeInvoice

    with_stripe, not_sent = late(books, "Miller", 10), late(books, "Doubt", 10)
    with database.SessionLocal() as db:
        for i, state in ((with_stripe, "open"), (not_sent, "not_sent")):
            row = StripeInvoice(invoice_id=i, state=state, send_key=f"key {i}")
            for column in StripeInvoice.__table__.columns:
                if not column.nullable and column.default is None and column.server_default is None and getattr(row, column.name) is None and not column.primary_key:
                    setattr(row, column.name, {str: "x", datetime: datetime.now(timezone.utc)}.get(column.type.python_type, 0))
            db.add(row)
        db.commit()
    assert [x["invoice_id"] for x in seen(books)["letters"]] == [not_sent]
    assert why_left(books, with_stripe) == "Stripe sent this one and collects it."


def test_one_letter_for_a_customer_about_the_oldest(books):
    who = customer(books, "Miller")
    young, old, fresh, disputed = invoice(books, who, 5, 200), invoice(books, who, 30, 500), invoice(books, who, 1, 70), invoice(books, who, 8, 999)
    assert books.post(f"{AT}/{disputed}/hold", json={"kind": "dispute"}).status_code == 200
    (x,) = seen(books)["letters"]
    assert x["invoice_id"] == old
    number = {i: books.get(f"/api/invoices/{i}").json()["invoice_number"] for i in (young, old, fresh, disputed)}
    line = f"Also open: Invoice {number[young]}, $200.00, due {cards.day(TODAY - timedelta(days=5))}."
    assert x["body"].split("\n\n")[-2:] == [line, "Thank you,\nAlpha Hardware"]
    assert [o["number"] for o in x["others"]] == [number[young]]
    assert number[disputed] not in x["body"] and "999" not in x["body"] and number[fresh] not in x["body"]
    assert reminders.card() == {"n": 1, "count": 1, "amount": "700.00", "oldest": 30}


def test_many_others_are_counted(books):
    who = customer(books, "Miller")
    for _ in range(13):
        invoice(books, who, 10)
    (x,) = seen(books)["letters"]
    assert x["body"].count("Invoice 10") == 11 and "; and 2 more." in x["body"] and len(x["others"]) == 12


def test_two_tenants_of_one_property_are_one_letter(books):
    elm = customer(books, "Elm House")
    flats = [customer(books, n, parent_customer_id=elm, bill_with_parent=True) for n in ("One Flat", "Two Flat")]
    first, second = invoice(books, flats[0], 20), invoice(books, flats[1], 9)
    (x,) = seen(books)["letters"]
    assert (x["invoice_id"], x["to"], x["customer"], x["customer_id"], x["about"], len(x["others"])) == (first, "elm@x.test", "Elm House", elm, "One Flat", 1)
    yes(books, x)
    assert seen(books)["letters"] == [] and "They got a reminder" in why_left(books, second)


def test_a_tenant_does_not_read_what_another_one_owes(books, smtp):
    """Written to the tenant, with the property as a copy."""
    setting(books, invoice_reminders_billed_sub_to="both")
    elm = customer(books, "Elm House")
    for n in ("One Flat", "Two Flat"):
        invoice(books, customer(books, n, parent_customer_id=elm, bill_with_parent=True), 20)
    found = seen(books)["letters"]
    assert {(x["to"], *x["copies"]) for x in found} == {("one@x.test", "elm@x.test"), ("two@x.test", "elm@x.test")}
    assert all(x["others"] == [] and "Also open" not in x["body"] for x in found)


def test_two_customers_at_one_address_do_not_get_two(books, smtp):
    a, b = invoice(books, customer(books, "Miller", "office@x.test"), 20), invoice(books, customer(books, "Miller Shop", "Office@X.test"), 10)
    (x,) = seen(books)["letters"]
    assert x["invoice_id"] == a and x["others"] == []
    assert why_left(books, b) == "Another reminder goes to the same address first."
    yes(books, x)
    assert "They got a reminder" in why_left(books, b)


def test_the_next_text_and_then_none(books, smtp):
    """1st, 2nd, last, and then a call. Never two within the days between,
    and never the same text again."""
    i = late(books, "Miller", 40)
    said = []
    for _ in range(3):
        x = letter(books, i)
        said.append((x["nth"], x["subject"].split(":")[0]))
        assert yes(books, x) == [{"invoice_id": i, "state": "sent", "reason": None}]
        for n in (0, 6):  # today, and six days later
            days_pass(n)
            assert seen(books)["letters"] == [], "within the seven days"
            assert "They got a reminder" in why_left(books, i) or len(said) == 3
        days_pass(1)
    assert said == [("1st", "Friendly reminder"), ("2nd", "Payment needed"), ("last", "Final reminder")]
    assert why_left(books, i) == "3 reminders went out. A call may help more."
    assert len(smtp.mail) == len({subject for _, subject in smtp.mail}) == 3


def test_upstreams_own_reminders_count_too(books, smtp):
    """One it sent today, one it is sending, one that failed and still
    reached somebody; not one that failed."""
    a, b, c, d = (late(books, n, 19) for n in ("Anna", "Ben", "Cleo", "Dora"))
    assert books.post(f"/api/collections/invoices/{a}/remind").status_code == 200  # the final one, at once
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    for i, state in ((b, "sending"), (d, "failed")):
        sql("INSERT INTO invoice_reminders (invoice_id, rule_id, customer_id, recipient, status, trigger, days_from_due, balance_due, sent_at) "
            "SELECT id, 4, customer_id, 'x@x.test', :s, 'run', 19, 100, :now FROM invoices WHERE id = :i", i=i, s=state, now=now)  # fmt: skip
    books.post(f"/api/customers/{books.get(f'/api/invoices/{c}').json()['customer_id']}/contacts", json={"first_name": "Copy", "email": "copy@x.test", "receives_reminders": True})
    smtp.refuses = {"cleo@x.test"}
    books.post(f"/api/collections/invoices/{c}/remind")
    now = seen(books)
    assert [x["invoice_id"] for x in now["letters"]] == [d]
    assert {x["invoice_id"]: x["code"] for x in now["left"]} == {a: "used_up", b: "used_up", c: "used_up"}, "the firmest text was theirs"


def test_one_of_upstreams_today_is_enough_for_all_their_invoices(books, smtp):
    who = customer(books, "Miller")
    young, old = invoice(books, who, 5), invoice(books, who, 20)
    assert books.post(f"/api/collections/invoices/{young}/remind").status_code == 200
    assert seen(books)["letters"] == [] and "They got a reminder" in why_left(books, old)
    days_pass(7)
    assert letter(books, old)["nth"] == "1st"


def test_never_a_softer_text_after_a_firmer_one(books):
    i = late(books, "Miller", 19)
    books.post(f"/api/collections/invoices/{i}/remind")  # "Final reminder"
    days_pass(8)
    assert seen(books)["letters"] == [] and why_left(books, i) == "1 reminder went out. A call may help more."


def test_the_days_between_are_the_persons_to_choose(books, smtp):
    i = late(books, "Miller", 40)
    yes(books, letter(books, i))
    days_pass(3)
    assert seen(books)["letters"] == []
    assert books.put(f"{AT}/settings", json={"gap": 3}).json() == {"on": True, "gap": 3}
    assert letter(books, i)["nth"] == "2nd"
    for wrong in (0, 61, "x"):
        assert books.put(f"{AT}/settings", json={"gap": wrong}).status_code == 422


# -- not ticked ------------------------------------------------------------------


def test_never_marked_as_sent_and_never_emailed(books, smtp):
    asked, mailed, sent = late(books, "Anna", 10, sent=False), late(books, "Ben", 10, sent=False), late(books, "Cleo", 10)
    assert books.post(f"/api/invoices/{mailed}/email", json={"recipient": "ben@x.test"}).status_code == 200
    sql("UPDATE email_log SET sent_at = datetime('now', '-8 days')")  # that email was a contact of its own
    days_pass(0)
    assert {i: (letter(books, i)["picked"], letter(books, i)["why"]) for i in (asked, mailed, sent)} == {
        asked: (False, "Did they get this invoice? It was never marked as sent."), mailed: (True, None), sent: (True, None),
    }  # fmt: skip


def test_money_of_theirs_that_no_invoice_has_yet(books):
    i = late(books, "Miller", 10)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    books.post("/api/payments", json={"customer_id": who, "date": TODAY.isoformat(), "amount": 500, "method": "check", "allocations": []})
    x = letter(books, i)
    assert (x["picked"], x["why"]) == (False, "$500.00 from them is not applied to an invoice yet.")


def test_a_credit_of_theirs_counts_as_well(books):
    i = late(books, "Miller", 10)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    made = books.post("/api/credit-memos", json={"customer_id": who, "date": TODAY.isoformat(), "lines": [{"description": "back", "quantity": 1, "rate": 30}]})
    assert made.status_code == 201, made.text
    assert "$30.00 from them" in letter(books, i)["why"]


def test_after_a_restore_nothing_is_ticked_for_a_while(books):
    i = late(books, "Miller", 10)
    sql("INSERT INTO settings (key, value) VALUES ('sign_in_restore_mark', 'm1')")
    (x,) = reminders.current().letters  # in the page everybody signs in again first
    assert x.picked is False and "restored from a backup" in x.why
    with store.write() as c:
        store._set(c, "restored_at", (datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
        store.note(c, "test", None, "test")
    assert reminders.current().letters[0].picked is True and reminders.current().letters[0].invoice_id == i


def test_test_mode_is_said_and_a_look_in_it_is_no_yes_to_the_real_thing(books, smtp):
    i = late(books, "Miller", 10)
    setting(books, email_safe_mode_enabled="true", email_safe_mode_redirect_to="me@our.test")
    x = letter(books, i)
    assert x["picked"] is False and "these go to me@our.test, not to your customers, and count as sent" in x["why"]
    setting(books, email_safe_mode_enabled="false")
    assert yes(books, x)[0]["state"] == "not_sent" and smtp.mail == []
    setting(books, email_safe_mode_enabled="true")
    assert yes(books, x)[0]["state"] == "sent" and smtp.mail[0][0] == ["me@our.test"]
    assert seen(books)["letters"] == [], "it counts as sent"


# -- left out, and off -----------------------------------------------------------


def test_why_there_is_no_letter(books):
    nobody, off, hold = invoice(books, customer(books, "Silent", ""), 10), invoice(books, customer(books, "Closed", invoice_reminders_enabled=False), 10), late(books, "Doubt", 10)
    books.post(f"{AT}/{hold}/hold", json={"kind": "dispute", "note": "The roof leaks"})
    assert seen(books)["letters"] == []
    assert (why_left(books, nobody), why_left(books, off)) == ("No email address on file.", "Reminders are turned off for this customer.")
    assert why_left(books, hold) == "There is a dispute. The roof leaks"


def _off_code(client):
    now = seen(client)
    assert now["letters"] == [] and routes.MORE["reminders"](None) is None, "no card"
    assert client.get("/api/edition/inbox").json()["more"] == {}
    return now["off"] and now["off"]["code"]


def test_what_turns_it_off(books, monkeypatch):
    i = late(books, "Miller", 10)
    for on, off, code in (
        ({"invoice_reminders_auto": "true"}, {"invoice_reminders_auto": "false"}, "auto"),
        ({"feature_email_reminders": "false"}, {"feature_email_reminders": "true"}, "feature"),
        ({"smtp_host": ""}, {"smtp_host": "127.0.0.1"}, "email"),
        ({"email_safe_mode_enabled": "true", "email_safe_mode_redirect_to": ""}, {"email_safe_mode_enabled": "false"}, "test"),
    ):
        letter(books, i)
        for key, value in on.items():
            _set(key, value)
        assert _off_code(books) == code
        for key, value in off.items():
            _set(key, value)
    assert books.put("/api/automatic-emails/reminders", json={"paused": True}).status_code == 200
    assert _off_code(books) == "theirs_paused"
    books.put("/api/automatic-emails/reminders", json={"paused": False})
    books.put("/api/edition/settings", json={"paused": True})
    assert _off_code(books) == "paused"
    books.put("/api/edition/settings", json={"paused": False})
    assert books.put(f"{AT}/settings", json={"on": False}).json()["on"] is False
    assert _off_code(books) == "ours" and seen(books)["on"] is False
    books.put(f"{AT}/settings", json={"on": True})
    with monkeypatch.context() as copy:
        copy.setattr("app.services.accountants_copy.mode_of", lambda db: {"copy_id": "x"})
        copy.setattr(reminders, "_last", {})
        assert _off_code(books) == "copy"
    monkeypatch.setattr(reminders, "_last", {})
    letter(books, i)
    for r in books.get("/api/collections/rules").json():
        books.put(f"/api/collections/rules/{r['id']}", json={"enabled": False})
    assert _off_code(books) == "rules"


def _set(key, value):
    from app.services.settings_service import set_setting

    with database.SessionLocal() as db:
        set_setting(db, key, value)
        db.commit()


def test_not_now_hides_the_card_and_keeps_the_letters(books):
    i = late(books, "Miller", 10)
    assert reminders.card()["count"] == 1
    until = books.post(f"{AT}/not-now").json()["until"]
    assert until == (TODAY + timedelta(days=7)).isoformat()
    assert reminders.card() is None and letter(books, i)
    store.save_setting("reminders_quiet_until", TODAY.isoformat(), "pat")
    assert reminders.card()["count"] == 1


def test_a_hold_runs_until_its_day(books):
    i = late(books, "Miller", 10)
    for body in ({"kind": "later"}, {"kind": "later", "until": TODAY.isoformat()}, {"kind": "perhaps"}, {"kind": "never", "why": "x"}):
        assert books.post(f"{AT}/{i}/hold", json=body).status_code == 422, body
    assert books.post(f"{AT}/999/hold", json={"kind": "never"}).status_code == 404
    until = TODAY + timedelta(days=2)
    books.post(f"{AT}/{i}/hold", json={"kind": "later", "until": until.isoformat()})
    assert why_left(books, i) == f"You are asked again on {cards.day(until)}."
    sql("UPDATE edition_reminder_holds SET until = :d", d=TODAY.isoformat())
    with store.write() as c:
        store.note(c, "test", None, "test")
    assert letter(books, i)
    books.post(f"{AT}/{i}/hold", json={"kind": "never"})
    assert seen(books)["letters"] == []
    assert books.delete(f"{AT}/{i}/hold").json() == {"held": False} and letter(books, i)


def test_a_company_that_uses_none_of_it_gets_no_rows(books):
    late(books, "Miller", 10)
    before = rows(sa.select(store.evidence.c.id))
    tables = [n for (n,) in sql("SELECT name FROM sqlite_master WHERE name LIKE 'edition%'")]
    seen(books), reminders.card(), reminders.summary(None), books.get("/api/edition/inbox"), run(books)
    assert [n for (n,) in sql("SELECT name FROM sqlite_master WHERE name LIKE 'edition%'")] == tables and rows(sa.select(store.evidence.c.id)) == before


# -- the person's words ----------------------------------------------------------


NASTY = [
    "Hi {{ customer_name }} {% raw %} \\ \"quoted\" 'one' }} {{ 7*7 }}",
    "Tab\tand <b>bold</b> & more \U0001f600 \u2028 \\n \\u0041",
    "{# gone? #}{{ config }}\n\n{%- for x in y %}",
]


def _sent_text(monkeypatch):
    """What the mail program is handed, whole."""
    got, real = [], upstream.send_email

    def noted(*a, **named):
        got.append(named)
        return real(*a, **named)

    monkeypatch.setattr(upstream, "send_email", noted)
    return got


@pytest.mark.parametrize("text", NASTY)
def test_what_was_typed_is_what_goes_out_to_the_letter(books, smtp, monkeypatch, text):
    import html

    i, got = late(books, "Miller", 10), _sent_text(monkeypatch)
    changed = books.put(f"{AT}/{i}", json={"hash": letter(books, i)["hash"], "subject": text, "body": text + "\r\nsecond line"})
    assert changed.status_code == 200, changed.text
    x = changed.json()
    assert (x["how"], x["picked"], x["subject"], x["body"]) == ("person", True, " ".join(text.split()), text + "\nsecond line")
    assert yes(books, x)[0]["state"] == "sent"
    assert got[0]["subject"] == x["subject"]
    assert html.unescape(got[0]["html_body"].removeprefix("<p>").removesuffix("</p>").replace("<br>", "\n")) == x["body"]
    assert got[0]["attachment_bytes"][:4] == b"%PDF"


def test_any_text_comes_through_the_template_as_it_is():
    made = random.Random(5)
    signs = "{}%#\"'\\/\n\t ab1é\u200b\u2028\U0001f600&<>$|-_()"
    for _ in range(400):
        text = "".join(made.choice(signs) for _ in range(made.randint(1, 60)))
        assert upstream._render(reminders._literal(text), {"customer_name": "X"}) == text


def test_a_customers_name_is_only_a_name(books, smtp, monkeypatch):
    name = "Miller {{ company_name }} <script>alert(1)</script> {% if %}"
    i, got = late(books, name, 10), _sent_text(monkeypatch)
    x = letter(books, i)
    assert x["body"].startswith(f"Hello {name},")
    yes(books, x)
    assert "<script>" not in got[0]["html_body"] and "{{ company_name }}" in got[0]["html_body"]


def test_a_typed_text_is_read_again_when_what_it_is_about_changed(books):
    i = late(books, "Miller", 10, amount=100)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    other = invoice(books, who, 5, 50)

    def typed():
        x = letter(books, i)
        return books.put(f"{AT}/{i}", json={"hash": x["hash"], "subject": x["subject"], "body": x["body"] + "\n\nThank you, really."}).json()

    assert typed()["picked"] is True
    pay(books, other, 50)  # named in the text
    x = letter(books, i)
    assert (x["picked"], x["how"]) == (False, "person") and "Read it again" in x["why"]
    assert books.put(f"{AT}/{i}", json={"plain": True}).json()["how"] == "plain"
    assert typed()["picked"] is True
    pay(books, i, 10)
    assert letter(books, i)["picked"] is False
    books.put(f"{AT}/{i}", json={"plain": True})
    typed()
    sql("UPDATE edition_reminder_letters SET days = days - 1")  # written yesterday
    with store.write() as c:
        store.note(c, "test", None, "test")
    assert letter(books, i)["picked"] is False


def test_the_plain_text_is_filled_in_anew(books):
    i = late(books, "Miller", 10)
    pay(books, i, 25)
    assert "$75.00" in letter(books, i)["body"] and letter(books, i)["picked"]


def test_a_text_that_cannot_be_saved(books):
    i = late(books, "Miller", 10)
    h = letter(books, i)["hash"]
    for body, status in (
        ({"hash": h, "subject": " ", "body": "x"}, 422), ({"hash": h, "subject": "x", "body": "\n"}, 422), ({"hash": h, "subject": "x"}, 422),
        ({"hash": "0" * 64, "subject": "x", "body": "y"}, 409), ({"hash": h, "subject": "x" * 201, "body": "y"}, 422), ({"hash": h, "subject": "x", "body": "y" * 5001}, 422),
    ):  # fmt: skip
        answer = books.put(f"{AT}/{i}", json=body)
        assert answer.status_code == status, body
    assert letters_kept() == []
    assert books.put(f"{AT}/999", json={"hash": h, "subject": "x", "body": "y"}).json()["detail"] == "There is no such invoice."


def test_a_rule_whose_text_is_broken_stops_only_its_own_letters(books):
    i = late(books, "Miller", 10)
    sql("UPDATE invoice_reminder_rules SET body = '{{ nothing.like.it }}' WHERE days_from_due = 3")
    reminders._last.clear()
    assert why_left(books, i) == reminders.BAD_TEXT


# -- the yes ---------------------------------------------------------------------


def test_nothing_goes_out_without_a_yes(books, smtp):
    late(books, "Miller", 40)
    for _ in range(3):
        seen(books), reminders.current(), reminders.card(), reminders.summary(None), reminders.settle(), books.get("/api/edition/count"), books.get("/api/edition/inbox")
    assert smtp.mail == [] and letters_kept() == [] and sql("SELECT count(*) FROM invoice_reminders") == [(0,)]


def test_a_yes_sends_what_was_read_once(books, smtp):
    a, b = late(books, "Anna", 10), late(books, "Ben", 20)
    found = seen(books)["letters"]
    assert [r["state"] for r in yes(books, *found)] == ["sent", "sent"]
    assert sorted(to[0] for to, _ in smtp.mail) == ["anna@x.test", "ben@x.test"]
    again = yes(books, *found)
    assert [r["state"] for r in again] == ["not_sent", "not_sent"] and "They got a reminder" in again[0]["reason"]
    assert len(smtp.mail) == 2
    # upstream's own records say the same, so its pages do
    assert sql("SELECT invoice_id, rule_id, status, trigger FROM invoice_reminders ORDER BY invoice_id") == [(a, 2, "sent", "manual"), (b, 2, "sent", "manual")]
    assert sql("SELECT DISTINCT status, entity_type, username FROM email_log") == [("sent", "reminder", "pat")]


def test_what_changed_between_the_look_and_the_yes(books, smtp):
    found = {n: late(books, n, 10) for n in ("Paid", "Part", "Void", "Held", "Closed", "Moved", "Same")}
    shown = {i: letter(books, i) for i in found.values()}
    pay(books, found["Paid"], 100)
    pay(books, found["Part"], 40)
    books.post(f"/api/invoices/{found['Void']}/void")
    books.post(f"{AT}/{found['Held']}/hold", json={"kind": "dispute"})
    for name, change in (("Closed", {"invoice_reminders_enabled": False}), ("Moved", {"email": "new@x.test"})):
        who = books.get(f"/api/invoices/{found[name]}").json()["customer_id"]
        assert books.put(f"/api/customers/{who}", json=change).status_code == 200
    said = {r["invoice_id"]: (r["state"], r["reason"]) for r in yes(books, *shown.values())}
    assert said == {
        found["Paid"]: ("not_sent", "It was paid meanwhile."), found["Part"]: ("not_sent", reminders.CHANGED), found["Void"]: ("not_sent", "It was voided meanwhile."),
        found["Held"]: ("not_sent", "There is a dispute."), found["Closed"]: ("not_sent", "Reminders are turned off for this customer."),
        found["Moved"]: ("not_sent", reminders.CHANGED), found["Same"]: ("sent", None),
    }  # fmt: skip
    assert [to for to, _ in smtp.mail] == [["same@x.test"]]


@pytest.mark.parametrize("what", ["paid", "part", "held", "paused", "off"])
def test_what_changes_in_the_last_moment(books, smtp, monkeypatch, what):
    """After the letter was worked out and before it is claimed."""
    i = late(books, "Miller", 10)
    x, real = letter(books, i), reminders._claim

    def claim(*given):
        if what in ("paid", "part"):
            pay(books, i, 100 if what == "paid" else 1)
        elif what == "held":
            reminders.hold(i, "never", None, None, "ben")
        else:
            store.save_setting("paused" if what == "paused" else "reminders_off", "1", "ben")
        return real(*given)

    monkeypatch.setattr(reminders, "_claim", claim)
    (said,) = yes(books, x)
    assert said["state"] == "not_sent" and smtp.mail == [] and letters_kept() == []


def test_a_pause_in_the_middle_stops_the_rest(books, smtp, monkeypatch):
    for n in ("Anna", "Ben", "Cleo"):
        late(books, n, 10)
    found, real = seen(books)["letters"], reminders._conclude

    def conclude(*given):
        real(*given)
        store.save_setting("paused", "1", "ben")

    monkeypatch.setattr(reminders, "_conclude", conclude)
    said = yes(books, *found)
    assert [r["state"] for r in said] == ["sent", "not_sent", "not_sent"] and "paused" in said[1]["reason"] and len(smtp.mail) == 1


def test_two_windows(books, smtp):
    for n in ("Anna", "Ben", "Cleo"):
        late(books, n, 10)
    found = seen(books)["letters"]
    picks, ready, out = [(x["invoice_id"], x["hash"]) for x in found], threading.Barrier(4), []

    def press():
        ready.wait()
        try:
            out.append(reminders.send(picks, "pat", True))
        except reminders.Refused as exc:
            out.append(str(exc))

    threads = [threading.Thread(target=press) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(smtp.mail) == 3 and sum(r["state"] == "sent" for o in out if isinstance(o, list) for r in o) == 3
    assert reminders.BUSY in out


def test_another_worker_that_is_sending(books, smtp):
    """Two processes share no lock: the row does it."""
    a, b = late(books, "Anna", 10), late(books, "Ben", 10)
    found = seen(books)["letters"]
    me = (reminders._company(), a)
    reminders._doing.add(me)
    try:
        with store.write() as c:
            c.execute(sa.insert(R).values(invoice_id=a, rule_id=2, how="plain", state="sending", mail_before=0, boot_id="other", at=store.now(), by="ben"))
        said = yes(books, *found)
    finally:
        reminders._doing.discard(me)
    assert {r["invoice_id"]: r["state"] for r in said} == {a: "not_sent", b: "not_sent"} and smtp.mail == []


def test_upstream_took_the_same_reminder_a_moment_before(books, smtp, monkeypatch):
    i = late(books, "Miller", 5)
    x, real = letter(books, i), reminders._hand_over

    def hand_over(*given):
        assert books.post(f"/api/collections/invoices/{i}/remind").status_code == 200
        return real(*given)

    monkeypatch.setattr(reminders, "_hand_over", hand_over)
    assert yes(books, x)[0]["state"] == "not_sent" and len(smtp.mail) == 1 and letters_kept() == []


def test_at_most_25(books):
    picks = [{"invoice_id": n, "hash": "0" * 64} for n in range(1, 27)]
    assert books.post(f"{AT}/send", json={"letters": picks}).status_code == 422
    with pytest.raises(reminders.Refused):
        reminders.send([(p["invoice_id"], p["hash"]) for p in picks], "pat", True)


def test_a_refused_address_can_be_tried_again(books, smtp):
    i = late(books, "Miller", 10)
    smtp.mode = "refuse"
    (said,) = yes(books, letter(books, i))
    assert said["state"] == "failed" and said["reason"]
    x = letter(books, i)
    assert x["error"] and x["picked"] and letters_kept() == [(i, 2, "failed")]
    smtp.mode = "ok"
    assert yes(books, x)[0]["state"] == "sent" and len(smtp.mail) == 1


def test_a_refused_address_whose_copy_arrived_is_not_sent_again(books, smtp):
    i = late(books, "Miller", 10)
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    books.post(f"/api/customers/{who}/contacts", json={"first_name": "Copy", "email": "copy@x.test", "receives_reminders": True})
    x = letter(books, i)
    assert x["copies"] == ["copy@x.test"]
    smtp.refuses = {"miller@x.test"}
    assert yes(books, x)[0]["state"] == "failed" and smtp.mail[0][0] == ["copy@x.test"]
    assert seen(books)["letters"] == [] and "They got a reminder" in why_left(books, i)


def test_an_answer_that_never_came_is_not_known_and_not_sent_again(books, smtp):
    i = late(books, "Miller", 19)
    smtp.mode = "drop"  # it takes the message, and then not a word
    (said,) = yes(books, letter(books, i))
    assert (said["state"], said["reason"]) == ("unclear", reminders.NOT_KNOWN) and len(smtp.mail) == 1
    smtp.mode = "ok"
    assert "not known" in why_left(books, i)
    first = smtp.mail[0][1]
    run(books)
    assert len(smtp.mail) == 1
    days_pass(8)
    run(books), books.post(f"/api/collections/invoices/{i}/remind")
    yes(books, *seen(books)["letters"])
    assert [subject for _, subject in smtp.mail].count(first) == 1


def test_an_invoice_that_cannot_be_drawn_goes_to_nobody_and_can_be_tried_again(books, smtp, monkeypatch):
    i = late(books, "Miller", 10)
    with monkeypatch.context() as broken:
        broken.setattr(upstream, "generate_invoice_pdf", lambda *a: 1 / 0)
        assert yes(books, letter(books, i))[0]["state"] == "failed"
    assert yes(books, letter(books, i))[0]["state"] == "sent"


def test_books_that_cannot_be_written_stop_the_rest(books, smtp, monkeypatch):
    for n in ("Anna", "Ben"):
        late(books, n, 10)
    found = seen(books)["letters"]
    with monkeypatch.context() as broken:
        broken.setattr(reminders, "_conclude", lambda *a: 1 / 0)
        assert [r["state"] for r in yes(books, *found)] == ["unclear", "not_sent"]
    assert len(smtp.mail) == 1
    seen(books)  # settles it: the list of emails has it
    assert [s for *_, s in letters_kept()] == ["sent"] and len(seen(books)["letters"]) == 1


# -- killed ----------------------------------------------------------------------


def _killed_at(point, picks, mail=True):
    """A process of its own sends, and is killed there as a power cut does it."""
    pid = os.fork()
    if pid == 0:
        try:
            database.current_engine().dispose(close=False)

            def die(*_a, **_k):
                os.kill(os.getpid(), signal.SIGKILL)

            def then_die(real):
                def call(*a, **k):
                    real(*a, **k)
                    die()

                return call

            from app.services import email_service

            if point == "claimed":
                reminders._claim = then_die(reminders._claim)
            elif point == "taken by upstream":
                upstream.generate_invoice_pdf = die
            elif point == "before the mail":
                upstream.send_email = die
            elif point == "after the mail":  # the mail program has it, the list of emails does not
                email_service.EmailLog = die
            elif point == "in the list":
                upstream.send_email = then_die(upstream.send_email)
            elif point == "sent":
                upstream._send_one = functools.wraps(upstream._send_one)(then_die(upstream._send_one))
            elif point == "said there":
                reminders._same_there = then_die(reminders._same_there)
            reminders.send(picks, "pat", True)
        finally:
            os._exit(3)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is killed by forking it")
@pytest.mark.parametrize(
    "point, state, mails",
    [
        ("claimed", "failed", 0), ("taken by upstream", "unclear", 0), ("before the mail", "unclear", 0), ("after the mail", "unclear", 1),
        ("in the list", "sent", 1), ("sent", "sent", 1), ("said there", "sent", 1),
    ],
)  # fmt: skip
@pytest.mark.parametrize("first", ["the Inbox", "Send due reminders", "Remind now", "the automatic run"])
def test_a_kill_and_whoever_comes_next(books, smtp, point, state, mails, first):
    """Whatever is pressed first after the start, minutes or days later, the
    same text is not sent twice."""
    i = late(books, "Miller", 5)  # one text is due, and it is the same one for everybody
    x = letter(books, i)
    _killed_at(point, [(i, x["hash"])])
    assert letters_kept() == [(i, 2, "sending")] and len(smtp.mail) == mails
    for table, column, fmt in (("edition_reminder_letters", "at", None), ("invoice_reminders", "sent_at", "%Y-%m-%d %H:%M:%S.%f")):  # upstream gives up on it after ten minutes
        for (at,) in sql(f"SELECT {column} FROM {table}"):
            then = datetime.fromisoformat(at) - timedelta(minutes=11)
            sql(f"UPDATE {table} SET {column} = :at", at=then.strftime(fmt) if fmt else then.isoformat())
    press = {
        "the Inbox": lambda: seen(books),
        "Send due reminders": lambda: run(books),
        "Remind now": lambda: books.post(f"/api/collections/invoices/{i}/remind"),
        "the automatic run": lambda: (_set("invoice_reminders_auto", "true"), books.post("/api/collections/reminders/run-if-due"), _set("invoice_reminders_auto", "false")),
    }
    press[first]()
    soft = [s for _, s in smtp.mail if s.startswith("Friendly")]
    if state == "failed":  # certain that nobody has it: it may go now, once
        assert len(soft) == (first != "the Inbox")
        if first == "the Inbox":
            assert letters_kept() == [(i, 2, "failed")] and letter(books, i)["error"] == reminders.NOT_BEGUN
            assert yes(books, letter(books, i))[0]["state"] == "sent"
    else:
        assert letters_kept() == [(i, 2, state)] and len(soft) == mails
    for n in (0, 8, 8):
        days_pass(n)
        for again in press.values():
            again()
    subjects = [s for _, s in smtp.mail]
    assert len(set(subjects)) == len(subjects), subjects


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is killed by forking it")
def test_a_later_failure_of_another_reminder_says_nothing_about_this_one(books, smtp):
    smtp.mode = "refuse"
    yes(books, letter(books, late(books, "Anna", 5)))
    refused, smtp.mode = sql("SELECT error_message FROM email_log")[0][0], "ok"  # one that says for certain that nobody has it
    i = late(books, "Miller", 5)
    _killed_at("after the mail", [(i, letter(books, i)["hash"])])
    # the firmer one, by hand, before anything was settled, and refused
    row = sql("SELECT coalesce(max(id), 0) FROM email_log")[0][0] + 1
    sql("INSERT INTO email_log (id, entity_type, entity_id, recipient, status, error_message, sent_at) VALUES (:r, 'reminder', :i, 'm@x.test', 'failed', :e, '2026-12-29 10:00:00.000000')", r=row, i=i, e=refused)
    sql("INSERT INTO invoice_reminders (invoice_id, rule_id, customer_id, recipient, status, trigger, days_from_due, balance_due, email_log_id, sent_at) "
        "SELECT id, 3, customer_id, 'm@x.test', 'failed', 'manual', 5, 100, :r, '2026-12-29 10:00:00.000000' FROM invoices WHERE id = :i", r=row, i=i)  # fmt: skip
    seen(books)
    assert letters_kept()[-1] == (i, 2, "unclear")


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is killed by forking it")
def test_a_backup_made_in_the_middle_of_a_sending(books, smtp):
    """Restored, it says "sending"; whether it went is not in it."""
    i = late(books, "Miller", 5)
    _killed_at("claimed", [(i, letter(books, i)["hash"])])
    sql("INSERT INTO settings (key, value) VALUES ('sign_in_restore_mark', 'm1')")
    assert reminders.current().letters == [] and letters_kept() == [(i, 2, "unclear")]
    days_pass(8)  # upstream has no row of it, and is told by ours
    with database.SessionLocal() as db:
        assert upstream.run_reminders(db, "run")["sent"] == 0 and smtp.mail == []


# -- upstream's own runs ---------------------------------------------------------


def test_send_due_reminders_respects_what_was_said_here(books, smtp):
    """A dispute, a letter that went out today, and another invoice of that
    customer; the rest goes as always."""
    held, ours, free = late(books, "Doubt", 19), late(books, "Miller", 19), late(books, "Other", 19)
    second = invoice(books, books.get(f"/api/invoices/{ours}").json()["customer_id"], 9)
    books.post(f"{AT}/{held}/hold", json={"kind": "dispute"})
    yes(books, letter(books, ours))
    smtp.mail.clear()
    due = books.get("/api/collections/reminders/due").json()
    assert [x["invoice_id"] for x in due["items"]] == [free]
    assert {x["invoice_id"]: x["reason"] for x in due["skipped"]} == {
        held: "left out in the Inbox: there is a dispute", ours: "reminded from the Inbox less than 7 days ago", second: "reminded from the Inbox less than 7 days ago",
    }  # fmt: skip
    assert (run(books)["sent"], [to for to, _ in smtp.mail]) == (1, [["other@x.test"]])
    # its own button on one invoice stays the person's
    assert books.post(f"/api/collections/invoices/{held}/remind").status_code == 200


def test_the_automatic_run_respects_it_too(books, smtp):
    held, ours = late(books, "Doubt", 19), late(books, "Miller", 19)
    books.post(f"{AT}/{held}/hold", json={"kind": "later", "until": (TODAY + timedelta(days=9)).isoformat()})
    yes(books, letter(books, ours))
    smtp.mail.clear()
    _set("invoice_reminders_auto", "true")
    assert books.post("/api/collections/reminders/run-if-due").json()["ran"] is True and smtp.mail == []


def test_pause_all_automation_reaches_the_automatic_run(books, smtp):
    late(books, "Miller", 19)
    _set("invoice_reminders_auto", "true")
    books.put("/api/edition/settings", json={"paused": True})
    assert books.post("/api/collections/reminders/run-if-due").json() == {"ran": False, "reason": "paused"} and smtp.mail == []
    books.put("/api/edition/settings", json={"paused": False})
    assert books.post("/api/collections/reminders/run-if-due").json()["sent"] == 1


def test_a_run_under_way_when_something_is_said_here(books, smtp, monkeypatch):
    """It looked before: each one is asked about again as it goes."""
    late(books, "Anna", 19)
    held = late(books, "Ben", 18)
    real = upstream.generate_invoice_pdf

    def draw(inv, given):
        if inv.id != held:
            reminders.hold(held, "dispute", None, None, "ben")
        return real(inv, given)

    monkeypatch.setattr(upstream, "generate_invoice_pdf", draw)
    said = run(books)
    assert (said["sent"], said["taken"]) == (1, 1) and [to for to, _ in smtp.mail] == [["anna@x.test"]]


def test_without_anything_said_here_upstreams_runs_are_as_ever(books, smtp):
    who = customer(books, "Miller")
    invoice(books, who, 19), invoice(books, who, 9)
    assert run(books)["sent"] == 2


# -- upstream's names ------------------------------------------------------------


def test_upstream_has_what_is_used_and_calls_ours():
    assert reminders._missing() == []
    for name in ("plan_reminders", "_send_one", "_release_stale", "run_if_due", "send_email"):
        made = getattr(upstream, name)
        assert made.func.__module__ == reminders.__name__ and made.theirs.__module__ in (upstream.__name__, "app.services.email_service"), name
    # by these names, looked up as it runs, upstream calls them
    for caller, names in ((upstream.run_reminders, ("plan_reminders(", "_send_one(", "_release_stale(")), (upstream.run_if_due.theirs, ("plan_reminders(",)),
                          (upstream.remind_invoice, ("_release_stale(", "_send_one(")), (upstream._send_one.theirs, ("send_email(",))):  # fmt: skip
        assert all(n in inspect.getsource(caller) for n in names), caller
    assert "svc.run_if_due(" in inspect.getsource(__import__("app.routes.collections", fromlist=["x"]))
    before = upstream.plan_reminders
    reminders.install()
    assert upstream.plan_reminders is before, "once"


def test_a_name_an_update_took_away_stops_this_part_alone(books, monkeypatch):
    late(books, "Miller", 10)
    for name in reminders.NEEDS:
        with monkeypatch.context() as update:
            update.setattr(reminders, "_last", {})
            update.delattr(upstream, name)
            now = seen(books)
            assert now["off"]["code"] == "broken" and now["letters"] == [], name
            assert books.get("/api/edition/inbox").status_code == books.get("/api/edition/count").status_code == 200, name
            reminders.install()  # as the start of the app does
            assert name not in vars(upstream)
            update.setattr(upstream, name, lambda something, else_: None, raising=False)
            assert reminders._missing() == ([name] if reminders.NEEDS[name] else [])
    assert reminders._missing() == []


# -- who may, and how much it takes ----------------------------------------------

ROUTES = [
    ("GET", "", None), ("PUT", "/1", {"plain": True}), ("POST", "/1/hold", {"kind": "never"}), ("DELETE", "/1/hold", None), ("POST", "/not-now", None), ("POST", "/kinder", None),
    ("POST", "/send", {"letters": [{"invoice_id": 1, "hash": "0" * 64}]}), ("PUT", "/kinder", {"rule_id": 2, "subject": "x", "body": "y"}), ("PUT", "/settings", {"on": False}),
    ("POST", "/money/1", None),
]  # fmt: skip


def test_only_who_decides(books, smtp, monkeypatch):
    late(books, "Miller", 10)
    there = {(m, r[2].removeprefix(AT)) for r in gatekeeper._table(app) if str(r[2]).startswith(AT) for m in r[1] if m != "HEAD"}
    assert there == {(m, p.replace("/money/1", "/money/{line_id}").replace("/1", "/{invoice_id}")) for m, p, _ in ROUTES}, "every route is in the list above"
    assert all(policy.refused(AT + p) for _, p, _ in ROUTES)
    other = TestClient(app)
    for label in ("AI assistant (Claude Code)", "robot"):
        token = books.post("/api/tokens", json={"label": label, "role": "bookkeeper"}).json()["token"]
        for method, path, body in ROUTES:
            answer = other.request(method, AT + path, json=body, headers={"Authorization": f"Bearer {token}"})
            assert answer.status_code == 403, (label, method, path)
    assert other.get(AT).status_code == 401
    for role in ("accountant", "readonly"):
        sql("UPDATE users SET role = :r WHERE username = 'pat'", r=role)
        assert all(books.request(m, AT + p, json=b).status_code == 403 for m, p, b in ROUTES), role
    sql("UPDATE users SET role = 'bookkeeper' WHERE username = 'pat'")
    assert seen(books)["letters"]
    with monkeypatch.context() as copy:
        copy.setattr("app.services.accountants_copy.mode", lambda: {"dividing_date": "2026-11-30"})
        assert all(books.request(m, AT + p, json=b).status_code == 403 for m, p, b in ROUTES)
    assert letters_kept() == [] and smtp.mail == []


def test_the_answer_is_kept_until_something_changed(books, monkeypatch):
    i = late(books, "Miller", 10)
    made, real = [], reminders.plan
    monkeypatch.setattr(reminders, "plan", lambda db: made.append(1) or real(db))
    reminders._last.clear()
    for _ in range(5):
        reminders.card()
    assert len(made) == 1
    who = books.get(f"/api/invoices/{i}").json()["customer_id"]
    changes = [
        lambda: pay(books, i, 1), lambda: reminders.hold(i, "never", None, None, "pat"), lambda: reminders.free(i, "pat"), lambda: books.put(f"/api/customers/{who}", json={"email": "n@x.test"}),
        lambda: setting(books, company_name="New"), lambda: _set("auto_email_pause_reminders", "true"), lambda: _set("auto_email_pause_reminders", "false"), lambda: store.save_setting("paused", "1", "pat"),
        lambda: store.save_setting("paused", None, "pat"), lambda: books.post(f"/api/invoices/{i}/email", json={"recipient": "n@x.test"}),
        lambda: books.put("/api/collections/rules/2", json={"subject": "Another {{ invoice_number }}"}), lambda: books.post(f"/api/collections/invoices/{i}/remind"),
    ]  # fmt: skip
    for n, change in enumerate(changes):
        made.clear()
        change()
        made.clear()
        reminders.card(), reminders.card()
        assert len(made) == 1, n
    real_day = reminders._marks
    monkeypatch.setattr(reminders, "_marks", lambda: (TODAY + timedelta(days=1), *real_day()[1:]))
    made.clear()
    reminders.card()
    assert len(made) == 1, "and each day"


def test_what_the_assistant_may_say(books):
    assert reminders.summary(None) == {"prepared": 0, "customers": [], "why": "No customer needs a reminder now."}
    late(books, "Miller", 10, amount=1234.5)
    said = reminders.summary(None)
    assert said["prepared"] == 1 and said["customers"] == [{"customer": "Miller", "number": "1001", "balance": "1234.50", "days_late": 10}] and said["why"] is None
    json.dumps(said)
    _set("invoice_reminders_auto", "true")
    assert reminders.summary(None)["prepared"] == 0 and "by themselves" in reminders.summary(None)["why"]


def test_several_currencies_are_added_in_the_companys_own(books):
    a, b = late(books, "Home", 10, amount=100), late(books, "Away", 10, amount=200)
    sql("UPDATE invoices SET currency = 'EUR', exchange_rate = 1.10 WHERE id = :i", i=b)
    reminders._last.clear()
    assert reminders.card()["amount"] == "320.00"
    x = letter(books, b)
    assert (x["balance"], x["balance_text"]) == ("200.00", "EUR 200.00") and "EUR 200.00" in x["body"] and a


# -- the kinder text -------------------------------------------------------------

GOOD = {
    "subject": "A small note about invoice {{ invoice_number }}",
    "body": "Hello {{customer_name}},\n\nWe hope you are well. {{ balance_due }}, due on {{ due_date }}, is still open. Could you have a look?\n\nThank you,\n{{ company_name }}",
}


@pytest.fixture
def ai(monkeypatch):
    from app import edition
    from app.routes import analytics
    from app.services import ai_service

    said = SimpleNamespace(answer=json.dumps(GOOD), asked=[], state={"off": False, "ready": True, "why": None, "where_text": "Stays on this computer"})

    def call_provider(provider, key, model, system, user, *_):
        said.asked.append(f"{system}\n{user}")
        if isinstance(said.answer, Exception):
            raise said.answer
        return said.answer

    monkeypatch.setattr(edition, "ai_use", SimpleNamespace(state=lambda: said.state), raising=False)
    monkeypatch.setattr(ai_service, "call_provider", call_provider)
    monkeypatch.setattr(analytics, "_read_ai_config", lambda _db: {"provider": "openai", "model": "m", "api_key": "k"})
    return said


def test_a_kinder_text_is_shown_once_and_used_on_a_press(books, smtp, ai):
    typed, second, firm = late(books, "Quarry", 10), late(books, "Miller", 12, amount=321.09), late(books, "Doubt", 40)
    x = letter(books, typed)
    books.put(f"{AT}/{typed}", json={"hash": x["hash"], "subject": "Mine", "body": "My words"})
    assert (seen(books)["kinder"], seen(books)["where_text"]) == (True, "Stays on this computer")
    before = letters_kept()
    (made,) = books.post(f"{AT}/kinder").json()["texts"]
    assert len(ai.asked) == 1, "one request for each text in use"
    for private in ("Quarry", "Miller", "Doubt", "321", "x.test", "1001", "1002", "Alpha Hardware"):
        assert private not in ai.asked[0], private
    assert letters_kept() == before, "nothing is kept yet"
    assert made["example"]["subject"].startswith("A small note about invoice 10") and "Hello Doubt," in made["example"]["body"]
    said = books.put(f"{AT}/kinder", json={k: made[k] for k in ("rule_id", "subject", "body")})
    assert said.json() == {"letters": 2}
    x = letter(books, second)
    assert x["how"] == "ai" and x["picked"] and x["body"].startswith("Hello Miller,") and "$321.09" in x["body"]
    assert (letter(books, typed)["body"], letter(books, firm)["how"]) == ("My words", "ai")
    pay(books, second, 21.09)
    assert "$300.00" in letter(books, second)["body"] and letter(books, second)["picked"], "filled in anew"
    assert yes(books, letter(books, second))[0]["state"] == "sent" and smtp.mail[-1][1] == "A small note about invoice 1002"
    assert books.put(f"{AT}/{firm}", json={"plain": True}).json()["how"] == "plain"


BAD = [
    ("a missing place", {"body": "Hello {{ customer_name }}, {{ balance_due }} is open."}, "left out"),
    ("a number", {"body": GOOD["body"] + " Within 5 days."}, "number"),
    ("a number of another alphabet", {"body": GOOD["body"] + " ٣"}, "number"),
    ("a threat", {"body": GOOD["body"] + " Our lawyer will write."}, "lawyer"),
    ("a fee", {"body": GOOD["body"] + " A late fee applies."}, "fee"),
    ("an agency", {"body": GOOD["body"] + " A Collection Agency is next."}, "agency"),
    ("a credit report", {"body": GOOD["body"] + " We tell the credit bureau."}, "credit report"),
    ("a bank account", {"body": GOOD["body"] + " Please send it to our new bank account."}, "way to pay"),
    ("a way to pay", {"body": GOOD["body"] + " Pay by Zelle."}, "way to pay"),
    ("spelled in wide letters", {"body": GOOD["body"] + " Ｂａｎｋ"}, "another alphabet"),
    ("spelled in other letters", {"body": GOOD["body"] + " b\u0430nk"}, "another alphabet"),
    ("hidden signs", {"body": GOOD["body"] + " b\u200bank"}, "hidden"),
    ("a link", {"body": GOOD["body"] + " See www.pay.test"}, "link"),
    ("an address", {"body": GOOD["body"] + " Write to me@home"}, "address"),
    ("a command", {"body": GOOD["body"] + " {% for x in y %}"}, "signs"),
    ("another place", {"body": GOOD["body"] + " {{ config }}"}, "does not know"),
    ("a place with more in it", {"body": GOOD["body"] + " {{ customer_name.upper() }}"}, "signs"),
    ("too long", {"body": GOOD["body"] + " word" * 300}, "too long"),
    ("nothing", {"body": ""}, "empty"),
    ("no text", {"body": ["x"]}, "empty"),
]


def test_a_text_of_the_ais_that_is_not_used(books, ai):
    late(books, "Miller", 10)
    for name, change, why in BAD:
        ai.answer = json.dumps({**GOOD, **change})
        (made,) = reminders.kinder("pat")
        assert made["subject"] is None and made["example"] is None and why in made["why"], (name, made["why"])
        assert made["why"].endswith("The text you have stays.")
        if isinstance(change["body"], str):  # and not from the page either
            said = books.put(f"{AT}/kinder", json={"rule_id": 2, **GOOD, **change})
            assert said.status_code == 422, name
    assert letters_kept() == []


def test_a_word_the_companys_own_text_has_may_stay():
    rule = SimpleNamespace(subject="About {{ invoice_number }}", body="Pay by check. {{ customer_name }} {{ balance_due }} {{ due_date }}")
    assert reminders.text_fault("About {{ invoice_number }}", "A check is fine. {{ customer_name }} {{ balance_due }} {{ due_date }}", rule) is None
    assert "way to pay" in reminders.text_fault("About {{ invoice_number }}", "A wire is fine. {{ customer_name }} {{ balance_due }} {{ due_date }}", rule)


def test_an_answer_in_no_shape(books, ai):
    late(books, "Miller", 10)
    for ai.answer in ("Sure! Here it is.", "", "[1]", "{", '{"subject": 1}'):
        assert "was empty" in reminders.kinder("pat")[0]["why"], ai.answer
    ai.answer = f"```json\n{json.dumps(GOOD)}\n```"
    assert books.post(f"{AT}/kinder").json()["texts"][0]["subject"]


def test_an_ai_that_does_not_answer(books, ai):
    from app.services.ai_service import AIProviderError

    late(books, "Miller", 10)
    ai.answer = AIProviderError("openai: network error")
    said = books.post(f"{AT}/kinder")
    assert (said.status_code, said.json()["detail"]) == (502, "Network error")
    ai.answer = RuntimeError("the key is k-123")
    said = books.post(f"{AT}/kinder")
    assert said.status_code == 502 and "k-123" not in said.text
    ai.state.update(ready=False, why="AI is turned off.")
    assert seen(books)["kinder"] is False and seen(books)["where_text"] == ""
    assert books.post(f"{AT}/kinder").json()["detail"] == "AI is turned off."


def test_upstreams_rows_are_what_this_file_thinks():
    assert {"invoice_id", "rule_id", "status", "sent_at", "email_log_id", "error", "recipient"} <= set(InvoiceReminder.__table__.columns.keys())
    assert Decimal("1.00") == Decimal(reminders._cents(1))
