"""/api/edition/documents and /api/edition/folder: the papers.

A signed-in person takes them in, looks at them and decides. An AI connection
gets two answers from here, both cut down: the list of papers that wait in
the Inbox, and one page with its bank and tax numbers covered. Every other
API token gets none.
"""

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.edition import documents, folder, masking
from app.edition.routes import _approver
from app.edition.bodies import StrictModel
from app.services.ai_service import AIProviderError
from app.services.file_store import SERVED_FILE_CSP
from app.services.request_utils import content_disposition

router = APIRouter(prefix="/api/edition", tags=["edition"], include_in_schema=False)
PRIVATE = {"Cache-Control": "private, no-store", "Content-Security-Policy": SERVED_FILE_CSP}


def _said(exc: documents.Refused) -> HTTPException:
    return HTTPException(exc.status, str(exc))


def _reader(request: Request, ref: str | None = None) -> bool:
    """Whoever may read the books may look at their papers, signed in. One
    that is not in the books is for those who decide on it: it can be a pay
    stub that was dropped by mistake. True for them."""
    if getattr(request.state, "token_principal", None) is not None:
        raise HTTPException(403, "Only a person signed in to PraxeumBooks can open this.")
    if request.session.get("authenticated") is not True or not request.session.get("user_id"):
        raise HTTPException(401, "Sign in again to see your papers.")
    decides = request.session.get("role") in ("admin", "bookkeeper")
    if ref and not decides and not _do(documents.entered, ref):
        raise HTTPException(404, documents.NOT_HERE)
    return decides


def _is_ai(request: Request) -> bool:
    return masking.is_ai(getattr(request.state, "token_principal", None))


@router.post("/documents")
async def drop(request: Request, file: UploadFile = File(...)):
    """One file a request: the page then shows how far it is, and what is
    refused does not keep back the rest."""
    actor = _approver(request)
    data = await file.read(documents.MAX_BYTES + 1)
    try:
        if bank := await run_in_threadpool(documents.bank_file, data):
            return {"bank_file": bank}  # nothing is taken in: the page asks, and the app's own import does it
        return await run_in_threadpool(documents.take, data, file.filename or "", "drop", actor)
    except documents.Refused as exc:
        raise _said(exc) from None


@router.get("/documents")
def listing(
    request: Request,
    state: str | None = Query(None, pattern="^(waiting|reading|read|stuck|aside|needs_you)$"),
    vendor: str | None = Query(None, max_length=200),
    year: int | None = Query(None, ge=1900, le=9998),
    q: str | None = Query(None, max_length=200),
    low: float | None = Query(None, ge=0, le=1e13, allow_inf_nan=False),
    high: float | None = Query(None, ge=0, le=1e13, allow_inf_nan=False),
    before: int | None = Query(None, ge=1),
):
    if _is_ai(request):
        keep = ("ref", "name", "kind", "vendor", "number", "date", "amount", "pages", "shown", "why", "item", "missing", "said_no")
        return {"documents": [{k: d[k] for k in keep} for d in documents.for_assistants()[:100]]}
    decides = _reader(request)
    rows = documents.listed(state, vendor, year, q, low, high, before, only_entered=not decides)
    return {"documents": rows, "next": rows[-1]["id"] if len(rows) == 100 else None, "kept": documents.size()}


@router.get("/documents/export")
def export(request: Request, year: int):
    _approver(request)
    try:
        out = documents.exported(year)
    except documents.Refused as exc:
        raise _said(exc) from None
    except OSError:
        raise HTTPException(507, "There is no room on the disk for this file.") from None

    def parts():
        with out:
            while part := out.read(1024 * 1024):
                yield part

    return StreamingResponse(parts(), media_type="application/zip", headers={**PRIVATE, "Content-Disposition": content_disposition(f"Papers {year}.zip", "attachment")})


@router.get("/documents/{ref}")
def one(ref: str, request: Request):
    _reader(request, ref)
    return _do(documents.get, ref)


@router.get("/documents/{ref}/pages/{n}")
def page(ref: str, n: int, request: Request, width: int = 1200):
    if _is_ai(request):
        return _for_ai(ref, n)
    _reader(request, ref)
    return Response(_do(documents.picture, ref, n, width), media_type="image/jpeg", headers=PRIVATE)


def _for_ai(ref: str, n: int):
    try:
        return _do(documents.for_assistant, ref, n)
    except AIProviderError as exc:  # page_ai's own: this page is not shown, and why
        raise HTTPException(403, str(exc)) from None


@router.get("/documents/{ref}/file")
def file(ref: str, request: Request):
    _reader(request, ref)
    data, name, mime = _do(documents.original, ref)
    return Response(data, media_type=mime, headers={**PRIVATE, "Content-Disposition": content_disposition(name, "attachment")})


def _do(what, *args):
    try:
        return what(*args)
    except documents.Refused as exc:
        raise _said(exc) from None


class Kind(StrictModel):
    kind: str = Field(..., pattern="^(receipt|bill|credit|refund|statement)$")


class Password(StrictModel):
    password: str = Field(..., min_length=1, max_length=512)


@router.post("/documents/{ref}/again")
def again(ref: str, request: Request):
    return _do(documents.again, ref, _approver(request))


@router.post("/documents/{ref}/aside")
def aside(ref: str, request: Request):
    return _do(documents.aside, ref, _approver(request))


@router.post("/documents/{ref}/split")
def split(ref: str, request: Request):
    return _do(documents.split, ref, _approver(request))


@router.post("/documents/{ref}/enter")
def enter(ref: str, body: Kind, request: Request):
    return _do(documents.enter, ref, body.kind, _approver(request))


@router.post("/documents/{ref}/password")
def password(ref: str, body: Password, request: Request):
    return _do(documents.password, ref, body.password, _approver(request))


@router.delete("/documents/{ref}")
def remove(ref: str, request: Request):
    _do(documents.remove, ref, _approver(request, admin=True))
    return {"ref": ref, "deleted": True}


# -- the watched folder --------------------------------------------------------


class Folder(StrictModel):
    on: bool
    folder: str | None = Field(None, max_length=1000)


def _at_this_computer(request: Request) -> str:
    """A path is of the computer the app runs on, and so is the choice."""
    from app.routes.auth import _desktop_window

    actor = _approver(request, admin=True)
    if not _desktop_window(request):
        raise HTTPException(403, "Choose the folder in the PraxeumBooks app on the computer it is installed on.")
    return actor


@router.get("/folder")
def the_folder(request: Request):
    _approver(request)
    found = folder.state()
    return found if request.session.get("role") == "admin" else {k: found[k] for k in ("available", "on", "problems", "only_in_cloud")}


@router.put("/folder")
def choose_folder(body: Folder, request: Request):
    return _do(folder.choose, body.on, body.folder, _at_this_computer(request))
