"""What is worth a second look: an amount far above the usual one, an account
far above its earlier months, a payee who is missing, a customer who was not
billed, the same amount twice, a bank account below zero, a customer's
payment that was entered as income, and a bill whose payment was entered as a
cost once more. Each a sentence with its reason, never a verdict.
"""

from datetime import timedelta
from decimal import Decimal
from statistics import median

import sqlalchemy as sa

from app.edition import bank_money, month as m
from app.edition.month import receipts
from app.edition.month.marks import Marks
from app.models.accounts import Account, AccountType
from app.models.contacts import Customer
from app.models.invoices import Invoice, InvoiceStatus
from app.models.transactions import Transaction, TransactionLine
from app.services import cash_basis

MOST = 10
COUNTS_TWICE = ("income:", "cost:", "from_bank:", "bills:", "billed:")
BACK = 13  # months looked back
ENTRIES, TIMES, MORE = 5, 3, Decimal(100)  # of one payee
MONTHS, TWICE, ABOVE = 5, 2, Decimal(200)  # of one account
GONE = 5
BILLED, OF = 5, 6  # months out of the last ones a customer got an invoice in
NEAR = timedelta(days=3)  # upstream's window for the same entry twice
_L, _T = TransactionLine, Transaction


def rows(db, month: str, *, admin: bool) -> tuple[list[dict], int]:
    """(the dearest, how many more)"""
    marks, (first, last) = Marks(month), m.ends(month)
    paid = receipts.went_out(db, m.ends(m.moved(month, -BACK))[0], last)
    found = [*_amounts(paid, first), *_accounts(db, month, admin), *(_gone(paid, month, marks) if m.over(month) else ()), *_twice(db, first, last, admin), *_below_zero(db, last),
             *(_not_billed(db, month, marks) if m.over(month) else ()), *_as_income(db, first, last), *_as_cost(db, first, last), *_from_the_bank_too(db, first, last, admin), *_two_bills(db, first, last), *_billed_twice(db, first, last)]  # fmt: skip
    left = [r for r in found if not marks.unchanged(r["key"], r["amount"])]
    # what counts an amount twice is said whatever else there is
    left.sort(key=lambda r: (not r["key"].startswith(COUNTS_TWICE), -abs(Decimal(r["amount"])), r["key"]))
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


def _not_billed(db, month: str, marks: Marks) -> list[dict]:
    """A customer with an invoice in nearly every month before, and none, not
    even a draft, in this one."""
    before = [m.moved(month, -n) for n in range(1, OF + 1)]
    q = (
        sa.select(Invoice.customer_id, Invoice.date, Invoice.total, Customer.name)
        .join(Customer, Customer.id == Invoice.customer_id)
        .where(Invoice.status != InvoiceStatus.VOID, Invoice.date >= m.ends(before[-1])[0], Invoice.date <= m.ends(month)[1], Customer.is_active.isnot(False))
    )  # fmt: skip
    by, called = {}, {}
    for i, day, total, name in db.execute(q):
        by.setdefault(i, {}).setdefault(m.of(day), []).append(Decimal(str(total or 0)))
        called[i] = " ".join(name.split())
    out = []
    for i, months in by.items():
        key, there = f"not_billed:{i}", [k for k in before if k in months]
        if month in months or len(there) < BILLED or marks.always(key):
            continue
        usual = median(sum(months[k]) for k in there)
        out.append(_row(key, f"You bill {called[i]} every month, and not this month. It is about {m.dollars(usual)} each time.", usual, f"#/customers/{i}", over=True) | {"payee": called[i]})
    return out


def _as_income(db, first, last) -> list[dict]:
    """Money of a customer that a bank rule, or somebody, entered as a sale:
    the invoice was the sale already, and it goes on standing open."""
    waiting, out = bank_money.Waiting(db, first), []
    for ln in waiting.income:
        if not first <= ln.on <= last:
            continue
        bill = waiting.bill_of_income(ln)
        if bill is None:
            if said := _of_a_payment(db, waiting, ln):
                out.append(said)
                continue
            if (bill := waiting.part_of(ln)) is None:
                if some := waiting.together(ln):
                    them = m.and_([f"Invoice {b.number} to {waiting.people.name(b.customer_id)}" for b in some])
                    text = (
                        f"{m.dollars(ln.amount)} from {bank_money._quoted(ln.text) or 'the bank'} went to {ln.account} on {m.day(ln.on)}. {them} are open and come to the same amount. "
                        "If this was their payment, your income counts it twice. Void the entry on the bank page. The line then waits there again: enter each payment with Receive payment, and then the deposit."
                    )
                    out.append(_row(f"income:{ln.entry}", text, ln.amount, bank_money.bank_page(ln.account_id)))
                continue
        who = waiting.people.name(bill.customer_id)
        open_ = f"{who} owes you {m.dollars(bill.balance)} for Invoice {bill.number}." if ln.amount < bill.balance else f"Invoice {bill.number} to {who} is open for the same amount." if bill.balance == ln.amount else f"{who} still has invoices open that come to the same amount, Invoice {bill.number} among them."
        text = (
            f"{m.dollars(ln.amount)} from {bank_money._quoted(ln.text) or 'the bank'} went to {ln.account} on {m.day(ln.on)}. {open_} "
            "If this was their payment, your income counts it twice. Void the entry on the bank page. The line then waits there again: press Match on it, and then Receive payment."
        )
        out.append(_row(f"income:{ln.entry}", text, ln.amount, bank_money.bank_page(ln.account_id)))
    for on, i, bill in waiting.receipts():
        if first <= on <= last:
            who = waiting.people.name(bill.customer_id)
            text = f"A sales receipt of {m.dollars(bill.balance)} to {who} is dated {m.day(on)}, and Invoice {bill.number} to them is open for the same amount. If this was the payment of the invoice, your income counts it twice. Void the sales receipt, and enter the payment with Receive payment."
            out.append(_row(f"income:receipt{i}", text, bill.balance, f"#/invoices/{i}"))
    return out


def _of_a_payment(db, waiting, ln) -> dict | None:
    """Income from the bank page, beside a payment of that customer that was
    typed for the same money."""
    from app.models.payments import Payment

    who = {*waiting.people.named(ln), ln.customer_id} - {None}
    if not who:
        return None
    near = timedelta(days=bank_money.BACK)
    q = sa.select(Payment.customer_id, Payment.date).where(Payment.customer_id.in_(who), Payment.amount == ln.amount, Payment.is_voided.isnot(True), Payment.date.between(ln.on - near, ln.on + near))
    linked = sa.exists().where(bank_money.B.transaction_id == Payment.transaction_id)
    paid = db.execute(q.where(~linked).order_by(Payment.id)).first()
    if paid is None:
        return None
    text = (
        f"{m.dollars(ln.amount)} from {bank_money._quoted(ln.text) or 'the bank'} went to {ln.account} on {m.day(ln.on)}, and you entered a payment of {waiting.people.name(paid.customer_id)} for the same amount on {m.day(paid.date)}. "
        "If it is the same money, it is in your books twice. Void the entry on the bank page. The line then waits there again: press Match on it."
    )
    return _row(f"income:{ln.entry}", text, ln.amount, bank_money.bank_page(ln.account_id))


def _went_out(db, first, last) -> list:
    """(line of the bank page, its entry, the category) of money that went out
    and was added there as a new entry."""
    B, A = bank_money.B, bank_money.A
    q = (
        sa.select(B.date, B.amount, B.payee, B.description, B.transaction_id, A.id.label("bank"), A.account_id, _T.vendor_id, Account.name)
        .join(A, A.id == B.bank_account_id).join(_T, _T.id == B.transaction_id).join(_L, _L.transaction_id == _T.id).join(Account, Account.id == _L.account_id)
        .where(B.match_status == "added", B.amount < 0, B.date.between(first, last), _T.source_type.in_(("bank_entry", "expense")), Account.account_type.in_((AccountType.EXPENSE, AccountType.COGS)))
        .order_by(B.date, B.id, _L.id)
    )  # fmt: skip
    seen, out = set(), []
    for r in db.execute(q):
        if r.transaction_id not in seen:
            seen.add(r.transaction_id)
            out.append(r)
    return out


def _as_cost(db, first, last) -> list[dict]:
    """The bank's payment of a bill, entered as a cost of its own: the bill was
    the cost already, and it goes on standing open."""
    from app.edition import names
    from app.models.bills import Bill, BillStatus
    from app.models.contacts import Vendor

    lines = _went_out(db, first, last)
    if not lines:
        return []
    back = timedelta(days=bank_money.EARLY)
    bills = db.query(Bill).filter(Bill.status.notin_((BillStatus.VOID, BillStatus.DRAFT)), sa.or_(Bill.balance_due > 0, Bill.date >= first - back)).order_by(Bill.due_date, Bill.id).all()
    called = {v.id: [v.name, *([v.company] if v.company else [])] for v in db.query(Vendor.id, Vendor.name, Vendor.company).filter(Vendor.id.in_({b.vendor_id for b in bills}))}
    out, owed = [], bank_money.Owed(db)
    for ln in lines:
        amount, text = -ln.amount, bank_money._text(ln.payee, ln.description)
        said = names.said_words(text)
        fits = [b for b in bills if ln.date >= b.date - back and (b.vendor_id == ln.vendor_id or any(names.names_it(said, n) for n in called.get(b.vendor_id, ())))]
        bill = next((b for b in fits if b.balance_due == amount), None)
        paid = bill or next((b for b in fits if b.total == amount and b.balance_due == 0 and ln.date - b.date <= back), None)
        if paid is None:
            if (some := owed.of(text, amount, ln.vendor_id)) and any(b.vendor_id == some[0] for b in fits):
                text = f"{m.dollars(amount)} to {bank_money._quoted(text) or 'the bank'} went to {ln.name} on {m.day(ln.date)}. You owe {some[1]} {m.dollars(some[2])}. If this paid some of it, the cost counts twice. Void the entry on the bank page. The line then waits there again: press Match on it, and then Pay bills."
                out.append(_row(f"cost:{ln.transaction_id}", text, amount, bank_money.bank_page(ln.account_id)))
            continue
        who = f"{paid.bill_number or f'of {m.day(paid.date)}'} of {called[paid.vendor_id][0]}"
        what = f"Bill {who} is open for the same amount. If this paid it, the cost counts twice." if bill else f"Bill {who} for the same amount is paid by another entry. If this is its payment, the cost counts twice."
        text = f"{m.dollars(amount)} to {bank_money._quoted(text) or 'the bank'} went to {ln.name} on {m.day(ln.date)}. {what} Void the entry on the bank page. The line then waits there again: press Match on it{', and then Pay bills' if bill else ''}."
        out.append(_row(f"cost:{ln.transaction_id}", text, amount, bank_money.bank_page(ln.account_id)))
    return out


def _from_the_bank_too(db, first, last, admin: bool) -> list[dict]:
    """An entry from the bank page beside one typed or approved for the same
    purchase up to 30 days away: the bank is often days later than the slip,
    and upstream's own look goes three days far."""
    from app.edition import names
    from app.services import bank_matching

    out, known = [], {r["key"].partition(":")[2] for r in _as_cost(db, first, last)}
    for ln in _went_out(db, first, last):
        if str(ln.transaction_id) in known:
            continue
        said = names.said_words(bank_money._text(ln.payee, ln.description))
        for c in bank_matching.candidate_lines(db, ln.account_id, ln.amount, ln.date, bank_money.BACK):
            who, on = " ".join(str(c["payee"] or "").split()), m.date.fromisoformat(c["date"])
            if not who or not names.names_it(said, who) or not admin and c["source_type"] in m.PAYROLL or abs(on - ln.date) <= NEAR:
                continue  # those of the last days are in _twice
            text = f"{who}: {m.dollars(-ln.amount)} is there on {m.day(on)}, and again from your bank page on {m.day(ln.date)}. Is it the same one? If it is, void the entry on the bank page. The line then waits there again: press Match on it."
            out.append(_row(f"from_bank:{ln.transaction_id}", text, -ln.amount, bank_money.bank_page(ln.account_id)))
            break
    return out


def _two_bills(db, first, last) -> list[dict]:
    """Two bills of one vendor for one amount within ten days: the paper's and
    the one that enters itself."""
    from app.models.bills import Bill, BillStatus
    from app.models.contacts import Vendor

    near, seen, out = timedelta(days=10), {}, []
    q = sa.select(Bill.id, Bill.vendor_id, Bill.total, Bill.date, Bill.due_date, Bill.bill_number, Vendor.name).join(Vendor, Vendor.id == Bill.vendor_id)
    for b in db.execute(q.where(Bill.status.notin_((BillStatus.VOID, BillStatus.DRAFT)), Bill.total > 0, Bill.date.between(first - timedelta(days=22), last + timedelta(days=22))).order_by(Bill.date, Bill.id)):
        same = seen.setdefault((b.vendor_id, b.total), [])
        # or one is to be paid on the very day the other has: the paper of the middle of October for November 1
        old = next((a for a in reversed(same) if b.date - a.date <= near or a.due_date and abs((a.due_date - b.date).days) <= 3 and (b.date - a.date).days <= 22), None)
        same.append(b)
        if old is None or not (first <= b.date <= last or first <= old.date <= last):
            continue
        text = f"{b.name} has two bills of {m.dollars(b.total)}: {old.bill_number or 'one without a number'} of {m.day(old.date)} and {b.bill_number or 'one without a number'} of {m.day(b.date)}. Is it the same one? If it is, void one of them."
        out.append(_row(f"bills:{old.id}:{b.id}", text, b.total, f"#/bills/{b.id}"))
    return out


def _billed_twice(db, first, last) -> list[dict]:
    """An invoice made by hand and one of a recurring invoice, for one
    customer and one amount, less than a month apart; or two of two
    recurring invoices on the same days."""
    near, by, out = timedelta(days=27), {}, []
    q = sa.select(Invoice.id, Invoice.customer_id, Invoice.total, Invoice.date, Invoice.invoice_number, Invoice.recurring_invoice_id, Customer.name).join(Customer, Customer.id == Invoice.customer_id)
    q = q.where(Invoice.status.notin_((InvoiceStatus.VOID, InvoiceStatus.DRAFT)), Invoice.is_sales_receipt.is_(False), Invoice.total > 0, Invoice.date.between(first - near, last + near))
    for i in db.execute(q.order_by(Invoice.date, Invoice.id)):
        by.setdefault((i.customer_id, i.total), []).append(i)
    for same in by.values():
        used = set()
        for b in (i for i in same if i.recurring_invoice_id):
            beside = [a for a in same if a.id != b.id and a.id not in used and abs(a.date - b.date) <= (near if a.recurring_invoice_id is None else timedelta(days=1)) and a.recurring_invoice_id != b.recurring_invoice_id]
            if not beside:
                continue
            a = min(beside, key=lambda a: (abs(a.date - b.date), a.id))
            if not any(first <= x.date <= last for x in (a, b)) or a.id in used and b.id in used:
                continue
            used |= {a.id, b.id}
            one, two = sorted((a, b), key=lambda x: (x.date, x.id))
            text = f"{b.name} was billed {m.dollars(b.total)} twice: Invoice {one.invoice_number} of {m.day(one.date)} and Invoice {two.invoice_number} of {m.day(two.date)}. {b.invoice_number} comes from a recurring invoice. If it is for the same thing, void one of them."
            out.append(_row(f"billed:{one.id}:{two.id}", text, b.total, f"#/invoices/{two.id}"))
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
