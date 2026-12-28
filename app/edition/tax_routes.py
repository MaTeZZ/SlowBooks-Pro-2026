"""/api/edition/tax: the Tax season page.

For people signed in alone: no API token reads any of it, an AI's least of all
(policy.NOT_READ_UNDER). Payroll is an administrator's, as it is in the rest
of the app; everybody else gets the dates and the contractors, with tax
numbers cut to their last four digits.
"""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.edition.routes import _approver, _password_is_right
from app.edition.tax import contractors, facts, pack, season
from app.edition.tax.shapes import plain
from app.routes.csv import _DESKTOP_HEADER
from app.edition.bodies import StrictModel
from app.services.request_utils import content_disposition

router = APIRouter(prefix="/api/edition/tax", tags=["edition"], include_in_schema=False)
NOT_CHECKED = f"PraxeumBooks has checked the tax rules for {facts.YEAR} only."


class Answer(StrictModel):
    about: str = Field(..., max_length=40)
    key: str = Field(..., max_length=40)
    value: str | bool | int | list[str] | None = None


class Answers(StrictModel):
    answers: list[Answer] = Field(..., min_length=1, max_length=200)


class Mark(StrictModel):
    item: str = Field(..., max_length=40)
    state: Literal["filed", "handed", "not_needed", "later", "open"]
    until: date | None = None
    note: str | None = Field(None, max_length=200)


class Pack(StrictModel):
    full_tins: bool = False
    books: bool = True
    password: str | None = Field(None, max_length=512)


def _person(request: Request) -> bool:
    """Somebody signed in. True for an administrator."""
    if getattr(request.state, "token_principal", None) is not None:
        raise HTTPException(403, "Only a person signed in to PraxeumBooks can open Tax season.")
    if request.session.get("authenticated") is not True or not request.session.get("user_id"):
        raise HTTPException(401, "Sign in again to open Tax season.")
    return request.session.get("role") == "admin"


def _checked(year: int) -> None:
    if year != facts.YEAR:
        raise HTTPException(404, NOT_CHECKED)


def _refused(exc: season.Refused) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@router.get("/{year}")
def overview(year: int, request: Request, db: Session = Depends(get_db)):
    return plain(season.overview(db, year, _person(request)))


@router.put("/{year}/answers")
def answers(year: int, body: Answers, request: Request, db: Session = Depends(get_db)):
    actor = _approver(request)
    _checked(year)
    try:
        season.answer(db, year, [a.model_dump() for a in body.answers], actor, _person(request))
    except season.Refused as exc:
        raise _refused(exc) from None
    return {"saved": len(body.answers)}


@router.post("/{year}/marks")
def marks(year: int, body: Mark, request: Request, db: Session = Depends(get_db)):
    actor = _approver(request)
    _checked(year)
    try:
        season.mark(db, year, body.item, body.state, actor, _person(request), body.until, body.note)
    except season.Refused as exc:
        raise _refused(exc) from None
    return {"item": body.item, "state": body.state}


@router.get("/{year}/contractors")
def people(year: int, request: Request, db: Session = Depends(get_db)):
    _person(request)
    _checked(year)
    rows = season.Case(db, year).rows
    keep = ("vendor_id", "name", "company", "box", "total", "limit", "needed", "marked", "sure", "exact", "asks_sort", "tin", "tin_kind", "w9", "address_ok", "missing", "why_not", "suggested", "answer", "payments", "left_out", "no_pay", "came_in", "same")
    return {"people": plain([{k: p[k] for k in keep} for p in rows]), "w9": {"text": season.W9, "link": season.w9_link()}}


@router.get("/{year}/forms/{form}")
def form(year: int, form: str, request: Request, period: str | None = None, who: int | None = None, db: Session = Depends(get_db)):
    """One form, line by line. period: Q1 to Q4 for the 941, nec or misc for
    the 1096. who: the vendor, or the employee; W-2 without one lists them."""
    admin = _person(request)
    _checked(year)
    case = season.Case(db, year)
    given = case.given
    payroll = form in ("941", "940", "w2", "w3")
    if payroll and not admin:
        raise HTTPException(403, "Payroll figures are for an administrator.")
    item = made = None
    if form == "941":
        quarter = (period or "Q4").upper().removeprefix("Q")
        if quarter not in ("1", "2", "3", "4"):
            raise HTTPException(422, "period is Q1, Q2, Q3 or Q4.")
        item, made = f"941:Q{quarter}", case.form_941(int(quarter))
    elif form == "940":
        item, made = "940", case.form_940
    elif form == "w3":
        made = case.w3
    elif form == "w2":
        if who is None:
            return {"people": plain(case.staff)}
        if who in {p["employee_id"] for p in case.staff}:
            made = season._payroll()._w2(case.books, who)
    elif form in ("nec", "misc") and who in {p["vendor_id"] for p in case.rows}:  # a number too large for the database, too
        make = contractors.form_nec if form == "nec" else contractors.form_misc
        made = make(db, year, who, given, full_tin=admin, rows=case.rows)
    elif form == "1096":
        made = contractors.form_1096(db, year, given, "misc" if (period or "").lower() == "misc" else "nec", case.online_only)
    if made is None:
        raise HTTPException(404, "There is no such form for this year.")
    if not payroll and season.not_over(year):
        made.checks.insert(0, ("warn", "The year is not over yet. The figures change with the next payment."))

    group = item or ("w2" if form in ("w2", "w3") else form)
    kept = season.shown_mark(case, group, season.marks(year).get(group), admin)
    if kept and item is None:  # one person's page: only what is about that person
        name = {"w3": "Total, "}.get(form) or f"{next((p['name'] for p in (case.staff if form == 'w2' else case.rows) if who in (p.get('employee_id'), p.get('vendor_id'))), '')}, "
        kept["changed"] = [{**c, "line": c["line"].removeprefix(name).removeprefix("box ")} for c in kept["changed"] if c["line"].startswith(name)]
    asked = dict.fromkeys((ln.about, ln.key) for ln in made.lines if ln.key)  # looked up one by one: a contractor's form needs no payroll read
    its = [q.plain() for q in (season.question(case, admin, *key) for key in asked) if q]
    return {**made.plain(), "item": item, "mark": plain(kept), "links": facts.links(form), "questions": its}


@router.post("/{year}/pack")
def make_pack(year: int, body: Pack, request: Request, db: Session = Depends(get_db)):
    actor = _approver(request, admin=body.full_tins)
    _checked(year)
    if body.full_tins:  # every time: the file leaves the app
        ask = {"X-Edition-Password": "ask"}
        if not body.password:
            raise HTTPException(403, "Enter your password to put whole tax numbers into the pack.", headers=ask)
        if not _password_is_right(request, body.password):
            raise HTTPException(403, "That is not your password.", headers=ask)
    case, admin = season.Case(db, year), _person(request)
    name, data = pack.build(case, {"full_tins": body.full_tins, "books": body.books}, actor, admin)
    season.pack_made(case, actor, admin, full_tins=body.full_tins, books=body.books)
    # the desktop window takes an attachment for itself and never hands it to the page
    how = "inline" if request.headers.get(_DESKTOP_HEADER) else "attachment"
    return Response(data, media_type="application/zip", headers={"Content-Disposition": content_disposition(name, how), "Cache-Control": "private, no-store"})


@router.get("/{year}/dates.ics")
def dates(year: int, request: Request, db: Session = Depends(get_db)):
    _person(request)
    _checked(year)
    how = "inline" if request.headers.get(_DESKTOP_HEADER) else "attachment"
    return Response(season.calendar(db, year), media_type="text/calendar; charset=utf-8", headers={"Content-Disposition": content_disposition(f"Tax season {year}.ics", how)})
