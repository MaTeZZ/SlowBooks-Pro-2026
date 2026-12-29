"""The month in short: at most seven sentences, by code alone.

Every figure is one of the report behind its link, from the same function and
on the company's own basis. Nothing is judged and nothing advised.
"""

from decimal import Decimal

import sqlalchemy as sa

from app.edition import month as m
from app.edition.month import ledger, receipts
from app.models.accounts import Account
from app.models.bills import Bill, BillPayment, BillStatus
from app.models.contacts import Vendor
from app.models.transactions import Transaction
from app.services import cash_basis

CHANGED, AT_LEAST = 3, Decimal(50)
_T = Transaction
_ZERO = Decimal("0.00")
BASIS = {
    "accrual": "Counted by the date of each invoice and bill, paid or not.",
    "cash": "Counted when money comes in or goes out, not by the date of an invoice or bill.",
}
# a void of these is a part of another one, or of an edit
_NOT_COUNTED = tuple(f"{kind}_void" for kind in ("payment_apply", "qbo_cogs", "wip_reversal", "job_cost_reversal"))


def _d(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class _Page:
    def __init__(self):
        self.parts, self.figures = [], {}

    def number(self, key: str, value, hash_: str) -> dict:
        self.figures[key] = m.exact(value)
        return {"key": key, "value": m.exact(value), "hash": hash_}

    def say(self, *parts) -> None:
        self.parts.append([p for p in parts if p != ""])


def look(db, month: str, *, admin: bool) -> dict:
    basis, page = cash_basis.company_basis(db), _Page()
    out = {"basis": BASIS[basis], "parts": page.parts, "figures": page.figures}
    name = m.name(month)
    if not _any(db, month):
        page.say(f"Nothing was entered for {name}{'' if m.over(month) else ' so far'}.")
        return out
    first, last = m.ends(month)
    over, before = m.over(month), m.moved(month, -1)
    now = _result(db, month)
    # a month that still runs is held against nothing: it is not all there
    past = _result(db, before) if over else None
    past = past if past and _said_something(past) else None
    _earned(page, month, now, past, over)
    ago = m.moved(month, -12)
    if over and _any(db, ago) and _said_something(old := _result(db, ago)):
        link = _pl(ago)
        page.say(f"In {m.label(ago)} you earned ", page.number("earned_year_ago", _d(old["total_income"]), link), " and spent ", page.number("spent_year_ago", _spent(old), link), ".")
    _bank(db, page, month, over)
    _owed(db, page, last, over)
    if past:
        _changed(db, page, month, now, past, admin)
    _also(db, page, first, last, over, admin)
    return out


def _any(db, month: str) -> bool:
    first, last = m.ends(month)
    return db.scalar(sa.select(_T.id).where(_T.date >= first, _T.date <= last).limit(1)) is not None


def _result(db, month: str) -> dict:
    from app.routes.reports.financial import profit_loss

    return profit_loss(*m.ends(month), db)


def _said_something(report: dict) -> bool:
    """Not a month before the business began, with a balance brought in."""
    return bool(_d(report["total_income"]) or _spent(report))


def _spent(report: dict) -> Decimal:
    return _d(report["total_cogs"]) + _d(report["total_expenses"])


def _pl(month: str) -> str:
    first, last = m.ends(month)
    return f"#/reports/profit-loss?start_date={first}&end_date={last}"


def _earned(page, month, now, past, over) -> None:
    link, net = _pl(month), _d(now["net_income"])
    said = ["You earned ", page.number("earned", _d(now["total_income"]), link), " and spent ", page.number("spent", _spent(now), link), "" if over else " so far", ". "]
    if net >= 0:
        said += [page.number("left", net, link), " is left"]
    else:
        said += ["That is ", page.number("short", -net, link), " more than you earned"]
    if past:
        was, prior = _d(past["net_income"]), m.moved(month, -1)
        if net < 0:
            said += [f". In {m.name(prior)} ", page.number("left_before" if was >= 0 else "short_before", abs(was), _pl(prior)), " was left" if was >= 0 else " more was spent than earned"]
        elif net == was:
            said += [f", as much as in {m.name(prior)}"]
        else:
            said += [", ", page.number("left_change", abs(net - was), _pl(prior)), f" {'more' if net > was else 'less'} than in {m.name(prior)}"]
    page.say(*said, ".")


def _money(db, on) -> tuple[list, list]:
    """(bank accounts, cards) of the Balance Sheet of a day, [(id, amount)]"""
    from app.routes.reports.financial import balance_sheet

    kinds = dict(db.execute(sa.select(Account.id, Account.bank_kind).where(Account.bank_kind.isnot(None))).all())
    found = balance_sheet(on, db)
    rows = [(r["account_id"], _d(r["amount"]), part) for part in ("assets", "liabilities") for r in found[part] if r["account_id"] in kinds]
    bank = [(i, a if part == "assets" else -a) for i, a, part in rows if kinds[i] == "bank"]
    return bank, [(i, a if part == "liabilities" else -a) for i, a, part in rows if kinds[i] != "bank"]


def _bank(db, page, month: str, over: bool) -> None:
    last = m.ends(month)[1] if over else m.today()
    bank, cards = _money(db, last)
    if not bank and not cards:
        return
    sheet, on = f"#/reports/balance-sheet?as_of_date={last}", m.day(last, long=True)
    said = []
    if bank:
        total = sum((a for _, a in bank), _ZERO)
        said = [f"On {on} there was ", page.number("bank", total, f"#/banking/{bank[0][0]}" if len(bank) == 1 else sheet), " in the bank"]
        prior = m.ends(m.moved(month, -1))[1]
        if over:
            was = sum((a for _, a in _money(db, prior)[0]), _ZERO)
            if was != total:
                said += [", ", page.number("bank_change", abs(total - was), f"#/reports/balance-sheet?as_of_date={prior}"), f" {'more' if total > was else 'less'} than a month before"]
            else:
                said += [", as much as a month before"]
    owed = sum((a for _, a in cards), _ZERO)
    if owed > 0:
        number = page.number("cards", owed, f"#/banking/{cards[0][0]}" if len(cards) == 1 else sheet)
        said += [", and ", number, " was owed on cards"] if said else [f"On {on} ", number, " was owed on cards"]
    if said:
        page.say(*said, ".")


def _owed(db, page, last, over: bool) -> None:
    from app.routes.reports.payables_tax import ap_aging_report
    from app.routes.reports.receivables import ar_aging_report

    last = last if over else m.today()
    for key, report, view, owed, held in (
        ("customers", ar_aging_report, "ar-aging", "Customers owed you ", "You owed customers "),
        ("vendors", ap_aging_report, "ap-aging", "You owed vendors ", "Vendors owed you "),
    ):
        totals, link = report(db, last)["totals"], f"#/reports/{view}?as_of_date={last}"
        total, late, credits = _d(totals["total"]), sum(_d(totals[k]) for k in ("over_30", "over_60", "over_90")), _d(totals["unapplied_credits"])
        if not total and not late:
            continue
        said = [owed if total >= 0 else held, page.number(key, abs(total), link), "." if total >= 0 else " in credits."]
        if key == "customers" and late > 0:
            said += [" ", page.number("late", late, link), " of it was late." if late <= total else " was late"]
            if late > total:  # what they have good is taken off the total alone
                said += [", and ", page.number("credits", credits, link), " of theirs is not used yet."] if credits > 0 else ["."]
        page.say(*said)


def _changed(db, page, month, now, past, admin: bool) -> None:
    """The accounts of the Profit & Loss that differ most from the month before."""
    parts = ("income", "cogs", "expenses", "other_income", "other_expense")
    then = {r["account_id"]: r for part in parts for r in past[part]}
    this = {r["account_id"]: r for part in parts for r in now[part]}
    hidden = set() if admin else m.payroll_accounts(db)
    rows = []
    for i in {*then, *this} - hidden:
        change = _d(this[i]["amount"] if i in this else 0) - _d(then[i]["amount"] if i in then else 0)
        if abs(change) >= AT_LEAST:
            rows.append((-abs(change), (this.get(i) or then[i])["account_name"], i, change))
    if not rows:
        return
    first, last = m.ends(month)
    said = ["What changed most: "]
    for n, (_, name, i, change) in enumerate(sorted(rows, key=lambda r: r[:3])[:CHANGED]):
        number = page.number(f"changed:{i}", abs(change), f"#/reports/account-transactions?account_id={i}&start_date={first}&end_date={last}")
        said += ["; " if n else "", f"{name}, ", number, " more" if change > 0 else " less"]
    page.say(*said, ".")


def _also(db, page, first, last, over: bool, admin: bool) -> None:
    said = []
    new = _new_vendors(db, first, last)
    if new:
        names = [*new[:3], f"{len(new) - 3} more"] if len(new) > 3 else new
        page.figures["new_vendors"] = str(len(new))
        said.append([m.several(len(new), "1 new vendor", "new vendors") + f" ({', '.join(names)})"])
    void = _voided(db, first, last, admin)
    if void:
        page.figures["voided"] = str(void)
        said.append([m.several(void, "1 entry voided", "entries voided")])
    paid = max(_payments(db, first, last), key=lambda p: (p[0], p[2]), default=None)
    if paid:
        said.append(["the largest payment was ", page.number("largest", paid[0], paid[2]), f" to {paid[1]}" if paid[1] else ""])
    if said:
        out = ["Also: "]
        for n, words in enumerate(said):
            out += [", " if n else "", *words]
        page.say(*out, ".")


def _new_vendors(db, first, last) -> list[str]:
    """Whose first bill or expense is of this month. In the first month of the
    books all of them are."""
    if db.scalar(sa.select(_T.id).where(_T.date < first).limit(1)) is None:
        return []
    void = sa.orm.aliased(_T)
    entries = sa.select(sa.case((_T.source_type == "expense", _T.source_id), else_=_T.vendor_id).label("vendor"), _T.date.label("day")).where(
        _T.source_type.in_(receipts.OUT), ~sa.exists().where(void.source_type == _T.source_type + "_void", void.source_id == _T.id)
    )
    bills = sa.select(Bill.vendor_id, Bill.date).where(Bill.status.notin_((BillStatus.VOID, BillStatus.DRAFT)))
    all_ = entries.union_all(bills).subquery()
    begins = sa.select(all_.c.vendor).where(all_.c.vendor.isnot(None)).group_by(all_.c.vendor).having(sa.func.min(all_.c.day).between(first, last))
    return list(db.scalars(sa.select(Vendor.name).where(Vendor.id.in_(begins)).order_by(Vendor.name)))


def _voided(db, first, last, admin: bool) -> int:
    """An entry that was changed is voided and made again: not counted."""
    left_out = _NOT_COUNTED + (() if admin else m.PAYROLL)
    q = sa.select(_T).where(_T.date >= first, _T.date <= last, _T.source_type.like("%\\_void", escape="\\"), _T.source_type.notin_(left_out))
    voids = db.scalars(q).all()
    return len(voids) - len(ledger.remade(db, voids))


def _payments(db, first, last) -> list[tuple]:
    """(amount, to whom, where), of what left the bank or a card. Not payroll:
    that is nobody's to read here."""
    from app.services.contact_balances import home_amount

    out = [(p.amount, p.payee, p.hash) for p in receipts.went_out(db, first, last) if p.kind != "bill"]
    q = sa.select(BillPayment, Vendor.name).join(Vendor, Vendor.id == BillPayment.vendor_id).where(BillPayment.date >= first, BillPayment.date <= last, BillPayment.is_voided.isnot(True))
    return out + [(_d(home_amount(p.amount, p.exchange_rate)), name, f"#/bill-payments/{p.id}") for p, name in db.execute(q)]
