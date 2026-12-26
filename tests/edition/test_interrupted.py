"""The app stopped in the middle of an approval, at every point of one: the
next start says what became of it, and nothing is entered twice."""

import os
import signal
import threading
import time

import httpx
import pytest

from tests.edition.real_app import DAY, PASSWORD, Office

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is killed by forking it")


@pytest.fixture(scope="module")
def office(tmp_path_factory):
    one = Office(tmp_path_factory.mktemp("office"))
    try:
        yield one
    finally:
        one.close()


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


def _at_once(n, do) -> list:
    answers, ready = [], threading.Barrier(n)

    def one():
        ready.wait()
        answers.append(do())

    threads = [threading.Thread(target=one) for _ in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return answers


def test_eight_clicks_at_once(office):
    office.start()
    ai, body = office.ai(), office.expense("Clicked")
    held = _at_once(8, lambda: ai.post("/api/expenses", json=body))
    assert {a.status_code for a in held} == {202} and len({a.json()["item"] for a in held}) == 1
    ref = held[0].json()["item"]
    yes = _at_once(8, lambda: office.approve(ref))
    assert sorted(a.status_code for a in yes) == [200] + [409] * 7, [a.text[:80] for a in yes]
    assert office.item(ref)["state"] == "applied" and office.paid("Clicked") == 1
    back = _at_once(4, lambda: office.person.post(f"/api/edition/proposals/{ref}/undo"))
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
