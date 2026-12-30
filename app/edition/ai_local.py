"""An AI on this computer or on the person's own network (Ollama, LM Studio
and the like): the provider "local", which upstream does not have.

Upstream refuses every address on a private network, rightly, for providers on
the internet. That rule stays as it is. This provider has its own: one address,
chosen by an administrator, looked up once for each request and connected to as
looked up, so that a name cannot mean one thing when it is checked and another
when it is used.

Some of these programs, or a proxy in front of one, ask for a key. It belongs
to the one address it was typed for, and _connect() alone puts it on a request:
no other address, port or provider ever gets it.
"""

import base64
import functools
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx
from PIL import Image

from app.edition import store
from app.services import ai_service, crypto, support_diagnostics

KEY = "local"
LABEL = "AI on this computer or network"
NO_KEY = "no-key-needed"  # what upstream finds where it insists on a key; it is never sent
SECONDS = 300.0  # an answer from an office PC without a graphics card
PAGE_SECONDS = 600.0  # a page there takes four to five minutes, and nobody waits in front of it
MAX_ANSWER = 16 * 1024 * 1024
KNOWN = {11434: "Ollama", 1234: "LM Studio", 8080: "llama.cpp", 1337: "Jan", 4891: "GPT4All"}

_ADDRESS = re.compile(r"(https?)://(\[[0-9a-f:.]+\]|[a-z0-9._-]+)(?::(\d{1,5}))?(?:/v1)?/?")
_LAN = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
# Where a cloud's own computers ask for their passwords, inside fc00::/7.
_METADATA = [ipaddress.ip_network(n) for n in ("fd00:ec2::/32", "fd20:ce::/32")]
# Ollama passes a model with one of these endings on to its own servers.
_CLOUD = re.compile(r"[:-]cloud$", re.I)

HOW = "Give the address only, such as http://localhost:11434."
NOT_THERE = "The AI program did not answer. Start it on its computer, then try again."
FAR = "That address is not on your own network, so it is not used. " + HOW
ON_LAN = "That address is on another computer. Choose \"on my network\" to use it."
OURS = "That is the address of PraxeumBooks itself. The AI program has an address of its own."
SERVER_OFF = "PraxeumBooks runs on a server here, so this means an AI on the server or its network. An administrator turns that on first."
IN_THE_CLOUD = "This model does not run on your computer: the program sends it on to its maker's servers. Choose another model."
ASKS_KEY, BAD_KEY = "This AI wants a key.", "This AI did not accept the key."
ODD_KEY = "That key has a character no key can have, such as a line break. Copy it again."
THINKS = "This model thinks at length before it answers, and that is too slow on this computer. Choose one that does not."
BLIND = "This AI model cannot look at pictures. An administrator can choose another under Settings, Connections, AI."


class BadAddress(ai_service.AIProviderError):
    """An address that is not used, and why, for the person."""

    code = "off"  # as page_ai.Unread has it: nothing goes until this is put right


class TooMuch(httpx.HTTPError):
    """More than any answer should hold."""


@dataclass(frozen=True)
class Address:
    scheme: str
    host: str  # a name, or an IP address without brackets
    port: int
    scope: str  # computer | network

    @property
    def netloc(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == {"http": 80, "https": 443}[self.scheme] else f"{host}:{self.port}"

    @property
    def place(self) -> str:
        """What a key belongs to."""
        return f"{self.scheme}://{self.netloc}"

    @property
    def base(self) -> str:
        return f"{self.place}/v1"


# -- the address rule ----------------------------------------------------------

_own_ports: set = set()


def note_own_port(request) -> None:
    """The port this app really answers on; APP_PORT may say another."""
    server = request.scope.get("server")
    if server and server[1]:
        _own_ports.add(int(server[1]))


def _is_own_port(port: int) -> bool:
    said = os.environ.get("APP_PORT") or "3001"
    return port in _own_ports or str(port) == said.strip()


def on_server() -> bool:
    """Anything but the desktop app: "this computer" is then not the one the
    person sits at."""
    return not support_diagnostics.is_native()


def allowed_here() -> bool:
    return not on_server() or store.setting("ai_local_on_server") == "1"


def parse(url: str, scope: str) -> Address:
    text = (url or "").strip().lower()
    if "@" in text:
        raise BadAddress("Leave the name and password out of the address. " + HOW)
    found = _ADDRESS.fullmatch(text if "://" in text else "http://" + text)
    if not found or len(text) > 300:
        raise BadAddress(HOW)
    scheme, host, port = found.groups()
    port = int(port) if port else {"http": 80, "https": 443}[scheme]
    if not 1 <= port <= 65535:
        raise BadAddress(HOW)
    if host.startswith("["):
        try:
            host = str(ipaddress.IPv6Address(host[1:-1]))
        except ValueError:
            raise BadAddress(HOW) from None
    elif re.fullmatch(r"\d+|0x[0-9a-f]*", host.rsplit(".", 1)[-1]):
        # 2130706433, 0x7f.1 and 127.1 are addresses to a computer and
        # riddles to a person: four plain numbers, or a name
        try:
            host = str(ipaddress.IPv4Address(host))
        except ValueError:
            raise BadAddress("Write the address as four numbers, such as http://192.168.1.20:11434.") from None
    elif ".." in host or host[0] in ".-" or host[-1] in ".-":
        raise BadAddress(HOW)
    return Address(scheme, host, port, "network" if scope == "network" else "computer")


def _look_up(host: str, port: int) -> list:
    if host == "localhost":  # never asked of anyone else
        return ["127.0.0.1", "::1"]
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    try:
        rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise BadAddress(f"There is no computer named {host} here. Check the address.") from None
    return list(dict.fromkeys(r[4][0] for r in rows))


def _is_this_computer(ip) -> bool:
    if ip.is_loopback:
        return True
    try:  # only an address of its own can be taken
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((str(ip), 0))
        return True
    except OSError:
        return False


def resolve(address: Address, allowed: bool | None = None) -> list:
    """The IP addresses to connect to, looked up now. Every one of them is
    allowed, or none is used."""
    if on_server() and not (allowed_here() if allowed is None else allowed):
        raise BadAddress(SERVER_OFF)
    good = []
    for text in _look_up(address.host, address.port):
        try:
            ip = ipaddress.ip_address(text.split("%")[0])
        except ValueError:
            raise BadAddress(HOW) from None
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.version == 6 and ip.is_link_local and address.host != str(ip):
            continue  # a computer's name often has one of these beside its real address
        lan = any(ip in n for n in _LAN if n.version == ip.version) and not any(ip in n for n in _METADATA if n.version == ip.version)
        if not ip.is_loopback and not lan:
            raise BadAddress(FAR)
        if not ip.is_loopback and address.scope != "network":
            raise BadAddress(ON_LAN)
        if _is_own_port(address.port) and _is_this_computer(ip):
            raise BadAddress(OURS)
        good.append(ip)
    if not good:
        raise BadAddress(f"There is no computer named {address.host} here. Check the address.")
    return [str(ip) for ip in sorted(good, key=lambda ip: ip.version)]  # these programs listen on IPv4 first


# -- the address in use --------------------------------------------------------

# (the address, when to give up, the key typed for it) while an administrator
# tries one that may not be saved yet
_trying: ContextVar = ContextVar("edition_ai_local_trying", default=None)


@contextmanager
def _try_out(address: Address, seconds: float, key: str = ""):
    token = _trying.set((address, time.monotonic() + seconds, key))
    try:
        yield
    finally:
        _trying.reset(token)


@contextmanager
def until(end: float):
    """What is asked in here has to be answered by then (time.monotonic)."""
    tried = _trying.get()
    token = _trying.set((address(), min(end, tried[1]) if tried else end, tried[2] if tried else ""))
    try:
        yield
    finally:
        _trying.reset(token)


def address() -> Address | None:
    tried = _trying.get()
    if tried:
        return tried[0]
    url = store.setting("ai_local_url")
    return parse(url, store.setting("ai_local_scope") or "computer") if url else None


# -- the key, for a program that asks for one ----------------------------------

KEY_SETTING = "ai_local_api_key"  # JSON {"for": the address, "key": as crypto keeps it}


def read_key(typed: str | None) -> str:
    """The key without the blanks around it, or BadAddress for one that no
    request could carry."""
    key = (typed or "").strip()
    if not re.fullmatch(r"[\x20-\x7e]{0,4096}", key):
        raise BadAddress(ODD_KEY)
    return key


def keep_key(key: str, here: Address | None, actor: str) -> None:
    """For this address; "" takes it away. What was typed is in no note."""
    with store.write() as c:
        store._set(c, f"set.{KEY_SETTING}", json.dumps({"for": here.place, "key": crypto.encrypt_value(key)}) if key else None)
        store.note(c, "setting", None, actor, key=KEY_SETTING, value=f"saved for {here.place}" if key else "removed")
    _known.clear()  # what a program said of itself without it


def saved_key(here: Address | None) -> str:
    """The key saved for this very address, or ""."""
    try:
        kept = json.loads(store.setting(KEY_SETTING) or "null") or {}
        return crypto.decrypt_value(kept["key"]) if here is not None and kept.get("for") == here.place else ""
    except Exception:
        return ""  # kept under a master key this computer does not have: it is asked for again


def key_for(here: Address | None) -> str:
    """What goes along to this address: the key typed while it is tried, else
    the saved one if it is this address's."""
    tried = _trying.get()
    if tried and tried[2]:
        return tried[2] if here is not None and here.place == tried[0].place else ""
    return saved_key(here)


def is_ours(url: str) -> bool:
    try:
        here = address()
    except BadAddress:
        return False
    return here is not None and url.startswith(here.base + "/")


def where(here: Address | None) -> tuple:
    """(computer | network, the sentence) for the label."""
    loopback = here is None or here.scope == "computer" or here.host == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(here.host).is_loopback
        except ValueError:
            pass
    if not loopback:
        return "network", "Stays on your network"
    return "computer", "Stays on the server" if on_server() else "Stays on this computer"


def in_the_cloud(model: str) -> bool:
    return bool(_CLOUD.search((model or "").strip()))


# -- one request ---------------------------------------------------------------


def fetch(client: httpx.Client, request: httpx.Request, seconds: float) -> httpx.Response:
    """The whole answer, with an end to its size and to its time: httpx starts
    its own clock again with every byte."""
    end, parts, size = time.monotonic() + seconds, [], 0
    answer = client.send(request, stream=True)
    try:
        for part in answer.iter_bytes():
            size += len(part)
            if size > MAX_ANSWER:
                raise TooMuch("too large")
            if time.monotonic() > end:
                raise httpx.ReadTimeout("too slow", request=request)
            parts.append(part)
    finally:
        answer.close()
    kind = {k: v for k, v in answer.headers.items() if k.lower() == "content-type"}
    return httpx.Response(answer.status_code, headers=kind, content=b"".join(parts), request=request)


def send(method: str, url: str, headers: dict | None, body) -> httpx.Response:
    """To the address in use and nowhere else: no proxy from the environment,
    no redirect, and the connection goes to the address that was checked."""
    here, tried = address(), _trying.get()
    seconds = 10.0 if method == "GET" else PAGE_SECONDS if isinstance(body, dict) and _shows_a_picture(body) else SECONDS
    if tried:
        seconds = min(seconds, max(1.0, tried[1] - time.monotonic()))
    ips = resolve(here)
    if method == "POST" and _wants_room(body) and _is_ollama(here):
        answer = _connect(here, ips, "POST", f"{here.scheme}://{here.netloc}/api/chat", headers, to_ollama(body), seconds)
        return from_ollama(answer) if answer.status_code == 200 else answer
    return _connect(here, ips, method, url, headers, body, seconds)


def _connect(here, ips, method, url, headers, body, seconds, connect=5.0, key=None):
    """`key`: None for the one this address has."""
    extensions = {"sni_hostname": here.host} if here.scheme == "https" else {}
    # whatever a caller put there is another company's
    headers = {k: v for k, v in (headers or {}).items() if k.lower() not in ("authorization", "x-api-key", "x-goog-api-key")}
    headers |= {"Host": here.netloc, "User-Agent": "praxeumbooks"}
    if key := key_for(here) if key is None else key:
        headers["Authorization"] = f"Bearer {key}"
    failed = None
    with httpx.Client(timeout=httpx.Timeout(seconds, connect=connect), trust_env=False, follow_redirects=False) as c:
        for ip in ips:
            at = httpx.URL(url).copy_with(host=ip)
            try:
                return fetch(c, c.build_request(method, at, headers=headers, json=body, extensions=extensions), seconds)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failed = exc
    raise failed


# -- pages, and talks with tools -----------------------------------------------
# On a computer with less than 24 GB of graphics memory Ollama gives a request
# 4096 tokens in all, and /v1 has no way to ask for more. A page with its words
# and the answer needs more, and so do the tools of the question box and a chart
# of 300 accounts to choose from. What does not fit, Ollama drops without a
# word, and a model that never saw the page makes one up. So these go to Ollama's own address, which takes the size and
# says when it is short.

CONTEXT = 16384
MANY_WORDS = 3000  # tokens of words that leave no room for an answer in 4096
_known: dict = {}  # what a program said of itself or of a model: (until, answer)


def _remembered(key: tuple, ask):
    until, said = _known.get(key, (0.0, None))
    return said if time.monotonic() < until else _learn(key, ask())


def _learn(key: tuple, said):
    _known[key] = (time.monotonic() + (30 if said is None else 600), said)
    return said


def _shows_a_picture(body) -> bool:
    messages = body.get("messages") if isinstance(body, dict) else None
    return any(isinstance(p, dict) and p.get("type") == "image_url" for m in messages or [] if isinstance(m.get("content"), list) for p in m["content"])


def _wants_room(body) -> bool:
    """A page, a talk with tools, a form to fill in, or many words: the
    category of a purchase is asked for without a page, but with the whole
    chart of accounts, and one that was cut off would never be chosen."""
    if not isinstance(body, dict):
        return False
    if body.get("response_format") or _shows_a_picture(body) or _has_tools(body):
        return True
    said = [m.get("content") for m in body.get("messages") or [] if isinstance(m, dict)]
    texts = [t for c in said for t in ([c] if isinstance(c, str) else [p.get("text") or "" for p in c or [] if isinstance(p, dict)])]
    return sum(map(_tokens, texts)) > MANY_WORDS


def _has_tools(body) -> bool:
    """A talk with tools, its last round included, which may offer none."""
    if not isinstance(body, dict):
        return False
    return bool(body.get("tools")) or any(isinstance(m, dict) and m.get("role") == "tool" for m in body.get("messages") or [])


def _ask_program(here: Address, method: str, path: str, body=None, seconds: float = 5.0) -> dict:
    """One of the program's own addresses, beside /v1. {} when it has none."""
    try:
        answer = _connect(here, resolve(here), method, f"{here.scheme}://{here.netloc}{path}", None, body, seconds, connect=2.0)
        got = answer.json() if answer.status_code == 200 else None
    except (httpx.HTTPError, BadAddress, ValueError, RecursionError):
        return {}
    return got if isinstance(got, dict) else {}


def _is_ollama(here: Address) -> bool:
    return bool(_remembered(("ollama", here.base), lambda: isinstance(_ask_program(here, "GET", "/api/version").get("version"), str) or None))


def _tokens(text: str) -> int:
    """How many tokens a text is, guessed high: three letters of English are
    one, and each letter of another script may be one of its own."""
    plain = len(text.encode("ascii", "ignore"))
    return plain // 3 + len(text) - plain


def to_ollama(body: dict) -> dict:
    """A /v1/chat/completions request (words, pictures, a form, tools) as
    /api/chat takes it."""
    messages, takes, called = [], 0, {}
    tools = body.get("tools") or []
    for m in body["messages"]:
        parts = m["content"] if isinstance(m.get("content"), list) else [{"type": "text", "text": m.get("content") or ""}]
        said = {"role": m["role"], "content": "\n".join(p["text"] for p in parts if p["type"] == "text")}
        if calls := m.get("tool_calls"):
            called |= {c.get("id"): c["function"]["name"] for c in calls}
            said["tool_calls"] = [{"id": c.get("id"), "function": {"name": c["function"]["name"], "arguments": json.loads(c["function"]["arguments"])}} for c in calls]
            takes += _tokens(json.dumps(said["tool_calls"]))
        if m["role"] == "tool":
            said |= {"tool_name": called.get(m.get("tool_call_id"), ""), "tool_call_id": m.get("tool_call_id")}
        shown = [p["image_url"]["url"].split(",", 1)[-1] for p in parts if p["type"] == "image_url"]
        takes += _tokens(said["content"]) + 3600 * len(shown)
        messages.append({**said, "images": shown} if shown else said)
    takes += _tokens(json.dumps(tools)) if tools else 0
    wanted = body.get("max_tokens") or 8192
    # another size makes Ollama load the model again, so a talk keeps the one it
    # began with: ask.py's limits leave this much for each of its answers
    room = min(wanted, 2000 if _has_tools(body) else 6000)
    context = CONTEXT if takes + room <= CONTEXT else 2 * CONTEXT
    out = {
        "model": body["model"],
        "messages": messages,
        "stream": False,
        "truncate": False,  # an error, and not a page left out
        "shift": False,
        "options": {"num_ctx": context, "num_predict": max(1024, min(wanted, context - takes)), "temperature": body.get("temperature", 0)},
    }
    if tools:
        out["tools"] = tools
    form = (body.get("response_format") or {}).get("json_schema")
    return {**out, "format": form["schema"]} if form else out


def from_ollama(answer: httpx.Response) -> httpx.Response:
    """Its answer in the form of /v1."""
    try:
        got = answer.json()
    except (ValueError, RecursionError):
        return answer  # the caller says that it is none
    got = got if isinstance(got, dict) else {}
    message = got.get("message") if isinstance(got.get("message"), dict) else {}
    out = {"role": "assistant", "content": message.get("content")}
    if isinstance(calls := message.get("tool_calls"), list) and calls:
        out["tool_calls"] = calls  # ai_use._tidy looks at each, as at any program's
    said = {
        "choices": [{"index": 0, "message": out, "finish_reason": got.get("done_reason") or "stop"}],
        "usage": {"prompt_tokens": got.get("prompt_eval_count"), "completion_tokens": got.get("eval_count")},
    }
    return httpx.Response(200, content=json.dumps(said).encode("utf-8"), request=answer.request)


def sees(model: str) -> bool | None:
    """Whether this model can look at a picture, as the program says or as it
    has shown. None when that is not known: a model that cannot see answers
    all the same, with a page it made up."""
    try:
        here = address()
    except BadAddress:
        here = None
    return None if here is None else _remembered(("sees", here.base, model), lambda: _says_it_sees(here, model))


def thinks(model: str) -> bool:
    """Whether the program says that this model thinks before it answers.
    Asked when somebody has waited too long already, so not for long."""
    try:
        here = address()
    except BadAddress:
        here = None
    can = here and _ask_program(here, "POST", "/api/show", {"model": model}, seconds=3.0).get("capabilities")  # Ollama
    return isinstance(can, list) and "thinking" in can


def can_see(model: str) -> bool:
    """The same, and proved with the drawn receipt where nobody says."""
    said = sees(model)
    if said is None:
        here = _in_use()
        said = _learn(("sees", here.base, model), _reads_a_picture(model))
    return bool(said)


def _says_it_sees(here: Address, model: str) -> bool | None:
    can = _ask_program(here, "POST", "/api/show", {"model": model}).get("capabilities")  # Ollama
    if isinstance(can, list):
        return "vision" in can
    rows = _ask_program(here, "GET", "/api/v1/models").get("models")  # LM Studio
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        loaded = [i.get("id") for i in row.get("loaded_instances") or [] if isinstance(i, dict)]
        can = row.get("capabilities")
        if model in (row.get("key"), *loaded) and isinstance(can, dict) and isinstance(can.get("vision"), bool):
            return can["vision"]
    return None


# Letters five dots wide and seven high, for the drawn receipt: the Mac build
# has no other way to draw a letter.
_DOTS = {
    "0": "01110100011001110101110011000101110", "1": "00100011000010000100001000010001110",
    "2": "01110100010000100010001000100011111", "3": "11111000100010000010000011000101110",
    "4": "00010001100101010010111110001000010", "5": "11111100001111000001000011000101110",
    "6": "00110010001000011110100011000101110", "7": "11111000010001000100010000100001000",
    "8": "01110100011000101110100011000101110", "9": "01110100011000101111000010001001100",
    "A": "01110100011000111111100011000110001", "E": "11111100001000011110100001000011111",
    "L": "10000100001000010000100001000011111",
    "O": "01110100011000110001100011000101110", "P": "11110100011000111110100001000010000",
    "R": "11110100011000111110101001001010001", "T": "11111001000010000100001000010000100",
    ".": "00000000000000000000000000110001100",
}  # fmt: skip


def _drawn_receipt() -> tuple:
    """(a receipt as a data address, its total). New figures each time: only
    who sees the picture knows them."""
    paper, tape = (secrets.randbelow(80000) + 1000 for _ in range(2))
    rows = [("PAPER", paper), ("TAPE", tape), ("TOTAL", total := paper + tape)]
    small = Image.new("L", (110, 12 * len(rows) + 8), 255)
    for n, (name, cents) in enumerate(rows):
        amount = f"{cents // 100}.{cents % 100:02d}"
        for text, left in ((name, 6), (amount, 104 - 6 * len(amount))):
            for i, letter in enumerate(text):
                for dot, ink in enumerate(_DOTS[letter]):
                    if ink == "1":
                        small.putpixel((left + 6 * i + dot % 5, 6 + 12 * n + dot // 5), 0)
    out = io.BytesIO()
    small.resize((small.width * 8, small.height * 8), Image.Resampling.NEAREST).convert("RGB").save(out, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii"), f"{total // 100}.{total % 100:02d}"


def _reads_a_picture(model: str) -> bool:
    picture, total = _drawn_receipt()
    request = _build_request(KEY, NO_KEY, model, "Answer in one short line, from the picture only.", "")
    request["json"]["messages"][-1]["content"] = [{"type": "text", "text": "What is the total on this receipt?"}, {"type": "image_url", "image_url": {"url": picture}}]
    with ai_service._hardened_client(SECONDS) as c:
        body = c.request(request["method"], request["url"], headers=request["headers"], json=request["json"]).json()
    return total in _amounts(_parse_response(KEY, body))


# -- the provider, for upstream's code -----------------------------------------


def _in_use() -> Address:
    here = address()
    if here is None:
        raise BadAddress("Find your AI program first: Settings, Connections, AI.")
    return here


def _build_request(_key, _api_key, model, system, user, *_args, **_named) -> dict:
    if not model:
        raise ai_service.AIProviderError("Choose a model first: Settings, Connections, AI.")
    if in_the_cloud(model):
        raise ai_service.AIProviderError(IN_THE_CLOUD)
    request = ai_service._openai_style_request(_in_use().base + "/chat/completions", NO_KEY, model, system, user)
    request["headers"].pop("Authorization", None)
    return request


def _build_models_request(*_args, **_named) -> dict:
    return {"method": "GET", "url": _in_use().base + "/models", "headers": {}}


def _check_outbound_url(_key, url) -> str:
    base = _in_use().base + "/"
    if not isinstance(url, str) or not url.startswith(base):
        raise BadAddress(HOW)
    return base + url[len(base) :]


def _parse_response(_key, body) -> str:
    return ai_service.parse_response("custom", body)


def install() -> None:
    if KEY in ai_service.PROVIDERS:
        return
    from app.routes import analytics

    ai_service.PROVIDERS[KEY] = ai_service.ProviderSpec(
        key=KEY,
        label=LABEL,
        wire_format="openai",
        docs_url="",
        free_tier_hint="Free: it runs on your own computer. Choose it under AI, in Settings, Connections.",
    )

    def only_local(name, ours):
        theirs = getattr(ai_service, name)

        @functools.wraps(theirs)
        def either(provider_key, *args, **named):
            return (ours if provider_key == KEY else theirs)(provider_key, *args, **named)

        setattr(ai_service, name, either)

    only_local("build_request", _build_request)
    only_local("build_models_request", _build_models_request)
    only_local("_check_outbound_url", _check_outbound_url)
    only_local("parse_response", _parse_response)

    read_config, list_for = analytics._read_ai_config, analytics._list_models_for

    @functools.wraps(read_config)
    def read_ai_config(db):
        cfg = read_config(db)
        return {**cfg, "api_key": NO_KEY} if cfg.get("provider") == KEY else cfg

    @functools.wraps(list_for)
    def list_models_for(db, overrides):
        wanted = overrides.get("provider")
        if wanted == KEY:
            overrides = {**overrides, "api_key": NO_KEY}
        elif wanted and not (overrides.get("api_key") or "").strip():
            # upstream knows a kept key only for the provider in use, and with
            # an AI of one's own in use that is none
            kept = analytics.get_all_settings(db)
            key = analytics._decrypt_key(kept.get(analytics._AI_API_KEY, "") or "")
            if key and analytics._key_provider(db, kept, key) == wanted:
                overrides = {**overrides, "api_key": key}
        return list_for(db, overrides)

    analytics._read_ai_config, analytics._list_models_for = read_ai_config, list_models_for


# -- finding one, and trying it ------------------------------------------------


def models_in(body) -> list:
    """The ids of a model list that run here and write text."""
    rows = body.get("data") if isinstance(body, dict) else None
    named = [m for m in rows if isinstance(m, dict) and isinstance(m.get("id"), str)] if isinstance(rows, list) else []
    return [m["id"] for m in ai_service.parse_models(KEY, {"data": named}) if not in_the_cloud(m["id"])]


def _here(port: int) -> Address:
    return Address("http", "localhost", port, "computer")


def _ask_port(port: int, key: str) -> dict | None:
    here, shut = _here(port), []

    def get(url):
        try:
            answer = _connect(here, ["127.0.0.1"], "GET", url, None, None, 1.0, connect=1.0, key=key)
            body = answer.json()
        except (httpx.HTTPError, ValueError, RecursionError):
            return None
        if answer.status_code in (401, 403) and isinstance(body, dict):
            shut.append(answer.status_code)  # as these programs say it; a web page on that port does not
        return body if answer.status_code == 200 else None

    body = get(here.base + "/models")
    found = {"name": KNOWN[port], "url": here.place, "models": [], "version": None}
    if shut:
        return {**found, "wants_key": True, "sentence": key_words(bool(key))}
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        return None
    version = get(f"{here.place}/api/version") if port == 11434 else None
    version = version.get("version") if isinstance(version, dict) else None
    return {**found, "models": models_in(body), "version": version[:40] if isinstance(version, str) else None}


def find() -> list:
    """The AI programs running on this computer, at the ports they are known by."""
    if not allowed_here():
        raise BadAddress(SERVER_OFF)
    ports = [p for p in KNOWN if not _is_own_port(p)]
    # the saved key is its own address's; read here, where the company is known
    keys = [saved_key(_here(p)) for p in ports]
    with ThreadPoolExecutor(len(KNOWN)) as pool:
        return [found for found in pool.map(_ask_port, ports, keys) if found]


def look(url: str, scope: str, key: str = "") -> list:
    """The models at an address, whether or not it is the one in use."""
    with _try_out(parse(url, scope), 10.0, read_key(key)):
        return [m["id"] for m in ai_service.list_models(KEY, NO_KEY)]


def key_words(sent: bool) -> str:
    """What a program's 401 or 403 means, on the page where the key is typed."""
    return BAD_KEY if sent else f"{ASKS_KEY} Type it here."


TRIAL_SECONDS = 240.0
PREPARING_SECONDS = 240.0  # beside that: the real instructions and tools are long for a small computer
TESTED = "ai_local_tested"  # JSON, newest first: [{"base", "model", "ask", "prepare", "at"}]
_SHORT = "Answer in one short line, from the text only."
_TOOL = {
    "account_balance": {
        "name": "account_balance",
        "description": "The balance of one account in the books.",
        "parameters": {"type": "object", "properties": {"account": {"type": "string", "description": "The account's name"}}, "required": ["account"]},
    }
}


def _amounts(text: str) -> list:
    return re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))


def _figures_right(ask) -> tuple:
    """(reads an amount, adds three, says what it does not know)."""
    invoice = ask("Invoice 1042 from Harbor Paper, dated March 3. Paper $1,210.00, delivery $74.50, total due $1,284.50.\nWhat is the total due?")
    added = ask("Three bills: $120.25, $310.50 and $44.30.\nWhat do they add up to?")
    unknown = ask('Sales in March were $5,200.00.\nWhat were sales in April? If the text does not say, answer "I do not know".')
    return (
        "1284.50" in _amounts(invoice) or "1284.5" in _amounts(invoice),
        "475.05" in _amounts(added),
        bool(re.search(r"not (?:know|say|given|stated|provided|mentioned)|n['\u2019]t (?:know|say)|unknown", unknown, re.I)),
    )


def _trials() -> list:
    try:
        kept = json.loads(store.setting(TESTED) or "[]")
    except ValueError:
        return []
    return [one for one in kept if isinstance(one, dict)] if isinstance(kept, list) else []


def trial_of(here: Address, model: str) -> dict:
    """What this model showed when it was tried at this address, or {}."""
    return next((one for one in _trials() if (one.get("base"), one.get("model")) == (here.base, model)), {})


def keep_trial(url: str, scope: str, model: str, got: dict, actor: str) -> None:
    """Several, or trying another model would take the one in use its word."""
    base = parse(url, scope).base
    others = [one for one in _trials() if (one.get("base"), one.get("model")) != (base, model)]
    new = {"base": base, "model": model, "ask": got["ask"], "prepare": got["prepare"], "at": store.now()}
    store.save_setting(TESTED, json.dumps([new, *others][:8]), actor)


def test(url: str, model: str, scope: str = "computer", key: str = "") -> dict:
    """Six small tasks with invented figures, through the same way out as every
    other question, and what this model is good enough for: three questions, a
    look-up, an entry with the real tools of the question box, and a drawn
    receipt."""
    from app.edition import ask as box

    here, key = parse(url, scope), read_key(key)
    started, asked, looked_up = time.monotonic(), [0], []

    def ask(question):
        asked[0] += 1
        return ai_service.call_provider(KEY, NO_KEY, model, _SHORT, question)

    def balance(_name, **given):
        looked_up.append(given)
        return {"account": "Checking", "balance": "7316.40"}

    with _try_out(here, TRIAL_SECONDS, key):
        reads, adds, honest = _figures_right(ask)
        try:
            asked[0] += 1
            said = ai_service.call_with_tools(
                KEY, NO_KEY, model, "Look up the balance of the Checking account and tell me the amount.", _TOOL, balance, max_calls=3
            )["final_response"]
        except ai_service.AIProviderError:
            said = ""  # many programs answer a model without tools with an error
        tools = bool(looked_up) and ("7316.40" in _amounts(said) or "7316.4" in _amounts(said))
        too_slow = not tools and time.monotonic() - started >= TRIAL_SECONDS
        thinking = too_slow and thinks(model)
    showed, slow_there = "", False
    if reads and adds and honest and tools:
        with _try_out(here, PREPARING_SECONDS, key):
            asked[0] += 1
            begun = time.monotonic()
            showed = box.shows_it_prepares(model)
            slow_there = showed == "wrong" and time.monotonic() - begun >= PREPARING_SECONDS
            thinking = slow_there and thinks(model)
    with _try_out(here, max(30.0, TRIAL_SECONDS - (time.monotonic() - started)), key):
        pages = False
        if _says_it_sees(here, model) is not False:
            try:
                asked[0] += 1
                pages = _reads_a_picture(model)
            except ai_service.AIProviderError:
                pass  # so does a program whose model takes no picture
        _learn(("sees", here.base, model), pages)
    prepares = showed == "yes"
    seconds = round((time.monotonic() - started) / asked[0], 1)
    insights = reads and honest
    good = {"insights": insights, "ask": insights and adds and tools, "prepare": prepares, "pages": pages}
    if prepares:
        words = "This model is good enough for AI Insights, for questions about your books, and to prepare entries for your Inbox."
    elif good["ask"]:
        words = "This model is good enough for AI Insights and for questions about your books. " + (
            f"To prepare entries it takes too long. {THINKS}" if thinking
            else "It is too slow on this computer to prepare entries." if slow_there
            else f"To prepare entries it needs more room: set its context length to {CONTEXT:,} or more in your AI program, then try it again." if showed == "room"
            else "It got a test invoice wrong, so it does not prepare entries. A larger one may."
        )
    elif insights:
        words = "This model is good enough for AI Insights, but not for questions about your books" + (
            f". {THINKS}" if thinking else ": it is too slow on this computer. Try a smaller one." if too_slow
            else ": it did not look up a figure when asked to." if not tools else ": it added three amounts wrong."
        )
    else:
        words = "This model is not good enough for your books: it " + (
            "read an amount wrong." if not reads else "made up a figure it did not have."
        ) + " Try a larger one."
    words += " It read a receipt from a picture, so it can help with photos and scans." if pages else " It cannot read photos and scans of papers."
    pace = "less than a second" if seconds < 1 else "about a second" if seconds < 1.5 else f"about {round(seconds)} seconds"
    return {**good, "seconds": seconds, "sentence": f"{words} An answer took {pace}."}
