"""The Inbox lives in the company file, so it goes wherever the file goes:
into backups and back, into a second company, through encryption and through
upstream's own upgrades. What was waiting comes back waiting, nothing is
entered twice, and an old backup gives no AI its old rights back."""

import os
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import date

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.edition import store
from tests.edition.real_app import PASSWORD, Office, at_once, kept_through_an_upgrade, rows_of, shared_office

forks = pytest.mark.skipif(not hasattr(os, "fork"), reason="the app is started by forking it")
GRANTS = {"allow_backups": True, "allow_payroll": True, "allow_imports": True, "allow_tax_forms": True}


@pytest.fixture
def office():
    one = shared_office()
    one.new_company()
    yield one
    one.stop()


def _tables(path) -> set:
    with closing(sqlite3.connect(path)) as c:
        return {n for (n,) in c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'edition%'")}


# -- the tables ----------------------------------------------------------------


def test_upstreams_upgrades_leave_the_inbox_alone():
    """From the oldest version upstream still upgrades to this one."""
    _, before, after = kept_through_an_upgrade()
    assert before == after and len(before["edition_proposals"]) == 1 and before["indexes"]


def test_the_tables_stay_out_of_upstreams_way():
    """A trigger makes a backup "not a company backup", a key into upstream's
    tables stops a restore on Postgres, and a name on its Base is upgraded."""
    assert not [t for t in Base.metadata.tables if t.startswith("edition_")]
    for table in store.MD.tables.values():
        assert table.name.startswith("edition_") and not table.foreign_keys
        assert all(i.name.startswith("ix_edition_") for i in table.indexes)
    engine = sa.create_engine("sqlite://")
    store.MD.create_all(engine)
    with engine.connect() as c:
        assert {k for (k,) in c.execute(sa.text("SELECT DISTINCT type FROM sqlite_master"))} == {"table", "index"}


def test_a_file_from_before_the_assistant_prepared_work(client, db_session):
    """Schema 5, the last one with Tax season: looking at the Inbox brings it
    up to date, and what was in it stays."""
    new = ("edition_wishes", "edition_reminder_letters", "edition_reminder_holds", "edition_month_marks", "edition_month_signoffs")
    with store.write() as c:
        for name in new:
            c.exec_driver_sql(f"DROP TABLE {name}")
        c.exec_driver_sql("ALTER TABLE edition_proposals DROP COLUMN wish")
        store._set(c, "schema", "5")
        c.exec_driver_sql("INSERT INTO edition_proposals (ref, origin, kind, tier, state, content_hash, made_at, note) VALUES ('OLD234', 'ai', 'vendor', 'single', 'needs_you', 'c', '2026-12-01T10:00:00+00:00', 'kept')")
    seen = client.get("/api/edition/inbox?group=needs_you")
    assert seen.status_code == 200 and [(i["ref"], i["note"]) for i in seen.json()["items"]] == [("OLD234", "kept")]
    there = sa.inspect(db_session.connection())
    with store.write() as c:
        assert store._get(c, "schema") == "6"
        c.execute(sa.update(store.proposals).values(wish="WISHAB"))
    assert not [i for i in there.get_indexes("edition_proposals") if "wish" in i["column_names"]]
    keys = [tuple(there.get_pk_constraint(name)["constrained_columns"]) for name in new]
    assert keys == [("ref",), ("invoice_id", "rule_id"), ("invoice_id",), ("month", "item"), ("id",)]
    # one row for one invoice and rule, and one word on one line of a month
    letter = {"invoice_id": 7, "rule_id": 3, "how": "plain", "state": "sending", "at": "t"}
    mark = {"month": "2026-12", "item": "receipts", "state": "fine", "at": "t"}
    for table, row in ((store.reminder_letters, letter), (store.month_marks, mark)):
        with store.write() as c:
            c.execute(sa.insert(table).values(**row))
        with pytest.raises(sa.exc.IntegrityError), store.write() as c:
            c.execute(sa.insert(table).values(**row))


@forks
def test_looking_makes_no_tables(office):
    person = office.start()
    ai = office.ai("readonly")
    for path in ("count", "inbox", "inbox?group=done", "settings", "connections", "proposals/ABCDEF"):
        for who in (person, ai):
            assert who.get(f"/api/edition/{path}").status_code in (200, 403, 404), path
    assert ai.post("/api/expenses", json=office.expense("x")).status_code == 403
    assert _tables(office.file) == set()
    assert office.ai().post("/api/expenses", json=office.expense("x")).status_code == 202
    assert "edition_proposals" in _tables(office.file)


def test_a_file_a_newer_version_wrote_says_so(client, unauthed_client, seed_accounts):
    token = client.post("/api/tokens", json={"label": "AI assistant", "role": "bookkeeper"}).json()["token"]
    ai = {"Authorization": f"Bearer {token}"}
    with store.write() as c:
        store._set(c, "schema", "99")
    for path in ("count", "inbox", "settings", "proposals/ABCDEF"):
        answer = client.get(f"/api/edition/{path}")
        assert answer.status_code == 503 and "newer version" in answer.json()["detail"], path
    assert unauthed_client.post("/api/vendors", headers=ai, json={"name": "V"}).status_code == 503
    assert client.get("/api/vendors").json() == []


def test_a_file_that_cannot_be_written(client, unauthed_client, seed_accounts, db_session):
    token = client.post("/api/tokens", json={"label": "AI assistant", "role": "bookkeeper"}).json()["token"]
    ai = {"Authorization": f"Bearer {token}"}
    ref = unauthed_client.post("/api/vendors", headers=ai, json={"name": "V"}).json()["item"]
    db_session.execute(sa.text("PRAGMA query_only = ON"))
    try:
        assert client.get("/api/edition/inbox").json()["items"][0]["ref"] == ref
        assert unauthed_client.post("/api/vendors", headers=ai, json={"name": "W"}).status_code == 503
    finally:
        db_session.execute(sa.text("PRAGMA query_only = OFF"))
    assert client.get("/api/vendors").json() == []


# -- backups -------------------------------------------------------------------


def _backup(office):
    made = office.person.post("/api/backups", json={})
    assert made.status_code in (200, 201), made.text
    return made.json()["filename"]


def _restore(office, name, **more) -> str:
    done = office.person.post("/api/backups/restore", json={"filename": name, **more})
    assert done.status_code == 200, done.text
    office.sign_in(office.person)
    return done.json()["safety_backup"]


def _ai_on_again(office):
    assert office.person.get("/api/edition/ai").json()["restored"] is True
    on = office.person.put("/api/edition/ai", json={"off": False}).json()
    assert (on["off"], on["restored"]) == (False, False)


@forks
def test_a_backup_does_not_turn_ai_on_again(office):
    """Nor does it bring back a client's yes that was taken back since."""
    person = office.start()
    ai = office.ai("readonly")
    before_the_tables = _backup(office)

    def choose(**now):
        assert person.put("/api/edition/ai", json=now).status_code == 200

    choose(books="client", consent={"who": "Pat", "date": "2026-12-01"})
    with_a_yes = _backup(office)
    assert ai.get("/api/vendors").status_code == 200
    choose(consent=None)
    choose(off=True)
    assert person.get("/api/edition/ai").json()["restored"] is False
    for name in (with_a_yes, before_the_tables):
        _restore(office, name)
        assert ai.get("/api/vendors").status_code == 403, name
        now = office.person.get("/api/edition/ai").json()
        assert now["off"] and now["restored"] and now["consent"] is None and "restored from a backup" in now["why"]
        _ai_on_again(office)
        # an own company's assistant goes on; a client's waits for a new yes
        assert ai.get("/api/vendors").status_code == (403 if now["books"] == "client" else 200)


@forks
def test_a_backup_brings_the_inbox_back(office):
    office.start()
    old = office.ai(**GRANTS)
    before_the_inbox = _backup(office)
    waiting = old.post("/api/expenses", json=office.expense("Waiting")).json()["item"]
    midway = old.post("/api/expenses", json=office.expense("Midway")).json()["item"]
    with closing(sqlite3.connect(office.file)) as c:  # as it is while the app is at work on it
        c.execute("UPDATE edition_proposals SET state = 'applying' WHERE ref = ?", (midway,))
        c.execute("UPDATE edition_steps SET state = 'applying', save_id = 's1', boot_id = 'b1', started_at = 't' WHERE id = 2")
        c.commit()
    with_items = _backup(office)
    with closing(sqlite3.connect(office.file)) as c:
        c.execute("UPDATE edition_proposals SET state = 'needs_you' WHERE ref = ?", (midway,))
        c.execute("UPDATE edition_steps SET state = 'waiting' WHERE id = 2")
        c.commit()
    assert office.approve(waiting).json()["state"] == "applied"
    assert office.approve(midway).json()["state"] == "applied"

    safety = _restore(office, with_items)
    assert office.paid("Waiting") == office.paid("Midway") == 0, "a restore enters nothing by itself"
    item = office.item(waiting)
    assert item["state"] == "needs_you" and item["reason"] == store.RESTORED
    one = [{"ref": waiting, "content_hash": item["content_hash"]}]
    assert office.person.post("/api/edition/proposals/approve-batch", json={"items": one, "shown_total": "0"}).status_code == 409
    office.person.get("/api/edition/count")
    assert office.item(midway)["state"] in ("unclear", "failed"), "nobody was at work on it in these books"
    assert office.approve(waiting).json()["state"] == "applied" and office.paid("Waiting") == 1

    _restore(office, safety)  # the restore itself taken back
    assert office.item(waiting)["state"] == office.item(midway)["state"] == "applied"
    assert office.paid("Waiting") == office.paid("Midway") == 1

    _restore(office, before_the_inbox)  # from when the token could post
    _ai_on_again(office)
    assert next(t["role"] for t in office.person.get("/api/tokens").json() if t["id"] == old.token_id) == "bookkeeper"
    for method, path, status in (("POST", "/api/backups", 403), ("PUT", "/api/settings", 403), ("POST", "/api/payroll", 403), ("POST", "/api/expenses", 202)):
        assert old.request(method, path, json=office.expense("Back again")).status_code == status, path
    assert office.paid("Back again") == 0
    now = next(t for t in office.person.get("/api/tokens").json() if t["id"] == old.token_id)
    assert now["role"] == "readonly" and not any(now[g] for g in GRANTS), "and it cannot, even with the gate lost"


@forks
def test_a_backup_opened_as_a_company_of_its_own(office, monkeypatch):
    """Two companies with the same items and the same tokens: a yes in one is
    a yes in that one."""
    from app.services import backup_files

    office.start()
    ref = office.ai().post("/api/expenses", json=office.expense("Twin")).json()["item"]
    name = _backup(office)
    monkeypatch.setenv("SLOWBOOKS_DATA_DIR", str(office.folder))
    opened = backup_files.add_company_from_backup(office.folder / "backups" / name)
    assert opened["success"], opened
    only_here = office.ai().post("/api/expenses", json=office.expense("Only here")).json()["item"]

    original, twin = office.person, office.sign_in(office.browser(), company=opened["file"])
    office.person = twin
    assert office.item(ref)["state"] == "needs_you" and office.item(ref)["reason"] == store.RESTORED
    content = original.get(f"/api/edition/proposals/{only_here}").json()["content_hash"]
    for call in ("approve", "reject"):
        assert twin.post(f"/api/edition/proposals/{only_here}/{call}", json={"content_hash": content}).status_code == 404
    assert office.approve(ref).json()["state"] == "applied" and office.paid("Twin") == 1
    _ai_on_again(office)
    # an AI of the second company, asking for it by name, reaches that one only
    assert office.ai(company=opened["file"]).post("/api/vendors", json={"name": "Elsewhere"}).status_code == 202
    office.person = original
    assert office.item(ref)["state"] == "ready" and office.paid("Twin") == 0
    assert len(original.get("/api/edition/inbox").json()["items"]) == 2


SECRET = "Quarterly bonus for Imogen Featherstonehaugh"


@forks
def test_encryption_covers_the_inbox(office):
    """Turned on, given a new recovery key, and restored from under the old one."""
    office.start()
    ai = office.ai()
    ref = ai.post("/api/expenses", json=office.expense(SECRET)).json()["item"]
    assert SECRET.encode() in office.file.read_bytes() + office.file.with_name("acme.db-wal").read_bytes()
    asked = {"company_name": "Acme", "password": PASSWORD}
    on = office.person.post("/api/company-file/encryption", json={"enabled": True, **asked})
    assert on.status_code == 200, on.text
    kept = _backup(office)
    for path in office.folder.rglob("*"):
        assert not path.is_file() or SECRET.encode() not in path.read_bytes(), path.name
    assert office.item(ref)["steps"][0]["body"]["payee"] == SECRET
    assert office.person.post("/api/company-file/encryption/recovery-key", json=asked).status_code == 200
    assert office.approve(ref).json()["state"] == "applied" and office.paid(SECRET) == 1
    assert ai.post("/api/expenses", json=office.expense("After")).status_code == 202
    _restore(office, kept, recovery_key=on.json()["recovery_key"])
    assert office.item(ref)["state"] == "needs_you" and office.paid(SECRET) == 0


def test_an_accountants_copy_leaves_without_the_inbox(tmp_path, monkeypatch):
    from app.services import accountants_copy

    path = tmp_path / "acme.db"
    path.write_bytes(kept_through_an_upgrade()[0].read_bytes())
    engine = sa.create_engine(f"sqlite:///{path}")
    store.MD.create_all(engine)
    with engine.begin() as c:
        c.execute(sa.insert(store.meta).values(key="schema", value="1"))
        store.note(c, "proposed", "ABCDEF", SECRET)
        # a paper nobody entered stays with the owner; one that belongs to an entry goes along
        for n, what in ((901, SECRET), (902, "the entered paper")):
            c.execute(sa.text("INSERT INTO stored_files (id, kind, original_name, size, data) VALUES (:i, 'edition_document', 'a.pdf', 9, :d)"), {"i": n, "d": what.encode()})
        c.execute(sa.text("INSERT INTO attachments (entity_type, entity_id, filename, file_path, stored_file_id) VALUES ('bill', 1, 'a.pdf', 'stored_files/902', 902)"))
    monkeypatch.setenv("SLOWBOOKS_DATA_DIR", str(tmp_path / "theirs"))
    with sessionmaker(bind=engine)() as db:
        content, words, _ = accountants_copy.make_copy(db, date(2026, 12, 31), source_path=path, company_name="Acme")
    opened = accountants_copy.open_copy(content, words, companies_root=tmp_path / "theirs")
    engine.dispose()
    copy = tmp_path / "theirs" / opened["file"]
    from app.services import company_file

    with closing(company_file.connect_raw(copy)) as c:
        names = {n for (n,) in c.execute("SELECT name FROM sqlite_master")}
        assert list(c.execute("SELECT id, data FROM stored_files")) == [(902, b"the entered paper")]
    assert "accounts" in names and not [n for n in names if n.startswith("edition")]
    assert SECRET.encode() not in copy.read_bytes()
    assert "edition_evidence" in _tables(path), "the owner's own file keeps it"


# -- Postgres ------------------------------------------------------------------


@pytest.fixture
def postgres():
    """An empty database on the server SLOWBOOKS_TEST_POSTGRES_URL names, as
    upstream's own Postgres tests have it."""
    at = os.environ.get("SLOWBOOKS_TEST_POSTGRES_URL")
    if not at:
        pytest.skip("SLOWBOOKS_TEST_POSTGRES_URL is not set")
    pytest.importorskip("psycopg2")
    name = "edition_" + uuid.uuid4().hex[:12]
    admin = sa.create_engine(at, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text(f'CREATE DATABASE "{name}"'))
    try:
        yield sa.make_url(at).set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as c:
            c.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@forks
def test_the_same_on_postgres(postgres, tmp_path):
    """Two workers (each a start of its own), a kill, a backup and a restore."""
    from app.services import company_service

    company_service._init_company_db(postgres, "Acme")
    office = Office(tmp_path / "office", postgres)
    engine = sa.create_engine(postgres)
    try:
        office.start()
        assert not rows_of(engine)["indexes"]
        ai = office.ai()
        body = office.expense("One")
        # the first writes of all, in one moment: they make the tables too
        held = at_once(6, lambda: ai.post("/api/expenses", json=body))
        assert {a.status_code for a in held} == {202}, [a.text for a in held]
        ref = held[0].json()["item"]
        assert {a.json()["item"] for a in held} == {ref}
        # another worker is at work on it: this one leaves it alone
        mark = "UPDATE edition_{} SET state = '{}'"
        with engine.begin() as c:
            c.execute(sa.text(mark.format("proposals", "applying") + ", decided_at = :now"), {"now": store.now()})
            c.execute(sa.text(mark.format("steps", "applying") + ", save_id = 's1', boot_id = 'another', started_at = :now"), {"now": store.now()})
        office.person.get("/api/edition/count")
        assert office.item(ref)["state"] == "applying"
        with engine.begin() as c:  # and long ago: nobody can be
            c.execute(sa.text("UPDATE edition_steps SET started_at = '2026-01-01T00:00:00+00:00'"))
        office.person.get("/api/edition/count")
        assert office.item(ref)["state"] == "failed"
        kept = _backup(office)
        yes = at_once(6, lambda: office.approve(ref))
        assert sorted(a.status_code for a in yes) == [200] + [409] * 5 and office.paid("One") == 1
        _restore(office, kept)
        assert office.item(ref)["state"] == "failed" and office.paid("One") == 0
        assert office.approve(ref).json()["state"] == "applied" and office.paid("One") == 1
        _ai_on_again(office)
        assert re.fullmatch(r"[2-9A-Z]{6}", ai.post("/api/vendors", json={"name": "V"}).json()["item"])
    finally:
        office.close()
        engine.dispose()
