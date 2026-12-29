"""What came with SlowBooks 2.34.0 and touches the Inbox, its checks and the
AI connections: drafts that are not in the books, items that take whole pieces
only, cost categories that post elsewhere, invoices Stripe sent, schedules
that bill a lease, and API tokens limited to a pack."""

import os
from datetime import datetime

import pytest

from app.edition import cards, policy, schedules
from app.models.recurring import RecurringInvoice
from app.models.stripe_invoices import StripeInvoice
from tests.edition import schedule_books as office
from tests.edition.test_bad_ai import ai, world  # noqa: F401
from tests.edition.test_cards import DAY, books, step  # noqa: F401
from tests.edition.schedule_books import books as desk, served, smtp  # noqa: F401
from tests.edition.test_checks import found, known, make_invoice  # noqa: F401
from tests.test_lease_billing_1631 import _billed as lease_billed
from tests.test_leases_rent_roll import building  # noqa: F401

WORK = [{"description": "Work", "quantity": 1, "rate": "100.00"}]


def _ok(r):
    assert r.status_code in (200, 201, 202), r.text
    return r.json()


# -- drafts --------------------------------------------------------------------


def test_a_draft_is_not_paid_mailed_marked_or_voided(client, known):  # noqa: F811
    draft = make_invoice(client, known, status="draft")
    assert draft["status"] == "draft"
    pays = {"customer_id": known["acme"], "date": DAY, "amount": "100", "allocations": [{"invoice_id": draft["id"], "amount": "100"}]}
    at = f"/api/invoices/{draft['id']}"
    for steps in (step("/api/payments", pays), step(f"{at}/email", {}), step(f"{at}/send"), step(f"{at}/void")):
        says = found(steps, level="stop")
        assert any("draft" in c["text"] for c in says.values()), (steps["path"], says)
    # ... and the app says the same of each, but for the email's own rules
    assert client.post("/api/payments", json=pays).status_code == 409
    assert client.post(f"{at}/void").status_code == 409
    _ok(client.post(f"{at}/post"))
    assert not found(step(f"{at}/send"), level="stop") and not found(step(f"{at}/void"), level="stop")
    assert "void_free" in found(step(f"{at}/void"))


def test_an_ai_proposes_no_draft_and_no_money_on_a_journal_entry(world, ai):  # noqa: F811
    send = ai("propose")
    sale = world.good["/api/invoices"]
    told = send("POST", "/api/invoices", json={**sale, "status": "draft"})
    assert told.status_code == 422 and "Leave status out" in told.json()["detail"]
    linked = send("POST", "/api/edition/proposals", json={"steps": [{"path": "/api/invoices", "body": {**sale, "status": "draft"}}]})
    assert linked.status_code == 422 and "Leave status out" in linked.json()["detail"]
    pays = {**world.good["/api/payments"], "ledger_applications": [{"transaction_line_id": 1, "amount": "1"}]}
    told = send("POST", "/api/payments", json=pays)
    assert told.status_code == 422 and "Leave ledger_applications out" in told.json()["detail"]
    assert send("POST", "/api/invoices", json={**sale, "status": "open"}).status_code == 202
    assert send("POST", "/api/payments", json={**pays, "ledger_applications": []}).status_code == 202


# -- what an invoice's line may be, and where it posts -----------------------------


def test_a_fraction_of_a_whole_piece_is_stopped_before_the_yes(client, known):  # noqa: F811
    crate = _ok(client.post("/api/items", json={"name": "Crate", "item_type": "product", "rate": "10", "allows_fractional_quantity": False}))["id"]
    line = {"item_id": crate, "description": "Crate", "quantity": "2.5", "rate": "10"}
    for path, body in (
        ("/api/invoices", {"customer_id": known["acme"], "date": DAY, "lines": [line]}),
        ("/api/vendor-credits", {"vendor_id": known["zeta"], "date": DAY, "ref_number": "C1", "lines": [{**line, "account_id": known["6400"]}]}),
        ("/api/bills", {"vendor_id": known["zeta"], "date": DAY, "bill_number": "N1", "lines": [{**line, "account_id": known["6400"]}]}),
    ):
        says = found(step(path, body))
        assert says["whole"]["level"] == "stop" and "Crate takes whole quantities, and 2.5 is not one." in says["whole"]["text"], path
        refused = client.post(path, json=body)
        assert refused.status_code == 422, "the app takes it now"
        body["lines"][0]["quantity"] = "3"
        assert "whole" not in found(step(path, body)), path


def test_a_cost_category_posts_where_the_card_says(client, known):  # noqa: F811
    account = _ok(client.post("/api/accounts", json={"name": "Costs billed", "account_number": "4872", "account_type": "income"}))["id"]
    kind = _ok(client.post("/api/cost-categories", json={"name": "Consultants", "posting": "income_account", "income_account_id": account}))["id"]
    sale = {"customer_id": known["acme"], "date": DAY, "tax_rate": 0, "lines": [{**WORK[0], "cost_category_id": kind}, *WORK]}
    card = cards.describe([step("/api/invoices", sale)])
    assert {"Costs billed up $100.00", "Service Income up $100.00"} <= set(card["lines"])
    assert {"label": "Line 1, cost category", "value": "Consultants"} in card["rows"]
    before = {a["name"]: float(a["balance"]) for a in client.get("/api/accounts").json()}
    _ok(client.post("/api/invoices", json=sale))
    moved = {a["name"]: float(a["balance"]) - before[a["name"]] for a in client.get("/api/accounts").json()}
    assert moved["Costs billed"] == moved["Service Income"] == 100.0
    # one that is not in use is refused, and the card says it first
    _ok(client.put(f"/api/cost-categories/{kind}", json={"is_active": False}))
    assert "not in use" in " ".join(c["text"] for c in found(step("/api/invoices", sale), level="stop").values())


# -- Stripe ---------------------------------------------------------------------


def test_what_stripe_sent_is_left_to_stripe(client, known, db_session):  # noqa: F811
    sent = make_invoice(client, known)
    now = datetime(2026, 12, 9)
    db_session.add(StripeInvoice(invoice_id=sent["id"], send_key="k", state="sent", livemode=False, started_at=now, claimed_at=now))
    db_session.commit()
    pays = {"customer_id": known["acme"], "date": DAY, "amount": "100", "allocations": [{"invoice_id": sent["id"], "amount": "100"}]}
    at = f"/api/invoices/{sent['id']}"
    for one in (step("/api/payments", pays), step(f"{at}/email", {}), step(f"{at}/void")):
        assert "Stripe" in " ".join(c["text"] for c in found(one, level="stop").values()), one["path"]


# -- a lease --------------------------------------------------------------------


def test_a_leases_schedule_stays_with_its_own_page(client, building, db_session, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "1")  # the suite has it at 0
    lease = lease_billed(client, building)
    rec = db_session.query(RecurringInvoice).filter(RecurringInvoice.lease_id == lease["id"]).one()
    for mode in ("ask", "auto"):
        told = client.put(f"/api/edition/schedules/{rec.id}", json={"mode": mode, "max_amount": "5000", "password": "test-password-123"})
        assert told.status_code == 409 and told.json()["detail"] == schedules.OF_A_LEASE
    assert client.put(f"/api/edition/schedules/{rec.id}", json={"mode": "press"}).status_code == 200
    one = step(f"/api/recurring/{rec.id}/generate", {"occurrence": rec.next_due.isoformat()})
    one["template"] = "/api/recurring/{rec_id}/generate"
    assert found(one)["lease"] == {"level": "stop", "code": "lease", "text": schedules.OF_A_LEASE}


# -- tokens limited to a pack -----------------------------------------------------


PACKS = {"receipt-capture": "/api/expenses", "tax-preparation": "/api/journal"}


@pytest.mark.parametrize("pack, path", PACKS.items())
def test_a_pack_makes_an_ai_no_less_of_one(world, unauthed_client, pack, path):  # noqa: F811
    """What a token is limited to is one thing, whose it is another. One named
    as an assistant is held at the Inbox, whatever its pack may write."""
    made = world.post("/api/tokens", json={"label": f"AI assistant ({pack})", "pack": pack})
    assert made.status_code == 201, made.text
    bearer = {"Authorization": f"Bearer {made.json()['token']}"}
    held = unauthed_client.post(path, json=world.good[path], headers=bearer)
    assert held.status_code == 202 and held.json()["held"] is True, held.text
    # and its other name stays refused
    renamed = world.put(f"/api/tokens/{made.json()['id']}", json={"label": "receipt robot"})
    assert renamed.status_code == 400, renamed.text


@pytest.mark.parametrize("pack, path", PACKS.items())
def test_a_program_with_a_pack_reaches_nothing_of_ours(world, unauthed_client, pack, path):  # noqa: F811
    """A token with a pack and any other name is a program's, not an AI
    connection's: an administrator made it to enter things by itself, as API
    Tokens says. It gets neither the assistant's door nor the Inbox, so it can
    approve nothing."""
    made = world.post("/api/tokens", json={"label": "scanner", "pack": pack}).json()
    bearer = {"Authorization": f"Bearer {made['token']}"}
    assert unauthed_client.post(path, json=world.good[path], headers=bearer).status_code == 201
    for method, at in (
        ("POST", "/api/mcp"), ("GET", "/api/edition/inbox"), ("GET", "/api/edition/count"), ("GET", "/api/edition/documents"),
        ("POST", "/api/edition/proposals"), ("POST", "/api/edition/ask"), ("GET", "/api/edition/tax/2026"), ("PUT", "/api/edition/settings"),
    ):
        assert unauthed_client.request(method, at, json={}, headers=bearer).status_code == 403, at


# -- what may be read ------------------------------------------------------------


def test_the_new_parts_with_other_peoples_money_are_closed():
    for path in (
        "/api/brokerage/agents", "/api/brokerage/trust-accounts/{trust_id}", "/api/reports/brokerage-agents", "/api/reports/brokerage-trust-ledger",
        "/api/ledgersync/status", "/api/ledgersync/documents/register", "/api/stripe-invoicing/invoices/{invoice_id}",
        "/api/time-entries/weekly", "/api/time-entries/hours-report", "/api/tax-forms/1099-misc", "/api/payments/payment-link/{invoice_id}",
        "/api/something-of-tomorrow",
    ):
        assert not policy.may_read(path), path
    for path in ("/api/customers/{customer_id}/account-history", "/api/leases/rent-roll", "/api/time-entries", "/api/reports/books-check/update"):
        assert policy.may_read(path), path


def test_nothing_new_is_proposed_until_somebody_says_so():
    """Refunds, returned checks, posting a draft, and all that asks another
    company: each was looked at, and stays with the person."""
    for path in (
        "/api/payments/{}/refund", "/api/payments/{}/return", "/api/credit-memos/{}/refund", "/api/invoices/{}/post", "/api/stripe-invoicing/invoices/{}/send",
        "/api/ledgersync/sync", "/api/companies/sandbox", "/api/time-entries/weekly/review", "/api/leases/{}/billing", "/api/brokerage/deals/{}/close",
    ):
        assert policy.rule("POST", path) is None, path


# -- the schedules ------------------------------------------------------------------


@pytest.mark.skipif(not hasattr(os, "fork"), reason="real files, as the other schedules' tests")
def test_an_unsent_invoice_is_the_open_one_now(desk):  # noqa: F811
    """What a schedule made and nobody sent used to say "draft". It says "open"
    now, and a real draft, which is not in the books, is not one of them."""
    rid = office.schedule(desk)
    office.choose(desk, rid, "ask")
    _ok(desk.post(f"/api/recurring/{rid}/generate", json={"occurrence": office.YESTERDAY}))
    made = desk.get("/api/invoices").json()[0]
    assert made["status"] == "open"
    draft = _ok(desk.post("/api/invoices", json={"customer_id": made["customer_id"], "date": DAY, "status": "draft", "lines": WORK}))
    office.sql("UPDATE invoices SET recurring_invoice_id = :r WHERE id = :i", r=rid, i=draft["id"])
    schedules._made_elsewhere(rid)
    assert [r["invoice_id"] for r in office.ledger()] == [made["id"]]
