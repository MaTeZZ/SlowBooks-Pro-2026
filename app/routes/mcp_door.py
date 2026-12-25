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
# here, and only a token is let in: a signed-in browser is not. The door opens
# nothing by itself. Each tool sends its own request back to this app with
# the same token, so the token's role, the closing date, validation and the
# audit log ("token:<label>") all apply, as to any other program.
#
# The tools and the protocol are app/switchboard's (Apache-2.0, standard
# library only), without its relay.
# ============================================================================

import hashlib
import json
import re
import threading
from collections import OrderedDict

import anyio
from fastapi import APIRouter, HTTPException, Request, Response

from app import __version__
from app.switchboard import remote
from app.switchboard.client import ApiClient, urllib_transport
from app.switchboard.config import Config
from app.switchboard.server import INSTRUCTIONS, Mcp, build_registry, serve_mcp

router = APIRouter(prefix="/api/mcp", tags=["mcp"], include_in_schema=False)

API_TIMEOUT = 120.0  # one request a tool makes; a big report takes a while
MAX_DOORS = 16  # tokens remembered at once, each with its open sessions
# A tool holds a thread while its own request needs one of the server's worker
# threads. Taken from those same workers, enough calls at once would leave none
# and every request would wait on the others for good. So the calls run on
# threads of their own, this many at a time; the rest wait without a thread.
MAX_CALLS = 8

HIDDEN = "[hidden from AI]"
HIDDEN_SENT = (
    f"A value reading {HIDDEN} is a tax ID or bank number this connection does "
    "not see. Leave that field out, and it stays as it is. Nothing was changed."
)
# Never shown to an AI, whatever the token's role. `account_number` alone is
# the chart of accounts' own number (1000 Checking), so it counts as a bank's
# only beside a routing number or when it is as long as one.
_SECRET_FIELD = re.compile(
    r"(^|_)(ssn|itin|ein|tax_id|routing_number|fractional_routing|iban)(_|$)", re.I
)
_BANK_NUMBER = re.compile(r"^\s*\d[\d -]{6,}\d\s*$")
_IN_TEXT = re.compile(r"(?<![\d-])(?:\d{3}-\d{2}-\d{4}|\d{2}-\d{7})(?![\d-])")

_doors: OrderedDict = OrderedDict()
_doors_lock = threading.Lock()
_limiter: anyio.CapacityLimiter | None = None


def hide(value, key: str = "", beside_routing: bool = False):
    """The app's answer with tax IDs and bank numbers taken out."""
    if isinstance(value, dict):
        routing = any("routing_number" in str(k).lower() for k in value)
        return {k: hide(v, str(k), routing) for k, v in value.items()}
    if isinstance(value, list):
        return [hide(v, key, beside_routing) for v in value]
    if isinstance(value, bool) or value in (None, ""):
        return value
    if _SECRET_FIELD.search(key):
        return HIDDEN
    if "account_number" in key.lower() and (
        beside_routing or _BANK_NUMBER.match(str(value))
    ):
        return HIDDEN
    return _IN_TEXT.sub(HIDDEN, value) if isinstance(value, str) else value


def _hiding(send):
    """A transport whose answers hide those numbers, and which never sends
    the stand-in back: it would overwrite the real one."""

    def transport(method, path, params, body, headers):
        if body is not None and HIDDEN in json.dumps(body, default=str):
            return 400, {"detail": HIDDEN_SENT}, None
        answer = send(method, path, params, body, headers)
        return (answer[0], hide(answer[1]), *answer[2:])

    return transport


def _asks_first(registry):
    """Every tool that can change the books is marked so Claude Code asks the
    person each time, whatever its permission mode. (Only Claude Code reads
    the mark; the token's role is the rule that holds for every program.)"""
    plain = registry.definitions

    def definitions():
        found = plain()
        for tool in found:
            if not tool["annotations"].get("readOnlyHint"):
                tool["_meta"] = {"anthropic/requiresUserInteraction": True}
        return found

    registry.definitions = definitions
    return registry


def _door(token: str, company: str) -> Mcp:
    """The tools and open sessions of one token in one company."""
    from app.services.switchboard_link import _app_base_url

    base = _app_base_url()
    key = (hashlib.sha256(token.encode("utf-8")).hexdigest(), company, base)
    with _doors_lock:
        found = _doors.pop(key, None)
        if found is None:
            client = ApiClient(
                _hiding(urllib_transport(Config(base, token, API_TIMEOUT))),
                company=company or None,
                expect_served=company,
            )
            found = Mcp(_asks_first(build_registry(client)), INSTRUCTIONS)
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
    if getattr(request.state, "token_principal", None) is None:
        raise HTTPException(
            status_code=401,
            detail="Connect with an API token (Settings, Connections, AI assistant).",
        )
    from app.services import served_companies

    token = (request.headers.get("authorization") or "")[7:].strip()
    return _door(token, served_companies.current_file() or "")


async def _body(request: Request) -> bytes:
    parts, size = [], 0
    async for part in request.stream():
        size += len(part)
        if size > remote.MAX_BODY:
            raise HTTPException(status_code=413, detail="The message is too large.")
        parts.append(part)
    return b"".join(parts)


async def _serve(door: Mcp, message, headers) -> tuple:
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(MAX_CALLS)
    return await anyio.to_thread.run_sync(
        serve_mcp, door, message, headers, limiter=_limiter
    )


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
        status, extra, answer = await _serve(door, message, _Headers(request.headers))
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
