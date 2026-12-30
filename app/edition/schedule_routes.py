"""/api/edition/schedules: what each recurring invoice may do by itself."""

from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field

from app.edition import memorized, proposals, routes, schedules, store
from app.edition.routes import _approver, _refused, confirm_password
from app.edition.bodies import StrictModel

router = APIRouter(prefix="/api/edition/schedules", tags=["edition"], include_in_schema=False)


routes.MORE["due"] = schedules.waiting_for_you
routes.MORE["went_out"] = schedules.went_out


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
    return {"rules": schedules.rules(), "a_day": schedules.A_DAY}


@router.get("/same")
def same(customer_id: int = Query(..., ge=1, le=2**53), amount: Decimal = Query(..., ge=0, le=Decimal("100000000")), besides: int | None = Query(None, ge=1, le=2**53)):
    """For the invoice form: what a schedule bills this customer just now.
    `besides`: for the choice of that schedule, what another one bills."""
    return {"text": schedules.beside_a_schedule(customer_id, amount.quantize(Decimal("0.01")), besides)}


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


@router.post("/memorized/{memorized_id}/same")
def same_one(memorized_id: int, body: Skip, request: Request):
    """The books have this one already: the next date moves on, and nothing
    is entered."""
    actor = _approver(request)
    if (following := memorized.the_same_one(memorized_id, body.occurrence)) is None:
        raise HTTPException(409, "This one is not waiting any more. Look at the Inbox again.")
    with store.write() as c:
        store.note(c, "memorized_same", None, actor, memorized_id=memorized_id, occurrence=body.occurrence.isoformat())
    return {"next_date": following.isoformat()}


@router.post("/{recurring_id}/skip")
def skip(recurring_id: int, body: Skip, request: Request):
    actor = _approver(request)
    try:
        return {"next_due": schedules.skip(recurring_id, body.occurrence.isoformat(), actor)}
    except proposals.Refused as exc:
        raise _refused(exc) from None
