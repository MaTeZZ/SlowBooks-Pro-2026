"""What a person said of a line: fine as it is, no receipt needed, over."""

import hashlib
import json
import re

import sqlalchemy as sa

from app.edition import month as m, proposals, store

K = store.month_marks
# line -> what may be said of it
_ITEMS = {
    r"bank:\d{1,18}": ("fine",),
    r"(bank_lines|inbox|no_category|drafts|not_sent|bills_due|not_applied|undeposited|repeating|receipts)": ("fine",),
    r"(expense|cc_charge|bank_entry|bill):\d{1,18}": ("none",),
    r"amount:(expense|cc_charge|bank_entry|bill):\d{1,18}": ("fine",),
    r"(account|below_zero|income|cost|from_bank):\d{1,18}|income:receipt\d{1,18}|(bills|billed):\d{1,18}:\d{1,18}": ("fine",),
    r"not_billed:\d{1,18}": ("fine", "gone"),
    r"twice:[0-9,a-f]{1,100}": ("fine",),
    r"gone:[0-9a-f]{16}": ("fine", "gone"),
    r"payee:[0-9a-f]{16}": ("none",),
}  # fmt: skip


def of_these(number, ids) -> str:
    """What the page sends back of a line that counts: its number, and which
    ones they are in 12 letters."""
    return f"{number}:{hashlib.sha256(json.dumps(sorted(map(str, ids))).encode()).hexdigest()[:12]}"[-24:]


class Marks:
    """Those of one month, and those that hold for every month."""

    def __init__(self, month: str):
        with store.read() as c:
            rows = [] if c is None else c.execute(sa.select(K).where(K.c.month.in_((month, m.ALWAYS)))).all()
        self._month = {r.item: r for r in rows if r.month != m.ALWAYS}
        self._always = {r.item: r for r in rows if r.month == m.ALWAYS}

    def of(self, item: str):
        return self._month.get(item)

    def always(self, item: str):
        return self._always.get(item)

    def for_good(self, kind: str) -> list[dict]:
        """Payees nobody wants to be asked about again, to take back."""
        return sorted(({"key": k, "name": r.note or ""} for k, r in self._always.items() if k.startswith(f"{kind}:")), key=lambda r: r["name"].casefold())

    def holds(self, item: str, now, ids: tuple = ()) -> bool:
        """Said, and what it was said of has not grown since: no more, and
        none among them that was not there then."""
        said = self.of(item)
        if said is None or ids and not set(map(str, ids)) <= set(json.loads(said.which or "[]")):
            return False
        return said.seen is None or proposals.money(_number(now)) <= (proposals.money(_number(said.seen)) or 0)

    def unchanged(self, item: str, now) -> bool:
        said = self.of(item)
        return said is not None and (said.seen is None or proposals.money(said.seen) == proposals.money(now))


def _number(seen) -> str:
    return str(seen or "0").partition(":")[0]


def put(month: str, item: str, state: str | None, actor: str, *, always: bool = False, seen: str | None = None, note: str | None = None, ids: tuple = ()) -> None:
    allowed = next((states for pattern, states in _ITEMS.items() if re.fullmatch(pattern, item, re.ASCII)), None)
    if allowed is None or state is not None and state not in allowed:
        raise m.Refused("There is nothing like this on the page. Open Month end again.", 422)
    kind = item.split(":")[0]
    for_all = kind == "payee" or state == "gone"
    if for_all and not always or always and not (for_all or kind == "bank" or kind in ("gone", "not_billed") and state is None):
        raise m.Refused("This can be said for one month only." if always else "This is said for every month.", 422)
    if for_all and state and not (note or "").strip():
        raise m.Refused("note is the payee's name.", 422)
    number = proposals.money(seen and _number(seen))
    if seen is not None and (number is None or not number.is_finite()) or state == "fine" and not always and seen is None:
        raise m.Refused("seen is the number on the line.", 422)
    of = m.ALWAYS if always else month
    with store.write() as c:
        c.execute(sa.delete(K).where(K.c.month == of, K.c.item == item))
        if state is not None:
            c.execute(sa.insert(K).values(month=of, item=item, state=state, seen=seen, which=json.dumps(sorted(map(str, ids))) if ids else None, note=(note or "").strip() or None, by=actor, at=store.now()))
        store.note(c, "month_mark", None, actor, month=of, item=item, state=state)
