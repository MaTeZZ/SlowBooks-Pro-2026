"""What the ledger says of a month, kept at the sign-off and held against it
afterwards.

The ledger itself is the proof: the change log also has a row for a payment
made in December or a reconciliation, which move no figure of November, and
none for a payment put on another invoice, which moves one on the cash basis.
"""

from decimal import Decimal

import sqlalchemy as sa

from app.edition import month as m
from app.models.accounts import Account, AccountType
from app.models.audit import AuditLog
from app.models.transactions import BASIS_CASH, READ_CASH, Transaction, TransactionLine
from app.services import cash_basis

RESULT = (AccountType.INCOME, AccountType.COGS, AccountType.EXPENSE)
UNSAID = "The change log does not say why. The books may have been restored from a backup."
RETYPED = " (another kind of account now)"
MOST = 5  # entries named
_L, _T = TransactionLine, Transaction


def _cents(amount) -> int:
    # SQLite adds up in floating point: the half cent decides nothing here
    return int((Decimal(str(amount or 0)) * 100).to_integral_value())


def _net():
    return sa.func.coalesce(sa.func.sum(_L.debit - _L.credit), 0)


def _types(db, ids) -> dict:
    """ "expense", "asset:bank": an account made another kind counts elsewhere,
    with not one line of the ledger moved."""
    rows = db.execute(sa.select(Account.id, Account.account_type, Account.bank_kind).where(Account.id.in_(ids)))
    return {i: f"{t.value}:{bank}" if bank else t.value for i, t, bank in rows}


# Upstream reads every ledger line without those of the cash basis unless it is
# asked for them; that is said here once more, as a sign-off depends on it.


def print_of(db, month: str) -> dict:
    """{account: [type, before the month, in the month]}, debit less credit in
    cents. An account where both are nothing is left out: an entry made and
    voided moves no figure."""
    first, last = m.ends(month)
    before = sa.case((_T.date < first, _L.debit - _L.credit), else_=0)
    rows = db.execute(
        sa.select(_L.account_id, sa.func.sum(before), _net())
        .join(_T, _T.id == _L.transaction_id)
        .where(_T.date <= last, _L.basis != BASIS_CASH)
        .group_by(_L.account_id)
    ).all()
    found = {i: (_cents(b), _cents(whole) - _cents(b)) for i, b, whole in rows}
    types = _types(db, found)
    return {str(i): [types.get(i), *sums] for i, sums in found.items() if any(sums)}


def _by_month(db, months: list[str], reading: str | None = None):
    """{(account, year, month): cents} up to the last of these months. Of the
    cash basis only these months, and what makes the result."""
    year, n = sa.extract("year", _T.date), sa.extract("month", _T.date)
    q = sa.select(_L.account_id, year, n, _net()).join(_T, _T.id == _L.transaction_id).where(_T.date <= m.ends(max(months))[1])
    if reading:
        q = q.join(Account, Account.id == _L.account_id).where(_T.date >= m.ends(min(months))[0], Account.account_type.in_(RESULT))
        q = q.execution_options(**cash_basis.reading(reading))
    else:
        q = q.where(_L.basis != BASIS_CASH)
    return {(i, f"{int(y):04d}-{int(k):02d}"): _cents(net) for i, y, k, net in db.execute(q.group_by(_L.account_id, year, n))}


def prints(db, months: list[str]) -> dict[str, dict]:
    """The same as print_of for several months, from one query."""
    cells = _by_month(db, months)
    types = _types(db, {i for i, _ in cells})
    out = {}
    for month in months:
        found: dict = {}
        for (i, k), cents in cells.items():
            if k <= month:
                sums = found.setdefault(i, [0, 0])
                sums[k == month] += cents
        out[month] = {str(i): [types.get(i), *sums] for i, sums in found.items() if any(sums)}
    return out


def cash_of(db, months: list[str]) -> dict[str, dict]:
    """{month: {account: cents}}: the Profit & Loss of each month as money moved.
    Another invoice for a payment changes it, and not one line of the ledger."""
    cells, out = _by_month(db, months, READ_CASH), {k: {} for k in months}
    for (i, k), cents in cells.items():
        if k in out and cents:
            out[k][str(i)] = cents
    return out


def last_change(db) -> int:
    return db.scalar(sa.select(sa.func.max(AuditLog.id))) or 0


# -- what changed since --------------------------------------------------------


def same(kept: dict, now: dict, cash_now: dict | None) -> bool:
    return kept["ledger"] == now and (kept.get("cash") is None or kept["cash"] == cash_now)


def changed(db, signoff: dict, now: dict, cash_now: dict | None, *, role: str) -> dict | None:
    """What is not as it was when the month was signed off, and who changed it.
    None when every figure is the same."""
    kept = signoff["print"]
    if same(kept, now, cash_now):
        return None
    moved = _accounts(db, kept, now, cash_now)
    hidden = m.payroll_accounts(db) if role != "admin" else set()
    accounts = []
    if any(a["id"] in hidden for a in moved):
        # what left the bank with it is what somebody was paid
        accounts.append({"name": "Payroll", "before": None, "now": None})
        banks = set(db.scalars(sa.select(Account.id).where(Account.bank_kind.isnot(None))))
        moved = [{**a, "before": None, "now": None} if a["id"] in banks else a for a in moved]
    accounts += [{k: a[k] for k in ("name", "before", "now")} for a in moved if a["id"] not in hidden]
    entries = []
    if role != "readonly":  # the change log is not for a sign-in that only reads
        entries = _entries(db, signoff, {a["id"] for a in moved}, cash=kept.get("cash") != cash_now, admin=role == "admin")
    first = accounts[0]
    if first["before"] is None or first["name"].endswith(RETYPED):
        said = f"{first['name']} changed."
    else:
        said = f"{first['name']} was {m.dollars(first['before'])} and is {m.dollars(first['now'])}."
    if role != "readonly":
        said += f" {entries[0]['text']}" if entries else f" {UNSAID}"
    return {"accounts": accounts, "entries": entries, "sentence": said}


def _accounts(db, kept: dict, now: dict, cash_now: dict | None) -> list[dict]:
    """The accounts that moved, the result's first: that is what the page said."""
    was, ledger, cash = kept["ledger"], [], []
    names = {i: (n, t) for i, n, t in db.execute(sa.select(Account.id, Account.name, Account.account_type))}
    results = {t.value for t in RESULT}
    normal = {AccountType.ASSET.value, AccountType.EXPENSE.value, AccountType.COGS.value}

    def row(i, title, type_, before, after, rank):
        sign = 1 if (type_ or "").split(":")[0] in normal else -1
        return {"id": int(i), "name": title, "before": m.exact(Decimal(sign * before) / 100), "now": m.exact(Decimal(sign * after) / 100), "rank": (rank, -abs(after - before), int(i))}

    on_cash = kept.get("cash") is not None
    for i in {*was, *now}:
        old, new = was.get(i), now.get(i)
        if old == new:
            continue
        old, new = old or [new[0], 0, 0], new or [old[0], 0, 0]
        title = names.get(int(i), ("An account that is gone", None))[0]
        if old[0] != new[0]:
            title += RETYPED
        kinds = {(k or "").split(":")[0] for k in (old[0], new[0])}
        if kinds & results:
            if old[2] != new[2] or old[0] != new[0]:
                title += " (by the date of the invoice or bill)" if on_cash else ""
                ledger.append(row(i, title, new[0], old[2], new[2], 3 if on_cash else 0))
            else:  # the year before it, in months that are over as well
                ledger.append(row(i, f"{title} (the months before)", new[0], old[1], new[1], 4))
        else:
            ledger.append(row(i, title, new[0], sum(old[1:]), sum(new[1:]), 2))
    if on_cash:
        for i in {*kept["cash"], *(cash_now or {})}:
            old, new = kept["cash"].get(i, 0), (cash_now or {}).get(i, 0)
            if old != new:
                title, type_ = names.get(int(i), ("An account that is gone", None))
                cash.append(row(i, title, type_ and type_.value, old, new, 0))
    return sorted(ledger + cash, key=lambda a: a["rank"])


def _entries(db, signoff: dict, accounts: set, *, cash: bool, admin: bool) -> list[dict]:
    """The entries behind it, from the change log since the sign-off."""
    from app.services.audit_redaction import without_hr_rows

    since, last = signoff["audit_id"], m.ends(signoff["month"])[1]
    if since is None:
        return []

    def log(table, *more):
        q = db.query(AuditLog).filter(AuditLog.id > since, AuditLog.table_name == table, *more)
        return q if admin else without_hr_rows(q, AuditLog.table_name)

    found: dict[int, list] = {}  # {entry: [its newest row of the log, touches one of the accounts]}

    def put(entry, row, touches):
        if entry is not None:
            known = found.setdefault(int(entry), [row, False])
            known[0] = max(known[0], row, key=lambda r: r.id)
            known[1] = known[1] or touches

    # the lines that are there, by the ledger; the ones that are not, by the log
    there = log("transaction_lines", AuditLog.action != "DELETE").join(_L, _L.id == AuditLog.record_id).join(_T, _T.id == _L.transaction_id)
    for row, line, entry in there.filter(_T.date <= last).with_entities(AuditLog, _L.account_id, _L.transaction_id).execution_options(ledger_basis="all"):
        fields = set(row.changed_fields or ())
        if row.action == "INSERT" or fields & {"debit", "credit", "account_id", "transaction_id", "basis"}:
            put(entry, row, line in accounts or (row.old_values or {}).get("account_id") in accounts)
    for row in log("transaction_lines", AuditLog.action == "DELETE"):
        put((row.old_values or {}).get("transaction_id"), row, (row.old_values or {}).get("account_id") in accounts)
    moved = {}
    text = sa.cast(AuditLog.changed_fields, sa.Text)
    for row in log("transactions", sa.or_(AuditLog.action == "DELETE", sa.and_(AuditLog.action == "UPDATE", text.like('%"date"%')))):
        moved[row.record_id] = row
        put(row.record_id, row, True)
    if cash:  # which invoice or bill a payment is for
        for entry, row in _applied(db, log, last):
            put(entry, row, True)

    known = {t.id: t for t in db.scalars(sa.select(_T).where(_T.id.in_(found)))}
    out, skipped = [], remade(db, [t for t in known.values() if (t.source_type or "").endswith("_void")])
    for entry, (row, touches) in sorted(found.items(), key=lambda kv: -kv[1][0].id):
        t = known.get(entry)
        was = (moved[entry].old_values or {}).get("date") if entry in moved else None
        if not touches or t is None and (was is None or was > last.isoformat()) or t is not None and t.date > last and (was is None or was > last.isoformat()):
            continue
        if entry in skipped:
            continue  # an entry that is changed is voided and made again
        out.append(_said(db, t, row, was, since, admin))
        if len(out) == MOST:
            return out
    for row in log("accounts", AuditLog.action == "UPDATE", sa.or_(text.like('%"account_type"%'), text.like('%"bank_kind"%'))).order_by(AuditLog.id.desc()):
        if row.record_id in accounts and len(out) < MOST:
            on, who = m.local(row.timestamp), row.username or "PraxeumBooks"
            of = db.scalar(sa.select(Account.name).where(Account.id == row.record_id))
            out.append({"when": on and on.isoformat(), "who": who, "hash": "#/accounts", "text": f"{who} made {of or 'an account'} another kind of account{f' on {m.day(on)}' if on else ''}."})
    return out


def remade(db, voids: list) -> set[int]:
    """The ids of those voids whose entry was not taken out but changed:
    voided and made again."""
    from app.services.voids import DOCUMENT_KEYED_VOIDS

    by: dict[str, dict] = {}
    for v in voids:
        by.setdefault(v.source_type or "", {}).setdefault(v.source_id, []).append(v.id)
    out: set[int] = set()
    for kind, sources in by.items():
        model = DOCUMENT_KEYED_VOIDS.get(kind, (_T,))[0]
        if hasattr(model, "replaced_by_id"):
            for i in db.scalars(sa.select(model.id).where(model.id.in_(sources), model.replaced_by_id.isnot(None))):
                out.update(sources[i])
    return out


def _applied(db, log, last):
    from app.models.bills import BillPayment, BillPaymentAllocation
    from app.models.payments import Payment, PaymentAllocation

    for table, model, key, paid in (
        ("payment_allocations", PaymentAllocation, "payment_id", Payment),
        ("bill_payment_allocations", BillPaymentAllocation, "bill_payment_id", BillPayment),
    ):
        there = dict(db.execute(sa.select(model.id, getattr(model, key))).all())
        for row in log(table):
            values = row.old_values if row.action == "DELETE" else row.new_values
            payment = db.get(paid, (values or {}).get(key) or there.get(row.record_id) or 0)
            if payment is not None and payment.date <= last and payment.transaction_id:
                yield payment.transaction_id, row


def _said(db, t, row, was, since: int, admin: bool) -> dict:
    """ "ben changed an expense of Nov 14 on Dec 12." """
    from app.services import bank_register
    from app.services.closing_date_exceptions import _label, record_word
    from app.services.terminology import terms_from_db

    on, who = m.local(row.timestamp), row.username or "PraxeumBooks"
    when = f" on {m.day(on)}" if on else ""
    out = {"when": on and on.isoformat(), "who": who, "hash": None}
    kind = (t.source_type or "") if t is not None else ""
    if not admin and kind in m.PAYROLL:
        return {**out, "text": f"{who} changed payroll{when}."}
    if t is None:
        return {**out, "text": f"{who} deleted {_an(record_word('transactions'))} of {m.day(m.date.fromisoformat(was))}{when}."}
    void = kind.endswith("_void")
    word = bank_register.source_word(kind.removesuffix("_void").removesuffix("_edit"), terms_from_db(db), t.source_kind)
    word = word if word[:3] == "IIF" else word[:1].lower() + word[1:]
    label = _label({"description": (t.description or "").removeprefix("VOID ")})
    for start in (word, "cc charge"):  # "Expense: Elm Street" says expense twice
        if label.casefold().startswith(start):
            label = label[len(start) :].lstrip(" :-")
    named = f" ({label[:60]})" if label else ""
    link = bank_register.source_link(t)
    out["hash"] = (link or f"/#/journal/{t.id}").removeprefix("/")
    of = m.day(t.date)
    if was and was != t.date.isoformat():
        return {**out, "text": f"{who} moved {_an(word)}{named} from {m.day(m.date.fromisoformat(was))} to {of}{when}."}
    new = db.scalar(sa.select(AuditLog.id).where(AuditLog.id > since, AuditLog.table_name == "transactions", AuditLog.record_id == t.id, AuditLog.action == "INSERT").limit(1))
    verb = "voided" if void else "changed" if t.replaces_id or kind.endswith("_edit") or not new else "entered"
    return {**out, "text": f"{who} {verb} {_an(word)}{named} of {of}{when}."}


def _an(word: str) -> str:
    return f"{'an' if word[:1].lower() in 'aeiou' else 'a'} {word}"
