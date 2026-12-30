"""What is not a paper's fault: a reader ended from outside, books that are
locked, an app that closes. And what other workers of the same app know."""

import sqlite3
from contextlib import contextmanager

import pytest
import sqlalchemy as sa
from starlette.testclient import TestClient

from app import database
from app.edition import daily, documents, layer, store
from app.edition.reading import Unreadable
from tests.edition import papers_fake as fake
from tests.edition.papers_fake import drop, item, paper, pdf, read, shell
from tests.edition.test_cards import books  # noqa: F401  (books is a fixture)
from tests.edition.test_checks import DAY, known  # noqa: F401  (known is a fixture)
from tests.edition.test_documents import BILL, desk  # noqa: F401  (desk is a fixture)


@pytest.fixture(autouse=True)
def fresh():
    for kept in (documents._ended, documents._not_its_fault):
        kept.clear()


def _tries(ref) -> tuple:
    row = documents._row(ref)
    return row.state, row.tries


def _ended_from_outside(times, monkeypatch):
    real, left = documents._open, [times]

    def open_(data, password=None):
        if left[0]:
            left[0] -= 1
            exc = Unreadable("damaged")
            exc.code = "stopped"
            raise exc
        return real(data, password)

    monkeypatch.setattr(documents, "_open", open_)


def test_a_reader_ended_from_outside_says_nothing_of_the_file(desk, monkeypatch):  # noqa: F811
    _ended_from_outside(1, monkeypatch)
    ref = drop(desk, shell(DAY))["ref"]
    asked = iter([False, True])  # the app is closing too
    documents.run(lambda: next(asked))
    assert _tries(ref) == ("waiting", 0) and paper(desk, ref)["why"] is None
    documents.run()
    assert _tries(ref) == ("read", 1) and paper(desk, ref)["item"]


def test_but_not_for_ever(desk, monkeypatch):  # noqa: F811
    _ended_from_outside(99, monkeypatch)
    bad, good = drop(desk, shell(DAY))["ref"], drop(desk, pdf(BILL))["ref"]
    asked = iter([False] * 20)
    documents.run(lambda: next(asked))
    assert paper(desk, bad)["why"] == documents.NOT_READ and _tries(good)[0] == "stuck"


# -- the books are locked ------------------------------------------------------


@contextmanager
def _locked(monkeypatch):
    """Something else writes: what begin_write then raises, straight from the driver."""
    def refuse(session):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(database, "begin_write", refuse)
        yield


def test_a_drop_while_something_else_writes(desk, monkeypatch):  # noqa: F811
    paper(desk, drop(desk, pdf(BILL))["ref"])
    with _locked(monkeypatch):
        answer = desk.post("/api/edition/documents", files={"file": ("a.pdf", shell(DAY), "application/pdf")})
    assert (answer.status_code, answer.json()["detail"]) == (503, documents.BUSY)
    with monkeypatch.context() as m:
        m.setattr(database, "begin_write", lambda s: (_ for _ in ()).throw(sqlite3.OperationalError("database or disk is full")))
        answer = desk.post("/api/edition/documents", files={"file": ("a.pdf", shell(DAY), "application/pdf")})
    assert (answer.status_code, answer.json()["detail"]) == (507, documents.NO_ROOM)


@pytest.mark.parametrize("point", ["_keep_pages", "_finish"])
def test_a_paper_being_read_then_is_read_again(desk, monkeypatch, point):  # noqa: F811
    ref, real = drop(desk, shell(DAY))["ref"], getattr(documents, point)
    for _ in range(3):  # more often than a file may be tried
        with monkeypatch.context() as m:
            def locked(*a, m=m, **k):
                m.setattr(database, "begin_write", lambda s: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
                return real(*a, **k)

            m.setattr(documents, point, locked)
            row = documents._claim()
            documents._read_one(row)
        assert _tries(ref)[0] == "reading"
        documents._left_behind()
        assert _tries(ref) == ("waiting", 0)
    documents.run()
    assert _tries(ref) == ("read", 1) and len(desk.get("/api/edition/inbox").json()["items"]) == 1


# -- the app closes ------------------------------------------------------------


def test_closing_gives_the_try_back_unless_it_takes_for_ever(desk):  # noqa: F811
    from app.edition.reading.worker import FILE_SECONDS

    ref = drop(desk, shell(DAY))["ref"]
    documents._claim()
    documents.let_go()
    assert _tries(ref) == ("reading", 0)
    with store.write() as c:
        c.execute(sa.update(store.documents).values(tries=1, started_at="2026-01-01T00:00:00+00:00"))
    documents.let_go()
    assert _tries(ref) == ("reading", 1), f"at it for more than {FILE_SECONDS} seconds: the next start is its last"
    documents._with_an_ai.add((documents._company(), ref))
    try:
        documents.let_go()
    finally:
        documents._with_an_ai.clear()
    assert _tries(ref) == ("reading", 0), "a slow AI had it, and that is not the paper's fault"


def test_every_company_is_let_go(desk, monkeypatch):  # noqa: F811
    seen = []

    @contextmanager
    def of(company):
        seen.append(company)
        yield

    monkeypatch.setattr(daily, "companies", lambda: iter([None, "beta.db", "gamma.db"]))
    monkeypatch.setattr(database, "use_company", of)
    done = []
    monkeypatch.setattr(documents, "let_go", lambda: done.append(seen[-1]) or (1 / 0 if seen[-1] is None else None))
    daily.let_go()
    assert done == [None, "beta.db", "gamma.db"], "one that cannot does not keep back the others"


@pytest.mark.parametrize("status, tries", [(200, 0), (403, 1)])
def test_the_launchers_last_request_lets_go_first(desk, monkeypatch, status, tries):  # noqa: F811
    """On Windows it ends the app as soon as it has the answer."""
    async def closing(scope, receive, send):
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    ref = drop(desk, shell(DAY))["ref"]
    documents._claim()
    assert TestClient(layer.EditionLayer(closing)).post(layer.CLOSING).status_code == status
    assert _tries(ref) == ("reading", tries)


def test_the_launcher_still_asks_there():
    import inspect

    import desktop_launcher

    assert layer.CLOSING in inspect.getsource(desktop_launcher.ask_for_close_backup)


# -- several workers -----------------------------------------------------------


def test_a_password_is_known_to_every_worker(desk, monkeypatch, db_session):  # noqa: F811
    """On PostgreSQL several processes answer: this one has never heard of it."""
    from app.edition.reading import worker

    def draw(data, n, *, width, turned=0, password=None):
        if password != "letmein-77":
            raise Unreadable("password")
        return b"\xff\xd8\xff"

    monkeypatch.setattr(worker, "draw", draw)
    monkeypatch.setattr(documents, "_several", lambda c: c is not None)
    ref = read(desk, pdf(BILL, password="letmein-77"))["ref"]
    picture = lambda n: desk.get(f"/api/edition/documents/{ref}/pages/1", params={"width": 300 + n})  # noqa: E731
    desk.post(f"/api/edition/documents/{ref}/password", json={"password": "letmein-77"})
    documents.run()
    assert documents._passwords == {} and paper(desk, ref)["shown"] == "in_inbox"
    assert picture(1).status_code == 200
    kept = lambda: [r.value for r in db_session.execute(sa.text("SELECT value FROM edition_meta WHERE key LIKE 'pass.%'"))]  # noqa: E731
    assert len(kept()) == 1 and "letmein" not in kept()[0]
    monkeypatch.setattr(documents, "_STARTED", "9999")  # the app was started again
    documents.run()
    assert kept() == [] and picture(2).status_code == 423


def test_a_password_typed_for_a_paper_that_was_read_is_tried(desk, monkeypatch):  # noqa: F811
    """After a new start of the app the page asks for it again."""
    from app.edition.reading import SENTENCES, worker

    def draw(data, n, *, width, turned=0, password=None):
        if password != "right":
            raise Unreadable("password")
        return b"\xff\xd8\xff"

    monkeypatch.setattr(worker, "draw", draw)
    ref = read(desk, pdf(BILL))["ref"]
    look = lambda: desk.get(f"/api/edition/documents/{ref}/pages/1")  # noqa: E731
    say = lambda word: desk.post(f"/api/edition/documents/{ref}/password", json={"password": word})  # noqa: E731
    assert (look().status_code, look().json()["detail"]) == (423, SENTENCES["password"])
    say("wrong")
    answer = look()
    assert (answer.status_code, answer.json()["detail"]) == (423, documents.WRONG_PASSWORD)
    say("right")
    assert look().status_code == 200 and paper(desk, ref)["shown"] == "in_inbox"


def test_two_workers_do_not_bring_the_tables_up_to_date_at_once(desk, monkeypatch):  # noqa: F811
    """On PostgreSQL the second waits for the first, and then has nothing to do."""
    read(desk, shell(DAY))
    done = []

    class Postgres:
        """This connection, that says it is another database's."""
        def __init__(self, c, meanwhile):
            self.c, self.meanwhile, self.dialect = c, meanwhile, type("Dialect", (), {"name": "postgresql"})

        def exec_driver_sql(self, text):
            assert "pg_advisory_xact_lock" in text
            done.append("lock")
            if self.meanwhile:
                store._set(self.c, "schema", str(store.SCHEMA))

        def execute(self, *a):
            return self.c.execute(*a)

    monkeypatch.setattr(store, "_there", lambda c: True)
    monkeypatch.setattr(store.MD, "create_all", lambda c: done.append("tables"), raising=False)
    monkeypatch.setattr(store.sa, "inspect", lambda c: type("I", (), {"get_columns": lambda self, name: [{"name": col.name} for col in store.MD.tables[name].columns]})())
    with store.write() as c:
        for meanwhile, expected in ((False, ["lock", "tables"]), (True, ["lock"])):
            store._set(c, "schema", "3")
            done.clear()
            store._bring_up_to_date(Postgres(c, meanwhile))
            assert done == expected and store._get(c, "schema") == str(store.SCHEMA)


# -- how a page asks to be paid is found where it was read ---------------------


def test_the_search_in_a_page_is_the_readers(desk, monkeypatch):  # noqa: F811
    """fields.find and the rest run in the limited process, once, with the
    company's name and currency; a card asks for nothing of it again."""
    from app.edition import paper as papers
    from app.edition.reading import worker

    asked = []

    def facts(pages, us="", home="USD"):
        asked.append((us, home))
        if pages[0].words[0].text == "HOSTILE":
            raise Unreadable("slow")
        return fake.find(pages), None, ["021000021"]

    monkeypatch.undo()  # of the stand-ins only what is needed here
    monkeypatch.setattr(documents, "_open", fake.open_)
    monkeypatch.setattr(worker, "facts", facts, raising=False)
    monkeypatch.setattr(papers, "payment_details", lambda pages: pages and pytest.fail("in the app's own process"))
    bad, good = drop(desk, pdf(["HOSTILE"]))["ref"], drop(desk, pdf(BILL))["ref"]
    documents.run()
    assert len(asked) == 2 and asked[0][1] == "USD"
    assert (paper(desk, bad)["shown"], paper(desk, bad)["code"]) == ("needs_you", "slow")
    assert "pay_details" in {c["code"] for c in item(desk, paper(desk, good))["checks"]}
