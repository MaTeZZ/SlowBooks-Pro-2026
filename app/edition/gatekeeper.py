"""H2: what an AI connection's request may do.

An AI connection is an API token whose name starts "AI assistant" (upstream
keeps that name from being changed away). It reads, and it proposes: a write
it sends is saved to the Inbox and answered 202, and nothing in the books
changes until a person signed in says yes. There is no exception and no
setting: a program that should post by itself gets an ordinary API token.

The gate fails closed. An error here refuses the request.
"""

import hashlib
import json
import logging
import re

import sqlalchemy as sa
from fastapi.dependencies.utils import request_body_to_args, request_params_to_args
from fastapi.exceptions import RequestValidationError
from fastapi.routing import iter_route_contexts
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import URL
from starlette.responses import JSONResponse

from app.edition import ai_use, masking, policy, store

log = logging.getLogger("praxeumbooks.edition")

MAX_BODY = 256 * 1024
MAX_DRAIN = 4 * 1024 * 1024  # read this much of a body that is too large before answering
MAX_STEPS = 10

NOT_READ = "An AI connection cannot read this. The person can open it in PraxeumBooks."
NOT_YET = (
    "This is not available to an AI connection. The person can do it in PraxeumBooks."
)
ONLY_READS = (
    "This AI connection only reads the books. An administrator can let it propose "
    "changes: Settings, Connections, AI assistant."
)
CLOSED = "The Inbox cannot take this just now. Nothing was changed. Try again in a minute."
NOT_IN_COPY = "This is an accountant's copy of the books: an AI connection only reads it."
PAUSED = (
    "The person has paused all automation, so nothing can be added to the Inbox. "
    "Tell them: the switch is at the top of the Inbox."
)
RESTORING = "The books are being restored from a backup. Try again in a few minutes."
TURNS_TEXT = (
    "The text holds a hidden character that changes the order in which it is read, "
    "such as U+202E. Leave it out and send it again."
)
# A name with one of these can show the amount beside it backwards. Only the
# embeddings, overrides and isolates: ordinary names in Arabic, Hebrew or
# Persian use the marks and joiners at U+200C to U+200F.
_TURNS_TEXT = re.compile("[\u202a-\u202e\u2066-\u2069]")
# "$1.id" stands for a record, where a record is named, and for nothing else: as
# a price, or a total in an id's place, it would post what the card did not say.
_REF_IN = re.compile(r"\$(\d+)\.(id|invoice_ids\.0)")
_NAMES_A_RECORD = {"vendor_id", "customer_id", "parent_customer_id", "item_id", "invoice_id", "bill_id"}
_DATES = {"date", "due_date", "start_date", "end_date", "occurrence", "dated", "coi_expires", "as_of"}
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_routes: tuple | None = None


def refuse(detail: str, status: int = 403) -> JSONResponse:
    return JSONResponse({"detail": detail}, status)


def token_hash(request) -> str:
    bearer = (request.headers.get("authorization") or "")[7:].strip()
    return hashlib.sha256(bearer.encode("utf-8")).hexdigest()


def _table(app) -> list:
    """(pattern, methods, template, route) of every route, in the app's order."""
    global _routes
    if _routes is None or _routes[0] is not app or _routes[1] != len(app.routes):
        rows = [
            (rc.path_regex, rc.methods or set(), rc.path, rc)
            for rc in iter_route_contexts(app.routes)
            if getattr(rc, "path_regex", None) is not None
        ]
        _routes = (app, len(app.routes), rows)
    return _routes[2]


def find(app, method: str, path: str):
    for pattern, methods, template, route in _table(app):
        if pattern.match(path) and (not methods or method in methods):
            return template, route
    return None, None


def never(app, method: str, path: str) -> str | None:
    """Why no AI connection's request for this reaches the app, or None."""
    if path == "/api/mcp":  # the door: each tool's own request comes back here
        return None
    if method not in ("GET", "HEAD", "OPTIONS"):
        return NOT_YET
    template, _ = find(app, "GET", path)
    return None if policy.may_read(template) else NOT_READ


# -- the connection ------------------------------------------------------------


def scope_of(hashed: str, principal: dict) -> str:
    """propose | read. A token made for reading only stays so; every other AI
    token proposes, one from before the Inbox, or from a restored backup,
    included: it is noted here and its role taken down to read-only, so that
    it could not post even if this gate were lost."""
    with store.read() as c:
        row = c and c.execute(
            sa.select(store.ai_connections.c.scope).where(
                store.ai_connections.c.token_hash == hashed
            )
        ).first()
    if row is None and principal["role"] == "readonly":
        return "read"
    if row is None or principal["role"] != "readonly" or _granted(principal):
        with store.write() as c:
            put_on_the_inbox(c, hashed, principal.get("label"))
    return "propose"


def _granted(principal: dict) -> bool:
    return any(v for k, v in principal.items() if k.startswith("allow_"))


def put_on_the_inbox(c, hashed: str, actor: str | None) -> None:
    token = c.execute(
        sa.text("SELECT id FROM api_tokens WHERE token_hash = :h"), {"h": hashed}
    ).first()
    if token is None:
        return
    c.execute(
        sa.text(
            "UPDATE api_tokens SET role = 'readonly', allow_backups = :no, "
            "allow_payroll = :no, allow_imports = :no, allow_tax_forms = :no "
            "WHERE token_hash = :h"
        ),
        {"h": hashed, "no": False},
    )
    known = sa.select(store.ai_connections).where(store.ai_connections.c.token_hash == hashed)
    if c.execute(known).first() is None:
        c.execute(
            sa.insert(store.ai_connections).values(
                token_hash=hashed, token_id=token[0], scope="propose", made_by=actor, made_at=store.now()
            )
        )
        store.note(c, "connection", None, actor, scope="propose")


# -- one request ---------------------------------------------------------------


async def judge(request):
    principal = getattr(request.state, "token_principal", None)
    if not masking.is_ai(principal):
        return None
    try:
        return await _judge(request, principal)
    except store.NewerThanThisApp as exc:
        return refuse(str(exc), 503)
    except RecursionError:
        return refuse("The body is nested too deeply.", 400)
    except Exception:
        log.exception("The Inbox gate refused a request it could not judge")
        return refuse(CLOSED, 503)


async def _judge(request, principal):
    from app.services import auth

    method, path = request.method, request.scope["path"]
    if await run_in_threadpool(auth.restore_under_way):
        return refuse(RESTORING, 503)
    # "Turn off all AI" is for the person's own assistant too, at the MCP door
    # and at every other address, and so is a client who has not agreed.
    closed = await run_in_threadpool(ai_use.closed_to_assistants)
    if closed:
        return refuse(closed)
    if path == "/api/mcp":
        return None
    if method in ("GET", "HEAD", "OPTIONS"):
        why = never(request.app, method, path)
        return refuse(why) if why else None
    hashed = token_hash(request)
    if await run_in_threadpool(scope_of, hashed, principal) != "propose":
        return refuse(ONLY_READS)
    if path != request.url.path:
        return refuse(NOT_YET)  # an address with odd characters in it
    linked = (method, path) == ("POST", "/api/edition/proposals")
    template, route = find(request.app, method, path)
    if not linked and policy.rule(method, template) is None:
        return refuse(NOT_YET)
    body, bad = await _body(request)
    if bad is not None:
        return bad
    query, paper = request.query_params.multi_items(), None
    if linked:
        paper = body.pop("document", None) if isinstance(body, dict) else None
    else:
        if paper := request.query_params.get("document"):
            query = [q for q in query if q[0] != "document"]
        body = {"steps": [{"method": method, "path": path, "query": dict(query), "body": body}]}
    answer, bad = await take(request.app, body, proposer=principal["label"], token_hash=hashed, document=paper)
    return JSONResponse(answer, 202) if bad is None else bad


def closed(ours: bool = False, person: bool = False) -> JSONResponse | None:
    """Why nothing can be put into the Inbox by an AI just now, or None.
    `ours`: the AI chosen in PraxeumBooks itself, behind the question box.
    `person`: somebody pressed a button for it, and no AI has a part in it."""
    from app.services import accountants_copy, auth

    if auth.restore_under_way():
        return refuse(RESTORING, 503)
    if not person and (why := ai_use.closed_to_ours() if ours else ai_use.closed_to_assistants()):
        return refuse(why)
    if accountants_copy.mode():
        return refuse(NOT_IN_COPY)  # nobody could ever approve it there
    if not person and store.setting("paused") == "1":
        return refuse(PAUSED)
    return None


async def take(app, body, *, proposer, token_hash=None, document=None, wish=None, guessed=None, origin="ai", subject=None):
    """({"held", "item", "message", "again"}, None), or (None, why not).

    The one way in for what an AI prepares, whichever AI: Claude Code's
    requests come here from _judge, the question box's from prepare.py. `body`
    is {"steps": [{"path", "method"?, "query"?, "body"?}], "note"?}. With a
    `wish` (wishes.Wish) the entry is held against the person's own words;
    `guessed` says which names the app itself had to guess. Another `origin`
    than "ai": a person's own press (bank_money.prepare), with its `subject`."""
    from app.edition import proposals

    if (bad := await (run_in_threadpool(closed, wish is not None) if origin == "ai" else run_in_threadpool(closed, person=True))) is not None:
        return None, bad
    try:
        text = json.dumps(body, allow_nan=False, ensure_ascii=False)
        text.encode("utf-8")
    except (TypeError, ValueError):
        return None, refuse("The body is not valid JSON.", 400)
    if masking.HIDDEN in text:
        return None, refuse(masking.HIDDEN_SENT, 400)
    if _TURNS_TEXT.search(text):
        return None, refuse(TURNS_TEXT, 400)
    if document is not None and (not isinstance(document, str) or not await run_in_threadpool(_has_paper, document)):
        return None, refuse("There is no such paper in the Inbox. list_inbox_documents says which there are.", 422)
    steps, note, bad = await _linked(app, body)
    if bad is not None:
        return None, bad

    def keep():
        if wish is None:
            return proposals.save(steps, origin=origin, proposer=proposer, token_hash=token_hash, note=note, subject=subject, document=document)
        extra = wish.checks(steps, document, guessed)
        new = wish.start()
        again = True
        try:
            ref, again = proposals.save(steps, origin="ai", proposer=proposer, note=note, document=document, wish=wish.ref, extra=extra)
            return ref, again
        finally:
            if new and again:  # refused, or there already: a wish without a card is no wish
                wish.forget()

    try:
        ref, again = await run_in_threadpool(keep)
    except proposals.Refused as exc:
        return None, refuse(str(exc), exc.status)
    said = "It was already there: nothing was added." if again else "Nothing has been posted."
    return {
        "held": True,
        "item": ref,
        "message": f"Saved to the Inbox as item {ref}. {said} A person approves it in PraxeumBooks.",
        "again": again,
    }, None


def _has_paper(ref: str) -> bool:
    from app.edition import documents

    return documents.of(ref) is not None


async def _body(request):
    """(the parsed body or None, a refusal or None)."""
    size, parts = 0, []
    async for part in request.stream():
        size += len(part)
        if size <= MAX_BODY:
            parts.append(part)
        elif size > MAX_DRAIN:
            break
    if size > MAX_BODY:
        return None, refuse("That is too large for one item.", 413)
    raw = b"".join(parts)
    if not raw:
        return None, None
    kind = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        return None, refuse("Send application/json. Files are dropped into the Inbox by the person.", 415)

    def never(name):
        raise ValueError(name)

    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=never)
        # an item is shown beside others, so what cannot be written out stays out
        text = json.dumps(body, allow_nan=False, ensure_ascii=False)
        text.encode("utf-8")
    except (ValueError, RecursionError):
        return None, refuse("The body is not valid JSON.", 400)
    return body, None


async def _linked(app, body):
    """{"steps": [{"method", "path", "query"?, "body"?}], "note"?, "document"?}:
    several changes as one item, made from that paper. "$1.id" stands for the id of what step 1 makes."""
    wrong = 'Send {"steps": [{"method": "POST", "path": "/api/...", "body": {...}}], "note": "why"}.'
    if not isinstance(body, dict) or not isinstance(body.get("steps"), list):
        return None, None, refuse(wrong, 422)
    given, note = body["steps"], body.get("note")
    if not 1 <= len(given) <= MAX_STEPS or (note is not None and not isinstance(note, str)):
        return None, None, refuse(f"{wrong} An item has 1 to {MAX_STEPS} steps.", 422)
    steps = []
    for n, one in enumerate(given, 1):
        if not isinstance(one, dict) or not isinstance(one.get("path"), str):
            return None, None, refuse(f"Step {n}: {wrong}", 422)
        query = one.get("query") or {}
        if not isinstance(query, dict):
            return None, None, refuse(f"Step {n}: query is an object of names and values.", 422)
        step, bad = await check_step(
            app, str(one.get("method") or "POST").upper(), one["path"],
            [(str(k), str(v)) for k, v in query.items()], one.get("body"), None, before=n - 1,
        )
        if bad is not None:
            return None, None, _in_step(n, bad) if len(given) > 1 else bad
        steps.append(step)
    return steps, (note or "")[:1000] or None, None


def _in_step(n: int, bad: JSONResponse) -> JSONResponse:
    """The refusal, saying which of several steps it is about."""
    detail = json.loads(bad.body)["detail"]
    if isinstance(detail, list):
        detail = [{**d, "loc": [f"step {n}", *(d.get("loc") or [])]} for d in detail]
    else:
        detail = f"Step {n}: {detail}"
    return JSONResponse({"detail": detail}, bad.status_code)


# -- one step's shape ----------------------------------------------------------


class _ShapeOf:
    """What upstream's own 422 answer needs of a request."""

    def __init__(self, app, method, path, endpoint):
        self.app, self.method, self.url = app, method, URL(path=path)
        self.scope = {"type": "http", "path": path, "method": method, "headers": [], "query_string": b"", "endpoint": endpoint}
        self.headers, self.state = {}, type("S", (), {})()


def _stand_ins(value, before: int, bad: list, key: str | None = None):
    """`value` with 1 in place of each "$n.id", for the shape check. `key` is
    the field it was sent in; a part of the address has none."""
    if isinstance(value, dict):
        return {k: _stand_ins(v, before, bad, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_stand_ins(v, before, bad, key) for v in value]
    if isinstance(value, str) and "$" in value:
        whole = _REF_IN.fullmatch(value)
        if whole:
            if key is not None and key not in _NAMES_A_RECORD:
                bad.append(f"{value} cannot stand in {key}: it is the id of a record, such as a vendor_id.")
            elif not 1 <= int(whole.group(1)) <= before:
                bad.append(f"{value} points to a step that does not come before this one.")
            return 1
    return value


async def check_step(app, method, path, query, body, request=None, before: int = 0, person: bool = False):
    """(the step as it is kept, a refusal or None). The same checks of shape
    the app makes, so an assistant hears at once what is wrong with a request.
    A person changing an item may answer the app's questions; an AI may not."""
    wrong: list = []
    plain_path = "/".join(str(_stand_ins(p, before, wrong)) for p in path.split("/"))
    template, route = find(app, method, plain_path)
    rule = policy.rule(method, template)
    if rule is None:
        return None, refuse(NOT_YET)
    asked = []
    if not person:
        query = [(k, v) for k, v in query if not (k in policy.ANSWERS_IN_QUERY and asked.append(k) is None)]
    if isinstance(body, dict) and not person:
        asked += [k for k in body if k in policy.ANSWERS_IN_BODY and body[k]]
        body = {k: v for k, v in body.items() if k not in policy.ANSWERS_IN_BODY}
    if isinstance(body, dict):
        wrong += [said for k, (fine, said) in policy.NOT_IN_AN_ITEM.items() if body.get(k) and body[k] not in fine]
    shape = _stand_ins(body, before, wrong)
    if wrong:
        return None, refuse(wrong[0], 422)
    params = route.path_regex.match(plain_path).groupdict()
    d = route.dependant
    known = {f.alias for f in d.query_params}
    if any(k not in known for k, _ in query):
        return None, refuse(f"This takes no query named {next(k for k, _ in query if k not in known)}.", 422)
    from starlette.datastructures import QueryParams

    values, errors = request_params_to_args(d.path_params, params)
    errors = list(errors) + list(request_params_to_args(d.query_params, QueryParams(query))[1])
    if route.body_field is not None:
        errors += (
            await request_body_to_args(
                body_fields=d.body_params,
                received_body=shape,
                embed_body_fields=getattr(route, "_embed_body_fields", False),
            )
        )[1]
    elif body not in (None, {}):
        return None, refuse("This takes no body.", 422)
    if errors:
        answer = app.exception_handlers[RequestValidationError]
        shown = request or _ShapeOf(app, method, plain_path, route.endpoint)
        return None, await answer(shown, RequestValidationError(errors, body=shape))
    # the app also takes "2026-12-25T00:00:00" and 1765324800; the card and the checks read a day
    sent = [*query, *(body.items() if isinstance(body, dict) else ())]
    if (odd := next((v for k, v in sent if k in _DATES and v not in (None, "") and not _DAY.fullmatch(str(v))), None)) is not None:
        return None, refuse(f"Write a date as YYYY-MM-DD, not {odd}.", 422)
    if policy.bare(template) == "/api/recurring/{}/generate" and not (
        dict(query).get("occurrence") or (isinstance(body, dict) and body.get("occurrence"))
    ):
        return None, refuse('Say which installment: {"occurrence": "YYYY-MM-DD"}, the schedule\'s next_due.', 422)
    # 1, 01 and +1 are one invoice: one address for it, so that it is one item
    # and the card looks up the record the app will take
    path = "/".join(
        str(values[t[1:-1]]) if t.startswith("{") and not _REF_IN.fullmatch(p) else p if t.startswith("{") else t
        for t, p in zip(template.split("/"), path.split("/"))
    )
    return {
        "method": method,
        "template": template,
        "path": path,
        "query": [list(q) for q in query],
        "body": body,
        "asked": asked,
    }, None
