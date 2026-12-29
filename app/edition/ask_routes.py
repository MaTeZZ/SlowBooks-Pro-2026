"""POST /api/edition/ask: the question box."""

import sys

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app.edition import ask, store
from app.edition.bodies import StrictModel
from app.services.rate_limit import limiter

PATH = "/api/edition/ask"
router = APIRouter(tags=["edition"], include_in_schema=False)


class Past(StrictModel):
    q: str = Field(..., max_length=2000)
    a: str = Field(..., max_length=10_000)


class Question(StrictModel):
    question: str = Field(..., min_length=1, max_length=2000)
    history: list[Past] = Field(default_factory=list, max_length=6)
    # only with the answer to a question that was asked back: whose it is
    wish: str | None = Field(None, max_length=12)


@router.post(PATH)
@limiter.limit("10/minute")
def ask_about_the_books(body: Question, request: Request):
    session = request.session
    if getattr(request.state, "token_principal", None) is not None:
        raise HTTPException(403, "Only a person signed in to PraxeumBooks can ask here.")
    if session.get("authenticated") is not True or not session.get("user_id"):
        raise HTTPException(401, "Sign in again to ask about your books.")
    if session.get("role") not in ("admin", "bookkeeper", "accountant"):
        raise HTTPException(403, "Your role does not ask the AI. An administrator can change it.")
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Write a question first.")
    # an earlier turn with an empty side is refused by some providers
    past = [{"q": p.q.strip(), "a": p.a.strip()} for p in body.history if p.q.strip() and p.a.strip()]
    return ask.answer(question, past, _who(request), body.wish or None)


def _who(request: Request) -> dict:
    """The person, and whether the AI may prepare entries for them: only for
    those who decide in the Inbox, and only where a card could be said yes to."""
    from app.edition import ai_use
    from app.services import accountants_copy

    role = request.session.get("role")
    if role not in ("admin", "bookkeeper"):
        why = "Your role does not enter anything in the books. An administrator or a bookkeeper does."
    elif accountants_copy.mode():
        why = "This is an accountant's copy of the books, and nothing can be entered from it."
    elif store.setting("paused") == "1":
        why = "All automation is paused. The switch is at the top of the Inbox."
    else:
        now = ai_use.state()
        why = "" if now.get("prepares") else now.get("prepares_why") or "This AI only answers questions."
    return {"actor": request.session.get("username") or "admin", "role": role, "may": not why, "why_not": why, "request": request}


def open_to_accountants() -> None:
    """Upstream lets an accountant read everything and post only a few things.
    A question is a read that is sent as a POST, so that it is in no log."""
    main = sys.modules["app.main"]
    upstreams = main._role_allows

    def _role_allows(role: str, method: str, path: str) -> bool:
        return (role == "accountant" and method == "POST" and path == PATH) or upstreams(role, method, path)

    main._role_allows = _role_allows
