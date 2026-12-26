"""The app stopped in the middle of an approval, at every point of one: the
next start says what became of it, and nothing is entered twice."""

import os
import signal
import time

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.edition import checks, proposals, store
from tests.edition.real_app import DAY, PASSWORD, at_once, shared_office


@pytest.fixture(scope="module")
def office():
    if not hasattr(os, "fork"):
        pytest.skip("the app is killed by forking it")
    one = shared_office()
    one.new_company()
    yield one
    one.stop()


def test_killed_at_every_point_of_an_approval(office):
    """Each start of the app settles what the one before it left, and is then
    killed one step further on."""
    points = [
        # where it dies            what the next start says, and what the books hold
        ("chosen", "failed", 0),
        ("started", "failed", 0),
        ("before the books", "failed", 0),
        ("in the books", "applied", 1),
        ("answered", "applied", 1),
        ("recorded", "applied", 1),
    ]
    left = None
    for point, state, entries in [*points, ("", None, None)]:
        office.start(point)
        if left:
            payee, ref, was, had = left
            waiting = office.person.get("/api/edition/count").json()["waiting"]
            item = office.item(ref)
            assert (item["state"], office.paid(payee)) == (was, had), (payee, item["reason"])
            assert waiting == (was == "failed"), "the number in the menu says it needs someone"
            if was == "failed":
                assert "Nothing was " in item["reason"]
                shown = item["content_hash"]
                assert office.person.post(f"/api/edition/proposals/{ref}/reject", json={"content_hash": shown}).status_code == 200
            else:
                assert item["steps"][0]["records"][0][0] == "transactions"
                assert office.approve(ref).status_code == 409 and office.paid(payee) == 1
        if point:
            payee = f"Killed {point}"
            ref = office.ai().post("/api/expenses", json=office.expense(payee)).json()["item"]
            with pytest.raises(httpx.HTTPError):
                office.approve(ref)
            assert office.gone() == -signal.SIGKILL
            left = (payee, ref, state, entries)
    office.stop()


def test_a_job_of_two_steps_goes_on_where_it_stopped(office):
    office.start("recorded")
    spend = office.expense("x")["expense_account_id"]
    steps = [
        {"path": "/api/vendors", "body": {"name": "Zeta Tools"}},
        {"path": "/api/bills", "body": {"vendor_id": "$1.id", "date": DAY, "bill_number": "Z1", "lines": [{"account_id": spend, "amount": 100}]}},
    ]
    ref = office.ai().post("/api/edition/proposals", json={"steps": steps}).json()["item"]
    with pytest.raises(httpx.HTTPError):
        office.approve(ref)
    office.gone()

    office.start()
    office.person.get("/api/edition/count")
    item = office.item(ref)
    assert item["state"] == "failed" and [s["state"] for s in item["steps"]] == ["applied", "waiting"]
    assert "as far as step 1 of 2" in item["reason"] and "Nothing" not in item["reason"]
    assert office.approve(ref).json()["state"] == "applied"
    vendors = [v for v in office.person.get("/api/vendors").json() if v["name"] == "Zeta Tools"]
    bills = [b for b in office.person.get("/api/bills").json() if b["bill_number"] == "Z1"]
    assert len(vendors) == 1 and [b["vendor_id"] for b in bills] == [vendors[0]["id"]]
    office.stop()


def test_an_email_nobody_can_answer_for_is_unclear(office):
    """Mail leaves no trace in the change log: "nothing was sent" is not
    something the app can know."""
    office.start("started")
    person = office.person
    customer = person.post("/api/customers", json={"name": "Bee Co", "email": "bee@example.com"}).json()["id"]
    line = {"description": "Honey", "quantity": "1", "rate": "10", "amount": "10"}
    invoice = person.post("/api/invoices", json={"customer_id": customer, "date": DAY, "lines": [line]}).json()["id"]
    ref = office.ai().post(f"/api/invoices/{invoice}/email", json={"recipient": "bee@example.com"}).json()["item"]
    with pytest.raises(httpx.HTTPError):
        office.approve(ref)
    office.gone()
    office.start()
    assert office.person.get("/api/edition/count").json()["waiting"] >= 1
    assert office.item(ref)["state"] == "unclear"
    office.stop()


def test_killed_while_taking_something_back(office):
    office.start("undone in the books")
    ref = office.ai().post("/api/expenses", json=office.expense("Taken back")).json()["item"]
    assert office.approve(ref).json()["state"] == "applied"
    with pytest.raises(httpx.HTTPError):
        office.person.post(f"/api/edition/proposals/{ref}/undo")
    office.gone()
    office.start()
    # the books have the void; the item is asked again and finds it there
    assert office.item(ref)["state"] == "applied"
    assert office.person.post(f"/api/edition/proposals/{ref}/undo").json()["state"] == "undone"
    assert [e["status"] for e in office.person.get("/api/expenses").json() if e["payee"] == "Taken back"] == ["void"]
    office.stop()


def test_an_answer_that_comes_too_late_is_still_heard(office):
    office.start("slow")
    ref = office.ai().post("/api/expenses", json=office.expense("Slow")).json()["item"]
    assert office.approve(ref).json()["state"] == "unclear"
    # nobody can say yet that it did not go through: approving it again would enter it twice
    assert office.person.post(f"/api/edition/proposals/{ref}/resolve", json={"went_through": False}).status_code == 409
    assert office.approve(ref).status_code == 409
    until = time.monotonic() + 15
    while office.item(ref)["state"] == "unclear" and time.monotonic() < until:
        time.sleep(0.1)
    item = office.item(ref)
    assert item["state"] == "applied" and item["reason"] is None and office.paid("Slow") == 1
    office.stop()


def test_an_error_after_the_entry_was_made(office):
    """The app says 500 and the entry is there."""
    office.start("fails after")
    ref = office.ai().post("/api/expenses", json=office.expense("Odd")).json()["item"]
    done = office.approve(ref).json()
    assert done["state"] == "unclear" and done["steps"][0]["records"][0][0] == "transactions"
    said = office.person.post(f"/api/edition/proposals/{ref}/resolve", json={"went_through": False})
    assert said.status_code == 409 and "in your books" in said.json()["detail"]
    assert office.person.post(f"/api/edition/proposals/{ref}/resolve", json={"went_through": True}).json()["state"] == "applied"
    assert office.paid("Odd") == 1
    office.stop()


def test_eight_clicks_at_once(office):
    office.start()
    ai, body = office.ai(), office.expense("Clicked")
    held = at_once(8, lambda: ai.post("/api/expenses", json=body))
    assert {a.status_code for a in held} == {202} and len({a.json()["item"] for a in held}) == 1
    ref = held[0].json()["item"]
    yes = at_once(8, lambda: office.approve(ref))
    assert sorted(a.status_code for a in yes) == [200] + [409] * 7, [a.text[:80] for a in yes]
    assert office.item(ref)["state"] == "applied" and office.paid("Clicked") == 1
    back = at_once(4, lambda: office.person.post(f"/api/edition/proposals/{ref}/undo"))
    assert sorted(a.status_code for a in back) == [200] + [409] * 3
    assert office.paid("Clicked") == 1
    office.stop()


def test_another_programs_cookie_does_not_sign_the_step_out(office):
    """Programs on 127.0.0.1 share their cookies, whatever is in them."""
    office.start()
    ref = office.ai().post("/api/expenses", json=office.expense("Cookies")).json()["item"]
    mine = "; ".join(f"{k}={v}" for k, v in office.person.cookies.items())
    odd = office.browser(Cookie=f'theme={{"dark": true}}; a b=c; {mine}; last="x')
    done = odd.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": office.item(ref)["content_hash"], "password": PASSWORD})
    assert done.status_code == 200 and done.json()["state"] == "applied", done.text
    office.stop()


# -- the same without a server: errors inside the Inbox's own work -------------


@pytest.fixture
def desk(client, unauthed_client, seed_accounts, monkeypatch):
    """desk.item(*steps) -> ref, desk.yes(ref) -> the answer. An error in the
    app is an answer 500 here, as in a browser."""
    monkeypatch.setattr(checks, "run", lambda steps, origin, paper=None: [])
    token = client.post("/api/tokens", json={"label": "AI assistant", "role": "bookkeeper"}).json()["token"]
    ai = {"Authorization": f"Bearer {token}"}
    person = TestClient(client.app, cookies=client.cookies, raise_server_exceptions=False)
    number = {k: a.id for k, a in seed_accounts.items()}
    person.spend, person.bank = next(v for k, v in number.items() if k.startswith("6")), number["1000"]

    def item(*steps):
        made = unauthed_client.post("/api/edition/proposals", headers=ai, json={"steps": [{"path": p, "body": b} for p, b in steps]})
        assert made.status_code == 202, made.text
        return made.json()["item"]

    def yes(ref):
        content = person.get(f"/api/edition/proposals/{ref}").json()["content_hash"]
        return person.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": content, "password": PASSWORD})

    person.item, person.yes = item, yes
    return person


def _broken(*_a, **_k):
    raise sa.exc.OperationalError("COMMIT", {}, Exception("disk I/O error"))


VENDOR = ("/api/vendors", {"name": "Zeta"})


def test_an_error_before_anything_was_sent(desk, monkeypatch):
    ref = desk.item(VENDOR)
    with monkeypatch.context() as m:
        m.setattr(proposals, "_start", _broken)
        assert desk.yes(ref).status_code == 500
    assert proposals.get(ref)["state"] == "failed" and desk.get("/api/vendors").json() == []
    assert desk.yes(ref).json()["state"] == "applied" and len(desk.get("/api/vendors").json()) == 1


def test_an_error_while_the_result_was_written_down(desk, monkeypatch):
    """The entry is there and the Inbox could not note it: a person is asked,
    and the next step still finds what the first one made."""
    line = {"account_id": desk.spend, "amount": 70}
    ref = desk.item(VENDOR, ("/api/bills", {"vendor_id": "$1.id", "date": DAY, "bill_number": "Z1", "lines": [line]}))
    with monkeypatch.context() as m:
        m.setattr(proposals, "_record", _broken)
        assert desk.yes(ref).status_code == 500
    assert proposals.get(ref)["state"] == "unclear"
    at = f"/api/edition/proposals/{ref}/resolve"
    assert desk.post(at, json={"went_through": False}).status_code == 409
    assert desk.post(at, json={"went_through": True}).json()["state"] == "failed"
    assert "step 1 of 2" in proposals.get(ref)["reason"]
    assert desk.yes(ref).json()["state"] == "applied"
    assert [b["vendor_id"] for b in desk.get("/api/bills").json()] == [v["id"] for v in desk.get("/api/vendors").json()]


def test_a_step_whose_earlier_result_is_not_there(desk):
    line = {"account_id": desk.spend, "amount": 70}
    ref = desk.item(VENDOR, ("/api/bills", {"vendor_id": "$1.invoice_ids.0", "date": DAY, "lines": [line]}))
    done = desk.yes(ref)
    assert done.status_code == 200 and done.json()["state"] == "failed" and "$1.invoice_ids.0" in done.json()["reason"]


def test_a_late_answer_after_the_item_was_called_failed(desk):
    """Every step is in the books by the time someone presses again."""
    ref = desk.item(VENDOR)
    assert desk.yes(ref).json()["state"] == "applied"
    with store.write() as c:
        c.execute(sa.update(store.proposals).values(state="failed"))
    assert desk.yes(ref).json()["state"] == "applied" and len(desk.get("/api/vendors").json()) == 1


def test_something_written_is_not_the_payment(desk, db_session):
    """Paying a bill can put bills on hold and refuse: rows under the step's
    own id, and no payment among them."""
    from app.models.audit import AuditLog

    desk.post("/api/vendors", json=VENDOR[1])
    line = {"account_id": desk.spend, "amount": 70}
    desk.post("/api/bills", json={"vendor_id": 1, "date": DAY, "bill_number": "Z1", "lines": [line]})
    pay = {"vendor_id": 1, "date": DAY, "amount": 70, "pay_from_account_id": desk.bank, "allocations": [{"bill_id": 1, "amount": 70}]}
    ref = desk.item(("/api/bill-payments", pay))
    db_session.add(AuditLog(table_name="bills", record_id=1, action="UPDATE", save_id="s1"))
    db_session.commit()
    with store.write() as c:
        c.execute(sa.update(store.proposals).values(state="applying", decided_at=store.now()))
        c.execute(sa.update(store.steps).values(state="applying", save_id="s1", boot_id="before", started_at=store.now()))
    assert desk.get("/api/edition/count").status_code == 200
    assert proposals.get(ref)["state"] == "unclear" and "not the entry itself" in proposals.get(ref)["reason"]
    assert desk.post(f"/api/edition/proposals/{ref}/resolve", json={"went_through": False}).json()["state"] == "failed"
    assert desk.yes(ref).json()["state"] == "applied"


def test_a_refusal_to_undo_is_not_an_undo(desk):
    """"Already" can be in a customer's name."""
    desk.post("/api/customers", json={"name": "Already Paid Co"})
    line = {"description": "Honey", "quantity": "1", "rate": "10", "amount": "10"}
    desk.post("/api/invoices", json={"customer_id": 1, "date": DAY, "lines": [line]})
    ref = desk.item(("/api/payments", {"customer_id": 1, "date": DAY, "amount": "10", "allocations": [{"invoice_id": 1, "amount": "10"}]}))
    assert desk.yes(ref).json()["state"] == "applied"
    assert desk.put("/api/settings", json={"closing_date": DAY, "closing_date_password": "closed-books-1"}).status_code == 200
    back = desk.post(f"/api/edition/proposals/{ref}/undo").json()
    assert back["state"] == "applied" and "Already Paid Co" in back["reason"]
    assert desk.get("/api/payments").json()[0]["is_voided"] is False


def _spend(desk, payee, amount="10.00", on=DAY, account=None):
    return "/api/expenses", {"date": on, "payee": payee, "expense_account_id": account or desk.spend, "paid_from_account_id": desk.bank, "amount": amount}


def _spent(desk):
    return sorted((e["payee"], e["status"]) for e in desk.get("/api/expenses").json())


@pytest.mark.parametrize("first", ["void", "new"])
def test_a_correction_is_not_undone_by_half(desk, first):
    """The new entry could be voided and the old one not brought back: what
    was really spent would be in the books no more."""
    path, body = _spend(desk, "Shell")
    old = desk.post(path, json=body).json()["id"]
    steps = [(f"{path}/{old}/void", None), _spend(desk, "Shell again")]
    ref = desk.item(*(steps if first == "void" else steps[::-1]))
    assert desk.yes(ref).json()["state"] == "applied"
    before = _spent(desk)
    assert desk.get(f"/api/edition/proposals/{ref}").json()["can_undo"] is False
    back = desk.post(f"/api/edition/proposals/{ref}/undo")
    assert back.status_code == 409 and "a void is final. Nothing was changed." in back.json()["detail"]
    assert _spent(desk) == before == [("Shell", "void"), ("Shell again", before[1][1])] and before[1][1] != "void"
    assert proposals.get(ref)["state"] == "applied"


def test_what_was_taken_back_in_part_is_never_entered_again(desk, seed_accounts):
    """Three expenses, the last refused; then an undo that the closed books
    stop half way."""
    ref = desk.item(_spend(desk, "Alpha", on="2026-12-01"), _spend(desk, "Beta"), _spend(desk, "Gamma", account=seed_accounts["1100"].id))
    assert desk.yes(ref).json()["state"] == "failed"
    at = f"/api/edition/proposals/{ref}"
    close = lambda on: desk.put("/api/settings", json={"closing_date": on, "closing_date_password": "closed-books-1"})  # noqa: E731
    assert close("2026-12-05").status_code == 200
    back = desk.post(f"{at}/undo").json()
    assert back["state"] == "failed" and [s["state"] for s in proposals.get(ref)["steps"]] == ["applied", "undone", "failed"]
    # the Inbox does not ask for that password: it says where it is asked for
    assert "closing-date password" in back["reason"] and back["reason"].endswith("To do that, open the entry and void it there.")
    now = _spent(desk)
    again = desk.yes(ref)
    assert again.status_code == 409 and again.json()["detail"] == proposals.TAKEN_BACK
    assert _spent(desk) == now and ("Beta", "void") in now and len(now) == 2
    assert next(c for c in desk.get(at).json()["checks"] if c["level"] == "stop")["text"] == proposals.TAKEN_BACK
    # and when the books are open again, undo goes on where it stopped
    assert close("").status_code == 200
    assert desk.get(at).json()["can_undo"] is True
    assert desk.post(f"{at}/undo").json()["state"] == "undone"
    assert {status for _, status in _spent(desk)} == {"void"}


def test_not_this_says_what_stays_and_whether_it_can_be_undone(desk, seed_accounts):
    def refused(*steps):
        ref = desk.item(*steps)
        assert desk.yes(ref).json()["state"] == "failed"
        return ref

    def not_this(ref):
        shown = desk.get(f"/api/edition/proposals/{ref}").json()["content_hash"]
        assert desk.post(f"/api/edition/proposals/{ref}/reject", json={"content_hash": shown}).status_code == 200
        return proposals.get(ref)["reason"]

    bad = _spend(desk, "Bad", account=seed_accounts["1100"].id)
    path, body = _spend(desk, "Shell")
    old = desk.post(path, json=body).json()["id"]
    assert not_this(refused((f"{path}/{old}/void", None), (f"{path}/999/void", None))) == "Step 1 of 2 is in your books already and stays there."
    assert not_this(refused(_spend(desk, "One"), bad)) == "Step 1 of 2 is in your books already and stays there, unless you undo it."
    # a vendor who was given a bill since stays, the expense after it does not
    ref = refused(VENDOR, _spend(desk, "Two"), ("/api/customers", {"name": "Bee Co"}), bad)
    vendor = desk.get("/api/vendors").json()[0]["id"]
    desk.post("/api/bills", json={"vendor_id": vendor, "date": DAY, "bill_number": "Z1", "lines": [{"account_id": desk.spend, "amount": 70}]})
    customer = desk.get("/api/customers").json()[0]["id"]
    desk.post("/api/invoices", json={"customer_id": customer, "date": DAY, "lines": [{"description": "Honey", "quantity": 1, "rate": 10}]})
    desk.post(f"/api/edition/proposals/{ref}/undo")
    assert not_this(ref) == "Steps 1 and 3 of 4 are in your books already and stay there."


def test_two_workers_cannot_both_take_an_item(desk):
    """Each has a queue of its own (Postgres, Docker); the row decides."""
    item = proposals.get(desk.item(VENDOR))
    proposals._claim(item, "pat", None)
    with pytest.raises(proposals.Refused):
        proposals._claim(item, "lee", None)
