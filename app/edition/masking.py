"""Tax IDs and bank numbers never reach an AI connection.

An AI connection is an API token a person made for an assistant. Whatever it
asks for, by /api/mcp or by the API itself, its answer passes through here:

  * JSON goes out with those numbers replaced by HIDDEN;
  * anything else (a PDF, a spreadsheet, a backup) is refused: such a file
    cannot be checked, and a backup is the whole company;
  * an answer that cannot be read, or is too large to, is refused.

People signed in and ordinary integration tokens are not affected.
"""

import json
import re

from app.services.api_token_service import AI_TOKEN_PREFIX, is_ai_label

HIDDEN = "[hidden from AI]"
HIDDEN_SENT = (
    f"A value reading {HIDDEN} is a tax ID or bank number this connection does "
    "not see. Leave that field out, and it stays as it is. Nothing was changed."
)
NOT_FOR_AI = (
    "An AI connection reads the books as data, not as files. Ask the person to "
    "open this one in PraxeumBooks."
)
UNREADABLE = "This answer could not be checked for tax IDs and bank numbers, so it was not sent."
MAX_ANSWER = 32 * 1024 * 1024
# What every AI connection's token is called; a person can add to it.
AI_LABEL = AI_TOKEN_PREFIX

# Never shown to an AI, whatever the token's role. `account_number` alone is
# the chart of accounts' own number (1000 Checking), so it counts as a bank's
# only beside a routing number or when it is as long as one.
_SECRET_FIELD = re.compile(
    r"(^|_)(ssn|itin|ein|tax_id|routing_number|fractional_routing|iban)(_|$)", re.I
)
_BANK_NUMBER = re.compile(r"^\s*\d[\d -]{6,}\d\s*$")
_IN_TEXT = re.compile(r"(?<![\d-])(?:\d{3}-\d{2}-\d{4}|\d{2}-\d{7})(?![\d-])")
# In a sentence, a run of digits counts when the words before it say what it is.
_NAMED_IN_TEXT = re.compile(
    r"(\b(?:ssn|social security|itin|ein|tin|tax\s?id|taxpayer id|routing|aba|iban|"
    r"(?:account|acct)\.?\s*(?:number|num|no|\#))(?![a-z])[^\d\n]{0,20})"
    r"(?:\d[ -]?){7,16}\d",
    re.I,
)
# A row of a change list names its field beside the value: {"field": "ssn", "new": "..."},
# and so does an Inbox card's: {"key": "1.body.tax_id", ...}, {"label": "Tax ID", "value": "..."}
_NAMES_A_FIELD = ("field", "field_name", "key", "name", "column", "label")


def is_ai(principal) -> bool:
    """Whether a request's token (request.state.token_principal) is an AI's."""
    return bool(principal) and is_ai_label(principal.get("label"))


def hide(value, key: str = "", beside_routing: bool = False):
    """The app's answer with tax IDs and bank numbers taken out."""
    if isinstance(value, dict):
        routing = any("routing_number" in str(k).lower() for k in value)
        about = next((str(value[k]) for k in _NAMES_A_FIELD if isinstance(value.get(k), str)), "")
        about = about.rsplit(".", 1)[-1]
        if "label" in value and "value" in value:
            about = about.replace(" ", "_")
        if _SECRET_FIELD.search(about) and " " not in about:
            return {
                k: HIDDEN if isinstance(v, str) and k not in _NAMES_A_FIELD and re.search(r"\d{4}", v)
                else hide(v, str(k))
                for k, v in value.items()
            }
        bank = "account_number" in about.lower()
        return {k: hide(v, about if bank and k not in _NAMES_A_FIELD else str(k), routing) for k, v in value.items()}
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
    if not isinstance(value, str):
        return value
    return _NAMED_IN_TEXT.sub(rf"\g<1>{HIDDEN}", _IN_TEXT.sub(HIDDEN, value))


def _refusal(status: int, detail: str) -> tuple[int, list, bytes]:
    body = json.dumps({"detail": detail}).encode()
    return status, [(b"content-type", b"application/json")], body


def _checked(status: int, headers: list, body: bytes) -> tuple[int, list, bytes]:
    """One whole answer, as an AI connection may have it."""
    kind = dict(headers).get(b"content-type", b"").split(b";")[0].strip().lower()
    if not body:
        return status, headers, body
    if kind != b"application/json":
        # an error page's wording says nothing the refusal does not
        return _refusal(403 if status < 400 else status, NOT_FOR_AI)
    try:
        clean = json.dumps(hide(json.loads(body)), ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        return _refusal(500, UNREADABLE)
    return status, headers, clean


class HideFromAI:
    """Pure ASGI, innermost: inside the gate, which has said whose request it
    is, and inside gzip, so the answer is still plain."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        principal = (scope.get("state") or {}).get("token_principal")
        # The AI door's own answers are made of answers that came through here.
        if (
            scope["type"] != "http"
            or not is_ai(principal)
            or scope.get("path") == "/api/mcp"
        ):
            return await self.app(scope, receive, send)
        start, parts, size = None, [], 0

        async def hold(message):
            nonlocal start, size
            if message["type"] == "http.response.start":
                start = message
            elif message["type"] == "http.response.body":
                size += len(message.get("body") or b"")
                if size <= MAX_ANSWER:
                    parts.append(message.get("body") or b"")
                else:
                    parts.clear()

        await self.app(scope, receive, hold)
        if start is None:
            return
        raw = [(k.lower(), v) for k, v in start.get("headers") or []]
        if size > MAX_ANSWER:
            status, headers, body = _refusal(413, "That answer is too large. Ask for less.")
        else:
            status, headers, body = _checked(start["status"], raw, b"".join(parts))
        gone = (b"content-length", b"etag", b"content-disposition")
        headers = [(k, v) for k, v in headers if k not in gone]
        if scope.get("method") != "HEAD":
            headers.append((b"content-length", str(len(body)).encode()))
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
