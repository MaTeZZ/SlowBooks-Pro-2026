"""/api/edition: the Inbox and the edition's own settings.

Reading is for whoever may read the books. Deciding is a signed-in person's
alone: every route that decides goes through `_approver`, which refuses any
API token, whatever its role. (An AI's own proposals are answered by the gate
and never get here.)
"""

import logging
import threading
import time
from decimal import Decimal

import sqlalchemy as sa
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app import database
from app.edition import cards, daily, documents, gatekeeper, paper, proposals, replay, store, wishes
from app.edition.bodies import StrictModel

router = APIRouter(prefix="/api/edition", tags=["edition"], include_in_schema=False)

logger = logging.getLogger(__name__)

PASSWORD_SECONDS = 15 * 60
_ASKED_AT = "edition_password_at"
_MAX_WRONG = 5


def _refused(exc: proposals.Refused) -> HTTPException:
    return HTTPException(exc.status, str(exc), headers=exc.headers or None)


# What other parts of ours add under the list: name -> function(request) -> a dict
# with "n", how much it adds to the number in the menu, or None. The page draws
# it by the same name (EditionInbox.MORE). Each is asked once a minute by every
# open window, so it keeps its answer until something has changed.
MORE: dict = {}


def _is_a_token(request: Request) -> bool:
    return getattr(request.state, "token_principal", None) is not None


def _approver(request: Request, admin: bool = False) -> str:
    """The signed-in person's username. The gate has checked the sign-in
    itself; a cookie that names no user is not a person."""
    session = request.session
    if _is_a_token(request):
        raise HTTPException(403, "Only a person signed in to PraxeumBooks can decide this.")
    if session.get("authenticated") is not True or not session.get("user_id"):
        raise HTTPException(401, "Sign in again to decide what is in the Inbox.")
    if session.get("role") not in (("admin",) if admin else ("admin", "bookkeeper")):
        raise HTTPException(403, "An administrator does this." if admin else "Your role does not approve entries.")
    from app.services import accountants_copy

    if accountants_copy.mode():
        raise HTTPException(403, "An accountant's copy has no Inbox.")
    return session.get("username") or "admin"


# -- reading -------------------------------------------------------------------


def _short(item: dict, asked: dict | None = None) -> dict:
    """`asked`: wishes.asked_for() of a whole list, so that it is read once."""
    keep = ("ref", "origin", "proposer", "kind", "tier", "state", "reason", "note", "amount", "content_hash", "subject", "document", "batch", "wish", "made_at", "decided_at", "decided_by")
    card, asked = item["card"], wishes.asked_for([item["wish"]]) if asked is None else asked
    return {**{k: item[k] for k in keep}, "content_hash": proposals.seen_hash(item), "asked_for": asked.get(item["wish"]), **{k: card.get(k) for k in ("title", "party", "date", "lines")}}


@router.get("/count")
def count(request: Request):
    """The number beside Inbox in the menu."""
    if request.session.get("role") not in ("admin", "bookkeeper"):
        raise HTTPException(403, "Your role does not approve entries.")
    proposals.settle()  # after a crash this is the first to ask
    due = _due_forms(request)
    items, papers = proposals.waiting(), documents.counts()  # a paper nobody could read has no item to be counted by
    if papers["to_read"]:  # also after a crash, on a server where nothing runs by itself
        daily.wake_reader()
    more = sum(m["n"] for m in _more(request).values())
    needs = items["needs_you"] + papers["needs_you"] + len(due) + more
    return {"ready": items["ready"], "needs_you": needs, "waiting": items["ready"] + needs, "to_read": papers["to_read"], "reminders": len(due), "more": more}


def _due_forms(request: Request) -> list:
    """What Tax season has due soon: names and days, for a person signed in.
    The Inbox opens whatever happens there."""
    from app.edition.tax import season
    from app.services import accountants_copy

    if _is_a_token(request) or not request.session.get("role") or accountants_copy.mode():
        return []
    db = database.SessionLocal()
    try:
        return season.reminders(db, request.session.get("role") == "admin")
    except store.NewerThanThisApp:
        raise
    except Exception:
        logger.exception("Tax season's dates could not be worked out")
        return []
    finally:
        db.close()


def _more(request: Request) -> dict:
    """What MORE has to say, to those who decide. One that fails is left out:
    the Inbox opens whatever happens there."""
    from app.services import accountants_copy

    if _is_a_token(request) or request.session.get("role") not in ("admin", "bookkeeper") or accountants_copy.mode():
        return {}
    said = {}
    for name, ask in MORE.items():
        try:
            answer = ask(request)
            if answer is not None:
                said[name] = {**answer, "n": int(answer["n"])}
        except store.NewerThanThisApp:
            raise
        except Exception:
            logger.exception("The Inbox could not show its part %r", name)
    return said


@router.get("/inbox")
def inbox(request: Request, group: str = "open", before: int | None = None):
    states = {
        "ready": ("ready",),
        "needs_you": ("needs_you", "failed", "unclear", "applying"),
        "open": store.OPEN,
        "done": ("applied", "rejected", "undone"),
    }.get(group)
    if states is None:
        raise HTTPException(422, "group is ready, needs_you, open or done.")
    if group != "done":
        proposals.settle()
        proposals.papers_learn()
    rows = proposals.listed(states, 100 if group == "done" else 500, before)
    last = rows[-1]["id"] if group == "done" and len(rows) == 100 else None
    if _is_a_token(request):  # a bank statement is for the person alone
        rows = [r for r in rows if r["kind"] != "statement"]
    asked = {} if _is_a_token(request) else wishes.asked_for(r["wish"] for r in rows)
    # a paper that is no entry yet can be a pay stub dropped by mistake: only
    # for those who decide on it, as on the Documents page
    decides = not _is_a_token(request) and request.session.get("role") in ("admin", "bookkeeper")
    # the app's own cards that a person has to finish: their assistant could help
    closed = documents.not_shown([r["document"] for r in rows if r["origin"] == "document" and r["state"] == "needs_you" and r["kind"] != "statement"]) if decides else set()
    return {
        "items": [{**_short(r, asked), **({"not_shown": True} if r["origin"] == "document" and r["document"] in closed else {})} for r in rows],
        "documents": documents.without_an_item() if group in ("open", "needs_you") and decides else [],
        "reminders": _due_forms(request) if group in ("open", "needs_you") else [],
        "more": _more(request) if group in ("open", "needs_you") else {},
        "paused": store.setting("paused") == "1",
        "batch_most": proposals.MAX_BATCH,
        "batch_total": str(_batch_total()),
        "next": last,
    }


@router.get("/proposals/{ref}")
def one(ref: str, request: Request):
    try:
        item = proposals.look_again(ref)
    except proposals.Refused as exc:
        raise _refused(exc) from None
    if item["kind"] == "statement" and _is_a_token(request):
        raise HTTPException(403, "A bank statement is for a person signed in to PraxeumBooks alone.")
    out = _short(item, {} if _is_a_token(request) else None)
    out.update(card=item["card"], checks=item["checks"])
    out["steps"] = [{k: s[k] for k in ("position", "method", "path", "query", "body", "state", "records", "error")} for s in item["steps"]]
    out["history"] = _history(ref)
    out["can_undo"] = proposals.can_undo(item)
    return out


def _history(ref: str) -> list:
    e = store.evidence
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(e.c.at, e.c.event, e.c.actor, e.c.data).where(e.c.ref == ref).order_by(e.c.id)).all()
    return [{"at": r.at, "event": r.event, "actor": r.actor, "data": proposals._load(r.data, {})} for r in rows]


# -- deciding ------------------------------------------------------------------


class Decision(StrictModel):
    content_hash: str = Field(..., min_length=64, max_length=64)
    password: str | None = Field(None, max_length=512)


class Rejection(StrictModel):
    content_hash: str = Field(..., min_length=64, max_length=64)
    why: str | None = Field(None, max_length=300)


class Change(StrictModel):
    content_hash: str = Field(..., min_length=64, max_length=64)
    # {field key from the card: its new value}
    fields: dict


class BatchItem(StrictModel):
    ref: str = Field(..., max_length=12)
    content_hash: str = Field(..., min_length=64, max_length=64)


class Batch(StrictModel):
    items: list[BatchItem] = Field(..., min_length=1, max_length=proposals.MAX_BATCH)
    shown_total: str = Field(..., max_length=30)


class Resolution(StrictModel):
    went_through: bool


def _batch_total() -> Decimal:
    chosen = proposals.money(store.setting("batch_total"))
    return proposals.BATCH_TOTAL if chosen is None else chosen  # 0 is a choice


def _check_password(request: Request, item: dict, given: str | None) -> None:
    """Payments, voids and journal entries: the password, then not again for
    a while. Below an amount an administrator set, it is not asked."""
    if item["tier"] != "password":
        return
    free = proposals.money(store.setting("password_from"))
    amount = proposals.money(item["amount"])
    if free is not None and amount is not None and abs(amount) < free:
        return
    confirm_password(request, given, "Enter your password to approve this.")


def confirm_password(request: Request, given: str | None, wanted: str) -> None:
    asked = request.session.get(_ASKED_AT)
    if isinstance(asked, int) and 0 <= time.time() - asked < PASSWORD_SECONDS:
        return
    ask = {"X-Edition-Password": "ask"}
    if not given:
        raise HTTPException(403, wanted, headers=ask)
    if not _password_is_right(request, given):
        raise HTTPException(403, "That is not your password.", headers=ask)
    request.session[_ASKED_AT] = int(time.time())


_wrong: dict = {}
_counting = threading.Lock()


def _password_is_right(request: Request, given: str) -> bool:
    from app.models.users import User
    from app.services import auth

    who = (database.served_company(), request.session["user_id"])
    # Every try counts before it is looked at, or forty at once would all be
    # the first. A right one takes the count away again.
    with _counting:
        count, since = _wrong.get(who, (0, 0.0))
        if time.monotonic() - since >= 600:
            count = 0
        if count >= _MAX_WRONG:
            raise HTTPException(403, "Too many wrong passwords. Try again in ten minutes.")  # the page replaces a 429's own sentence
        _wrong[who] = (count + 1, time.monotonic())
    db = database.SessionLocal()
    try:
        user = db.get(User, request.session["user_id"])
        right = bool(user and user.password_hash and auth.verify_password(given, user.password_hash))
    finally:
        db.close()
    if right:
        with _counting:
            _wrong.pop(who, None)
    return right


@router.post("/proposals/{ref}/approve")
async def approve(ref: str, body: Decision, request: Request):
    actor = _approver(request)
    try:
        item = await run_in_threadpool(proposals.get, ref)
        await run_in_threadpool(_check_password, request, item, body.password)
        done = await proposals.approve(request, ref, body.content_hash, actor, closing_password=True)
    except proposals.Refused as exc:
        raise _refused(exc) from None
    request.session["last_activity"] = int(time.time())
    if done["override"]:
        # the app's own question about the closing date, for the page to ask
        raise HTTPException(403, done["reason"], headers={"X-Closing-Date-Override": done["override"]})
    return {**_short(done), "steps": [{"position": s["position"], "state": s["state"], "records": s["records"], "answer": s["answer"]} for s in done["steps"]]}


@router.post("/proposals/approve-batch")
async def approve_batch(body: Batch, request: Request):
    """Several ready items with one yes. The total on the screen must be the
    total here: what was seen is what is approved."""
    actor = _approver(request)
    try:
        items = [await run_in_threadpool(proposals.look_again, one.ref) for one in body.items]
    except proposals.Refused as exc:
        raise _refused(exc) from None
    if len({i["ref"] for i in items}) != len(items):
        raise HTTPException(422, "An item is named twice.")
    for one, item in zip(body.items, items):
        if proposals.seen_hash(item) != one.content_hash or item["state"] != "ready" or item["tier"] != "batch":
            raise HTTPException(409, f"{item['card'].get('title') or 'An item'} is not ready any more. Look at the list again.")
    total = sum((abs(proposals.money(i["amount"]) or 0) for i in items), Decimal(0))
    if total != proposals.money(body.shown_total):
        raise HTTPException(409, "The total changed. Look at the list again.")
    most = await run_in_threadpool(_batch_total)
    if total > most:
        raise HTTPException(409, f"Together these are {total:,.2f}, over your limit of {most:,.2f} for one yes. Choose fewer, or approve large ones by themselves.")
    batch, jar, results, stopped = store.new_ref(), replay.Jar(request), [], None
    for one, item in sorted(zip(body.items, items), key=lambda x: (x[1]["card"].get("date") or "", x[1]["id"])):
        if stopped:
            results.append({"ref": one.ref, "state": "ready", "reason": "Not tried: " + stopped})
            continue
        try:
            done = await proposals.approve(request, one.ref, one.content_hash, actor, jar=jar, batch=batch)
        except proposals.Refused as exc:
            results.append({"ref": one.ref, "state": "needs_you", "reason": str(exc)})
            continue
        results.append({"ref": one.ref, "state": done["state"], "reason": done["reason"]})
        if any(s["status_code"] in (401, 503) for s in done["steps"]):
            stopped = done["reason"] or "you were signed out."
    request.session["last_activity"] = int(time.time())
    return {"batch": batch, "results": results, "applied": sum(r["state"] == "applied" for r in results)}


@router.post("/proposals/{ref}/reject")
def reject(ref: str, body: Rejection, request: Request):
    actor = _approver(request)
    try:
        back = proposals.reject(ref, body.content_hash, actor, body.why)
    except proposals.Refused as exc:
        raise _refused(exc) from None
    return {"ref": ref, "state": "rejected", **({"back": back} if back else {})}


@router.post("/proposals/{ref}/change")
async def change(ref: str, body: Change, request: Request):
    actor = _approver(request)
    try:
        item = await run_in_threadpool(proposals.get, ref)
        if item["kind"] == "statement":
            raise HTTPException(409, "Change the lines of a statement on the statement itself.")
        shown = {f["key"]: f["value"] for f in item["card"].get("fields") or []}
        typed = {k: v for k, v in body.fields.items() if str(shown.get(k)) != str(v)}
        # what a person says of the paper itself is no field of the entry
        entry = {k: v for k, v in body.fields.items() if not (item["document"] and k in (paper.CALLED, paper.KNOWN_VENDOR, paper.NEW_VENDOR))}
        known, new = (body.fields.get(k) if item["document"] else None for k in (paper.KNOWN_VENDOR, paper.NEW_VENDOR))
        if new := str(new or "").strip():  # instead of one from the list, which may stay empty then
            entry = {k: v for k, v in entry.items() if not k.endswith((".body.vendor_id", ".body.payee"))}
        try:
            steps = await run_in_threadpool(cards.with_fields, item["steps"], entry)
            if new:
                steps = paper.with_new_vendor(steps, new)
            elif known not in (None, ""):
                steps = paper.with_known_vendor(steps, known)
            steps = cards.with_new_vendors_category(steps)
        except cards.BadField as exc:
            raise HTTPException(422, str(exc)) from None
        checked = []
        for n, s in enumerate(steps):
            if s["state"] == "applied":  # done, and the card offers nothing of it
                checked.append(s)
                continue
            step, bad = await gatekeeper.check_step(request.app, s["method"], s["path"], [tuple(q) for q in s["query"]], s["body"], None, before=n, person=True)
            if bad is not None:
                return bad
            checked.append(step)
        return _short(await run_in_threadpool(proposals.change, ref, body.content_hash, checked, actor, typed))
    except proposals.Refused as exc:
        raise _refused(exc) from None


@router.post("/proposals/{ref}/undo")
async def undo(ref: str, request: Request):
    actor = _approver(request)
    try:
        item = await run_in_threadpool(proposals.get, ref)
        if item["decided_by"] != actor and request.session.get("role") != "admin":
            raise HTTPException(403, f"{item['decided_by']} approved this. They or an administrator can undo it.")
        done = await proposals.undo(request, ref, actor)
    except proposals.Refused as exc:
        raise _refused(exc) from None
    request.session["last_activity"] = int(time.time())
    return _short(done)


@router.post("/proposals/{ref}/resolve")
def resolve(ref: str, body: Resolution, request: Request):
    actor = _approver(request)
    try:
        return _short(proposals.resolve(ref, body.went_through, actor))
    except proposals.Refused as exc:
        raise _refused(exc) from None


# -- the edition's settings ----------------------------------------------------


class Settings(StrictModel):
    paused: bool | None = None
    batch_total: Decimal | None = Field(None, ge=0, le=Decimal("100000000"))
    password_from: Decimal | None = Field(None, ge=0, le=Decimal("100000000"))


@router.get("/settings")
def settings(request: Request):
    return {
        "paused": store.setting("paused") == "1",
        "batch_total": str(_batch_total()),
        "password_from": store.setting("password_from"),
    }


@router.put("/settings")
def save_settings(body: Settings, request: Request):
    actor = _approver(request, admin="paused" not in body.model_fields_set or len(body.model_fields_set) > 1)
    for key in body.model_fields_set:
        value = getattr(body, key)
        store.save_setting(key, ("1" if value else "0") if key == "paused" else value, actor)
    return settings(request)


# -- AI connections ------------------------------------------------------------


class Connection(StrictModel):
    scope: str = Field(..., pattern="^(propose|read)$")


@router.get("/connections")
def connections(request: Request):
    """{token id: "propose" or "read"} of this company's AI connections."""
    _approver(request, admin=True)
    from app.models.api_tokens import ApiToken

    with store.read() as c:
        known = set() if c is None else {h for (h,) in c.execute(sa.select(store.ai_connections.c.token_hash))}
    db = database.SessionLocal()
    try:
        rows = db.query(ApiToken).filter(ApiToken.is_active.is_(True)).all()
        return {
            str(t.id): "propose" if t.token_hash in known or t.role != "readonly" else "read"
            for t in rows if gatekeeper.masking.is_ai({"label": t.label})
        }
    finally:
        db.close()


@router.put("/connections/{token_id}")
def set_connection(token_id: int, body: Connection, request: Request):
    actor = _approver(request, admin=True)
    from app.models.api_tokens import ApiToken

    db = database.SessionLocal()
    try:
        token = db.get(ApiToken, token_id)
        if token is None or not token.is_active or not gatekeeper.masking.is_ai({"label": token.label}):
            raise HTTPException(404, "There is no such AI connection.")
        hashed = token.token_hash
    finally:
        db.close()
    with store.write() as c:
        gatekeeper.put_on_the_inbox(c, hashed, actor)
        if body.scope == "read":
            c.execute(sa.delete(store.ai_connections).where(store.ai_connections.c.token_hash == hashed))
            store.note(c, "connection", None, actor, scope="read", token=token_id)
    return {"id": token_id, "scope": body.scope}
