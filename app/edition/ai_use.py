"""The one way out: every request the app makes to an AI passes here.

Upstream makes each of its AI requests with a client from
ai_service._hardened_client. install() puts our own there, around upstream's:
it asks whether the request may go, sends it, counts what it used, and turns
whatever comes back into an answer upstream's code can read or one sentence
for the person.
"""

import ast
import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import database
from app.edition import ai_local, store
from app.models.api_tokens import ApiToken
from app.services import ai_service
from app.services import api_token_service as tokens

log = logging.getLogger("praxeumbooks.edition")

MONTH_LIMIT = Decimal(25)  # dollars, until an administrator chooses
_PRICES = Path(__file__).resolve().parents[1] / "static" / "edition" / "ai_prices.json"
_MILLION = Decimal(1_000_000)
# what may follow a listed name and still be that model: a date or "latest"
_MAKERS = {"anthropic": "anthropic", "openai": "openai", "google": "gemini", "x-ai": "grok"}
_SMALL = re.compile(r"(^|-)(mini|nano|lite)(-|$)")
_SAME_MODEL = re.compile(r"(?:-latest|-\d{3}|-\d{8}|-\d{4}-\d{2}-\d{2})?")
_WHERE = "Settings, Connections, AI"

OFF = f"AI is turned off. An administrator can turn it on under {_WHERE}."
RESTORED = f"The books were restored from a backup, so AI is turned off. An administrator can turn it on again under {_WHERE}."
NO_CONSENT = (
    "These are a client's books, and the client has not agreed to an outside AI yet. "
    f"An administrator notes it under {_WHERE}."
)


def _sentence(words: str, code: str = "lost", status: int | None = None) -> ai_service.AIProviderError:
    """`code` is for who asks for a page (page_ai.Unread says what they mean)."""
    out = ai_service.AIProviderError(words)
    out.code, out.status = code, status
    return out


# -- may it go -----------------------------------------------------------------


def _choices() -> dict:
    return store.settings("ai_off", "ai_books", "ai_consent", "ai_month_limit", "ai_restored", "ai_pages", "ai_assistant_photos")


def limit_of(text: str | None) -> Decimal:
    try:
        return MONTH_LIMIT if text in (None, "") else Decimal(text)
    except InvalidOperation:
        return MONTH_LIMIT


def _shut(chosen: dict) -> str | None:
    """Why nothing may go to an outside AI, whatever it costs."""
    if chosen["ai_off"] == "1":
        return OFF
    if chosen["ai_books"] == "client" and not chosen["ai_consent"]:
        return NO_CONSENT
    return None


def shut() -> str | None:
    """OFF, NO_CONSENT or None: whether an outside AI is let in at all."""
    return _shut(_choices())


def closed_to_assistants() -> str | None:
    """Why an AI assistant's connection (Claude Code) is refused, or None."""
    why = shut()
    if why == OFF:
        return "The person has turned off all AI in PraxeumBooks. Tell them: the switch is under " + _WHERE + "."
    return why


def closed_to_ours() -> str | None:
    """The same for the AI chosen here, behind the question box. One of the
    person's own needs no client's yes: nothing leaves for another company."""
    from app.routes import analytics

    db = database.SessionLocal()
    try:
        provider = analytics._read_ai_config(db)["provider"]
    finally:
        db.close()
    why = shut()
    return None if why == NO_CONSENT and provider == ai_local.KEY else why


def _over(limit: Decimal, spent: Decimal, guessed: bool = False) -> str | None:
    if limit == 0:
        return f"The monthly limit for AI is $0, so nothing is sent to a paid AI. An administrator can change it under {_WHERE}."
    if spent >= limit:
        said = "By PraxeumBooks' estimate, AI has" if guessed else "AI has"
        return f"{said} reached this month's limit of ${limit:,.2f}. An administrator can raise it under {_WHERE}."
    return None


def _may_go(provider: str, free: bool) -> None:
    chosen = _choices()
    if provider == ai_local.KEY:
        why = OFF if chosen["ai_off"] == "1" else None
    else:
        why = _shut(chosen)
        if why is None and not free:
            # Asked at the same moment, a few can pass a limit nearly reached:
            # each costs cents, and a lock here would make people wait.
            total, _, guessed = spent()
            why = _over(limit_of(chosen["ai_month_limit"]), total, guessed)
    if why:
        raise _sentence(why, "off")


# -- what it costs -------------------------------------------------------------


@lru_cache
def prices() -> dict:
    return json.loads(_PRICES.read_text(encoding="utf-8"))


def _bare(model: str) -> str:
    """A model's name as gateways and makers both write it: claude-sonnet-5.6
    is claude-sonnet-5-6, and ":free" is the gateway's own word."""
    return (model or "").lower().split(":", 1)[0].replace(".", "-")


def price(provider: str, model: str) -> tuple:
    """(dollars in, dollars out, known) per million tokens."""
    known = prices()["providers"]
    maker, _, name = _bare(model).rpartition("/")
    # a gateway passes other makers' models on, under their names
    among = [known[provider]] if provider in known else list(known.values())
    for one in among:
        for listed, p in one["models"].items():
            if name.startswith(_bare(listed)) and _SAME_MODEL.fullmatch(name[len(listed) :]):
                return Decimal(p["in"]), Decimal(p["out"]), True
    if provider in known:
        one = known[provider]
    else:
        one = known.get(_MAKERS.get(maker.rsplit("/", 1)[-1]), {"unknown": prices()["gateway"]})
    p = one.get("unknown_small") if _SMALL.search(name) else None
    p = p or one["unknown"]
    return Decimal(p["in"]), Decimal(p["out"]), False


def page_cost(provider: str, model: str) -> str:
    """About what one page costs, in words, before any is sent: the picture,
    2,700 tokens of words beside it, and 1,300 of thinking and answer."""
    if provider not in ai_service.PROVIDERS or not model:
        return ""
    if provider == ai_local.KEY:
        return "It costs nothing: the AI is your own."
    picture = {"anthropic": 3250, "gemini": 1120}.get(provider, 4250)
    dear_in, dear_out, known = price(provider, model)
    cents = ((picture + 2700) * dear_in + 1300 * dear_out) / _MILLION * 100
    said = "less than a cent" if cents < 1 else "about a cent" if cents < Decimal("1.5") else f"about {cents:.0f} cents"
    return f"A page costs {said}." if known else f"A page costs at most {said}, by PraxeumBooks' estimate."


def _month() -> str:
    return date.today().isoformat()[:7]


def spent() -> tuple:
    """(dollars this month, requests, estimated high) to outside AI."""
    t = store.ai_spend
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(t).where(t.c.month == _month(), t.c.provider != ai_local.KEY)).all()
    total, requests, guessed = Decimal(0), 0, False
    for r in rows:
        dear_in, dear_out, known = price(r.provider, r.model)
        total += (r.tokens_in * dear_in + r.tokens_out * dear_out) / _MILLION
        requests += r.requests
        guessed = guessed or not known or r.unknown > 0
    return total, requests, guessed


def _count(value) -> int:
    return int(min(value, 10**9)) if isinstance(value, (int, float)) and value is not True and value > 0 else 0


def usage(body) -> tuple | None:
    """(tokens in, tokens out) as the answer gives them, or None."""
    if not isinstance(body, dict):
        return None
    u = body.get("usage")
    if isinstance(u, dict):
        into = sum(_count(u.get(k)) for k in ("prompt_tokens", "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        out = sum(_count(u.get(k)) for k in ("completion_tokens", "output_tokens"))
        # xAI's thinking is in the total and not in completion_tokens
        got = into, max(out, _count(u.get("total_tokens")) - into)
    elif isinstance(u := body.get("usageMetadata"), dict):
        got = _count(u.get("promptTokenCount")), _count(u.get("candidatesTokenCount")) + _count(u.get("thoughtsTokenCount"))
    else:
        return None
    return got if any(got) else None  # a gateway that does not count says 0 and 0


def _note(provider: str, model: str, used: tuple | None, sent: int, received: int) -> None:
    """Counted as it happens. The answer is paid for by now: when it cannot be
    written down, the person still gets it, and the log says so. What it does
    not count, or says is 0, is guessed from the characters."""
    t, said = store.ai_spend, used or (0, 0)
    unknown = 0 in said
    used = said[0] or sent // 4 + 1, said[1] or received // 4
    key = {"month": _month(), "provider": provider[:30], "model": (model or "?")[:120]}
    add = {"tokens_in": used[0], "tokens_out": used[1], "requests": 1, "unknown": int(unknown)}
    try:
        for _ in range(2):
            try:
                with store.write() as c:
                    row = sa.and_(*(t.c[k] == v for k, v in key.items()))
                    more = {k: t.c[k] + v for k, v in add.items()}
                    if c.execute(sa.update(t).where(row).values(**more)).rowcount == 0:
                        c.execute(sa.insert(t).values(**key, **add))
                return
            except IntegrityError:  # another request made the month's row first
                continue
    except (SQLAlchemyError, store.NewerThanThisApp):
        pass
    log.warning("An AI request could not be added to this month's count")


# -- sending -------------------------------------------------------------------


def _whose(url: str) -> tuple:
    """(provider, what to call it)"""
    if ai_local.is_ours(url):
        return ai_local.KEY, "The AI program"
    for key, prefix in ai_service._PROVIDER_URL_PREFIXES.items():
        if url.startswith(prefix):
            return key, ai_service.PROVIDERS[key].label
    return "custom", urlsplit(url).hostname or "The AI"  # upstream has checked it


def _model_in(url: str, body) -> str:
    if isinstance(body, dict) and isinstance(body.get("model"), str):
        return body["model"]
    found = re.search(r"/models/([^/:?]+):", url)  # Gemini's is in the address
    return found.group(1) if found else ""


def _room(body) -> int:
    """The most tokens the answer may have, as the request allows it."""
    given = body if isinstance(body, dict) else {}
    inner = given.get("generationConfig")
    most = [given.get("max_completion_tokens"), given.get("max_tokens"), inner.get("maxOutputTokens") if isinstance(inner, dict) else None]
    return max(map(_count, most))


def _with_real_json(body):
    """Upstream hands a tool call back with its arguments as Python writes
    them, {'a': 1}. Ollama refuses that; JSON it takes, as they all do."""
    for message in body.get("messages") or [] if isinstance(body, dict) else []:
        for call in (message.get("tool_calls") or []) if isinstance(message, dict) else []:
            given = call["function"]["arguments"]
            try:
                json.loads(given)
            except ValueError:
                try:
                    call["function"]["arguments"] = json.dumps(ast.literal_eval(given))
                except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
                    call["function"]["arguments"] = "{}"
    return body


class Client:
    """In the place of upstream's client. It has request() and nothing else to
    send with, so that a new way of sending does not go around the count."""

    def __init__(self, theirs: httpx.Client, seconds: float):
        self._theirs, self._seconds = theirs, seconds
        self._transport = theirs._transport  # upstream's test looks here for the certificates it trusts

    def __enter__(self):
        self._theirs.__enter__()
        return self

    def __exit__(self, *exc):
        self._theirs.__exit__(*exc)

    def close(self):
        self._theirs.close()

    def request(self, method: str, url: str, *, headers=None, json=None) -> httpx.Response:
        provider, name = _whose(url)
        listing = method == "GET"  # a list of models: free, and nothing of the books in it
        _may_go(provider, free=listing)
        model, body = _model_in(url, json), _with_real_json(json)
        asked = _weight(body)
        try:
            if provider == ai_local.KEY:
                answer = ai_local.send(method, url, headers, body)
            else:
                answer = ai_local.fetch(self._theirs, self._theirs.build_request(method, url, headers=headers, json=body), self._seconds)
        except httpx.HTTPError as exc:
            if not listing and not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                # it was sent, and is paid for: all the room may be used up
                _note(provider, model, None, asked, 0 if provider == ai_local.KEY else 4 * _room(body))
            not_there = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
            raise _sentence(_no_answer(provider, name, exc, model), "busy" if not_there else "lost") from None
        except (httpx.InvalidURL, UnicodeError, ValueError):
            # a key or a model name with a character no address or header takes
            raise _sentence(f"The key or the model name has a character that cannot be sent. Enter it again under {_WHERE}.", "off") from None
        if not 200 <= answer.status_code < 300:
            status = answer.status_code
            again = status in (402, 408, 409, 425, 429) or status >= 500
            key = ai_local.key_for(ai_local.address()) if provider == ai_local.KEY else ""
            raise _sentence(_said_no(provider, name, model, answer, [*_secrets(url, headers), *([key] if key else [])]), "busy" if again else "off", status)
        try:
            got = answer.json()
        except (ValueError, RecursionError):
            got = None
        if not listing:
            _note(provider, model, usage(got), asked, len(answer.content))
        if not isinstance(got, dict):
            raise _sentence(f"{name} sent something that is not an answer. Check the address under {_WHERE}." if provider in ("custom", ai_local.KEY) else f"{name} sent something that is not an answer. Try again.")
        if listing:
            got = _listed(provider, name, got)
        else:
            _tidy(got)
            _must_answer(provider, name, got)
        # half a character, or a number that is none, would stop the page later
        clean = _dumped(got).encode("utf-8", "replace")
        return httpx.Response(answer.status_code, content=clean, request=answer.request)


_PICTURE = re.compile(r"data:image/\w+;base64,[A-Za-z0-9+/]+={0,2}|[A-Za-z0-9+/]{8000,}={0,2}")
_PICTURE_WEIGHS = 4 * 5000  # characters: as many tokens as the dearest picture


def _weight(body) -> int:
    """How long a request is, in characters, for when the answer does not say
    what it used. 300 KB of a picture's base64 are not 100,000 tokens."""
    if isinstance(body, dict):
        return sum(len(str(k)) + _weight(v) for k, v in body.items())
    if isinstance(body, list):
        return sum(map(_weight, body))
    if isinstance(body, str):
        return _PICTURE_WEIGHS if _PICTURE.fullmatch(body) else len(body)
    return 0 if body is None else 4


def _dumped(body) -> str:
    return "" if body is None else json.dumps(body, default=str, ensure_ascii=False)


# -- what came back, in words --------------------------------------------------


def _no_answer(provider: str, name: str, exc: Exception, model: str = "") -> str:
    local = provider == ai_local.KEY
    if isinstance(exc, ai_local.TooMuch):
        return f"{name} sent far more than an answer. Nothing was used."
    if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
        if local and ai_local.thinks(model):
            return ai_local.THINKS
        return f"{name} took too long to answer. " + ("Try a smaller model, or a computer with a graphics card." if local else "Try again in a few minutes.")
    if local:
        return ai_local.NOT_THERE
    return f"{name} could not be reached. Check the internet connection and try again."


def _secrets(url: str, headers) -> list:
    found = [v.rsplit(" ", 1)[-1] for k, v in (headers or {}).items() if k.lower() in ("authorization", "x-api-key", "x-goog-api-key")]
    return [s for s in [*found, *re.findall(r"[?&]key=([^&]+)", url)] if s]


def _their_words(answer: httpx.Response, secrets: list) -> str:
    """The reason in an error, short, on one line, without the key."""
    try:
        body = answer.json()
    except (ValueError, RecursionError):
        return ""
    if isinstance(body, list) and body:
        body = body[0]
    said = body.get("error", body.get("message")) if isinstance(body, dict) else None
    said = said.get("message") if isinstance(said, dict) else said
    if not isinstance(said, str):
        return ""
    for secret in secrets:
        said = said.replace(secret, "(key)")
    said = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+", " ", said).strip()
    return f' It says: "{said[:200]}"' if said else ""


def _said_no(provider: str, name: str, model: str, answer: httpx.Response, secrets: list) -> str:
    code, words = answer.status_code, _their_words(answer, secrets)
    if 300 <= code < 400:
        return f"{name} pointed to another address, and that is not followed. Check the address under {_WHERE}."
    if code in (401, 403) and provider == ai_local.KEY:
        return f"{ai_local.BAD_KEY if secrets else ai_local.ASKS_KEY} An administrator can enter it under {_WHERE}.{words}"
    if code in (401, 403):
        return f"{name} did not accept the key. Check it under {_WHERE}.{words}"
    if code == 404:
        return f"{name} does not have the model {model[:80]}. Choose another under {_WHERE}.{words}" if model else f"{name} has no list of models at this address.{words}"
    if code in (402, 429):
        return f"{name} takes no more questions for now: it is busy, or your account there is used up. Try again later.{words}"
    if code >= 500:
        return f"{name} has a problem of its own just now. Try again in a few minutes.{words}"
    return f"{name} did not accept the question.{words}"


def _listed(provider: str, name: str, body: dict) -> dict:
    if provider != ai_local.KEY:
        return body
    ids = ai_local.models_in(body)
    if not ids:
        raise _sentence(f"{name} is running but has no model yet. Download one there, then look again.")
    return {"data": [{"id": i} for i in ids]}


def _tidy(body: dict) -> None:
    """Make the parts upstream's code opens what it takes them for. A small
    model gets these wrong, and a wrong one must not stop the page."""

    def dicts(x):
        return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []

    if "choices" in body:
        body["choices"] = choices = dicts(body["choices"])[:1]
        for choice in choices:
            m = choice["message"] = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            text = m.get("content")
            if isinstance(text, list):
                text = "".join(p["text"] for p in dicts(text) if isinstance(p.get("text"), str))
            m["content"] = _without_thinking(text) if isinstance(text, str) else ""
            calls = [c for c in dicts(m.get("tool_calls")) if isinstance(c.get("function"), dict) and isinstance(c["function"].get("name"), str)]
            for c in calls:
                c["function"]["arguments"] = json.dumps(_object(c["function"].get("arguments")))
            m["tool_calls"] = calls
    if "content" in body:
        body["content"] = dicts(body["content"])
        for block in body["content"]:
            if block.get("type") == "text" and not isinstance(block.get("text"), str):
                block["text"] = ""
            if block.get("type") == "tool_use":
                block["input"] = _object(block.get("input"))
    if "candidates" in body:
        body["candidates"] = candidates = dicts(body["candidates"])[:1]
        for candidate in candidates:
            content = candidate["content"] = candidate.get("content") if isinstance(candidate.get("content"), dict) else {}
            content["parts"] = dicts(content.get("parts"))
            for part in content["parts"]:
                if "text" in part and not isinstance(part["text"], str):
                    part["text"] = ""
                if "functionCall" in part:
                    call = part["functionCall"] = _object(part["functionCall"])
                    call["args"] = _object(call.get("args"))


def _object(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            value = {}
    return value if isinstance(value, dict) else {}


def _without_thinking(text: str) -> str:
    """Some programs leave a model's thinking in front of its answer, with or
    without the tag that opens it."""
    head, closed, tail = text.rpartition("</think>")
    if closed:
        return tail.strip()
    return "" if text.lstrip().startswith("<think>") else text


def _must_answer(provider: str, name: str, body: dict) -> None:
    wire = ai_service.PROVIDERS[provider].wire_format
    if ai_service.parse_response(provider, body) or ai_service._extract_tool_calls(wire, body):
        return
    if ai_service._ran_out_of_tokens(body):
        raise _sentence(f"{name} used up its room thinking and did not get to the answer. Try again, or choose another model.", "cut")
    if ai_service._refused(body) or any(c["message"].get("refusal") for c in body.get("choices") or []):
        raise _sentence(f"{name} declined to answer.", "refused")
    empty = _sentence(f"{name} sent an empty answer. Try again, or choose another model.")
    empty.wrote = (usage(body) or (0, 0))[1]  # what the model wrote and nobody was given
    raise empty


def _no_key_in_the_log(record) -> bool:
    """httpx notes each address it calls, and Gemini's has the key in it."""
    said = record.getMessage()
    if "key=" in said:
        record.msg, record.args = re.sub(r"([?&]key=)[^&\s\"]+", r"\1(key)", said), ()
    return True


def install() -> None:
    if hasattr(ai_service._hardened_client, "theirs"):
        return
    theirs = ai_service._hardened_client

    def _hardened_client(timeout: float) -> Client:
        return Client(theirs(timeout), timeout)

    _hardened_client.theirs = theirs
    ai_service._hardened_client = _hardened_client
    logging.getLogger("httpx").addFilter(_no_key_in_the_log)


# -- for the pages -------------------------------------------------------------


def _place(provider: str, endpoint_url: str | None, worker_url: str | None) -> tuple:
    """(its name, computer | network | provider, the sentence for the label)"""
    spec = ai_service.PROVIDERS.get(provider)
    if spec is None:
        return "", "", ""
    if provider == ai_local.KEY:
        try:
            here = ai_local.address()
        except ai_local.BadAddress:
            here = None
        return spec.label, *ai_local.where(here)
    label = spec.label
    if provider in ("custom", "cloudflare_worker"):  # whose it is, only the address says
        label = urlsplit((endpoint_url if provider == "custom" else worker_url) or "").hostname or label
    return label, "provider", f"Sent to {label}"


def where_text(provider: str, endpoint_url: str | None = None, worker_url: str | None = None) -> str:
    return _place(provider, endpoint_url, worker_url)[2]


def state() -> dict:
    """Which AI helps, where the books' words go, what it cost, and whether it
    can be used now. No key, and no address, in it."""
    from app.routes import analytics

    db = database.SessionLocal()
    try:
        cfg = analytics._read_ai_config(db)
    finally:
        db.close()
    chosen = _choices()
    shut = _shut(chosen)
    if not cfg["api_key"]:  # its key was taken away, and with it the choice
        cfg.update(provider="", model="")
    provider, model = cfg["provider"], cfg["model"]
    spec = ai_service.PROVIDERS.get(provider)
    total, requests, guessed = spent()
    limit = limit_of(chosen["ai_month_limit"])
    label, where, goes = _place(provider, cfg["endpoint_url"], cfg["worker_url"])
    if provider == ai_local.KEY:
        why = _missing_local(model)
    else:
        why = _missing(spec, cfg, label) or shut or _over(limit, total, guessed)
    off = chosen["ai_off"] == "1"
    restored = off and chosen["ai_restored"] == "1"
    if off:
        why = RESTORED if restored else OFF
    try:
        consent = json.loads(chosen["ai_consent"] or "null")
    except ValueError:
        consent = None
    return {
        "off": off,
        "restored": restored,  # until an administrator turns it on again
        "books": chosen["ai_books"] or "",
        "consent": consent,
        "provider": provider,
        "model": model,
        "label": label,
        "where": where,
        "where_text": goes,
        "pages": chosen["ai_pages"] == "1",  # it may read papers PraxeumBooks cannot read itself
        "page_cost": page_cost(provider, model),
        "assistant_photos": chosen["ai_assistant_photos"] == "1",  # page_ai.for_assistant
        "assistant": "" if shut else assistant(),
        "month": {"spent": f"{total:.2f}", "limit": f"{limit:.2f}", "requests": requests, "estimated": guessed},
        "ready": why is None,
        "why": why or "",
        **_prepares(provider, model, why),
    }


CANNOT_PREPARE = f"This AI answers questions, but it has not shown that it can prepare entries. An administrator can try it under {_WHERE}."


def _prepares(provider: str, model: str, why: str | None) -> dict:
    """Whether it may prepare entries. An AI company's can; of the person's
    own, it has to have shown it at the address and with the model in use
    (ai_local.keep_trial)."""
    if why is None and provider == ai_local.KEY:
        try:
            here = ai_local.address()
        except ai_local.BadAddress:
            here = None
        if here is None or ai_local.trial_of(here, model).get("prepare") is not True:
            why = CANNOT_PREPARE
    return {"prepares": why is None, "prepares_why": why or ""}


def assistant() -> str:
    """The name of an AI that is connected to these books, or "": it may look
    at the receipts and bills that wait. For everyone who drops a paper, so
    without the list of connections, which is the administrator's."""
    db = database.SessionLocal()
    try:
        rows = db.query(ApiToken).filter(ApiToken.is_active.is_(True)).order_by(ApiToken.id).all()
        named = [row.label for row in rows if tokens.is_ai_label(row.label) and not tokens.maker_gone(db, row)]
    finally:
        db.close()
    if not named:
        return ""
    if any("claude code" in label.lower() for label in named):
        return "Claude Code"
    inside = re.search(r"\(([^()]{1,40})\)", named[0])  # "AI assistant (Cursor)"
    return inside[1].strip() if inside and inside[1].strip() else "Your AI assistant"


def _missing(spec, cfg: dict, label: str) -> str | None:
    if spec is None:
        return f"No AI is chosen yet. An administrator chooses one under {_WHERE}."
    needs = {"needs_account_id": "cloudflare_account_id", "needs_worker_url": "worker_url", "needs_endpoint_url": "endpoint_url"}
    if any(getattr(spec, flag) and not cfg[field] for flag, field in needs.items()):
        return f"Something is missing for {label}. An administrator completes it under {_WHERE}."
    return None if cfg["model"].strip() else f"No model is chosen for {label}. An administrator chooses one under {_WHERE}."


def _missing_local(model: str) -> str | None:
    if not ai_local.allowed_here():
        return ai_local.SERVER_OFF
    try:
        here = ai_local.address()
    except ai_local.BadAddress:
        here = None
    if here is None or not model.strip():
        return f"The AI on your computer is not set up yet. An administrator does it under {_WHERE}."
    return ai_local.IN_THE_CLOUD if ai_local.in_the_cloud(model) else None
