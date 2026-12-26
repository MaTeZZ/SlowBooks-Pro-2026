"""The two loops that run for as long as the app does: the schedules, every
15 minutes, and the papers, as soon as one is there (documents.py, folder.py).

The schedules often, not once a day: it then notices a new day, a computer that slept, a
first sign-in and a changed choice without anyone telling it. What keeps
anything from happening twice is the ledger (schedules.py), never the clock.

SLOWBOOKS_AUTO_ENTER=0, upstream's switch for its own run, stops the first
one and the watched folder. A paper that a person drops is still read.
"""

import asyncio
import logging
import os
import threading

from app import database
from app.services import scheduler, served_companies

log = logging.getLogger("praxeumbooks.edition")

POLL_SECONDS = 15 * 60
# The desktop launcher ends the server 10 seconds after asking it to stop.
STOP_SECONDS = 7

OFF = (
    "PraxeumBooks does nothing by itself on this server: it was started with SLOWBOOKS_AUTO_ENTER=0. "
    "Whoever runs the server can take that setting out."
)

_runner = None  # of the schedules
_reader = None  # of the papers
_signed_in: set = set()  # the companies someone has signed in to since the start


def note_sign_in(scope) -> None:
    """Called for every request that got past the sign-in gate. The routes
    the gate lets everyone through to are not counted."""
    path, session = scope["path"], scope.get("session") or {}
    if (
        session.get("authenticated") is not True
        or session.get("must_change_password")
        or not path.startswith("/api/")
        or path.startswith("/api/auth/")
    ):
        return
    company = database.served_company()
    if company not in _signed_in:
        _signed_in.add(company)
        wake()


def off() -> bool:
    """Whether the switch keeps the loop from starting."""
    return os.environ.get(scheduler.ENV_SWITCH, "1").strip().lower() in ("0", "false", "off", "no")


def someone_signed_in() -> bool:
    return database.served_company() in _signed_in


def wake() -> None:
    """Look now, not at the next quarter of an hour."""
    if _runner is not None:
        _runner.wake()


def wake_reader() -> None:
    if _reader is not None:
        _reader.wake()


def companies():
    """None is the company the app was started for. Another one on the same
    server only once a sign-in has opened it: to open it here would upgrade and
    unlock a file nobody asked for."""
    yield None
    if served_companies.enabled():
        started = database.started_company_file()
        for row in served_companies.listed():
            if row["file"] != started and database.company_engine_is_open(row["file"]):
                yield row["file"]


def tick(stopping=lambda: False) -> None:
    from app.edition import schedules

    for company in companies():
        if stopping():
            return
        try:
            with database.use_company(company):
                schedules.run(stopping)
        except Exception:
            log.exception("The schedules of %s could not be run", company or "the company")


def read_papers(stopping=lambda: False) -> None:
    from app.edition import documents, folder

    for company in companies():
        for job in (folder.look, documents.run):
            if stopping():
                return
            try:
                with database.use_company(company):
                    job(stopping)
            except Exception:
                log.exception("The papers of %s could not be looked at", company or "the company")


def _until_the_next_paper() -> float:
    """A watched folder is looked at every few seconds. Without one the drop
    itself wakes the reader, and a minute is for what a crash left."""
    from app.edition import folder

    return folder.EVERY if folder.watched() else 60


class Runner:
    def __init__(self, work, rest, name: str, at_once: bool = True):
        self._work, self._rest, self._at_once = work, rest, at_once
        self._stopping = threading.Event()  # asked between two items, in the worker thread
        self._awake = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._run(), name=name)

    async def _run(self):
        if not self._at_once:
            await self._awake.wait()
        while not self._stopping.is_set():
            self._awake.clear()
            try:
                await asyncio.to_thread(self._work, self._stopping.is_set)
            except Exception:  # the loop has to outlive a bad quarter of an hour
                log.exception("%s stopped in the middle", self._task.get_name())
            try:
                await asyncio.wait_for(self._awake.wait(), self._rest())
            except asyncio.TimeoutError:
                pass

    def wake(self):
        try:
            self._loop.call_soon_threadsafe(self._awake.set)
        except RuntimeError:  # the app has stopped
            pass

    async def stop(self):
        """An email being sent is let finish, for as long as there is time.
        False when there was not enough."""
        self._stopping.set()
        self._awake.set()
        return bool((await asyncio.wait({self._task}, timeout=STOP_SECONDS))[0])


def let_go() -> None:
    """The app is about to end: the papers being read are not to blame."""
    from app.edition import documents

    for company in companies():
        try:
            with database.use_company(company):
                documents.let_go()
        except Exception:  # the file is read again, and has one try less
            log.exception("A paper of %s was left in the middle", company or "the company")


async def _stop() -> None:
    global _runner, _reader

    schedules, papers, _runner, _reader = _runner, _reader, None, None
    ended = await asyncio.gather(*(r.stop() for r in (papers, schedules) if r is not None))
    if papers is not None and not ended[0]:
        try:
            await asyncio.wait_for(asyncio.to_thread(let_go), 2)
        except asyncio.TimeoutError:
            log.warning("A paper was left in the middle")


async def with_the_app(app, scope, receive, send):
    """The app's start and end (the ASGI lifespan), with the loops inside it:
    started when upstream's start is complete, ended before upstream's end
    begins, which closes the books and makes the backup."""

    async def sent(message):
        global _runner, _reader
        if message["type"] == "lifespan.startup.complete":
            if not off():
                _runner = Runner(tick, lambda: POLL_SECONDS, "edition-schedules")
            _reader = Runner(read_papers, _until_the_next_paper, "edition-papers", at_once=not off())
        await send(message)

    async def received():
        message = await receive()
        if message["type"] == "lifespan.shutdown":
            await _stop()
        return message

    await app(scope, received, sent)
