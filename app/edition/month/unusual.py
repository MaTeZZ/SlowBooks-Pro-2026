"""What is worth a second look: an amount far above the usual one, an account
far above its earlier months, a payee who is missing, the same amount twice,
a bank account below zero. Each a sentence with its reason, never a verdict.
"""

from datetime import timedelta
from decimal import Decimal
from statistics import median

import sqlalchemy as sa

from app.edition import month as m
from app.edition.month import receipts
from app.edition.month.marks import Marks
from app.models.accounts import Account, AccountType
from app.models.transactions import Transaction, TransactionLine
from app.services import cash_basis

MOST = 10
BACK = 13  # months looked back
ENTRIES, TIMES, MORE = 5, 3, Decimal(100)  # of one payee
MONTHS, TWICE, ABOVE = 5, 2, Decimal(200)  # of one account
GONE = 5
NEAR = timedelta(days=3)  # upstream's window for the same entry twice
_L, _T = TransactionLine, Transaction


def rows(db, month: str, *, admin: bool) -> tuple[list[dict], int]:
    """(the dearest, how many more)"""
    marks, (first, last) = Marks(month), m.ends(month)
    paid = receipts.went_out(db, m.ends(m.moved(month, -BACK))[0], last)
    found = [*_amounts(paid, first), *_accounts(db, month, admin), *(_gone(paid, month, marks) if m.over(month) else ()), *_twice(db, first, last, admin), *_below_zero(db, last)]
    left = [r for r in found if not marks.unchanged(r["key"], r["amount"])]
    left.sort(key=lambda r: (-abs(Decimal(r["amount"])), r["key"]))
    return left[:MOST], max(0, len(left) - MOST)


def _row(key, text, amount, hash_, over=False) -> dict:
    return {"key": key, "text": text, "amount": m.exact(amount), "hash": hash_, "always": over}


def _amounts(paid: list, first) -> list[dict]:
    """An entry three times what its payee usually gets, and 100 more."""
    by: dict[str, list] = {}
    for p in sorted(paid, key=lambda p: (p.date, p.id)):
        if p.payee:
            by.setdefault(m.plain(p.payee), []).append(p)
    out = []
    for entries in by.values():
        for n, p in enumerate(entries):
            if p.date < first:
                continue
            earlier = [e for e in entries[:n] if e.date < p.date]
            if len(earlier) < ENTRIES:
                continue
            usual = median(e.amount for e in earlier)
            if p.amount >= TIMES * usual and p.amount >= usual + MORE:
                since = f"{earlier[0].date:%B}" if m.moved(m.of(p.date), -11) <= m.of(earlier[0].date) else f"{earlier[0].date:%B %Y}"
                out.append(_row(f"amount:{p.key}", f"{p.payee}: {m.dollars(p.amount)}. Usually about {m.dollars(usual)} ({len(earlier)} times since {since}).", p.amount, p.hash))
    return out


def _accounts(db, month: str, admin: bool) -> list[dict]:
    """A category twice its highest of the months before, and 200 more."""
    basis = cash_basis.company_basis(db)
    year, n = sa.extract("year", _T.date), sa.extract("month", _T.date)
    start = m.ends(m.moved(month, -BACK))[0]
    q = (
        sa.select(Account.id, Account.name, year, n, sa.func.sum(_L.debit - _L.credit))
        .join(_L, _L.account_id == Account.id).join(_T, _T.id == _L.transaction_id)
        .where(Account.account_type.in_((AccountType.EXPENSE, AccountType.COGS)), _T.date >= start, _T.date <= m.ends(month)[1])
        .group_by(Account.id, Account.name, year, n).execution_options(**cash_basis.reading(basis))
    )  # fmt: skip
    by: dict[int, dict] = {}
    names = {}
    for i, title, y, k, net in db.execute(q):
        names[i] = title
        by.setdefault(i, {})[f"{int(y):04d}-{int(k):02d}"] = Decimal(str(net or 0)).quantize(Decimal("0.01"))
    hidden = set() if admin else m.payroll_accounts(db)
    out = []
    for i, months in by.items():
        now, before = months.pop(month, Decimal(0)), [v for v in months.values() if v]
        if i in hidden or len(before) < MONTHS or now < TWICE * max(before) or now < max(before) + ABOVE:
            continue
        low, high = m.dollars(min(before)), m.dollars(max(before))
        said = low if low == high else f"{low} to {high}"
        first, last = m.ends(month)
        out.append(_row(f"account:{i}", f"{names[i]} came to {m.dollars(now)}. In {len(before)} earlier months it was {said}.", now, f"#/reports/account-transactions?account_id={i}&start_date={first}&end_date={last}"))
    return out


def _gone(paid: list, month: str, marks: Marks) -> list[dict]:
    by: dict[str, dict] = {}
    called = {}
    for p in paid:
        if p.payee:
            sums = by.setdefault(m.plain(p.payee), {})
            sums[m.of(p.date)] = sums.get(m.of(p.date), 0) + p.amount
            called[m.plain(p.payee)] = p.payee
    before, out = [m.moved(month, -n) for n in range(1, GONE + 1)], []
    for who, months in by.items():
        key = f"gone:{m.hashed(who)}"
        if month in months or marks.always(key) or not all(k in months for k in before):
            continue
        usual = median(months[k] for k in before)
        out.append(_row(key, f"Nothing to {called[who]} this month. It was there in each of the last {GONE} months, about {m.dollars(usual)}.", usual, "#/vendors", over=True) | {"payee": called[who]})
    return out


def _twice(db, first, last, admin: bool) -> list[dict]:
    from app.services.possible_duplicates import possible_duplicates

    out = {}
    for account in db.scalars(sa.select(Account).where(Account.bank_kind.isnot(None), Account.is_active).order_by(Account.id)):
        for g in possible_duplicates(db, account, first - NEAR, last + NEAR)["groups"]:
            days = sorted(e["date"] for e in g["entries"])
            if not any(first.isoformat() <= d <= last.isoformat() for d in days):
                continue
            if not admin and any(e["source_type"] in m.PAYROLL for e in g["entries"]):
                continue  # what a pay run paid
            key = g["key"] if len(g["key"]) <= 100 else m.hashed(g["key"])
            who = next((e["payee"] for e in g["entries"] if e["payee"]), "") or "The same amount"
            said = m.and_([m.day(m.date.fromisoformat(d)) for d in days])
            where = f"#/reports/possible-duplicates?account_id={account.id}&start_date={first - NEAR}&end_date={last + NEAR}"
            out[key] = _row(f"twice:{key}", f"{who}: {m.dollars(g['amount'])} is there {len(days)} times, on {said}. Is it the same one?", Decimal(str(g["amount"])), where)
    return list(out.values())


def _below_zero(db, last) -> list[dict]:
    on = min(last, m.today())
    q = (
        sa.select(Account.id, Account.name, sa.func.sum(_L.debit - _L.credit))
        .join(_L, _L.account_id == Account.id).join(_T, _T.id == _L.transaction_id)
        .where(Account.bank_kind == "bank", _T.date <= on).group_by(Account.id, Account.name)
    )  # fmt: skip
    out = []
    for i, title, net in db.execute(q):
        amount = Decimal(str(net or 0)).quantize(Decimal("0.01"))
        if amount < 0:
            out.append(_row(f"below_zero:{i}", f"{title} stood at {m.dollars(amount)} on {m.day(on, long=True)}.", amount, f"#/banking/{i}"))
    return out
