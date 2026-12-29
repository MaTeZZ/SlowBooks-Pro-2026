"""The sign-off of a month: who, when, over which figures, with what left open.

Whether it still holds is worked out each time it is read, from the ledger. A
figure put back makes it valid again. Nothing is locked, and nothing in the
books is changed.
"""

import hashlib
import json
import threading
import time

import sqlalchemy as sa

from app import database
from app.edition import month as m, store
from app.edition.month import checklist, ledger
from app.models.email_log import EmailLog
from app.services import cash_basis

S = store.month_signoffs
BACK = 12  # months watched for a change
UNTIL = 20  # of the next month: so long the Inbox says that a month is over
CASH_EVERY = 15 * 60  # the cash basis takes a second to read in a large company
SETTING = "month_line"
COUNTED = {"accrual": "by the date of each invoice and bill", "cash": "when money comes in or goes out"}


def _print(db, month: str, basis: str) -> dict:
    return {"basis": basis, "ledger": ledger.print_of(db, month), "cash": ledger.cash_of(db, [month])[month] if basis == "cash" else None}


def seen_hash(print_: dict, left: list) -> str:
    """Of what was on the page: every figure, and what was left to do."""
    said = json.dumps([print_, [[i["key"], i["seen"]] for i in left]], sort_keys=True)
    return hashlib.sha256(said.encode()).hexdigest()


def _open(rows: list[checklist.Item]) -> list[dict]:
    return [{"key": i.key, "title": i.title, "text": i.text, "seen": i.seen} for i in checklist.left(rows)]


def latest(c, month: str | None = None) -> dict[str, dict]:
    """{month: its last sign-off}"""
    if c is None:
        return {}
    newest = sa.select(sa.func.max(S.c.id)).group_by(S.c.month)
    q = sa.select(S).where(S.c.id.in_(newest if month is None else newest.where(S.c.month == month)))
    return {r.month: {**r._mapping, "print": json.loads(r.print), "open": json.loads(r.open or "[]")} for r in c.execute(q)}


def shown(db, month: str, rows: list[checklist.Item], role: str, may: bool) -> dict:
    """What the page shows of it, and what a yes would be a yes to."""
    now, left = _print(db, month, cash_basis.company_basis(db)), _open(rows)
    out = {"state": "none", "by": None, "at": None, "note": None, "sentence": "", "open": [], "changed": None, "may": may and m.over(month), "seen": seen_hash(now, left)}
    with store.read() as c:
        kept = latest(c, month).get(month)
    if kept is None:
        return out
    basis = kept["print"]["basis"]
    cash = now["cash"] if basis == now["basis"] else ledger.cash_of(db, [month])[month] if basis == "cash" else None
    changed = ledger.changed(db, kept, now["ledger"], cash, role=role)
    if changed is None and basis != now["basis"]:  # the page says other figures than he signed
        said = f"Your reports now count {COUNTED[now['basis']]}. Then they counted {COUNTED[basis]}."
        changed = {"accounts": [], "entries": [], "sentence": said}
    when = m.local(kept["at"])
    signed = f"Signed off by {kept['by']} on {m.day(when)}."
    out |= {"state": "changed" if changed else "signed", "by": kept["by"], "at": kept["at"], "note": kept["note"], "open": [i["title"] for i in kept["open"]], "changed": changed}
    out["sentence"] = f"{signed} Not valid any more: {changed['sentence']}" if changed else signed
    return out


def sign(db, month: str, actor: str, role: str, seen: str, note: str | None, figures: dict) -> None:
    if not m.over(month):
        raise m.Refused(f"{m.name(month)} is not over yet. Sign it off when it is.")
    # the log's last row first: what is saved while this reads counts as after it
    audit_id = ledger.last_change(db)
    now, left = _print(db, month, cash_basis.company_basis(db)), _open(checklist.items(db, month, role))
    if seen_hash(now, left) != seen:
        raise m.Refused("Something has changed since you opened this page. Look at it again, then sign off.")
    note = (note or "").strip() or None
    if left and not note:
        raise m.Refused("Something is still left to do. Write a few words why you sign off anyway.", 422)
    db.rollback()  # the reading is over: SQLite has one writer at a time
    with store.write() as c:
        c.execute(sa.insert(S).values(month=month, at=store.now(), by=actor, audit_id=audit_id, print=json.dumps(now), figures=json.dumps(figures), open=json.dumps(left), note=note))
        store.note(c, "month_signed", None, actor, month=month, left=[i["key"] for i in left])


# -- the line in the Inbox -----------------------------------------------------

_kept: dict = {}  # {(company, role): (what it was worked out from, when, the answer)}
_cash: dict = {}  # {company: (when, for which sign-offs, {month: its cash basis})}
_lock = threading.Lock()


def state(db, role: str) -> tuple:
    """The same as long as nothing was saved, signed or sent, and no new day
    has begun."""
    from app.models.audit import AuditLog

    last = db.execute(sa.select(AuditLog.id, AuditLog.save_id, AuditLog.timestamp).order_by(AuditLog.id.desc()).limit(1)).first()
    with store.read() as c:
        said = None if c is None else c.execute(sa.select(store.evidence.c.id, store.evidence.c.at).order_by(store.evidence.c.id.desc()).limit(1)).first()
    return database.served_company(), m.today(), role, tuple(last or ()), tuple(said or ()), db.scalar(sa.select(sa.func.max(EmailLog.id)))


def line(role: str) -> dict | None:
    """{n, lines: [{month, text, changed}]} for the Inbox, or None. Asked once a
    minute by every open window."""
    db = database.SessionLocal()
    try:
        of, at = state(db, role), (database.served_company(), role)

        def fresh():
            known = _kept.get(at)
            return known if known and known[0] == of and time.monotonic() - known[1] < CASH_EVERY else None

        if not fresh():
            with _lock:  # once, not for every window
                if not fresh():
                    _kept[at] = of, time.monotonic(), _line(db)
        return _kept[at][2]
    finally:
        db.close()


def _line(db) -> dict | None:
    today, last = m.today(), m.moved(m.of(m.today()), -1)
    with store.read() as c:
        signed = latest(c)
    lines = [{"month": k, "text": f"{m.name(k)} changed after it was signed off.", "changed": True} for k in _changed(db, signed)]
    n = len(lines)
    # "Not for me" ends this one. That a signed month is not what was signed is said always
    if today.day <= UNTIL and last not in signed and store.setting(SETTING) != "0" and _entries_in(db, last):
        lines.append({"month": last, "text": f"{m.name(last)} is over. See what is left.", "changed": False})
    return {"n": n, "text": lines[0]["text"], "lines": lines} if lines else None


def _entries_in(db, month: str) -> bool:
    from app.models.transactions import Transaction

    first, last = m.ends(month)
    return db.scalar(sa.select(Transaction.id).where(Transaction.date >= first, Transaction.date <= last).limit(1)) is not None


def _changed(db, signed: dict) -> list[str]:
    """The signed months of the last year whose figures are not what they were."""
    since, basis = m.moved(m.of(m.today()), -BACK), cash_basis.company_basis(db)
    signed = {k: s for k, s in signed.items() if k >= since}
    if not signed:
        return []
    now = ledger.prints(db, sorted(signed))
    on_cash = sorted(k for k, s in signed.items() if s["print"]["basis"] == "cash")
    cash = _cash_now(db, on_cash, max(s["id"] for s in signed.values())) if on_cash else {}
    return sorted(k for k, s in signed.items() if s["print"]["basis"] != basis or not ledger.same(s["print"], now[k], cash.get(k)))


def _cash_now(db, months: list[str], newest: int) -> dict:
    """Read again at most every 15 minutes, and after a sign-off, which is of
    what was there at that moment."""
    company = database.served_company()
    at, of, found = _cash.get(company, (0.0, None, {}))
    if of != (newest, tuple(months)) or time.monotonic() - at >= CASH_EVERY:
        found = ledger.cash_of(db, months)
        _cash[company] = time.monotonic(), (newest, tuple(months)), found
    return found
