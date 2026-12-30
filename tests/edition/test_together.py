# ruff: noqa: F811  (the fixtures come from schedule_books and wish_books)
"""The assistant, the payment reminders and Month end in one company: one
Inbox holds all three, one number counts them, one switch stops them."""

from datetime import timedelta

import pytest

import app.database as database
from app.edition import month as m, reminders, routes
from app.services import accountants_copy
from app.services import collections as upstream
from tests.edition.schedule_books import books, choose, schedule, served, smtp  # noqa: F401  (fixtures)
from tests.edition.test_reminders import TODAY, customer, invoice, late, run
from tests.edition.wish_books import helper  # noqa: F401  (a fixture)

ASK, INBOX, COUNT = "/api/edition/ask", "/api/edition/inbox", "/api/edition/count"
LAST = m.moved(m.of(TODAY), -1)


@pytest.fixture(autouse=True)
def rules(books):
    with database.SessionLocal() as db:
        upstream.seed_default_rules(db)


def spent(client, amount, day):
    by_number = {a["account_number"]: a["id"] for a in client.get("/api/accounts").json()}
    made = client.post("/api/expenses", json={"date": day, "expense_account_id": by_number["6000"], "paid_from_account_id": by_number["1000"], "amount": str(amount), "payee": "Shell"})
    assert made.status_code in (200, 201), made.text
    return made.json()["id"]


def a_signed_month_that_changed(client):
    day = f"{LAST}-05"
    spent(client, 40, day)
    page = client.get(f"/api/edition/month/{LAST}").json()
    signed = client.post(f"/api/edition/month/{LAST}/sign", json={"seen": page["signoff"]["seen"], "note": "Good enough"})
    assert signed.status_code == 200, signed.text
    spent(client, 7, day)


def wish(client, helper, *turns, words="Enter $42.50 at Shell and $18 at Costco"):
    helper.asked = []
    helper.plays(*turns)
    said = client.post(ASK, json={"question": words})
    assert said.status_code == 200, said.text
    return said.json()


TWO = [("propose_expense", {"payee": "Shell", "amount": 42.5, "category": "Fuel"}), ("propose_expense", {"payee": "Costco", "amount": 18, "category": "Fuel"})]


def test_one_inbox_and_one_number_for_all_three(books, helper):
    late(books, "Miller", 12)
    a_signed_month_that_changed(books)
    assert books.post("/api/accounts", json={"name": "Fuel", "account_number": "6961", "account_type": "expense"}).status_code == 201
    for name in ("Shell", "Costco"):
        assert books.post("/api/vendors", json={"name": name}).status_code == 201
    said = wish(books, helper, TWO, "Prepared.")
    assert len(said["cards"]) == 2, (said, helper.answers)
    seen = books.get(INBOX).json()
    assert {i["ref"] for i in seen["items"]} == {c["ref"] for c in said["cards"]}
    assert all(i["asked_for"] == {"by": "pat", "words": ["Enter $42.50 at Shell and $18 at Costco"]} for i in seen["items"])
    assert {name: part["n"] for name, part in seen["more"].items()} == {"reminders": 1, "month": 1}
    now = books.get(COUNT).json()
    assert now["more"] == 2 and now["waiting"] == 4 + now["reminders"]
    # each part goes by its own yes, and the others stay
    letters = books.get("/api/edition/reminders").json()["letters"]
    assert books.post("/api/edition/reminders/send", json={"letters": [{"invoice_id": x["invoice_id"], "hash": x["hash"]} for x in letters]}).json()["results"][0]["state"] == "sent"
    assert set(books.get(INBOX).json()["more"]) == {"month"} and books.get(COUNT).json()["waiting"] == now["waiting"] - 1


def test_who_is_late_is_answered_from_the_reminders(books, helper):
    who = customer(books, "Miller")
    invoice(books, who, 20, amount=1234.5)
    invoice(books, who, 10, amount=200)
    no_mail = invoice(books, customer(books, "Silent", email=""), 15, amount=90)
    hers = late(books, "Doubtful", 15, amount=77)
    assert books.post(f"/api/edition/reminders/{hers}/hold", json={"kind": "dispute"}).status_code == 200
    before = reminders.current().letters[0].others[0]["balance"]
    said = wish(books, helper, [("late_customers", {})], "Miller owes $1,234.50 and $200.00, Silent $90.00 and Doubtful $77.00.", words="Which customers are late?")
    assert "Customers who are late" in str(said["used"]) and said["cards"] == [] and said["answer"].endswith("$77.00."), "each figure is one the look-up gave"
    told = helper.told
    assert [(c["customer"], c["balance"], [o["balance"] for o in c["also_open"]]) for c in told["customers"]] == [("Miller", 1234.5, [200.0])]
    assert {(c["customer"], c["balance"], c["why"]) for c in told["late_without_a_reminder"]} == {("Silent", 90.0, "No email address on file."), ("Doubtful", 77.0, "There is a dispute.")}
    assert reminders.current().letters[0].others[0]["balance"] == before == "$200.00", "what is kept for the letters is not touched"
    assert no_mail and "you cannot send one" in str(helper.asked[0]["tools"])


def test_one_switch_stops_it_all(books, helper, smtp):
    """Pause all automation: recurring invoices, reminders by us and by
    upstream, and the assistant, both the one in the box and Claude Code."""
    from app.edition import schedules

    late(books, "Miller", 12)
    a_signed_month_that_changed(books)
    choose(books, schedule(books), "ask")
    assert books.put("/api/settings", json={"invoice_reminders_auto": "false"}).status_code == 200
    assert "reminders" in books.get(INBOX).json()["more"]
    token = books.post("/api/tokens", json={"label": "AI assistant (Claude Code)", "role": "bookkeeper"}).json()["token"]
    assert books.put("/api/edition/settings", json={"paused": True}).status_code == 200
    seen, mails = books.get(INBOX).json(), len(smtp.mail)
    # the month asks for nothing and does nothing by itself: a person hears of it still
    assert set(seen["more"]) == {"month"} and seen["paused"] is True
    schedules.run()
    letters = books.get("/api/edition/reminders").json()
    assert letters["letters"] == [] and letters["off"]["code"] == "paused"
    assert books.put("/api/settings", json={"invoice_reminders_auto": "true"}).status_code == 200
    with database.SessionLocal() as db:
        assert upstream.run_if_due(db, TODAY) == {"ran": False, "reason": "paused"}
    said = wish(books, helper, [("propose_expense", {"payee": "Shell", "amount": 42.5})], "It cannot be prepared now.")
    assert said["cards"] == [] and "All automation is paused" in helper.system and "propose_expense" not in str(helper.asked[0]["tools"])
    held = books.__class__(books.app).post("/api/vendors", json={"name": "Zeta"}, headers={"Authorization": f"Bearer {token}"})
    assert held.status_code == 403 and "paused all automation" in held.text, held.text
    assert books.get(INBOX).json()["items"] == [] and len(smtp.mail) == mails
    # and goes on when the switch is off again
    assert books.put("/api/settings", json={"invoice_reminders_auto": "false"}).status_code == 200
    assert books.put("/api/edition/settings", json={"paused": False}).status_code == 200
    schedules.run()
    assert "reminders" in books.get(INBOX).json()["more"] and len(books.get(INBOX).json()["items"]) == 1
    assert run(books)["sent"] == 1, "a person's own press was never stopped"


def test_an_accountants_copy_is_closed_to_all_of_it(books, helper, monkeypatch):
    late(books, "Miller", 12)
    a_signed_month_that_changed(books)
    monkeypatch.setattr(accountants_copy, "mode", lambda: {"dividing_date": (TODAY - timedelta(days=60)).isoformat()})
    monkeypatch.setattr(accountants_copy, "mode_of", lambda _db: {"dividing_date": (TODAY - timedelta(days=60)).isoformat()})
    reminders._last.clear()
    assert books.get(INBOX).json()["more"] == {}
    assert books.get("/api/edition/reminders").status_code == 403
    page = books.get(f"/api/edition/month/{LAST}").json()
    assert page["signoff"]["may"] is False, "Month end is there to be read"
    assert books.put(f"/api/edition/month/{LAST}/marks", json={"item": "drafts", "state": "fine"}).status_code == 403
    refused = books.post(ASK, json={"question": "Enter $42.50 at Shell"})
    if refused.status_code == 200:  # upstream lets the box through only when it is no copy
        assert refused.json()["cards"] == [] and "accountant's copy" in helper.system
    assert set(routes.MORE) == {"reminders", "money", "month", "due", "went_out"}, "there is something of each to be closed"
