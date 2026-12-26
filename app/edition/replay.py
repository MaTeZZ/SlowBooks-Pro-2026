"""An approved step, sent through the whole app as the person who approved it.

In the same process, the way upstream prints its own sheets
(app/routes/print_tokens.py): the sign-in, the role, the closing date,
validation and the change log all apply, and there is no address to get wrong.
"""

import asyncio
import hashlib
import json
from http.cookies import SimpleCookie

from app.edition.layer import SCOPE_KEY

TIMEOUT = 120.0
_FORWARD = {b"host", b"user-agent", b"accept-language", b"x-company-id"}
CLOSING_PASSWORD = b"x-closing-date-password"
_NEVER = ("/api/edition", "/api/mcp", "/api/auth", "/api/tokens", "/api/users")
_running: dict = {}  # {task: its save id}


class Answer:
    def __init__(self, status: int, headers: list, body: bytes):
        self.status, self.body = status, body
        self.headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in headers}
        self.cookies = [v for k, v in headers if k.lower() == b"set-cookie"]
        try:
            self.json = json.loads(body) if body else None
        except ValueError:
            self.json = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def sentence(self) -> str:
        """Why it was refused, in the app's own words."""
        detail = self.json.get("detail") if isinstance(self.json, dict) else None
        if isinstance(detail, dict):
            detail = detail.get("message")
        if isinstance(detail, list):
            detail = " ".join(str(d.get("message") or d.get("msg") or "") for d in detail if isinstance(d, dict))
        return str(detail or f"PraxeumBooks could not do this (HTTP {self.status}).")


class Jar:
    """The approver's cookies, kept fresh from one step to the next: a long
    batch must not run into the idle limit it keeps pushing back."""

    def __init__(self, request):
        # by hand: SimpleCookie gives up on the whole header at one odd cookie,
        # and every program on this computer shares 127.0.0.1's
        pairs = (part.strip().partition("=") for part in (request.headers.get("cookie") or "").split(";"))
        self._cookie = {name: value for name, _, value in pairs if name}

    def take(self, answer: Answer) -> None:
        for raw in answer.cookies:
            for name, one in SimpleCookie(raw.decode("latin-1")).items():
                self._cookie[name] = one.coded_value

    def header(self) -> bytes:
        return "; ".join(f"{k}={v}" for k, v in self._cookie.items()).encode("latin-1")


def running(save_id: str) -> bool:
    """Whether the app is still at work on this step."""
    return save_id in _running.values()


def _body(value) -> tuple[bytes, bytes]:
    """(the body, its type): JSON, or a form with one file in it for the app's
    upload routes, {"_file": {"name", "text"}, other fields ...}. The edge
    between the parts comes from the content, so a step is always the same bytes."""
    if value is None:
        return b"", b""
    if not (isinstance(value, dict) and "_file" in value):
        return json.dumps(value).encode("utf-8"), b"application/json"
    edge = hashlib.sha256(json.dumps(value, sort_keys=True).encode("utf-8")).hexdigest()[:40]
    file = value["_file"]
    parts = [f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="{file["name"]}"\r\nContent-Type: text/csv\r\n\r\n{file["text"]}\r\n']
    parts += [f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{json.dumps(v)}\r\n' for k, v in value.items() if k != "_file"]
    return "".join([*parts, f"--{edge}--\r\n"]).encode("utf-8"), f"multipart/form-data; boundary={edge}".encode()


async def send(request, step: dict, mark: dict, jar: Jar, on_answer, closing_password: bool = False):
    """The answer, or None when it took too long. `on_answer(answer)` is
    awaited whatever happens to the person's own request: a browser closed in
    the middle, or a wait given up, must not lose what the books did."""
    path = step["path"]
    if path.startswith(_NEVER):
        raise ValueError(path)
    body, kind = _body(step["body"])
    outer = request.scope
    keep = _FORWARD | ({CLOSING_PASSWORD} if closing_password else set())
    headers = [(k, v) for k, v in outer["headers"] if k in keep]
    headers += [
        (b"cookie", jar.header()),
        (b"content-length", str(len(body)).encode()),
        # payments keep one entry for one key, whatever happens in between
        (b"idempotency-key", f"inbox-{mark['save_id']}".encode()),
    ]
    if body:
        headers.append((b"content-type", kind))
    from urllib.parse import quote, urlencode

    scope = {k: outer.get(k) for k in ("asgi", "http_version", "scheme", "client", "server")}
    scope |= {
        "type": "http",
        "root_path": outer.get("root_path", ""),
        "method": step["method"],
        "path": path,
        "raw_path": quote(path).encode("ascii"),
        "query_string": urlencode([tuple(q) for q in step["query"] or []]).encode("ascii"),
        "headers": headers,
        "state": {},  # never the outer request's
        SCOPE_KEY: mark,
    }

    async def run():
        given, status, heads, parts = False, 500, [], []

        async def receive():
            nonlocal given
            if not given:
                given = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()  # nobody hangs up on an approved step

        async def collect(message):
            nonlocal status, heads
            if message["type"] == "http.response.start":
                status, heads = message["status"], list(message.get("headers") or [])
            elif message["type"] == "http.response.body":
                parts.append(message.get("body") or b"")

        try:
            await request.app(scope, receive, collect)
        except Exception:  # the app has answered 500 and logged it
            status = 500
        answer = Answer(status, heads, b"".join(parts))
        await on_answer(answer)
        return answer

    task = asyncio.create_task(run())
    _running[task] = mark["save_id"]
    task.add_done_callback(lambda done: _running.pop(done, None))
    try:
        answer = await asyncio.wait_for(asyncio.shield(task), TIMEOUT)
    except asyncio.TimeoutError:
        return None
    jar.take(answer)
    return answer
