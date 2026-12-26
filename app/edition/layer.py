"""The edition's one layer in the app (H1): innermost, inside the sign-in gate
and inside gzip. It hides numbers from an AI (masking), it marks what an
approved item writes, so the change log says which item and which save, and it
starts and stops the daily run with the app."""

from contextvars import ContextVar

from sqlalchemy import event
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from app.edition import daily, gatekeeper, masking
from app.services import audit, served_companies
from app.services.request_context import acting_source

# {"ref", "save_id", "company"} while an approved step runs
REPLAY: ContextVar[dict | None] = ContextVar("edition_replay", default=None)
SCOPE_KEY = "edition.replay"  # in the ASGI scope: no request from outside can carry it
CLOSING = "/api/auth/company-closing"  # the launcher's last request; on Windows it then ends the app at once


class EditionLayer:
    def __init__(self, app):
        self.app = app
        self.masked = masking.HideFromAI(app)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await daily.with_the_app(self.app, scope, receive, send)
        if scope["type"] == "http":
            daily.note_sign_in(scope)
            if scope["path"] == CLOSING:
                send = _let_go_first(send)
        mark = scope.get(SCOPE_KEY) if scope["type"] == "http" else None
        if mark is None:
            if scope["type"] == "http" and masking.is_ai((scope.get("state") or {}).get("token_principal")):
                # The gate (H2) has answered every write before this. Should an
                # update lose it, an AI still changes nothing.
                why = gatekeeper.never(scope["app"], scope["method"], scope["path"])
                if why:
                    return await gatekeeper.refuse(why)(scope, receive, send)
            return await self.masked(scope, receive, send)
        if (served_companies.current_file() or "") != mark["company"]:
            refusal = JSONResponse({"detail": "This item belongs to another company."}, 409)
            return await refusal(scope, receive, send)
        replay = REPLAY.set(mark)
        source = acting_source.set(f"inbox:{mark['ref']}")
        try:
            await self.app(scope, receive, send)
        finally:
            acting_source.reset(source)
            REPLAY.reset(replay)


def _let_go_first(send):
    """Before the launcher has its answer: after it there may be no time."""

    async def sent(message):
        if message["type"] == "http.response.start" and message["status"] == 200:
            await run_in_threadpool(daily.let_go)
        await send(message)

    return sent


@event.listens_for(Session, "before_flush")
def _use_the_steps_own_save_id(session, _context, _instances):
    """Everything an approved step writes carries the id chosen for it."""
    mark = REPLAY.get()
    if mark is not None:
        session.info[audit.SAVE_ID_KEY] = mark["save_id"]
