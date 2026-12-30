"""An item of the Inbox, from "prepared" to "done" or "not this".

    ready | needs_you -> applying -> applied | failed | unclear
    ready | needs_you | failed -> rejected          applied -> undone
    needs_you -> replaced: an AI connection completed the card the app itself
                 could only half fill. "Not this" to that one brings it back.

`ready` means every check passed and it may be approved with others.
`needs_you` says in one sentence why a person has to look.
`applying` is committed before anything is sent. If the app stops there, what
the books hold decides: each step writes under a save id chosen beforehand,
and the change log either has it or not (settle). Nothing is sent twice.
"""

import asyncio
import hashlib
import json
import logging
import re
import uuid
import weakref
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from decimal import Decimal, InvalidOperation
from functools import partial
from itertools import groupby

import sqlalchemy as sa
from starlette.concurrency import run_in_threadpool

from app import database
from app.edition import bank_lines, bank_money, cards, checks, daily, documents, names, new_schedule, paper, policy, replay, schedules, statements, store, wishes
from app.edition.store import proposals as P
from app.edition.store import steps as T

log = logging.getLogger("praxeumbooks.edition")

WAITING = ("ready", "needs_you", "failed")  # a person can still decide
MAX_BATCH = 25
MAX_OPEN = 200  # items one connection may have waiting
BATCH_TOTAL = Decimal("10000")  # setting "batch_total"
REPLACED = "{} filled in this card, and its own card took the place of this one. It is in your Inbox."
TAKEN_BACK = 'Part of this was taken back, so the rest is not entered any more. Undo what is left, or press "Not this".'
ONE_AT_A_TIME = {
    "single": "This kind of item is approved one at a time.",
    "password": "Payments, voids and journal entries are approved one at a time, with your password.",
}
# Checks that nobody can work out again: they are about the request, the
# person's words or what was looked up, and none of that is in the books.
CARRIED = {"filled_in", "asked", "not_said", "from_books", "mixed", "not_named", "namesake", "guessed", "wrote", "account_guess", "ai_changed", "turned_down", "item_price"}
_STARTED = store.now()
_ALREADY_VOID = re.compile(r"already (been )?void(ed)?\.?$")
SEARCH_TABLES = ("transactions", "bills", "invoices", "payments", "bill_payments", "vendors", "customers", "items", "bank_transactions")


class Refused(Exception):
    def __init__(self, text: str, status: int = 409, headers: dict | None = None):
        super().__init__(text)
        self.status, self.headers = status, headers or {}


def money(value) -> Decimal | None:
    try:
        return None if value in (None, "") else Decimal(str(value))
    except InvalidOperation:
        return None


def hash_of(steps: list[dict]) -> str:
    same = [[s["method"], s["path"], sorted(map(list, s["query"] or [])), s["body"]] for s in steps]
    return hashlib.sha256(json.dumps(same, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _open_hash(content: str, document: str | None) -> str:
    """One open item for the same request, but two for two papers that say
    the same: a second coffee of $4.50 is not the first one."""
    return hashlib.sha256(f"{content}:{document}".encode()).hexdigest() if document else content


def seen_hash(item: dict) -> str:
    """What the page is given to send back: this item, saying what it says
    now. A schedule or invoice it names may be edited under it, and the same
    expense entered by hand, so what the card says and what the checks ask are
    in it as well as what will be sent. A check that passed is not: its words
    change with things nobody was asked about."""
    asks = sorted(c["text"] for c in item["checks"] if c["level"] != "ok")
    said = [item["card"].get(k) for k in ("title", "party", "date", "lines", "rows", "notes")]
    shown = [item["content_hash"], item["state"], item["reason"], item["amount"], said, asks]
    return hashlib.sha256(json.dumps(shown, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def looked_at(steps: list[dict], origin: str, document: str | None = None) -> tuple[dict, list]:
    """(the card, the checks). Neither may stop an item from being saved: what
    cannot be checked is for the person to look at."""
    unseen = []
    try:
        card = cards.describe(steps)
    except Exception:
        log.exception("An Inbox card could not be made")
        card = {"title": "An entry", "rows": [], "lines": [], "fields": []}
        unseen = [{"level": "look", "code": "no_card", "text": "PraxeumBooks could not put this item into words. Look at what was sent before you approve it."}]
    try:
        # what the paper says comes first: "could not read the date" is clearer
        # than the app's own refusal of an entry without one
        seen = documents.of(document)
        printed = paper.compare(steps, seen) if document or origin == "document" else []
        asked_for = any(c["code"] == "needs" for c in printed)
        found = printed + [c for c in checks.run(steps, origin, seen) if not (asked_for and c["code"] == "refused")] + unseen
        if seen:
            if card.get("amount") is None and (total := seen.value("total")):  # the entry has none until its category is chosen
                card["title"] += f", {cards.money_text(total)}"
            card["fields"] = [*card["fields"], *paper.extra_fields(steps, printed)]
    except Exception:
        log.exception("An Inbox item could not be checked")
        found = [{"level": "look", "code": "unchecked", "text": "PraxeumBooks could not check this item. Look at it closely."}, *unseen]
    asked = sorted({a for s in steps for a in s.get("asked") or []})
    if any(s.get("state") == "undone" for s in steps):
        found.append({"level": "stop", "code": "undone", "text": TAKEN_BACK})
    if asked:
        found.append({"level": "look", "code": "asked", "text": "The AI asked to skip one of the app's own questions (" + ", ".join(asked) + "). It was not skipped."})
    return card, found


def judge(tier: str, found: list) -> tuple[str, str | None]:
    for level in ("stop", "look"):
        for check in found:
            if check["level"] == level:
                return "needs_you", check["text"]
    return ("ready", None) if tier == "batch" else ("needs_you", ONE_AT_A_TIME[tier])


def _voids_last(steps: list[dict]) -> list[dict]:
    """The same steps with each void behind the entries that follow it: when
    the app refuses the new entry, the old one still stands. An email of the
    new one waits for both. A list that needs its order comes back as it is."""
    kinds = [policy.rule(s["method"], s["template"]).kind for s in steps]
    order, voids = [], []
    for void, run in groupby(range(len(steps)), lambda n: kinds[n] == "void"):
        run = list(run)
        if void:
            voids = run
            continue
        entries = max((i for i, n in enumerate(run, 1) if kinds[n] not in ("invoice_email", "invoice_mark_sent")), default=0)
        order += run[:entries] + voids + run[entries:]
        voids = []
    order += voids
    now_at = {old + 1: new for new, old in enumerate(order, 1)}

    def moved(m, before: int) -> str:
        if now_at[int(m[1])] >= before:
            raise LookupError
        return f"${now_at[int(m[1])]}.{m[2]}"

    try:
        later = [_with_refs(steps[old], partial(moved, before=new)) for new, old in enumerate(order, 1)]
    except LookupError:  # it names what a void answers, or a step that is not there
        return steps
    return later if order != sorted(order) else steps


def in_order(steps: list[dict], origin: str, document: str | None = None) -> tuple[list, dict, list]:
    """(the steps in the order they are done, the card, the checks). A void
    stays first where the new entry needs it: a payment of the same invoice or
    bill, or whatever the app refuses while the old entry stands."""
    card, found = looked_at(steps, origin, document)
    later = _voids_last(steps)
    if later is not steps and not any(c["code"] == checks.OWED_AGAIN for c in found) and not checks.gives_room(steps):
        then = looked_at(later, origin, document)
        if _stops(then[1]) <= _stops(found):
            return later, *then
    return steps, card, found


def _stops(found: list) -> set:
    return {c["text"] for c in found if c["level"] == "stop"}


# -- made ----------------------------------------------------------------------


def save(steps, *, origin, proposer, token_hash=None, note=None, subject=None, tier=None, document=None, wish=None, extra=()) -> tuple[str, bool]:
    """(its ref, whether it was there already). `document` is the paper it
    was made from, whoever read it: the entry is then compared with it.
    `wish` is the request in the question box it was prepared for, and
    `extra` the checks against that, kept with it in the same write."""
    rules = [policy.rule(s["method"], s["template"]) for s in steps]
    half = _to_complete(steps, document) if document and token_hash else None
    tier = tier or policy.strictest(rules)
    with store.read() as c:
        same = P.c.open_hash.in_([_open_hash(hash_of(s), document) for s in (steps, _voids_last(steps))])
        there = c and c.execute(sa.select(P.c.ref).where(same)).first()
        if there:
            return there[0], True
        if c is not None and (token_hash or wish):
            theirs = P.c.token_hash == token_hash if token_hash else P.c.wish.isnot(None)
            if c.execute(sa.select(sa.func.count()).where(theirs, P.c.state.in_(WAITING))).scalar() >= MAX_OPEN:
                raise Refused(f"The Inbox already has {MAX_OPEN} items from {'this connection' if token_hash else 'the assistant'}. Ask the person to go through them first.", 429)
    steps, card, found = in_order(steps, origin, document)
    found = [*extra, *found]  # whose figure it is comes before whose category
    if half:
        if lacks := _lacking(found):
            raise Refused(f"The paper's item in the Inbox stays as it is: this does not complete it. It still lacks {lacks}.")
        if wrong := next((c["text"] for c in found if c["level"] == "stop" and c["code"] in WRONG), None):
            raise Refused(f"The paper's item in the Inbox stays as it is. {wrong}")
        found.append(_filled_in(proposer, half, steps))
    content = hash_of(steps)
    if document and (token_hash or wish):
        with store.read() as c:
            if said := c and (half or documents._live(c, document) is None) and _turned_down(c, document, steps):
                found.insert(0, said)
    elif token_hash:  # in the box it is the person who types it again
        with store.read() as c:
            if said := c and _said_no_before(c, steps, card.get("amount")):
                found.insert(0, said)
    found = _typed_by_them(found, wish, document)
    state, reason = judge(tier, found)
    ref = store.new_ref()
    # a void is final: the list offers no Undo for an item that holds one
    kind = min((r.kind for r in rules), key=lambda k: (k != "void", k in ("vendor", "customer", "item")))
    try:
        with store.write() as c:
            if document:  # here, where nobody else can add one in between
                if half and (now := half_filled(c, document)) is not None and (now.ref, now.content_hash) == (half.ref, half.content_hash):
                    c.execute(sa.update(P).where(P.c.id == now.id).values(state="replaced", open_hash=None, reason=REPLACED.format(name_of(proposer)), decided_at=store.now(), decided_by=None))
                    store.note(c, "replaced", now.ref, proposer, by=ref)
                if token_hash or wish:
                    documents.refuse_for_assistant(c, document)
                    _turned_down(c, document, steps)
                elif live := documents._live(c, document):  # two people said what it is at the same moment
                    return c.execute(sa.select(P.c.ref).where(P.c.document == document, P.c.state == live).order_by(P.c.id.desc())).scalar(), True
            made = c.execute(
                sa.insert(P).values(
                    ref=ref, origin=origin, proposer=proposer, token_hash=token_hash, kind=kind, tier=tier,
                    state=state, reason=reason, note=note, card=json.dumps(card), checks=json.dumps(found),
                    amount=card.get("amount"), content_hash=content, open_hash=_open_hash(content, document), subject=subject, document=document, wish=wish, made_at=store.now(),
                )
            )
            _put_steps(c, made.inserted_primary_key[0], steps)
            if document:
                documents.has_an_item(c, document)
            store.note(c, "proposed", ref, proposer, origin=origin, kind=kind, content=content)
    except documents.Refused as exc:
        raise Refused(str(exc)) from None
    except sa.exc.IntegrityError:  # the same request a moment ago
        with store.read() as c:
            there = c and c.execute(sa.select(P.c.ref).where(P.c.open_hash == _open_hash(content, document))).first()
        if not there:
            raise
        return there[0], True
    return ref, False


# What no person can answer on a card: an assistant hears of it, and the
# app's own card stays
WRONG = frozenset({"refused", "missing", "inactive", "not_a_bank", "zero", "adds_up", "negative", "not_theirs", "currency", "void", "too_much"})


def said_no(c, document: str) -> list:
    """[(row, why)] of the cards of this paper that a person turned down, the
    newest first, since they last took it up themselves."""
    e = store.evidence.c
    since = c.execute(sa.select(sa.func.max(e.id)).where(e.ref == document, e.event.in_(("paper_again", "paper_kind", "paper_password")))).scalar() or 0
    q = sa.select(P.c.id, P.c.ref, e.data).join(P, P.c.ref == e.ref).where(e.event == "rejected", e.id > since, P.c.document == document, P.c.state == "rejected")
    return [(row, " ".join(str(_load(row.data, {}).get("why") or "").split())) for row in c.execute(q.order_by(e.id.desc()))]


def _what_it_books(steps: list) -> str:
    """The same entry in other words is the same entry."""
    def bare(value):  # noqa: E306
        if isinstance(value, dict):
            return {k: bare(v) for k, v in value.items() if v not in (None, "", []) and k not in ("memo", "description", "notes", "reference")}
        if isinstance(value, list):
            return [bare(v) for v in value]
        number = None if isinstance(value, bool) else money(value)
        return str(value).strip().casefold() if number is None or not number.is_finite() else f"{number.normalize():f}"

    return json.dumps([[s["template"], bare(s["body"] or {})] for s in steps], sort_keys=True)


def _turned_down(c, document: str, steps: list) -> dict | None:
    """A person said no to a card of this paper. The same one does not come
    back; another one may be better, and says what they said: it is never
    Ready."""
    if not (gone := said_no(c, document)):
        return None
    reason = lambda why: f': "{checks.quote(why)}"' if why else ""  # noqa: E731
    now = _what_it_books(steps)
    for row, why in gone:
        old = [_step(s) for s in c.execute(sa.select(T).where(T.c.proposal_id == row.id).order_by(T.c.position))]
        if _what_it_books(old) == now:
            raise Refused(f"The person said no to exactly this{reason(why)}. Ask them before you propose it again. If they want it entered after all, they press \"Prepare it again\" beside the paper on the Documents page.")
    return {"level": "look", "code": "turned_down", "text": cards.one_stop(f"You said not this to another card for this paper{reason(gone[0][1])}.")}


def _said_no_before(c, steps: list, amount) -> dict | None:
    """The very entry a person turned down in the last weeks, sent without the
    paper it was from. They may want it now, but it is never Ready."""
    e, now, since = store.evidence.c, _what_it_books(steps), (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    rows = c.execute(sa.select(P.c.id, e.data).join(P, P.c.ref == e.ref).where(e.event == "rejected", e.at >= since, P.c.state == "rejected", P.c.decided_by.isnot(None), P.c.amount == amount).order_by(e.id.desc()).limit(100)).all()
    for row in rows:
        old = [_step(s) for s in c.execute(sa.select(T).where(T.c.proposal_id == row.id).order_by(T.c.position))]
        if _what_it_books(old) == now:
            why = " ".join(str(_load(row.data, {}).get("why") or "").split())
            text = "You said not this to the same entry before" + (f': "{checks.quote(why)}"' if why else "")
            return {"level": "look", "code": "turned_down", "text": cards.one_stop(f"{text}.")}
    return None


# -- the app's own card, completed ----------------------------------------------


def half_filled(c, document: str):
    """The row of the card the app itself made of this paper, when it could
    not finish it and no person has touched it. An AI connection may put a
    whole one in its place, for this very paper; every other card stays."""
    rows = c.execute(sa.select(P).where(P.c.document == document, P.c.state.in_(store.OPEN))).all()
    if len(rows) != 1 or (rows[0].origin, rows[0].state) != ("document", "needs_you") or rows[0].kind == "statement":
        return None
    [row] = rows
    said = c.execute(sa.select(store.documents.c.said).where(store.documents.c.ref == document)).scalar()
    if _load(said, {}) or not _lacking(_load(row.checks, [])):
        return None
    begun = sa.select(T.c.id).where(T.c.proposal_id == row.id, T.c.state != "waiting")
    e = store.evidence.c
    changed = sa.select(e.id).where(e.ref == row.ref, e.event == "changed", sa.func.coalesce(e.actor, "") != "system")
    return None if c.execute(begun).first() or c.execute(changed).first() else row


_BLANKS = {
    "vendor_id": "who it is from", "date": "the date", "amount": "the total", "rate": "the total", "account_id": "the category", "expense_account_id": "the category",
    "category_account_id": "the category", "paid_from_account_id": "the account it was paid from", "body.account_id": "the account",
}


def _lacking(checks_: list) -> str:
    """What nobody could read or tell yet, in words: "the date and the total"."""
    keys = [str(c.get("field") or "").partition(".")[2] for c in checks_ if (c["level"], c["code"]) == ("stop", "needs")]
    words = list(dict.fromkeys(_BLANKS.get(k) or _BLANKS.get(k.split(".")[-1], "something") for k in keys))
    return " and ".join([", ".join(words[:-1]), words[-1]]) if len(words) > 1 else "".join(words)


def lacking(c, document: str) -> str:
    """The same for the card that can be completed. "" for every other."""
    row = half_filled(c, document)
    return _lacking(_load(row.checks, [])) if row is not None else ""


def _to_complete(steps: list, document: str):
    """The half-filled card these steps are to replace, or None: then the
    paper has none, or one that stays. What an assistant was told on one paper
    must not end on the card of another, so the entry has to be one such a
    paper makes, and to say what this paper says wherever that was read."""
    with store.read() as c:
        there = c and half_filled(c, document)
    if not there:
        return None
    look_again(there.ref)  # a person may have answered it with another paper since
    with store.read() as c:
        there = half_filled(c, document)
    if there is None:
        return None
    if why := paper.contradicts(steps, documents.of(document)):
        raise Refused(f"The paper's item in the Inbox stays as it is. {why}")
    return there


def name_of(proposer: str | None) -> str:
    """"AI assistant (Claude Code)" is Claude Code to a person."""
    inside = re.search(r"\(([^()]{1,40})\)\s*$", proposer or "")
    return inside[1].strip() if inside and inside[1].strip() else "Your AI assistant"


def _filled_in(proposer: str, half, steps: list) -> dict:
    lacked, who = _lacking(_load(half.checks, [])), name_of(proposer)
    text = f"{who} filled in what PraxeumBooks could not tell: {lacked}. Compare {'them' if ' and ' in lacked else 'it'} with the paper."
    with store.read() as c:
        own = [_step(s) for s in c.execute(sa.select(T).where(T.c.proposal_id == half.id).order_by(T.c.position))]
    if more := _also_changed(own, steps, lacked):
        text += f" {who} also filled in or changed: {', '.join(more)}."
    return {"level": "look", "code": "filled_in", "text": text}


def _also_changed(old: list, new: list, lacked: str) -> list[str]:
    """What differs from the app's own card beside what that one lacked, by
    the names the card has for it."""
    def held(steps) -> dict:  # noqa: E306
        out = {}
        for s in steps:
            for key, value in (s["body"] or {}).items():
                for k, v in ((k, v) for ln in value for k, v in ln.items()) if key in ("lines", "allocations") and isinstance(value, list) else ((key, value),):
                    if v not in (None, "", []):
                        number = None if isinstance(v, bool) else money(v)
                        out.setdefault((s["template"], k), []).append(" ".join(str(v).split()).casefold() if number is None else number)
        return out

    was, now, words = held(old), held(new), []
    for (template, key), value in now.items():
        label = _BLANKS.get(key)
        if was.get((template, key)) == value or label and label in lacked or key in ("vendor_id", "payee", "quantity"):
            continue
        words.append((cards._LABELS.get(key) or key.replace("_", " ")).lower().replace("zip", "ZIP") if key != "name" else "the vendor's name")
    return list(dict.fromkeys(words))


def _bring_back(c, item: dict, actor: str) -> str | None:
    """The app's own card again, when a person says no to the one that took
    its place. Its ref."""
    if not any(one["code"] == "filled_in" for one in item["checks"]) or documents._live(c, item["document"]):
        return None
    old = c.execute(sa.select(P).where(P.c.document == item["document"], P.c.state == "replaced", P.c.id < item["id"]).order_by(P.c.id.desc())).first()
    if old is None:
        return None
    c.execute(sa.update(P).where(P.c.id == old.id).values(state="needs_you", open_hash=_open_hash(old.content_hash, old.document), reason=None, decided_at=None, decided_by=None))
    store.note(c, "back", old.ref, actor)
    return old.ref


def _put_steps(c, proposal_id: int, steps) -> None:
    for n, s in enumerate(steps, 1):
        c.execute(
            sa.insert(T).values(
                proposal_id=proposal_id, position=s.get("position") or n, method=s["method"], template=s["template"], path=s["path"],
                query=json.dumps(s["query"] or []), body=json.dumps(s["body"]), state="waiting",
            )
        )


# -- read ----------------------------------------------------------------------


def _load(value, empty):
    return empty if value in (None, "") else json.loads(value)


def _step(row) -> dict:
    return {
        "id": row.id, "position": row.position, "method": row.method, "template": row.template, "path": row.path,
        "query": _load(row.query, []), "body": _load(row.body, None), "state": row.state, "save_id": row.save_id,
        "status_code": row.status_code, "answer": _load(row.answer, None), "records": _load(row.records, []),
        "error": row.error, "boot_id": row.boot_id, "started_at": row.started_at,
    }


def _item(row, steps) -> dict:
    return {
        **{k: getattr(row, k) for k in ("id", "ref", "origin", "proposer", "kind", "tier", "state", "reason", "note", "amount", "content_hash", "subject", "document", "batch", "wish", "made_at", "decided_at", "decided_by")},
        "card": _load(row.card, {}), "checks": _load(row.checks, []), "steps": steps,
    }


def get(ref: str) -> dict:
    with store.read() as c:
        row = c and c.execute(sa.select(P).where(P.c.ref == ref)).first()
        if not row:
            raise Refused("There is no such item in this company's Inbox.", 404)
        steps = [_step(s) for s in c.execute(sa.select(T).where(T.c.proposal_id == row.id).order_by(T.c.position))]
        return _as_it_stands(c, row, _item(row, steps))


def _as_it_stands(c, row, item: dict) -> dict:
    """Which lines of a statement still wait is another answer each week, and
    not the one of the day of the yes."""
    if row.kind == "statement" and row.state == "applied" and statements.WAIT_THERE in (row.reason or ""):
        item["reason"] = statements.how_it_ended(c, row)
    return item


def listed(states, limit: int = 200, before: int | None = None) -> list[dict]:
    with store.read() as c:
        if c is None:
            return []
        q = sa.select(P).where(P.c.state.in_(states)).order_by(P.c.id.desc()).limit(limit)
        rows = c.execute(q if before is None else q.where(P.c.id < before)).all()
        return [_as_it_stands(c, r, _item(r, [])) for r in rows]


def waiting() -> dict:
    with store.read() as c:
        if c is None:
            return {"ready": 0, "needs_you": 0}
        counts = dict(c.execute(sa.select(P.c.state, sa.func.count()).where(P.c.state.in_(store.OPEN)).group_by(P.c.state)).all())
    ready = counts.pop("ready", 0)
    counts.pop("applying", None)
    return {"ready": ready, "needs_you": sum(counts.values())}


# -- decided -------------------------------------------------------------------


def look_again(ref: str) -> dict:
    """The checks as they are now: a vendor may have been added since, a
    period closed, or the same bill entered by hand."""
    item = get(ref)
    if item["state"] not in WAITING:
        return item
    if item["kind"] == "statement":
        return statements.look_again(item)
    item = _with_what_is_known_since(_with_party_added_since(item))
    card, found = looked_at(item["steps"], item["origin"], item["document"])
    kept = _carried(item, item["steps"], card)
    if item["wish"]:
        kept = wishes.as_it_is_now(item, kept)
    found = _typed_by_them(_together(kept, found), item["wish"], item["document"])
    state, reason = judge(item["tier"], found)
    if item["reason"] == store.RESTORED and state == "ready":
        state, reason = "needs_you", store.RESTORED
    if item["state"] == "failed":  # it keeps saying why until it is tried again
        state, reason = "failed", item["reason"]
    if (state, reason, card, found) != (item["state"], item["reason"], item["card"], item["checks"]):
        with store.write() as c:
            c.execute(
                sa.update(P)
                .where(P.c.ref == ref, P.c.content_hash == item["content_hash"], P.c.state == item["state"])
                .values(state=state, reason=reason, card=json.dumps(card), checks=json.dumps(found), amount=card.get("amount"))
            )
        item = get(ref)
    return item


def _typed_by_them(found: list, wish, document) -> list:
    """What only an entry that came from elsewhere is asked for: somebody who
    types "bill from Verizon, 89.99" has no number at hand, and knows whom
    they name. `alone`: the books have nothing beside it to be mistaken for."""
    if not wish or document or any(c["code"] in ("not_named", "guessed", "namesake") for c in found):
        return found
    return [{**c, "level": "ok"} if c["level"] == "look" and c.get("alone") else c for c in found]


def _together(carried: list, found: list) -> list:
    """Kept in the order save() gave them: "asked", and who filled it in, are the last."""
    last = ("asked", "filled_in")
    return [c for c in carried if c["code"] not in last] + found + [c for c in carried if c["code"] in last]


def _carried(item: dict, steps: list, card: dict, person: bool = False) -> list:
    """The checks of `item` that stay with it when its steps are now these.
    A person's change answers the ones about the fields they changed, and no
    others: whoever corrects a memo has not said where $777.00 is from."""
    old, places = item["steps"], _places(item["steps"], steps)
    out = []
    for check in item["checks"]:
        if check["code"] not in CARRIED:
            continue
        key = check.get("field")
        if not key:
            out.append(check)
            continue
        n, _, path = key.partition(".")
        at = places.get(int(n))
        if at is None:  # the step that added them is gone: it is about whom the entry names
            main = next((k for k, s in enumerate(steps, 1) if policy.of_step(s["method"], s["template"]).kind not in ("vendor", "customer", "item")), 1)
            if person:
                continue
            check = {**check, "field": f"{main}.body.{'customer_id' if old[int(n) - 1]['template'] == '/api/customers' else 'vendor_id'}"}
        else:
            # a payee's name and a vendor from the list say the same thing: who it was
            same = ("body.vendor_id", "body.payee") if path in ("body.vendor_id", "body.payee") else (path,)
            if person and any(_value(old[int(n) - 1], p) != _value(steps[at - 1], p) for p in same):
                continue
            check = {**check, "field": f"{at}.{path}"}
        if check.get("party") and check.get("amount") and card.get("party") and card["party"] != check["party"]:
            check = {**check, "party": card["party"], "text": wishes.mixed_text(check["amount"], card["party"])}
        out.append(check)
    return out


def _places(old: list, new: list) -> dict:
    """{a step's number: its number now}, when one that adds a vendor or a
    customer came or went. They keep their order otherwise."""
    blocks = SequenceMatcher(None, [s["template"] for s in old], [s["template"] for s in new], autojunk=False).get_matching_blocks()
    return {b.a + k + 1: b.b + k + 1 for b in blocks for k in range(b.size)}


def _value(step: dict, path: str):
    """What a field of a step holds, 42.5 and "42.50" being one."""
    where, _, rest = path.partition(".")
    found = step["body"] if where == "body" else dict(map(tuple, step["query"] or []))
    for part in rest.split("."):
        if isinstance(found, list):
            found = found[int(part)] if part.isdigit() and int(part) < len(found) else None
        else:
            found = found.get(part) if isinstance(found, dict) else None
    number = None if isinstance(found, bool) else money(found)
    return str(found or "").strip() if number is None or not number.is_finite() else number


def _with_party_added_since(item: dict) -> dict:
    """Several papers of one new vendor, or several cards of one request: the
    yes to the first adds them, and the others are then for that vendor or
    customer, not for a second one of that name. The checks for what was
    entered before need them too."""
    new = next((s for s in item["steps"] if s["template"] in ("/api/vendors", "/api/customers")), None)
    if not (item["document"] or item["wish"]) or new is None or len(item["steps"]) < 2 or ["force", "true"] in new["query"] or any(s["state"] not in ("waiting", "failed") for s in item["steps"]):
        return item
    kind = new["template"].removeprefix("/api/").removesuffix("s")
    db = database.SessionLocal()
    try:
        name = str(new["body"].get("name") or "")
        there = paper.named(db, name) if kind == "vendor" else names.the_same(db, kind, name)
    finally:
        db.close()
    if there is None:
        return item
    try:
        return change(item["ref"], seen_hash(item), names.with_known(item["steps"], kind, there), "system")
    except Refused:  # it was changed a moment ago, or another item says just that
        return get(item["ref"])


def _with_what_is_known_since(item: dict) -> dict:
    """The blanks a paper left, filled by what a person said of another one."""
    if not item["document"] or item["origin"] != "document" or any(s["state"] not in ("waiting", "failed") for s in item["steps"]):
        return item
    db = database.SessionLocal()
    try:
        steps = (seen := documents.of(item["document"])) and paper.filled_in(db, item["steps"], seen)
    except Exception:  # it goes on asking
        log.exception("The blanks of a paper's item could not be filled")
        return item
    finally:
        db.close()
    try:
        return change(item["ref"], seen_hash(item), steps, "system") if steps else item
    except Refused:
        return get(item["ref"])


_digits_seen: dict = {}  # {company: the bank accounts' last digits that waiting items were looked at with}


def papers_learn(vendor_id: int | None = None, document: str | None = None) -> None:
    try:
        _look_at_papers_again(vendor_id, document)
    except Exception:  # each is looked at again when it is opened
        log.exception("The waiting papers could not be looked at again")


def _look_at_papers_again(vendor_id: int | None, document: str | None) -> None:
    """The list shows items as they were last looked at. After a yes, those of
    the same vendor that lack something, and those of anybody paid with the
    card on the paper `document`: it is known by now which account it belongs
    to. Without a yes, those that name the last digits of an account that was
    added on the Banking page since."""
    from app.models.banking import BankAccount
    from app.models.contacts import Vendor
    from app.services import served_companies
    from app.services.possible_duplicates import payee_words

    company, db = served_companies.current_file() or "", database.SessionLocal()
    try:
        q = sa.select(P.c.ref, P.c.checks, T.c.template, T.c.body).join(T, T.c.proposal_id == P.c.id).where(P.c.document.isnot(None), P.c.origin == "document", P.c.state.in_(("ready", "needs_you")))
        if vendor_id is None and document is None:
            digits = {d for (d,) in db.query(BankAccount.last_four).filter(BankAccount.is_active.is_(True), BankAccount.account_id.isnot(None)) if d}
            added = digits - _digits_seen.get(company, set())
            _digits_seen[company] = digits
            if not added:
                return
            theirs = lambda row: any(d in c["text"] for c in _load(row.checks, []) for d in added)  # noqa: E731
        else:
            vendor = db.get(Vendor, vendor_id) if vendor_id else None
            words = vendor and payee_words(vendor.name)
            cards_on_it = paper.card_digits(documents.of(document))

            def theirs(row):
                body = _load(row.body, None) or {}
                unsure = [c["text"] for c in _load(row.checks, []) if c["code"] in ("paid_from", "needs") and c["level"] != "ok"]
                if any(re.search(rf"(?<!\d){d}(?!\d)", text) for d in cards_on_it for text in unsure):
                    return True
                if row.template == "/api/vendors":
                    return bool(words) and payee_words(str(body.get("name") or "")) == words
                if row.template == paper.PATHS["money_back"]:  # its purchase may be the entry that was just made
                    return not body.get("category_account_id") and (vendor_id is not None and str(body.get("vendor_id")) == str(vendor_id) or bool(words) and payee_words(str(body.get("payee") or "")) == words)
                lines = body.get("lines") or [body]
                blank = not (lines[0].get("account_id") or body.get("expense_account_id")) or any(c["code"] == "paid_from" and c["level"] != "ok" for c in _load(row.checks, []))
                return blank and vendor_id is not None and str(body.get("vendor_id")) == str(vendor_id)
    finally:
        db.close()
    with store.read() as c:
        rows = [] if c is None else c.execute(q.order_by(P.c.id)).all()
    for ref in dict.fromkeys(row.ref for row in rows if theirs(row)):
        try:
            look_again(ref)
        except Refused:  # decided a moment ago
            pass


def change(ref: str, content_hash: str, steps: list[dict], actor: str, typed: dict | None = None, extra=None) -> dict:
    """The person's own correction. What was approved before no longer is.
    `typed` is what they filled in, which counts for more than a reading.
    `extra` marks a change that is not a person's: the assistant's, with what
    the card then says of it. "system" is the app itself."""
    item = get(ref)
    _not_replaced(item["state"], item["reason"], saved=False)
    _same(item, content_hash)
    if item["state"] not in WAITING:
        raise Refused("This item has been decided already.")
    if any(s["state"] == "undone" for s in item["steps"]):
        raise Refused(TAKEN_BACK)
    # what is in the books already stays as it was sent; the others keep
    # their ids, so that the item is not taken for a copy of itself
    steps = [old if old["state"] == "applied" else {**s, "id": old["id"], "position": old["position"]} for s, old in zip(steps, item["steps"])] + steps[len(item["steps"]) :]
    begun, tier = sum(s["state"] == "applied" for s in item["steps"]), item["tier"]
    before, after = (policy.strictest([policy.rule(s["method"], s["template"]) for s in some]) for some in (item["steps"], steps))
    if (item["origin"] == "document" or item["wish"]) and tier == before:
        tier = after  # the vendor is known by now, or is a new one after all
    if item["document"] and typed:
        with store.write() as c:
            # their word on the paper counts for whatever card it has, so it
            # is only written down while this one is still theirs to change
            now = c.execute(sa.select(P.c.state, P.c.reason, P.c.content_hash).where(P.c.ref == ref)).first()
            if now is not None:
                _not_replaced(now.state, now.reason, saved=False)
            if now is None or now.state not in WAITING or now.content_hash != item["content_hash"]:
                raise Refused("This item changed in the meantime. Look at it again.")
            documents.person_said(c, item["document"], typed, paper.total_of(steps))
    if begun:  # still one that stopped halfway: undo takes back what is done, a yes does the rest
        card, found = looked_at(steps, item["origin"], item["document"])
        found = _together(_carried(item, steps, card, person=extra is None and actor != "system"), found)
        state, reason = "failed", f"Done as far as step {begun} of {len(steps)}. The rest has not been done yet."
    else:
        steps, card, found = in_order([{k: v for k, v in s.items() if k != "position"} for s in steps], item["origin"], item["document"])
        kept = _carried(item, steps, card, person=extra is None and actor != "system")
        again = {c["field"] for c in extra or ()}
        found = [*(extra or ()), *_together([c for c in kept if c["code"] != "ai_changed" or c["field"] not in again], found)]
        found = _typed_by_them(found, item["wish"], item["document"])
        state, reason = judge(tier, found)
    content = hash_of(steps)
    try:
        with store.write() as c:
            done = c.execute(
                sa.update(P)
                .where(P.c.ref == ref, P.c.content_hash == item["content_hash"], P.c.state.in_(WAITING))
                .values(content_hash=content, open_hash=_open_hash(content, item["document"]), tier=tier, state=state, reason=reason, card=json.dumps(card), checks=json.dumps(found), amount=card.get("amount"))
            )
            if done.rowcount != 1:
                now = c.execute(sa.select(P.c.state, P.c.reason).where(P.c.ref == ref)).first()
                _not_replaced(now.state, now.reason, saved=False)
                raise Refused("This item changed in the meantime. Look at it again.")
            c.execute(sa.delete(T).where(T.c.proposal_id == item["id"], T.c.state != "applied"))
            _put_steps(c, item["id"], [s for s in steps if s.get("state") != "applied"])
            store.note(c, "changed", ref, actor, before=item["content_hash"], after=content)
    except sa.exc.IntegrityError:
        raise Refused("Another item in the Inbox already says exactly this.") from None
    return get(ref)


def reject(ref: str, content_hash: str, actor: str, why: str | None = None, *, bring_back: bool = True) -> str | None:
    """The ref of the app's own card, when that one is there again."""
    item, back = get(ref), None
    _not_replaced(item["state"], item["reason"])
    _same(item, content_hash)
    stays = _what_stays(item)
    with store.write() as c:
        done = c.execute(
            sa.update(P)
            .where(P.c.ref == ref, P.c.state.in_(WAITING), P.c.content_hash == item["content_hash"])
            .values(state="rejected", open_hash=None, decided_at=store.now(), decided_by=actor, reason=stays or item["reason"])
        )
        if done.rowcount != 1:
            raise Refused("This item has been decided already.")
        store.note(c, "rejected", ref, actor, why=why)
        if bring_back and not stays:
            back = _bring_back(c, item, actor)
    if back:
        look_again(back)
    if (item["subject"] or "").startswith("recurring:"):
        look_at_the_others(item["subject"].rsplit(":", 1)[0])
    return back


def look_at_the_others(schedule: str) -> None:
    """A schedule's later cards may wait for the one just decided or skipped,
    and the list shows them as they were last looked at."""
    with store.read() as c:
        waiting = [r for (r,) in c.execute(sa.select(P.c.ref).where(P.c.subject.like(f"{schedule}:%"), P.c.state.in_(WAITING)))]
    for ref in waiting:
        look_again(ref)


def _what_stays(item: dict) -> str | None:
    """What a "not this" leaves in the books, of an item that was begun."""
    done = [str(s["position"]) for s in item["steps"] if s["state"] == "applied"]
    if not done:
        return None
    if item["kind"] == "statement":
        return statements.WHAT_STAYS
    one, of = len(done) == 1, len(item["steps"])
    which = f"Step {done[0]} of {of} is" if one else f"Steps {', '.join(done[:-1])} and {done[-1]} of {of} are"
    unless = f", unless you undo {'it' if one else 'them'}" if can_undo(item) else ""
    return f"{which} in your books already and {'stays' if one else 'stay'} there{unless}."


def _seen_before_it_failed(item: dict) -> str:
    state, reason = judge(item["tier"], item["checks"])
    return seen_hash({**item, "state": state, "reason": reason})


def _not_replaced(state: str, reason: str | None, saved: bool = True) -> None:
    if state == "replaced":
        raise Refused(f"{reason or ''}{'' if saved else ' What you typed was not saved.'}".strip())


def _same(item: dict, content_hash: str) -> None:
    if seen_hash(item) != content_hash:
        raise Refused("This item changed after it was shown to you. Look at it again.")


# -- approved ------------------------------------------------------------------

_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    """One approval at a time in a company, so each is checked against what
    the one before it posted."""
    from app.services import served_companies

    mine = _locks.setdefault(asyncio.get_running_loop(), {})
    return mine.setdefault(served_companies.current_file() or "", asyncio.Lock())


async def approve(request, ref: str, content_hash: str, actor: str, *, jar=None, batch=None, closing_password=False) -> dict:
    """The item afterwards. The caller has checked who asks, and the password."""
    async with _lock():
        item = await run_in_threadpool(look_again, ref)
        _not_replaced(item["state"], item["reason"])
        # The page answers the closing-date question by sending its yes again,
        # and being asked made the item a failed one: that yes was to the item before.
        answers = closing_password and item["state"] == "failed" and replay.CLOSING_PASSWORD.decode() in request.headers
        if not answers or content_hash != _seen_before_it_failed(item):
            _same(item, content_hash)
        if item["state"] not in WAITING:
            raise Refused("This item has been decided already.")
        stop = next((c for c in item["checks"] if c["level"] == "stop"), None)
        if stop:
            raise Refused(stop["text"])
        if batch and item["state"] != "ready":
            raise Refused(item["reason"] or "This item needs a look of its own.")
        await run_in_threadpool(_claim, item, actor, batch)
        jar = jar or replay.Jar(request)
        outcome = answer = None
        try:
            for step in item["steps"]:
                if step["state"] == "applied":
                    continue
                outcome, answer = await _do(request, item, step, jar, closing_password)
                if outcome not in ("applied", "refused"):
                    break
        finally:  # whatever went wrong here, the item says where it stands
            await run_in_threadpool(_finish, item["id"], ref, actor)
        await run_in_threadpool(_say_it_whole, ref)
        if item["document"]:
            await run_in_threadpool(_keep_the_paper, item["document"])
        done = await run_in_threadpool(get, ref)
        if any(s["template"] == "/api/recurring" for s in item["steps"]):  # the first one can be due today
            daily.wake()
        await run_in_threadpool(_find_on_the_bank_page, done)
        if done["state"] == "applied" and ((vendor_id := _whom(done)) or done["document"]):
            await run_in_threadpool(papers_learn, vendor_id, done["document"])
        done["override"] = answer.headers.get("x-closing-date-override") if answer and outcome == "failed" else None
        return done


def _whom(item: dict) -> int | None:
    """The vendor of an entry that is in the books."""
    made = next(((s["answer"] or {}).get("id") for s in item["steps"] if s["template"] == "/api/vendors"), None)
    said = next((v for s in item["steps"] if str(v := (s["body"] or {}).get("vendor_id")).isdigit()), None)
    return made or said and int(said)


def _keep_the_paper(document: str) -> None:
    try:
        documents.link(document)
    except Exception:  # the entry is in the books: the queue attaches it later
        log.exception("Paper %s could not be attached", document)


def _find_on_the_bank_page(item: dict) -> None:
    """A line of the bank that came before the entry. A statement's lines are
    matched by its own steps."""
    if item["kind"] != "statement":
        done = [s for s in item["steps"] if s["state"] == "applied" and s["save_id"]]
        made_from = bank_money.line_of(item["subject"])
        bank_lines.match_later(item["ref"], {i for s in done for t, i in s["records"] or written_under(s["save_id"]) if t == "transactions"}, made_from)


def _say_it_whole(ref: str) -> None:
    """An item that took more than one try: its card was last made of what was
    left, and the list of what is done has to name what it entered."""
    item = get(ref)
    if item["state"] != "applied" or not any(n.startswith(cards.DONE_ALREADY) for n in item["card"].get("notes") or []):
        return
    card, _ = looked_at(item["steps"], item["origin"], item["document"])
    with store.write() as c:
        c.execute(sa.update(P).where(P.c.id == item["id"]).values(card=json.dumps(card), amount=card.get("amount")))


def _claim(item: dict, actor: str, batch: str | None) -> None:
    with store.write() as c:
        done = c.execute(
            sa.update(P)
            .where(P.c.id == item["id"], P.c.content_hash == item["content_hash"], P.c.state == item["state"])
            .values(state="applying", batch=batch, decided_at=store.now(), decided_by=actor, reason=None)
        )
        if done.rowcount != 1:
            raise Refused("This item changed in the meantime. Look at it again.")
        schedules.claim(c, item)
        store.note(c, "approved", item["ref"], actor, content=item["content_hash"], batch=batch)


def _alone(step: dict) -> bool:
    rule = policy.of_step(step["method"], step["template"])
    return bool(rule and rule.alone)


async def _do(request, item, step, jar, closing_password):
    from app.services import served_companies

    if _alone(step):
        ready, why = await run_in_threadpool(statements.at_last, item["ref"], step)
        if ready is None:
            await run_in_threadpool(_not_sent, step, why, "refused")
            return "refused", None
    else:
        earlier = await run_in_threadpool(get, item["ref"])
        try:
            ready = fill_in(step, earlier["steps"])
        except Refused as exc:
            await run_in_threadpool(_not_sent, step, str(exc))
            return "failed", None
    save_id = await run_in_threadpool(_start, step)
    mail = step["template"].endswith("/email")
    before = await run_in_threadpool(checks.last_email) if mail else None
    outcome = {}

    async def on_answer(answer):
        outcome["is"] = await run_in_threadpool(_record, ready, save_id, answer, before if mail else None)
        await run_in_threadpool(_say_it_whole, item["ref"])  # an answer nobody waited for can be the last one

    mark = {"ref": item["ref"], "save_id": save_id, "company": served_companies.current_file() or ""}
    answer = await replay.send(request, ready, mark, jar, on_answer, closing_password)
    return ("unclear" if answer is None else outcome["is"]), answer


def _with_refs(step: dict, look_up) -> dict:
    """The step with every "$n.id" replaced by what `look_up` says of it."""
    from app.edition.gatekeeper import _REF_IN

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        whole = _REF_IN.fullmatch(value) if isinstance(value, str) else None
        return look_up(whole) if whole else value

    path = "/".join(str(fill(p)) for p in step["path"].split("/"))
    return {**step, "path": path, "body": fill(step["body"]), "query": [[k, fill(v)] for k, v in step["query"] or []]}


def fill_in(step: dict, steps: list[dict]) -> dict:
    """The step with every "$n.id" replaced by what step n made."""
    made = {s["position"]: s["answer"] for s in steps if s["state"] == "applied"}

    def look_up(m):
        value = made.get(int(m.group(1)))
        for part in m.group(2).split("."):
            value = value[int(part)] if isinstance(value, list) else (value or {}).get(part)
        if value is None:
            raise Refused(f"What {m.group(0)} stands for is not there.")
        return value

    return _with_refs(step, look_up)


def _start(step: dict) -> str:
    from app.services.auth import BOOT_ID

    save_id = uuid.uuid4().hex
    with store.write() as c:
        c.execute(
            sa.update(T).where(T.c.id == step["id"])
            .values(state="applying", save_id=save_id, boot_id=BOOT_ID, started_at=store.now(), error=None, answer=None, records=None, status_code=None)
        )
    return save_id


def _not_sent(step: dict, why: str | None, state: str = "failed") -> None:
    with store.write() as c:
        c.execute(sa.update(T).where(T.c.id == step["id"]).values(state=state, error=why))


def written_under(save_id: str) -> list:
    """[[table, id], ...] of the records one step made or changed."""
    from app.models.audit import AuditLog

    db = database.SessionLocal()
    try:
        rows = db.query(AuditLog.table_name, AuditLog.record_id).filter(AuditLog.save_id == save_id).order_by(AuditLog.id)
        return [list(r) for r in dict.fromkeys(tuple(r) for r in rows)]
    finally:
        db.close()


KEPT = ("id", "invoice_ids", "invoice_number", "bill_number", "total", "amount", "status", "note", "occurrence", "next_due", "name")


def _record(step: dict, save_id: str, answer, mail_before) -> str:
    """What the answer and the books say happened."""
    wrote = written_under(save_id)
    if mail_before is not None:
        state, error = checks.email_outcome(step["path"], mail_before, answer)
    elif answer.ok and not wrote and (why := statements.nothing_came(step, answer)):
        state, error = "failed", why
    elif answer.ok:
        state, error = "applied", None
    elif wrote:
        state, error = "unclear", "Something was written, but the app reported a problem: " + answer.sentence()
    elif _alone(step) and answer.status in (400, 403, 404, 409, 422):  # about this one line; signed out or broken is about all
        state, error = "refused", answer.sentence()
    else:
        state, error = "failed", answer.sentence()
    kept = {k: answer.json[k] for k in KEPT if k in answer.json} if answer.ok and isinstance(answer.json, dict) else None
    kept = _as_made(step["method"], step["template"], kept)
    with store.write() as c:
        c.execute(
            sa.update(T).where(T.c.id == step["id"], T.c.save_id == save_id)
            .values(state=state, status_code=answer.status, error=error, answer=json.dumps(kept, default=str), records=json.dumps(wrote))
        )
        # the wait was given up on before the answer came: say what it was
        _settle_row(c, step["id"])
    return state


def _settle_row(c, step_id: int) -> None:
    pid = c.execute(sa.select(T.c.proposal_id).where(T.c.id == step_id)).scalar()
    row = c.execute(sa.select(P).where(P.c.id == pid)).first()
    if row is not None and row.state in ("unclear", "failed"):
        _conclude(c, row, row.decided_by)


def _finish(proposal_id: int, ref: str, actor: str) -> None:
    with store.write() as c:
        row = c.execute(sa.select(P).where(P.c.id == proposal_id)).first()
        _conclude(c, row, actor)


def _conclude(c, row, actor) -> None:
    """The item's state from its steps'."""
    states = [s for (s,) in c.execute(sa.select(T.c.state).where(T.c.proposal_id == row.id).order_by(T.c.position))]
    error = c.execute(
        sa.select(T.c.error).where(T.c.proposal_id == row.id, T.c.state.in_(("failed", "unclear", "applying"))).order_by(T.c.position)
    ).scalar()
    done = sum(s in ("applied", "refused") for s in states)
    said = f"Done as far as step {done} of {len(states)}. " if 0 < done < len(states) else ""
    if done == len(states):
        values = {"state": "applied", "open_hash": None, "reason": statements.how_it_ended(c, row) if row.kind == "statement" else None}
    elif any(s in ("unclear", "applying") for s in states):
        values = {"state": "unclear", "reason": said + (error or "PraxeumBooks does not know yet whether this went through.")}
    else:
        values = {"state": "failed", "reason": said + (error or ("The rest has not been done yet." if done else "It did not go through. Nothing was posted."))}
    if values["state"] != row.state or values["reason"] != row.reason:
        c.execute(sa.update(P).where(P.c.id == row.id).values(**values))
        store.note(c, values["state"], row.ref, actor, reason=values["reason"])
    schedules.concluded(c, row)
    new_schedule.asks(c, row, actor)


def settle() -> None:
    """Items an earlier start of the app left in the middle: the books say
    what became of each. Called when the Inbox is read."""
    from app.services.auth import BOOT_ID

    with store.read() as c:
        if c is None:
            return
        # A server on Postgres runs several workers, each a start of its own:
        # there a step is left behind only when nobody can be at it any more.
        several = c.dialect.name == "postgresql"
        left = c.execute(
            sa.select(T).join(P, P.c.id == T.c.proposal_id)
            .where(T.c.state == "applying", T.c.boot_id != BOOT_ID, P.c.state.in_(("applying", "unclear")),
                   T.c.started_at < _minutes_ago(10) if several else sa.true())
        ).all()
        lost = c.execute(
            sa.select(P).where(P.c.state == "applying", ~sa.exists().where(T.c.proposal_id == P.c.id, T.c.state == "applying"),
                               P.c.decided_at <= (_minutes_ago(10) if several else max(_STARTED, _minutes_ago(10))))
        ).all()
    for row in left:
        wrote = written_under(row.save_id)
        makes = _makes(row.method, row.template)
        made = _made(makes, wrote)
        if row.template.endswith("/email"):
            with store.read() as c:
                steps = [_step(s) for s in c.execute(sa.select(T).where(T.c.proposal_id == row.proposal_id))]
            try:
                path = fill_in(_step(row), steps)["path"]  # "$1.invoice_ids.0" is the invoice step 1 made
                state, error = checks.email_outcome(path, None, None, since=row.started_at)
            except Refused:
                state, error = "unclear", "PraxeumBooks was closed in the middle of this, so it cannot say whether the email went out."
        elif made or (wrote and not makes):
            state, error = "applied", None
        elif wrote:
            state, error = "unclear", "PraxeumBooks was closed in the middle of this. Something was written, but not the entry itself. Look in your books."
        else:
            state, error = "failed", "PraxeumBooks was closed before this was posted. Nothing was written."
        answer = _as_made(row.method, row.template, _answer_for(made)) if state == "applied" else None
        with store.write() as c:
            c.execute(sa.update(T).where(T.c.id == row.id, T.c.state == "applying").values(state=state, error=error, records=json.dumps(wrote), answer=json.dumps(answer)))
            item = c.execute(sa.select(P).where(P.c.id == row.proposal_id)).first()
            _conclude(c, item, "system")
        _say_it_whole(item.ref)
        _find_on_the_bank_page(get(item.ref))
    for row in lost:
        with store.write() as c:
            _conclude(c, c.execute(sa.select(P).where(P.c.id == row.id)).first(), "system")
        _find_on_the_bank_page(get(row.ref))
    _bank_lines_of_the_last_start()


_looked_after: set = set()  # the companies this start has done it for


def _bank_lines_of_the_last_start() -> None:
    """The entry was made and said so, and the app was closed before its line
    on the bank page was found. Looked for once more, once in each start."""
    from app.services import served_companies

    company = served_companies.current_file() or ""
    if company in _looked_after:
        return
    _looked_after.add(company)
    with store.read() as c:
        found = c.execute(sa.select(P.c.ref).where(P.c.state == "applied", P.c.decided_at >= _minutes_ago(3 * 24 * 60), P.c.decided_at <= _STARTED)).scalars().all()
    for ref in found:
        try:
            _find_on_the_bank_page(get(ref))
        except Exception:  # the next yes, or the next lines of the bank, find it
            log.exception("The bank line of item %s could not be looked for", ref)


def _makes(method: str, template: str) -> str | None:
    rule = policy.rule(method, template)
    return rule.makes if rule else None


def _made(makes: str | None, wrote: list) -> int | None:
    """The record the step was for, among what it wrote."""
    return next((i for t, i in wrote if t == makes), None)


def _answer_for(made: int | None) -> dict:
    """What stands in for an answer that was lost."""
    return {"id": made, "invoice_ids": [made]}


def _as_made(method: str, template: str, answer: dict | None) -> dict | None:
    """The answer, with what the entry says now that it has just been made:
    undo compares it (checks.why_keep)."""
    rule = policy.rule(method, template)
    record = _record_of({"answer": answer}, rule)
    says = checks.what_it_says(rule.kind, record) if rule and record else None
    return {**answer, "says": says} if says else answer


def _minutes_ago(n: int) -> str:
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) - timedelta(minutes=n)).isoformat(timespec="seconds")


def resolve(ref: str, went_through: bool, actor: str) -> dict:
    """The person looked and says what happened to an unclear item."""
    item = get(ref)
    if item["state"] != "unclear":
        raise Refused("This item is not waiting for that.")
    asked = [s for s in item["steps"] if s["state"] in ("unclear", "applying")]
    if any(replay.running(s["save_id"]) for s in asked):
        raise Refused("PraxeumBooks is still working on this. Look again in a minute.")
    found = {s["id"]: _made(_makes(s["method"], s["template"]), written_under(s["save_id"])) for s in asked if s["save_id"]}
    if not went_through and any(found.values()):
        # approving it once more would enter it twice
        raise Refused("It is in your books: it went through. Say so, and then undo it if it should not be there.")
    answers = {s["id"]: _as_made(s["method"], s["template"], _answer_for(found.get(s["id"]))) for s in asked}
    with store.write() as c:
        for s in asked:
            c.execute(
                sa.update(T).where(T.c.id == s["id"], T.c.state.in_(("unclear", "applying")))
                .values(
                    state="applied" if went_through else "failed",
                    error=None if went_through else "You said this did not go through.",
                    answer=json.dumps(s["answer"] or answers[s["id"]]) if went_through else None,
                )
            )
        store.note(c, "resolved", ref, actor, went_through=went_through)
        _conclude(c, c.execute(sa.select(P).where(P.c.id == item["id"])).first(), actor)
    _say_it_whole(ref)
    _find_on_the_bank_page(get(ref))
    return get(ref)


# -- taken back ----------------------------------------------------------------

UNDO_FROM = ("applied", "failed", "rejected")


def _voided(item: dict) -> bool:
    """A void is final. Taking back only what was entered in its place would
    leave neither in the books."""
    return any(s["state"] == "applied" and (r := policy.rule(s["method"], s["template"])) and r.kind == "void" for s in item["steps"])


def can_undo(item: dict) -> bool:
    """Whether undo has something to take back here, and the books let it."""
    if item["kind"] == "statement":
        return item["state"] in UNDO_FROM and statements.can_take_back(item)
    return item["state"] in UNDO_FROM and not _voided(item) and any(checks.undoable(s) for s in item["steps"])


async def undo(request, ref: str, actor: str, *, jar=None) -> dict:
    """The entries voided the ordinary way, last one first, as this person.
    It stops at the first one the app refuses (paid, reconciled, closed)."""
    async with _lock():
        item = await run_in_threadpool(get, ref)
        if item["state"] not in UNDO_FROM or not any(s["state"] == "applied" for s in item["steps"]):
            raise Refused("Only an item that is done can be undone.")
        if item["kind"] == "statement":
            return await statements.take_back(request, item, actor, jar or replay.Jar(request))
        if _voided(item):
            raise Refused("This cannot be undone here: it voided an entry, and a void is final. Nothing was changed. If you need the voided entry, enter it again. If this made a new one, open that and void it there.")
        if not any(s["state"] == "applied" and (r := policy.rule(s["method"], s["template"])) and r.undo for s in item["steps"]):
            raise Refused("This cannot be undone here. Open the entry to change or void it.")
        jar = jar or replay.Jar(request)
        problem, in_use = None, {}
        for step in reversed(item["steps"]):
            rule = policy.rule(step["method"], step["template"])
            record = _record_of(step, rule)
            if not rule or not rule.undo or record is None or step["state"] != "applied":
                continue
            kept = await run_in_threadpool(checks.why_keep, rule.kind, record, step["answer"])
            if kept:
                problem = kept
                if rule.kind in ("vendor", "customer", "item"):
                    in_use[step["id"]] = kept
                continue
            method, path = rule.undo
            back = {"method": method, "path": path.replace("{id}", str(record)), "query": [], "body": None}
            said = {}

            async def on_answer(answer, step=step, said=said):
                done = answer.ok or bool(_ALREADY_VOID.search(answer.sentence()))
                said["done"], said["why"] = done, answer.sentence()
                if "x-closing-date-override" in answer.headers:  # the entry's own page asks for it, the Inbox does not
                    said["why"] += " To do that, open the entry and void it there."
                if done:
                    await run_in_threadpool(_undone, step["id"])

            from app.services import served_companies

            mark = {"ref": ref, "save_id": uuid.uuid4().hex, "company": served_companies.current_file() or ""}
            await replay.send(request, back, mark, jar, on_answer)
            if not said.get("done"):
                problem = said.get("why") or "PraxeumBooks does not know yet whether this was undone."
                break
        await run_in_threadpool(_after_undo, item, actor, problem, in_use)
        return await run_in_threadpool(get, ref)


def _record_of(step: dict, rule) -> int | None:
    answer = step["answer"] or {}
    if rule and rule.kind == "recurring":
        return (answer.get("invoice_ids") or [None])[0] or answer.get("id")
    return answer.get("id")


def _undone(step_id: int) -> None:
    with store.write() as c:
        c.execute(sa.update(T).where(T.c.id == step_id).values(state="undone"))


def _after_undo(item: dict, actor: str, problem: str | None, in_use: dict) -> None:
    """`in_use`: {step: why its record stays}. A vendor that other entries use
    by now is no part of this entry any more: with the money out, it is undone.
    An item that stopped halfway still waits for a "not this"."""
    with store.write() as c:
        steps = c.execute(sa.select(T).where(T.c.proposal_id == item["id"])).all()
        left = [s for s in steps if s.state == "applied" and (r := policy.rule(s.method, s.template)) and r.undo]
        if item["state"] == "applied" and any(s.state == "undone" for s in steps) and all(s.id in in_use for s in left):
            left = []
        if left:
            c.execute(sa.update(P).where(P.c.id == item["id"]).values(reason=f"Not all of it could be undone. {problem or ''}".strip()))
        else:
            c.execute(sa.update(P).where(P.c.id == item["id"]).values(state="undone", reason=" ".join(in_use.values()) or None, open_hash=None))
        new_schedule.gone(c, steps)
        store.note(c, "undone" if not left else "undo_stopped", item["ref"], actor, problem=problem)
