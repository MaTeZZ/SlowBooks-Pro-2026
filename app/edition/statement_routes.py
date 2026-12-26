"""/api/edition/statements: the lines of a bank statement, for a person alone.

No AI connection reads or answers any of this (policy.NOT_READ_UNDER), and no
API token does.
"""

from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from app.edition import proposals, statements
from app.edition.routes import _approver, _refused
from app.schemas.common import StrictModel

router = APIRouter(prefix="/api/edition/statements", tags=["edition"], include_in_schema=False)


class Choice(StrictModel):
    bank_account_id: int


class LineChange(StrictModel):
    """What is not sent stays; what is sent as null goes back to the app's own."""

    n: int = Field(..., ge=1)
    account_id: int | None = None
    vendor_id: int | None = None
    decision: Literal["same", "other", "list"] | None = None
    date: str | None = Field(None, max_length=10)
    payee: str | None = Field(None, max_length=200)
    amount: Decimal | None = None
    removed: Literal[False] | None = None


class NewLine(StrictModel):
    date: str = Field(..., max_length=10)
    payee: str = Field(..., max_length=200)
    amount: Decimal
    page: int | None = Field(None, ge=1)
    y: float | None = Field(None, ge=0)


class Lines(StrictModel):
    content_hash: str = Field(..., min_length=64, max_length=64)
    changes: list[LineChange] = Field(default_factory=list, max_length=2000)
    add: list[NewLine] = Field(default_factory=list, max_length=200)
    remove: list[int] = Field(default_factory=list, max_length=2000)
    opening: Decimal | None = None
    closing: Decimal | None = None


class One(StrictModel):
    n: int = Field(..., ge=1)


@router.get("/{ref}")
def one(ref: str, request: Request):
    _approver(request)
    return _done(statements.get, ref)


@router.post("/{ref}/account")
def account(ref: str, body: Choice, request: Request):
    _done(statements.choose_account, ref, body.bank_account_id, _approver(request))
    return _done(statements.get, ref)


@router.post("/{ref}/lines")
def lines(ref: str, body: Lines, request: Request):
    actor = _approver(request)
    changes = [c.model_dump(exclude_unset=True) for c in body.changes]
    more = {"add": [a.model_dump() for a in body.add], "remove": body.remove, "opening": body.opening, "closing": body.closing}
    _done(statements.change_lines, ref, body.content_hash, actor, changes=changes, **more)
    return _done(statements.get, ref)


@router.post("/{ref}/always")
def always(ref: str, body: One, request: Request):
    return _done(statements.always, ref, body.n, _approver(request))


def _done(do, *args, **more):
    try:
        return do(*args, **more)
    except proposals.Refused as exc:
        raise _refused(exc) from None
