"""GET /api/edition/ai/claude-code: the four lines about Claude Code."""

from fastapi import APIRouter, Request

from app.edition import claude_code
from app.edition.routes import _approver
from app.routes import auth

router = APIRouter(prefix="/api/edition/ai", tags=["edition"], include_in_schema=False)


@router.get("/claude-code")
def claude_code_status(request: Request):
    # who connects an AI is an administrator, signed in: never an API token,
    # which would be the AI asking about the computer it runs on
    _approver(request, admin=True)
    # upstream's own test of "the desktop app, at this computer"
    return claude_code.status(here=auth._desktop_window(request))
