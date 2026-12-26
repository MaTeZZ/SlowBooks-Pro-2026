"""/api/edition/schedules: what each recurring invoice may do by itself."""

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from app.edition import proposals, schedules
from app.edition.routes import _approver, _refused, confirm_password
from app.schemas.common import StrictModel

router = APIRouter(prefix="/api/edition/schedules", tags=["edition"], include_in_schema=False)


class Choice(StrictModel):
    mode: Literal["press", "ask", "auto"]
    max_amount: Decimal | None = Field(None, gt=0, le=Decimal("100000000"), decimal_places=2)
    ends_on: date | None = None
    recipient: str | None = Field(None, max_length=254)  # none: the customer's own address
    cc: str | None = Field(None, max_length=2000)  # none: the contacts who get invoices; "": nobody
    password: str | None = Field(None, max_length=512)


class Skip(StrictModel):
    occurrence: date


@router.get("")
def rules():
    return {"rules": schedules.rules()}


@router.put("/{recurring_id}")
def choose(recurring_id: int, body: Choice, request: Request):
    actor = _approver(request)
    if body.mode == "auto":
        confirm_password(request, body.password, "Enter your password to let these invoices go out by themselves.")
    wanted = {
        "mode": body.mode,
        "max_amount": None if body.max_amount is None else str(body.max_amount),
        "ends_on": body.ends_on and body.ends_on.isoformat(),
        "recipient": (body.recipient or "").strip() or None,
        "cc": body.cc,
        "base_url": str(request.base_url),
    }
    try:
        return schedules.choose(recurring_id, wanted, actor)
    except proposals.Refused as exc:
        raise _refused(exc) from None


@router.post("/{recurring_id}/skip")
def skip(recurring_id: int, body: Skip, request: Request):
    actor = _approver(request)
    try:
        return {"next_due": schedules.skip(recurring_id, body.occurrence.isoformat(), actor)}
    except proposals.Refused as exc:
        raise _refused(exc) from None
