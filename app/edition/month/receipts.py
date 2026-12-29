"""Money that went out in the month and has no paper.

Not a tax rule: from an amount on that the owner sets. An entry that was
changed is a new one, and upstream leaves its receipt on the old one, so what
it replaces is looked at too.
"""

from decimal import Decimal
from typing import NamedTuple

import sqlalchemy as sa

from app.edition import month as m, proposals, store
from app.edition.month.marks import Marks
from app.models.accounts import Account
from app.models.attachments import Attachment
from app.models.bills import Bill, BillLine, BillStatus
from app.models.transactions import Transaction, TransactionLine

FROM = Decimal("75.00")
SETTING = "month_receipt_from"
MOST = 50
OUT = ("expense", "cc_charge", "bank_entry")
# an entry is its own document under any of these: one shown as "Check" may
# have its file under either
_ENTRY = (*OUT, "journal_entry")
_L, _T = TransactionLine, Transaction


class Paid(NamedTuple):
    """Money that went out, or a bill."""

    kind: str  # expense | cc_charge | bank_entry | bill
    id: int
    date: object
    payee: str
    amount: Decimal  # in the company's own currency
    replaces: int | None
    account: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    @property
    def hash(self) -> str:
        where = {"expense": "expenses", "cc_charge": "cc-charges", "bank_entry": "journal", "bill": "bills"}
        return f"#/{where[self.kind]}/{self.id}"


def limit() -> Decimal:
    said = proposals.money(store.setting(SETTING))
    return FROM if said is None else said  # 0 is a choice


def went_out(db, first, last) -> list[Paid]:
    """Every expense, card charge and register entry with money going out, and
    every bill, dated in these days and not void."""
    from app.services import bank_register
    from app.services.contact_balances import home_amount

    void = sa.orm.aliased(_T)
    entries = db.scalars(
        sa.select(_T).where(
            _T.date >= first, _T.date <= last, _T.source_type.in_(OUT),
            ~sa.exists().where(void.source_type == _T.source_type + "_void", void.source_id == _T.id),
        )
    ).all()  # fmt: skip
    # what left the bank or the card. An expense paid from anywhere else (the
    # owner's own pocket) is the sum of what it was paid from.
    sums: dict[int, list] = {}
    dated = sa.and_(_T.date >= first, _T.date <= last, _T.source_type.in_(OUT))
    lines = sa.select(_L.transaction_id, Account.bank_kind.isnot(None), sa.func.sum(_L.credit - _L.debit), sa.func.sum(_L.credit), sa.func.sum(sa.case((Account.bank_kind.is_(None), 1), else_=0)))
    lines = lines.join(_T, _T.id == _L.transaction_id).join(Account, Account.id == _L.account_id).where(dated).group_by(_L.transaction_id, Account.bank_kind.isnot(None))
    for entry, bank, net, credit, others in db.execute(lines):
        at = sums.setdefault(entry, [None, Decimal(0), 0])
        if bank:
            at[0] = net
        at[1] += credit or 0
        at[2] += others or 0
    payees = bank_register.payees_for(db, entries)
    out = []
    for t in entries:
        net, credit, others = sums.get(t.id, (None, 0, 0))
        amount = Decimal(str(net if net is not None else credit)).quantize(Decimal("0.01"))
        if amount > 0 and others:  # both sides a bank account: money that only moved
            out.append(Paid(t.source_type, t.id, t.date, _payee(t, payees), amount, t.replaces_id))
    bills = sa.select(Bill).options(sa.orm.joinedload(Bill.vendor)).where(Bill.date >= first, Bill.date <= last, Bill.status.notin_((BillStatus.VOID, BillStatus.DRAFT)))
    out += [
        Paid("bill", b.id, b.date, b.vendor.name if b.vendor else "", Decimal(str(home_amount(b.total or 0, b.exchange_rate))).quantize(Decimal("0.01")), None)
        for b in db.scalars(bills) if (b.total or 0) > 0
    ]  # fmt: skip
    return out


def _payee(t, payees: dict) -> str:
    name = (payees.get(t.id) or "").strip()
    return "" if name in ("Expense", "Credit Card Charge") else name


def missing(db, month: str, marks: Marks | None = None) -> list[Paid]:
    """Those without a paper that a person has said nothing of, largest first."""
    marks, least = marks or Marks(month), limit()
    rows = [p for p in went_out(db, *m.ends(month)) if p.amount >= least and not marks.always(f"payee:{m.hashed(p.payee)}")]
    chains = _earlier(db, [p for p in rows if p.replaces])
    ids = {p.key: {p.id, *chains.get(p.id, ())} for p in rows}
    entries = {i for p in rows if p.kind != "bill" for i in ids[p.key]}
    bills = {p.id for p in rows if p.kind == "bill"}
    has = _with_paper(db, entries, bills)

    def answered(p):
        kinds = ("bill",) if p.kind == "bill" else OUT
        return any(marks.of(f"{kind}:{i}") for kind in kinds for i in ids[p.key])

    left = [p for p in rows if not any((p.kind == "bill", i) in has for i in ids[p.key]) and not answered(p)]
    return sorted(left, key=lambda p: (-p.amount, p.date, p.key))


def _earlier(db, rows: list[Paid]) -> dict[int, set]:
    """{entry: every one it stands for}"""
    chains = {p.id: {p.replaces} for p in rows}
    ahead = {p.replaces: {p.id} for p in rows}
    while ahead:  # a chain is as long as somebody changed the same entry often
        found, after = db.execute(sa.select(_T.id, _T.replaces_id).where(_T.id.in_(ahead), _T.replaces_id.isnot(None))).all(), {}
        for entry, older in found:
            for newest in ahead[entry]:
                if older not in chains[newest]:  # not twice, whatever the file says
                    chains[newest].add(older)
                    after.setdefault(older, set()).add(newest)
        ahead = after
    return chains


def _with_paper(db, entries: set, bills: set) -> set[tuple[bool, int]]:
    """{(is a bill, its id)} of those with a file, upstream's or ours."""
    A, D = Attachment, store.documents
    q = sa.select(A.entity_type, A.entity_id).where(sa.or_(sa.and_(A.entity_type.in_(_ENTRY), A.entity_id.in_(entries)), sa.and_(A.entity_type == "bill", A.entity_id.in_(bills))))
    has = {(kind == "bill", i) for kind, i in db.execute(q)}
    with store.read() as c:
        if c is not None:
            q = sa.select(D.c.record_type, D.c.record_id).where(D.c.record_id.isnot(None), D.c.record_type.in_(("expense", "bill")))
            has |= {(kind == "bill", i) for kind, i in c.execute(q) if i in (bills if kind == "bill" else entries)}
    return has


def shown(db, month: str) -> dict:
    marks = Marks(month)
    rows = missing(db, month, marks)
    names = _accounts(db, rows[:MOST])
    out = [
        {"key": p.key, "date": p.date.isoformat(), "payee": p.payee, "payee_key": m.hashed(p.payee) if p.payee else None, "amount": m.exact(p.amount), "account": names.get(p.key, ""), "hash": p.hash}
        for p in rows[:MOST]
    ]  # fmt: skip
    return {"from": m.exact(limit()), "rows": out, "more": max(0, len(rows) - MOST), "never": marks.for_good("payee")}


def _accounts(db, rows: list[Paid]) -> dict[str, str]:
    """What each was for: the account with the most of it."""
    best: dict[str, tuple] = {}
    entries, bills = [p.id for p in rows if p.kind != "bill"], [p.id for p in rows if p.kind == "bill"]
    kinds = {p.id: p.kind for p in rows if p.kind != "bill"}
    q = sa.select(_L.transaction_id, Account.name, _L.debit).join(Account, Account.id == _L.account_id).where(_L.transaction_id.in_(entries), _L.debit > 0, Account.bank_kind.is_(None))
    found = [(f"{kinds[i]}:{i}", name, amount) for i, name, amount in db.execute(q)]
    q = sa.select(BillLine.bill_id, Account.name, BillLine.amount).join(Account, Account.id == BillLine.account_id).where(BillLine.bill_id.in_(bills))
    found += [(f"bill:{i}", name, amount) for i, name, amount in db.execute(q)]
    for key, name, amount in found:
        if key not in best or (amount or 0) > best[key][1]:
            best[key] = name, amount or 0
    return {key: name for key, (name, _) in best.items()}
