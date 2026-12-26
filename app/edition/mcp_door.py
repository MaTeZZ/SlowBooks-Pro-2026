# ============================================================================
# The local door for the person's own AI (the Beeon.net edition): Claude Code
# on this computer, signed in with the person's own Claude plan, works the
# books here. No relay and no service in between.
#
#   POST   /api/mcp   one Model Context Protocol message (JSON-RPC, over the
#                     Streamable HTTP transport)
#   DELETE /api/mcp   ends an MCP session
#   GET    /api/mcp   405: this server starts no messages of its own
#
# The gate (app.main) has already checked the API token when a request gets
# here, and only an AI assistant's token is let in: a signed-in browser is not.
# The door opens nothing by itself. Each tool sends its own request through
# this app with the same token, so masking and the Inbox's gate apply to it
# as to any other request.
#
# The protocol and most tools are app/switchboard's (Apache-2.0, standard
# library only), without its relay; what the assistant reads is mcp_ext's.
# ============================================================================

import json
import logging
import threading
from collections import OrderedDict
from urllib.parse import unquote, urlencode

import anyio
from fastapi import APIRouter, HTTPException, Request, Response

from app import __version__
from app.edition import gatekeeper, masking, mcp_ext, store
from app.switchboard import remote
from app.switchboard.client import ApiError
from app.switchboard.server import Mcp, serve_mcp

log = logging.getLogger("praxeumbooks.edition")
router = APIRouter(prefix="/api/mcp", tags=["mcp"], include_in_schema=False)

API_TIMEOUT = 120.0  # one request a tool makes; a big report takes a while
MAX_DOORS = 16  # tokens remembered at once, each with its open sessions
# A tool holds a thread while its own request needs one of the server's worker
# threads. Taken from those same workers, enough calls at once would leave none
# and every request would wait on the others for good. So the calls run on
# threads of their own, this many at a time; the rest wait without a thread.
MAX_CALLS = 8

_doors: OrderedDict = OrderedDict()
_doors_lock = threading.Lock()
_limiter: anyio.CapacityLimiter | None = None


def _through_the_app(request: Request):
    """A transport for the tools. Their requests go through the whole app, its
    sign-in gate first, without leaving this process: there is no address to
    get wrong, and an app that insists on HTTPS does not send them away."""
    app, outer = request.app, request.scope
    ours = [(k, v) for k, v in outer["headers"] if k in (b"host", b"authorization")]
    base = {
        k: outer.get(k)
        for k in ("type", "asgi", "http_version", "scheme", "client", "server", "root_path")
    }

    async def ask(method, path, params, body, headers) -> tuple:
        path, _, query = path.partition("?")
        query = "&".join(q for q in (query, urlencode(params or {}, doseq=True)) if q)
        sent = b"" if body is None else json.dumps(body).encode("utf-8")
        heads = [(k.lower().encode(), str(v).encode()) for k, v in (headers or {}).items()]
        heads += [*ours, (b"accept", b"application/json"), (b"content-length", b"%d" % len(sent))]
        if body is not None:
            heads.append((b"content-type", b"application/json"))
        scope = {
            **base,
            "method": method,
            "path": unquote(path),
            "raw_path": path.encode("utf-8"),
            "query_string": query.encode("utf-8"),
            "headers": heads,
            "state": {},  # never the outer request's
        }
        given, status, answered, parts = False, 500, {}, []

        async def receive():
            nonlocal given
            if given:
                await anyio.sleep_forever()
            given = True
            return {"type": "http.request", "body": sent, "more_body": False}

        async def collect(message):
            nonlocal status, answered
            if message["type"] == "http.response.start":
                status = message["status"]
                for k, v in message.get("headers") or []:
                    k, v = k.decode("latin-1").lower(), v.decode("latin-1")
                    answered[k] = f"{answered[k]}, {v}" if k in answered else v
            elif message["type"] == "http.response.body":
                parts.append(message.get("body") or b"")

        with anyio.fail_after(API_TIMEOUT):
            try:
                await app(scope, receive, collect)
            except Exception:  # what a server logs, after the app's own 500
                log.exception("%s %s failed", method, path)
                status = 500
        raw = b"".join(parts).decode("utf-8", errors="replace")
        try:
            return status, json.loads(raw), answered
        except ValueError:
            return status, raw, answered

    def send(method, path, params, body, headers) -> tuple:
        try:
            return anyio.from_thread.run(ask, method, path, params, body, headers)
        except TimeoutError:
            raise ApiError(0, "PraxeumBooks took too long to answer") from None

    return send


def _door(request: Request, hashed: str, company: str) -> Mcp:
    """The tools and open sessions of one token in one company."""
    key = (hashed, company)
    with _doors_lock:
        found = _doors.pop(key, None)
        if found is None:
            client = mcp_ext.Proposer(
                _through_the_app(request), company=company or None, expect_served=company
            )
            found = Mcp(mcp_ext.make_tools(client), mcp_ext.INSTRUCTIONS["read"])
            # this app's own name, not the vendored server's and its website
            found.server_info.pop("websiteUrl", None)
            found.server_info.update(name="praxeumbooks", version=__version__)
        _doors[key] = found
        while len(_doors) > MAX_DOORS:
            _doors.popitem(last=False)
    return found


class _Headers:
    """The request's headers as serve_mcp reads them."""

    def __init__(self, headers):
        self._headers = headers

    def get(self, name, default=None):
        return self._headers.get(name, default)

    def get_all(self, name):
        return self._headers.getlist(name)


def _token_door(request: Request) -> Mcp:
    principal = getattr(request.state, "token_principal", None)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail="Connect with an API token (Settings, Connections, AI assistant).",
        )
    if not masking.is_ai(principal):
        # Any other token posts by itself and sees tax IDs and bank numbers.
        raise HTTPException(
            status_code=403,
            detail="This API token is not an AI assistant's. Connect the assistant in "
            "PraxeumBooks under Settings, Connections, AI assistant.",
        )
    from app.services import served_companies

    return _door(request, gatekeeper.token_hash(request), served_companies.current_file() or "")


async def _body(request: Request) -> bytes:
    parts, size = [], 0
    async for part in request.stream():
        size += len(part)
        if size > remote.MAX_BODY:
            raise HTTPException(status_code=413, detail="The message is too large.")
        parts.append(part)
    return b"".join(parts)


def _answer(door: Mcp, request: Request, message) -> tuple:
    """On a thread of its own. What the assistant is told follows what its
    connection may do now, not what it could when the session was opened."""
    from app.services import auth

    if auth.restore_under_way():
        raise HTTPException(503, gatekeeper.RESTORING)
    try:
        scope = gatekeeper.scope_of(gatekeeper.token_hash(request), request.state.token_principal)
    except store.NewerThanThisApp as exc:
        raise HTTPException(503, str(exc)) from None
    mcp_ext.SCOPE.set(scope)
    door.instructions = door.stateless.instructions = mcp_ext.INSTRUCTIONS[scope]
    return serve_mcp(door, message, _Headers(request.headers))


async def _serve(door: Mcp, request: Request, message) -> tuple:
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(MAX_CALLS)
    return await anyio.to_thread.run_sync(_answer, door, request, message, limiter=_limiter)


@router.post("")
async def mcp_message(request: Request):
    door = _token_door(request)
    kind = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if kind != "application/json":
        raise HTTPException(status_code=415, detail="Send application/json.")
    try:
        message = json.loads((await _body(request)).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        status, extra = 400, {}
        answer = remote._rpc_error(None, remote.PARSE_ERROR, "Parse error.")
    else:
        status, extra, answer = await _serve(door, request, message)
    headers = {**extra, "Cache-Control": "no-store"}
    if answer is None:
        return Response(status_code=status, headers=headers)
    return Response(
        json.dumps(answer),
        status_code=status,
        headers=headers,
        media_type="application/json",
    )


@router.delete("")
def mcp_end(request: Request):
    door = _token_door(request)
    sid = request.headers.get(remote.SESSION_HEADER)
    if not sid:
        return Response(status_code=400)
    return Response(status_code=200 if door.sessions.close(sid) else 404)
