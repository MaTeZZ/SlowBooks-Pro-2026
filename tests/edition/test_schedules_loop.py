# ruff: noqa: F811  (the fixtures come from schedule_books)
"""The loop starts with the app, looks when it is woken, outlives an error and
stops before the app does."""

import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.edition import daily
from app.edition.layer import EditionLayer
from tests.edition.schedule_books import books, choose, schedule, served, smtp  # noqa: F401


def _until(true, seconds=20):
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.02)
    return true()


def _small_app(done):
    app = FastAPI(on_shutdown=[lambda: done.append("the app ends")])
    app.add_middleware(EditionLayer)
    return app


def test_it_starts_wakes_and_stops_with_the_app(monkeypatch):
    done = []

    def tick(stopping):
        done.append("look")
        if len(done) == 1:
            raise RuntimeError("a bad quarter of an hour")

    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "1")
    monkeypatch.setattr(daily, "tick", tick)
    with TestClient(_small_app(done)):
        assert _until(lambda: len(done) == 1)
        time.sleep(0.1)
        assert done == ["look"], "then it waits"
        daily.wake()
        assert _until(lambda: len(done) == 2)
    assert done == ["look", "look", "the app ends"]
    daily.wake()  # nobody is there: no error


def test_what_is_under_way_is_let_finish_before_the_app_ends(monkeypatch):
    done, begun = [], threading.Event()

    def tick(stopping):
        begun.set()
        assert _until(stopping)
        time.sleep(0.2)
        done.append("sent")

    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "1")
    monkeypatch.setattr(daily, "tick", tick)
    with TestClient(_small_app(done)):
        assert begun.wait(20)
    assert done == ["sent", "the app ends"]


def test_the_switch_keeps_it_from_starting(monkeypatch):
    done = []
    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "0")
    monkeypatch.setattr(daily, "tick", lambda stopping: done.append("look"))
    with TestClient(_small_app(done)):
        time.sleep(0.1)
    assert done == ["the app ends"]


def test_the_first_sign_in_and_a_saved_choice_wake_it(books, monkeypatch):
    woken = []
    monkeypatch.setattr(daily, "wake", lambda: woken.append(1))
    monkeypatch.setattr(daily, "_signed_in", set())
    books.get("/api/settings")
    books.get("/api/settings")
    assert len(woken) == 1
    choose(books, schedule(books), "ask")
    assert len(woken) == 2


def test_only_a_company_somebody_opened_is_looked_at(books):
    from app import database

    database.forget_company_engines()  # as after a start; upstream's sign-in opens them
    assert list(daily.companies()) == [None]
    with database.use_company("bravo.db"):
        database.current_engine()
    assert list(daily.companies()) == [None, "bravo.db"]
