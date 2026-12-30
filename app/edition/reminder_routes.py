"""/api/edition/reminders: the payment reminders that wait for a yes.

For the people who decide alone, the reading of it too: customers' names and
what they owe. No API token gets here, an AI's least of all."""

from dataclasses import asdict
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.edition import bank_money, reminders, store
from app.edition.bodies import StrictModel
from app.edition.routes import _approver
from app.services.rate_limit import limiter

router = APIRouter(prefix="/api/edition/reminders", tags=["edition"], include_in_schema=False)

_HASH = Field(..., min_length=64, max_length=64)


class Text(StrictModel):
    hash: str | None = Field(None, min_length=64, max_length=64)
    subject: str | None = Field(None, max_length=reminders.SUBJECT)
    body: str | None = Field(None, max_length=reminders.BODY)
    plain: bool = False


class Hold(StrictModel):
    kind: Literal["dispute", "later", "never"]
    until: date | None = None
    note: str | None = Field(None, max_length=200)


class Pick(StrictModel):
    invoice_id: int = Field(..., ge=1)
    hash: str = _HASH


class Picks(StrictModel):
    letters: list[Pick] = Field(..., min_length=1, max_length=reminders.MOST)


class Kinder(StrictModel):
    rule_id: int = Field(..., ge=1)
    subject: str = Field(..., max_length=reminders.SUBJECT)
    body: str = Field(..., max_length=reminders.AI_BODY + 200)


class Choices(StrictModel):
    on: bool | None = None
    gap: int | None = Field(None, ge=1, le=60)


def _said(work, *given):
    try:
        return work(*given)
    except reminders.Refused as exc:
        raise HTTPException(exc.status, str(exc)) from None


@router.get("")
def show(request: Request):
    _approver(request)
    from app.edition import ai_use

    now, chosen, ai = reminders.current(), reminders.settings(), ai_use.state()
    can = ai["ready"] and not ai["off"]
    return {
        "letters": [asdict(x) for x in now.letters],
        "left": now.left,
        "off": now.off,
        "gap": chosen.gap,
        "on": chosen.on,
        "kinder": bool(can and any(x.how != "person" for x in now.letters)),
        "where_text": ai["where_text"] if can else "",
        "most": reminders.MOST,
    }


@router.put("/settings")
def choose(body: Choices, request: Request):
    actor = _approver(request)
    if body.gap is not None:
        store.save_setting("reminders_gap", body.gap, actor)
    if body.on is not None:
        store.save_setting("reminders_off", None if body.on else "1", actor)
    chosen = reminders.settings()
    return {"on": chosen.on, "gap": chosen.gap}


@router.post("/send")
def send(body: Picks, request: Request):
    """The yes: to these letters, as they were read."""
    actor = _approver(request)
    picks = [(p.invoice_id, p.hash) for p in body.letters]
    return {"results": _said(reminders.send, picks, actor, request.session.get("role") == "admin")}


@router.post("/not-now")
def not_now(request: Request):
    return {"until": reminders.not_now(_approver(request))}


@router.post("/money/{line_id}")
async def receive(line_id: int, request: Request):
    """One press on "Money from customers": the payment of that line of the
    bank as a card in the Inbox, which a person then says yes to."""
    actor = await run_in_threadpool(_approver, request)
    try:
        made, bad = await bank_money.prepare(request.app, line_id, actor)
    except bank_money.Refused as exc:
        raise HTTPException(409, str(exc)) from None
    return bad if bad is not None else {"item": made["item"], "again": made["again"]}


@router.post("/kinder")
@limiter.limit("10/minute")
def kinder(request: Request):
    return {"texts": _said(reminders.kinder, _approver(request))}


@router.put("/kinder")
def use(body: Kinder, request: Request):
    return {"letters": _said(reminders.use, body.rule_id, body.subject, body.body, _approver(request))}


@router.put("/{invoice_id}")
def change(invoice_id: int, body: Text, request: Request):
    actor = _approver(request)
    if body.plain:
        return asdict(_said(reminders.plain, invoice_id, actor))
    if body.hash is None or body.subject is None or body.body is None:
        raise HTTPException(422, "A changed reminder needs its subject and its text.")
    return asdict(_said(reminders.change, invoice_id, body.hash, body.subject, body.body, actor))


@router.post("/{invoice_id}/hold")
def hold(invoice_id: int, body: Hold, request: Request):
    actor = _approver(request)
    _said(reminders.hold, invoice_id, body.kind, body.until, body.note, actor)
    return {"held": True}


@router.delete("/{invoice_id}/hold")
def free(invoice_id: int, request: Request):
    reminders.free(invoice_id, _approver(request))
    return {"held": False}
