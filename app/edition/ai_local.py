"""An AI on this computer or on the person's own network (Ollama, LM Studio
and the like): the provider "local", which upstream does not have.

Upstream refuses every address on a private network, rightly, for providers on
the internet. That rule stays as it is. This provider has its own: one address,
chosen by an administrator, looked up once for each request and connected to as
looked up, so that a name cannot mean one thing when it is checked and another
when it is used.
"""

import functools
import ipaddress
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx

from app.edition import store
from app.services import ai_service, support_diagnostics

KEY = "local"
LABEL = "AI on this computer or network"
NO_KEY = "no-key-needed"  # what upstream finds where it insists on a key; it is never sent
SECONDS = 300.0  # an answer from an office PC without a graphics card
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


class BadAddress(ai_service.AIProviderError):
    """An address that is not used, and why, for the person."""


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
    def base(self) -> str:
        return f"{self.scheme}://{self.netloc}/v1"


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

# (the address, when to give up) while an administrator tries one not saved yet
_trying: ContextVar = ContextVar("edition_ai_local_trying", default=None)


@contextmanager
def _try_out(address: Address, seconds: float):
    token = _trying.set((address, time.monotonic() + seconds))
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
    seconds = SECONDS if method != "GET" else 10.0
    if tried:
        seconds = min(seconds, max(1.0, tried[1] - time.monotonic()))
    return _connect(here, resolve(here), method, url, headers, body, seconds)


def _connect(here, ips, method, url, headers, body, seconds, connect=5.0):
    extensions = {"sni_hostname": here.host} if here.scheme == "https" else {}
    headers = {**(headers or {}), "Host": here.netloc, "User-Agent": "praxeumbooks"}
    failed = None
    with httpx.Client(timeout=httpx.Timeout(seconds, connect=connect), trust_env=False, follow_redirects=False) as c:
        for ip in ips:
            at = httpx.URL(url).copy_with(host=ip)
            try:
                return fetch(c, c.build_request(method, at, headers=headers, json=body, extensions=extensions), seconds)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failed = exc
    raise failed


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


def _ask_port(port: int) -> dict | None:
    here = Address("http", "127.0.0.1", port, "computer")

    def get(url):
        try:
            answer = _connect(here, ["127.0.0.1"], "GET", url, None, None, 1.0, connect=1.0)
            return answer.json() if answer.status_code == 200 else None
        except (httpx.HTTPError, ValueError, RecursionError):
            return None

    body = get(here.base + "/models")
    if not isinstance(body, dict) or not isinstance(body.get("data"), list):
        return None
    version = get(f"http://{here.netloc}/api/version") if port == 11434 else None
    version = version.get("version") if isinstance(version, dict) else None
    return {
        "name": KNOWN[port],
        "url": f"http://localhost:{port}",
        "models": models_in(body),
        "version": version[:40] if isinstance(version, str) else None,
    }


def find() -> list:
    """The AI programs running on this computer, at the ports they are known by."""
    if not allowed_here():
        raise BadAddress(SERVER_OFF)
    ports = [p for p in KNOWN if not _is_own_port(p)]
    with ThreadPoolExecutor(len(KNOWN)) as pool:
        return [found for found in pool.map(_ask_port, ports) if found]


def look(url: str, scope: str) -> list:
    """The models at an address, whether or not it is the one in use."""
    with _try_out(parse(url, scope), 10.0):
        return [m["id"] for m in ai_service.list_models(KEY, NO_KEY)]


TRIAL_SECONDS = 240.0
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


def test(url: str, model: str, scope: str = "computer") -> dict:
    """Four small questions with invented figures, through the same way out as
    every other question, and what this model is good enough for."""
    here = parse(url, scope)
    started, asked, looked_up = time.monotonic(), [0], []

    def ask(question):
        asked[0] += 1
        return ai_service.call_provider(KEY, NO_KEY, model, _SHORT, question)

    def balance(_name, **given):
        looked_up.append(given)
        return {"account": "Checking", "balance": "7316.40"}

    with _try_out(here, TRIAL_SECONDS):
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
    seconds = round((time.monotonic() - started) / asked[0], 1)
    insights = reads and honest
    good = {"insights": insights, "ask": insights and adds and tools}
    if good["ask"]:
        words = "This model is good enough for AI Insights and for questions about your books."
    elif insights:
        words = "This model is good enough for AI Insights, but not for questions about your books: it " + (
            "is too slow on this computer. Try a smaller one." if too_slow
            else "did not look up a figure when asked to." if not tools else "added three amounts wrong."
        )
    else:
        words = "This model is not good enough for your books: it " + (
            "read an amount wrong." if not reads else "made up a figure it did not have."
        ) + " Try a larger one."
    pace = "less than a second" if seconds < 1 else "about a second" if seconds < 1.5 else f"about {round(seconds)} seconds"
    return {**good, "seconds": seconds, "sentence": f"{words} An answer took {pace}."}
