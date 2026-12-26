"""The real app on real files, for the tests that stop it in the middle.

One process imports the app once; each start is a fork of it, so a start
takes a moment and can be killed at an exact point of an approval. Not a test
itself: test_interrupted.py and test_restore_and_copies.py use it.
"""

import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "test-password-123"
DAY = "2026-12-10"
PLAIN = {"verify": False, "trust_env": False}  # http on this computer: no certificates to load, no proxy


# -- in the test ---------------------------------------------------------------


@lru_cache
def kept_through_an_upgrade() -> tuple[Path, dict, dict]:
    """(a company file at this version, the edition's rows put in it at the
    oldest version upstream still upgrades, and the same rows now)."""
    from alembic import command

    from app.edition import store
    from app.services import company_service
    from app.services.backup_service import _migration_script
    from app.services.migration_floor import MIGRATION_FLOOR
    from tests.conftest import SUITE_DATA_DIR

    path = SUITE_DATA_DIR / "edition-template" / "acme.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    url = "sqlite:///" + path.as_posix()
    config, _ = _migration_script()
    config.attributes["database_url"] = url
    command.upgrade(config, MIGRATION_FLOOR)
    engine = sa.create_engine(url)
    with engine.begin() as c:
        store.MD.create_all(c)
        c.execute(sa.insert(store.meta), [{"key": "schema", "value": str(store.SCHEMA)}, {"key": "restore_mark", "value": ""}])
        c.execute(sa.insert(store.proposals).values(ref="OLD234", origin="ai", kind="vendor", tier="single", state="rejected", content_hash="c", made_at="t", note="kept"))
        c.execute(sa.insert(store.steps).values(proposal_id=1, position=1, method="POST", template="/api/vendors", path="/api/vendors", body='{"name": "V"}', state="waiting"))
        store.note(c, "rejected", "OLD234", "pat")
    before = rows_of(engine)
    company_service._init_company_db(url, "Acme")
    after = rows_of(engine)
    with engine.begin() as c:
        store.MD.drop_all(c)
    engine.dispose()
    return path, before, after


def rows_of(engine) -> dict:
    """{table: rows} of the edition's own tables, and their indexes."""
    look = sa.inspect(engine)
    names = [n for n in look.get_table_names() if n.startswith("edition_")]
    with engine.connect() as c:
        found = {n: [tuple(r) for r in c.execute(sa.text(f'SELECT * FROM "{n}"'))] for n in names}
    return {**found, "indexes": sorted(i["name"] for n in names for i in look.get_indexes(n))}


class Office:
    """One data folder with a company in it, and the app over it."""

    def __init__(self, folder: Path, url: str | None = None):
        self.folder, self.child, self.url = folder, None, url
        self.file = folder / "companies" / "acme.db"
        self.log = open(folder.parent / f"{folder.name}.log", "w", encoding="utf-8")
        self.new_company()
        self.env = {
            **os.environ, "SLOWBOOKS_DATA_DIR": str(folder), "SLOWBOOKS_ENV_FILE": str(folder / ".env"), 
            "PAYROLL_ENCRYPTION_SECRET": "for-this-test-only-0123456789",
            "SLOWBOOKS_DESKTOP": "1", "SLOWBOOKS_SERVER_MODE": "1",  # as the installed app shares its companies
            "DATABASE_URL": url or "sqlite:///" + self.file.as_posix(), "PYTHONPATH": str(ROOT),
        }  # fmt: skip
        self.launcher = subprocess.Popen(
            [sys.executable, "-m", "tests.edition.real_app"], cwd=ROOT, env=self.env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
        )  # fmt: skip

    def new_company(self) -> None:
        """Everything as on the first day."""
        self.stop()
        self.file.parent.mkdir(parents=True, exist_ok=True)
        for old in self.folder.rglob("*"):  # the folders stay: the app made them as it was imported
            if old.is_file():
                old.unlink()
        if self.url is None:
            shutil.copy(kept_through_an_upgrade()[0], self.file)
        listed = {"companies": [{"name": "Acme", "file": "acme.db"}], "last_opened": "acme.db"}
        (self.folder / "companies.json").write_text(json.dumps(listed), encoding="utf-8")
        self.person = None

    def _heard(self) -> dict:
        for line in self.launcher.stdout:
            if line.startswith("@"):
                return json.loads(line[1:])
        raise AssertionError(Path(self.log.name).read_text(encoding="utf-8")[-3000:])

    def start(self, point: str = "") -> httpx.Client:
        """The app running, killed later at `point`; the person's browser."""
        self.stop()  # a test that failed left it running
        self.launcher.stdin.write(point + "\n")
        self.launcher.stdin.flush()
        started = self._heard()
        self.child, self.at = started["pid"], f"http://127.0.0.1:{started['port']}"
        for _ in range(300):
            try:
                if httpx.get(self.at + "/health", **PLAIN).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            raise AssertionError(Path(self.log.name).read_text(encoding="utf-8")[-3000:])
        cookies = self.person.cookies if self.person else None
        self.person = self.browser()
        if cookies:  # the browser stayed open
            self.person.cookies = cookies
        elif not self.person.get("/api/auth/status").json()["setup_needed"]:
            self.sign_in(self.person)
        else:
            assert self.person.post("/api/auth/setup", json={"password": PASSWORD}).status_code == 200
        return self.person

    def browser(self, **headers) -> httpx.Client:
        # a fresh connection each time: the app closes one after a 5xx
        return httpx.Client(base_url=self.at, **PLAIN, timeout=60, headers={"Origin": self.at, **headers}, limits=httpx.Limits(max_keepalive_connections=0))

    def sign_in(self, client, company=None):
        if company:
            assert client.post("/api/auth/company", json={"file": company}).status_code == 200
        done = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        assert done.status_code == 200, done.text
        return client

    def stop(self) -> None:
        """As a power cut does it, unless the app is dead already."""
        if self.child:
            try:
                os.kill(self.child, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.gone()

    def gone(self) -> int:
        code, self.child = self._heard()["code"], None
        return code

    def close(self) -> None:
        self.stop()
        self.launcher.stdin.close()
        self.launcher.wait(20)
        self.log.close()

    # what the tests do again and again

    def ai(self, role="bookkeeper", company=None, **grants) -> httpx.Client:
        made = self.person.post("/api/tokens", json={"label": f"AI assistant ({time.monotonic_ns()})", "role": role, **grants})
        assert made.status_code == 201, made.text
        named = {"X-PraxeumBooks-Company": company} if company else {}
        client = self.browser(Authorization="Bearer " + made.json()["token"], **named)
        client.token_id = made.json()["id"]
        return client

    def expense(self, payee: str) -> dict:
        by_number = {a["account_number"]: a["id"] for a in self.person.get("/api/accounts").json()}
        spend = next(v for k, v in by_number.items() if k and k.startswith("6"))
        return {"date": DAY, "expense_account_id": spend, "paid_from_account_id": by_number["1000"], "amount": "42.50", "payee": payee}

    def item(self, ref: str) -> dict:
        found = self.person.get(f"/api/edition/proposals/{ref}")
        assert found.status_code == 200, found.text
        return found.json()

    def approve(self, ref: str, **more) -> httpx.Response:
        return self.person.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": self.item(ref)["content_hash"], **more})

    def paid(self, payee: str) -> int:
        return sum(e["payee"] == payee for e in self.person.get("/api/expenses").json())


@lru_cache
def shared_office() -> Office:
    """One for the whole run: importing the app is what takes the time."""
    from tests.conftest import SUITE_DATA_DIR

    one = Office(SUITE_DATA_DIR / "edition-office")
    atexit.register(one.close)
    return one


def at_once(n, do) -> list:
    """The answers of `n` threads that call `do` in the same moment."""
    answers, ready = [], threading.Barrier(n)

    def one():
        ready.wait()
        answers.append(do())

    threads = [threading.Thread(target=one) for _ in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return answers


# -- in the app's own process --------------------------------------------------


def _stop_at(point: str) -> None:
    """Dies there, the way a power cut would: nothing is tidied up. "started#3"
    is the third time it gets there."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.edition import documents, proposals, replay
    from app.edition.layer import REPLAY

    point, _, nth = point.partition("#")
    left = [int(nth or 1)]

    def die(*_a, **_k):
        left[0] -= 1
        if not left[0]:
            os.kill(os.getpid(), signal.SIGKILL)

    def after(module, name):
        real = getattr(module, name)

        def then_die(*a, **k):
            answer = real(*a, **k)
            die()
            return answer

        setattr(module, name, then_die)

    def in_the_step(when, do):
        event.listen(Session, when, lambda _s: REPLAY.get() and do())

    def fail():
        raise RuntimeError("after the commit")

    if point == "chosen":
        after(proposals, "_claim")
    elif point == "started":
        after(proposals, "_start")
    elif point == "before the books":
        in_the_step("before_commit", die)
    elif point == "in the books":
        in_the_step("after_commit", die)
    elif point == "answered":
        record = proposals._record

        def answered(*a):
            die()
            return record(*a)

        proposals._record = answered
    elif point == "recorded":
        after(proposals, "_record")
    elif point == "undone in the books":
        real = proposals.undo

        async def undo(*a, **k):
            in_the_step("after_commit", die)
            return await real(*a, **k)

        proposals.undo = undo
    elif point == "slow":
        replay.TIMEOUT = 0.3
        naps = [2]
        event.listen(Session, "before_flush", lambda *_a: REPLAY.get() and naps and time.sleep(naps.pop()))
    elif point == "fails after":
        in_the_step("after_commit", fail)
    elif point == "paper claimed":
        after(documents, "_claim")
    elif point == "paper opened":  # as a file does that breaks more than its own reader
        documents._facts_of = die
    elif point == "pages kept":
        after(documents, "_keep_pages")
    elif point == "paper kept":
        after(documents, "_keep")
    elif point == "paper has its item":
        after(documents, "_propose")
    elif point == "paper before its entry":
        documents.link = die
    elif point:
        raise ValueError(point)


def _main() -> None:
    import asyncio
    import secrets

    import uvicorn

    from app import database
    from app.edition import checks, proposals, store
    from app.main import app, lifespan
    from app.services import auth
    from tests.edition import papers_fake

    checks.run = lambda steps, origin, paper=None: []  # what makes an item ready has tests of its own
    papers_fake.use(pytest.MonkeyPatch())

    async def once():
        async with lifespan(app):
            pass

    asyncio.run(once())  # what the first start works out, every fork has then
    database.engine.dispose()
    assert threading.active_count() == 1, "a fork would lose a thread"
    for line in sys.stdin:
        config = uvicorn.Config(app, host="127.0.0.1", port=int(os.environ.get("EDITION_TEST_PORT", 0)), log_level="warning")
        socket = config.bind_socket()
        pid = os.fork()
        if pid == 0:
            database.engine.dispose(close=False)
            os.environ["APP_PORT"] = str(socket.getsockname()[1])  # where /api/mcp sends each tool's own request
            auth.BOOT_ID, proposals._STARTED = secrets.token_hex(16), store.now()
            _stop_at(line.strip())
            uvicorn.Server(config).run([socket])
            os._exit(0)
        print("@" + json.dumps({"pid": pid, "port": socket.getsockname()[1]}), flush=True)
        socket.close()
        print("@" + json.dumps({"code": os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])}), flush=True)


if __name__ == "__main__":
    _main()
