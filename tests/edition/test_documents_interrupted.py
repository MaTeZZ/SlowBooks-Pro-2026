"""The app stopped in the middle of the queue, at every point of it: the next
start goes on, no paper is lost and none becomes two entries."""

import os
import signal
import time

import httpx
import pytest

from tests.edition.papers_fake import pdf, shell
from tests.edition.real_app import DAY, shared_office


@pytest.fixture(scope="module")
def office():
    if not hasattr(os, "fork"):
        pytest.skip("the app is killed by forking it")
    one = shared_office()
    one.new_company()
    yield one
    one.stop()


def _drop(person, data, name="a.pdf") -> str:
    answer = person.post("/api/edition/documents", files={"file": (name, data, "application/pdf")})
    assert answer.status_code == 200, answer.text
    return answer.json()["ref"]


def _paper(person, ref) -> dict:
    return person.get(f"/api/edition/documents/{ref}").json()


def _until(person, ref, *states, seconds=30) -> dict:
    end = time.monotonic() + seconds
    person.get("/api/edition/count")  # the page asks for it all the time, and wakes the queue
    while (seen := _paper(person, ref))["state"] not in states and time.monotonic() < end:
        time.sleep(0.1)
    assert seen["state"] in states, seen
    return seen


def _items(person) -> list:
    return person.get("/api/edition/inbox").json()["items"]


@pytest.mark.parametrize("point", ["paper claimed", "paper opened", "pages kept", "paper kept", "paper has its item"])
def test_one_paper_and_one_stop(office, point):
    office.new_company()
    office.start()
    office.start(point)
    ref = _drop(office.person, shell(DAY))
    assert office.gone() == -signal.SIGKILL
    person = office.start()
    seen = _until(person, ref, "read")
    items = _items(person)
    assert [(i["ref"], i["document"], i["title"]) for i in items] == [(seen["item"]["ref"], ref, "Expense: Shell, $42.50")], "one item, however far it had come"
    office.stop()


def test_a_paper_that_stops_the_app_every_time_is_left_alone(office):
    office.new_company()
    office.start()
    office.start("paper opened")
    bad = _drop(office.person, pdf(["x"]))
    assert office.gone() == -signal.SIGKILL
    office.start("paper opened")
    with pytest.raises(httpx.HTTPError):
        _until(office.person, bad, "stuck")
    assert office.gone() == -signal.SIGKILL
    person = office.start("paper opened")  # and this start lives: it does not open it a third time
    seen = _until(person, bad, "stuck")
    assert "stopped twice" in seen["why"] and person.get("/api/edition/count").json()["needs_you"] == 1
    office.stop()


def test_an_entry_made_and_then_a_stop(office):
    """The yes went through, and the paper was not attached yet."""
    office.new_company()
    office.start()
    person = office.start()
    ref = _drop(person, shell(DAY))
    item = _until(person, ref, "read")["item"]["ref"]
    ids = office.expense("x")
    put = {"2.body.expense_account_id": ids["expense_account_id"], "2.body.paid_from_account_id": ids["paid_from_account_id"]}
    changed = person.post(f"/api/edition/proposals/{item}/change", json={"content_hash": office.item(item)["content_hash"], "fields": put})
    assert changed.status_code == 200, changed.text
    office.start("paper before its entry")
    with pytest.raises(httpx.HTTPError):
        office.approve(item)
    assert office.gone() == -signal.SIGKILL

    person = office.start()
    assert office.item(item)["state"] == "applied" and _paper(person, ref)["entry"] is None
    entry = office.item(item)["steps"][1]["records"][0][1]
    _until(person, _drop(person, pdf(["the next one"])), "read")
    assert _paper(person, ref)["entry"]["id"] == entry
    assert len(person.get(f"/api/attachments/expense/{entry}").json()) == 1
    office.stop()
