"""/api/edition/month: the Month end page.

For people signed in alone: no API token reads any of it (policy.NOT_READ_UNDER).
Every role reads; an administrator or a bookkeeper decides. Payroll figures
are an administrator's, as in the rest of the app.
"""

from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.edition import month as m, routes, store
from app.edition.bodies import StrictModel
from app.edition.month import checklist, ledger, look, marks, receipts, signoff, unusual
from app.edition.routes import _approver, _is_a_token

router = APIRouter(prefix="/api/edition/month", tags=["edition"], include_in_schema=False)
WEEKS = "Your reports count in fiscal periods of four or five weeks. This page counts calendar months."


class Mark(StrictModel):
    item: str = Field(..., max_length=120)
    state: Literal["fine", "none", "gone"] | None = None
    always: bool = False
    seen: str | None = Field(None, max_length=24)
    note: str | None = Field(None, max_length=300)


class Sign(StrictModel):
    seen: str = Field(..., min_length=64, max_length=64)
    note: str | None = Field(None, max_length=1000)


class Settings(StrictModel):
    receipt_from: Decimal | None = Field(None, ge=0, le=Decimal("100000000"))
    line: bool | None = None


def _person(request: Request) -> str:
    """Somebody signed in: the role."""
    if _is_a_token(request):
        raise HTTPException(403, "Only a person signed in to PraxeumBooks can open Month end.")
    if request.session.get("authenticated") is not True or not request.session.get("user_id"):
        raise HTTPException(401, "Sign in again to open Month end.")
    return request.session.get("role") or "readonly"


def _refused(exc: m.Refused) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _month(month: str) -> str:
    try:
        return m.checked(month)
    except m.Refused as exc:
        raise _refused(exc) from None


def _decides(role: str) -> bool:
    from app.services import accountants_copy

    return role in ("admin", "bookkeeper") and not accountants_copy.mode()


def _months(db) -> list[dict]:
    """To choose from: back to the first entry, two years at most."""
    from app.models.transactions import Transaction

    now = m.of(m.today())
    first = db.scalar(sa.select(sa.func.min(Transaction.date)))
    n = 0 if first is None else min(24, max(0, (m.today().year - first.year) * 12 + m.today().month - first.month))
    return [{"month": k, "label": m.label(k)} for k in (m.moved(now, -i) for i in range(max(n, 1) + 1))]


@router.get("/{month}")
def show(month: str, request: Request, db: Session = Depends(get_db)):
    from app.services.fiscal_year import fiscal_calendar

    role = _person(request)
    _month(month)
    for _ in range(3):  # its figures, its list and what a sign-off is of are of one moment
        before = ledger.last_change(db)
        short, rows = look.look(db, month, admin=role == "admin"), checklist.items(db, month, role)
        signed = signoff.shown(db, month, rows, role, _decides(role))
        if ledger.last_change(db) == before:
            break
        db.expire_all()
    return {
        "month": month, "label": m.label(month), "name": m.name(month), "over": m.over(month), "months": _months(db),
        "look": short,
        "items": [i.plain() for i in rows],
        "signoff": signed,
        "line": store.setting(signoff.SETTING) != "0",
        "weeks": WEEKS if fiscal_calendar(db).is_weeks else None,
    }  # fmt: skip


@router.get("/{month}/papers")
def papers(month: str, request: Request, db: Session = Depends(get_db)):
    _person(request)
    return receipts.shown(db, _month(month))


@router.get("/{month}/unusual")
def odd(month: str, request: Request, db: Session = Depends(get_db)):
    role = _person(request)
    rows, more = unusual.rows(db, _month(month), admin=role == "admin")
    return {"rows": rows, "more": more, "over": [r for kind in ("gone", "not_billed") for r in marks.Marks(month).for_good(kind)]}


@router.get("/{month}/books-check")
def books_check(month: str, request: Request, db: Session = Depends(get_db)):
    """Up to five seconds in a large company: the page asks for it by itself."""
    role = _person(request)
    return checklist.agrees(db, _month(month), signoff.state(db, role))


@router.put("/{month}/marks")
def mark(month: str, body: Mark, request: Request, db: Session = Depends(get_db)):
    actor, ids = _approver(request), ()
    try:
        if body.state == "fine" and ":" in (body.seen or ""):  # said of these ones: which they are, the server knows
            now = next((i for i in checklist.items(db, _month(month), _person(request)) if i.key == body.item), None)
            if now is None or now.seen != body.seen:
                raise m.Refused("This line has changed since you opened the page. Open Month end again.", 409)
            ids = now.ids
            db.rollback()  # the reading is over: SQLite has one writer at a time
        marks.put(_month(month), body.item, body.state, actor, always=body.always, seen=body.seen, note=body.note, ids=ids)
    except m.Refused as exc:
        raise _refused(exc) from None
    return {"item": body.item, "state": body.state}


@router.post("/{month}/sign")
def sign(month: str, body: Sign, request: Request, db: Session = Depends(get_db)):
    actor, role = _approver(request), _person(request)
    _month(month)
    try:
        figures = look.look(db, month, admin=role == "admin")["figures"]
        signoff.sign(db, month, actor, role, body.seen, body.note, figures)
    except m.Refused as exc:
        raise _refused(exc) from None
    rows = checklist.items(db, month, role)
    return signoff.shown(db, month, rows, role, True)


@router.put("/settings")
def settings(body: Settings, request: Request):
    actor = _approver(request)
    if body.receipt_from is not None:
        store.save_setting(receipts.SETTING, body.receipt_from, actor)
    if body.line is not None:
        store.save_setting(signoff.SETTING, "1" if body.line else "0", actor)
    return {"receipt_from": m.exact(receipts.limit()), "line": store.setting(signoff.SETTING) != "0"}


routes.MORE["month"] = lambda request: signoff.line(request.session.get("role"))
