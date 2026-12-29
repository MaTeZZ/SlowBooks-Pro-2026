"""A person changes the half-filled card in one window, and Claude Code
completes it, in the very same moment: in the real app, over HTTP, with a real
company file. One of the two has it, and nothing of the other is kept."""

import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tests.edition.papers_fake import shell
from tests.edition.real_app import DAY, shared_office
from tests.edition.test_documents_interrupted import _drop, _items, _until

ROUNDS = 8


@pytest.fixture(scope="module")
def office():
    if not hasattr(os, "fork"):
        pytest.skip("the app is started by forking it")
    one = shared_office()
    one.new_company()
    one.start()
    yield one
    one.stop()


def test_one_of_the_two_has_it(office):
    person, claude, won = office.person, office.ai(role="readonly"), {"person": 0, "claude": 0}
    token = [c for c in person.get("/api/tokens").json() if c["is_active"]][-1]["id"]
    assert person.put(f"/api/edition/connections/{token}", json={"scope": "propose"}).status_code == 200
    body = office.expense("x")
    assert person.post("/api/expenses", json=body).status_code == 201  # by now it knows which account usually pays
    for n in range(ROUNDS):
        name = f"SHOP {'ABCDEFGH'[n]}{'ABCDEFGH'[n]}{'ABCDEFGH'[n]}"
        ref = _drop(person, shell(DAY, shell=name), f"{n}.pdf")
        half = office.item(_until(person, ref, "read")["item"]["ref"])
        assert half["reason"] == "Choose a category."
        steps = [{"path": "/api/vendors", "body": {"name": name.title()}}, {"path": "/api/expenses", "body": {k: v for k, v in body.items() if k != "payee"} | {"vendor_id": "$1.id"}}]
        key = next(f["key"] for f in half["card"]["fields"] if f["key"].endswith(".body.memo"))
        ready = Barrier(2)

        def changes(half=half, key=key, ready=ready, n=n):
            ready.wait()
            time.sleep(0.05 * n)  # Claude's way in is the longer one, by how much depends on the computer
            return person.post(f"/api/edition/proposals/{half['ref']}/change", json={"content_hash": half["content_hash"], "fields": {key: "Van 2"}})

        def completes(steps=steps, ref=ref, ready=ready):
            ready.wait()
            return claude.post("/api/edition/proposals", json={"steps": steps, "document": ref})

        with ThreadPoolExecutor(2) as two:
            mine, its = two.submit(changes), two.submit(completes)
            mine, its = mine.result(), its.result()
        assert sorted((mine.status_code == 200, its.status_code == 202)) == [False, True], (mine.text, its.text)
        [left] = [i for i in _items(person) if i["document"] == ref]
        said = sqlite3.connect(office.file).execute("SELECT said FROM edition_documents WHERE ref = ?", (ref,)).fetchone()[0]
        if mine.status_code == 200:
            won["person"] += 1
            assert left["ref"] == half["ref"] and "Van 2" in said and its.status_code == 409
        else:
            won["claude"] += 1
            assert left["ref"] == its.json()["item"] and "Van 2" not in (said or "") and mine.status_code == 409, mine.text
    assert sum(won.values()) == ROUNDS, won
