"""What is left to do for a month. Only lines that touch this company, each
with the place where it is done."""

import json
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal

import sqlalchemy as sa

from app.edition import documents, month as m, proposals, schedules, store
from app.edition.month import receipts
from app.edition.month.marks import Marks, of_these
from app.models.accounts import Account
from app.models.banking import BankAccount, BankTransaction, Reconciliation, ReconciliationStatus
from app.models.bills import Bill, BillStatus
from app.models.contacts import Customer
from app.models.email_log import EmailLog
from app.models.invoices import Invoice, InvoiceStatus
from app.models.transactions import Transaction, TransactionLine

_L, _T = TransactionLine, Transaction


@dataclass
class Item:
    key: str
    title: str
    state: str  # done | left | fine | info
    text: str
    n: int
    go: dict | None = None  # {hash, text}
    amount: str | None = None
    seen: str | None = None  # what "fine" is said of: its number, or its amount
    note: str | None = None
    by: str | None = None
    at: str | None = None
    always: bool = False
    ids: tuple = ()  # which ones it counts: "fine" is said of these, not of a number

    def __post_init__(self):
        if self.ids:
            self.seen = of_these(self.seen, self.ids)

    def plain(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k != "ids"}


def items(db, month: str, role: str) -> list[Item]:
    marks, (first, last) = Marks(month), m.ends(month)
    found = [
        *_banks(db, month, marks), _bank_lines(db, last), _inbox(first, last), _no_category(db, first, last), *_drafts(db, last),
        _not_sent(db, last), _bills_due(db, last), _not_applied(db, month), _undeposited(db, last), _repeating(db, last), _receipts(db, month, marks),
        _sales_tax(db, first, last), _payroll_taxes(db, last) if role == "admin" else None,
    ]  # fmt: skip
    out = [i for i in found if i]
    for i in out:
        said = marks.of(i.key)
        if i.state == "left" and marks.holds(i.key, i.seen, i.ids):
            i.state, i.note, i.by, i.at = "fine", said.note, said.by, said.at
    return out


def left(rows: list[Item]) -> list[Item]:
    return [i for i in rows if i.state == "left"]


def _go(hash_: str, text: str = "Go") -> dict:
    return {"hash": hash_, "text": text}


def _count(key, title, n, text, go, amount=None, state="left", ids=()) -> Item | None:
    if not n:
        return None
    amount = None if amount is None else m.exact(amount)
    return Item(key, title, state, text, n, go, amount, seen=amount if amount is not None else str(n), ids=tuple(ids))


# -- the bank ------------------------------------------------------------------


def _banks(db, month: str, marks: Marks) -> list[Item]:
    first, last = m.ends(month)
    used = db.execute(
        sa.select(Account.id, Account.name).where(
            Account.bank_kind.isnot(None),
            sa.exists().where(_L.account_id == Account.id, _T.id == _L.transaction_id, _T.date >= first, _T.date <= last),
        ).order_by(Account.account_number, Account.name)
    ).all()  # fmt: skip
    old_way = dict(db.execute(sa.select(BankAccount.id, BankAccount.account_id)).all())
    finished: dict[int, list] = {}
    begun: dict[int, date] = {}
    R = Reconciliation
    for account, bank, day, status in db.execute(sa.select(R.account_id, R.bank_account_id, R.statement_date, R.status)):
        account = account or old_way.get(bank)
        if status == ReconciliationStatus.COMPLETED:
            finished.setdefault(account, []).append(day)
        else:
            begun[account] = day
    out = []
    for i, title in used:
        days, key = finished.get(i, []), f"bank:{i}"
        always = marks.always(key) is not None
        reached = max(days, default=None)
        done = reached is not None and (reached >= last or always and any(first <= d <= last for d in days))
        if done:
            text = f"Checked against the statement of {m.day(reached)}."
        elif not m.over(month):
            continue  # there is no statement to its last day yet
        elif i in begun:
            text = f"Checking against the statement of {m.day(begun[i])} is begun and not finished."
        else:
            text = (f"Last finished: {m.day(reached)}." if reached else "Never checked against a bank statement.") + " Press Reconcile on its page." + _statement_of(i, last)
        out.append(Item(key, title, "done" if done else "left", text, 0 if done else 1, _go(f"#/banking/{i}"), seen="1", always=always))
    return out


def _statement_of(account_id: int, last) -> str:
    """The Inbox has read the statement that is to be compared with."""
    from app.edition import statements

    t, P = statements.table.c, store.proposals.c
    with store.read() as c:
        if c is None:
            return ""
        q = sa.select(t.data, t.end, t.bank_account_id).join(store.proposals, P.ref == t.ref).where(t.end.is_not(None), t.end >= m.ends(m.of(last))[0].isoformat(), P.state.in_((*store.OPEN, "applied")))
        rows = c.execute(q.order_by(t.end.desc())).all()
    if not rows:
        return ""
    from app import database

    with database.SessionLocal() as db:
        theirs = {i for (i,) in db.execute(sa.select(BankAccount.id).where(BankAccount.account_id == account_id))}
    for r in rows:
        if r.bank_account_id in theirs and r.end <= last.isoformat() and (closing := statements._account(json.loads(r.data), False).closing) is not None:
            return f" Your statement to {m.day(date.fromisoformat(r.end))} is in the Inbox: closing balance {m.dollars(closing)}."
    return ""


def _bank_lines(db, last) -> Item | None:
    B = BankTransaction
    ids = db.scalars(sa.select(B.id).where(B.match_status == "unmatched", B.date <= last)).all()
    n = len(ids)
    came = _feed_came_in(db)
    if not n and came is None:
        return None
    go, title = _go("#/banking"), "Lines from the bank"
    late = came is not None and came <= last and last < m.today()
    said = f" The bank feed last came in on {m.day(came)}{', so lines may be missing' if late else ''}." if came else ""
    if n:
        what = m.several(n, "1 line from the bank is", "lines from the bank are")
        return Item("bank_lines", title, "left", f"{what} not in your books yet.{said}", n, go, seen=str(n), ids=tuple(ids))
    return Item("bank_lines", title, "left" if late else "done", said.strip() if late else f"Every line is in your books.{said}", 0, go, seen="0")


def _feed_came_in(db) -> date | None:
    """When the feed that is furthest behind last brought something."""
    from app.services.settings_service import get_setting_raw

    said = [get_setting_raw(db, f"{feed}_last_sync") for feed in ("mercury", "ledgersync")]
    each = get_setting_raw(db, "simplefin_feed_last_sync")
    try:
        each = json.loads(each) if each else {}
    except ValueError:
        each = {}
    said += list(each.values()) if isinstance(each, dict) and each else [get_setting_raw(db, "simplefin_last_sync")]
    return min((d for d in map(m.local, (s for s in said if isinstance(s, str) and s)) if d), default=None)


# -- what is not in the books yet ----------------------------------------------


def _inbox(first, last) -> Item | None:
    """Cards and papers up to the month's end. One without a date counts when
    it came in during the month or the one after."""
    P, D = store.proposals, documents.D
    until = m.ends(m.moved(m.of(last), 1))[1]
    with store.read() as c:
        if c is None:
            return None
        # the yes to a new recurring invoice enters nothing
        cards = c.execute(sa.select(P.c.ref, P.c.card, P.c.made_at).where(P.c.state.in_(store.OPEN), P.c.state != "applying", P.c.kind != "schedule")).all()
        found = [(ref, proposals._load(card, {}).get("date"), at) for ref, card, at in cards]
        found += c.execute(sa.select(D.c.ref, D.c.dated, D.c.received_at).where(documents._NEEDS)).all()
        used = bool(found) or c.execute(sa.select(P.c.id).limit(1)).first() is not None
    ids = []
    for ref, dated, at in found:
        came = m.local(at)
        if dated[:10] <= last.isoformat() if dated else came is not None and first <= came <= until:
            ids.append(ref)
    n = len(ids)
    if n:
        return Item("inbox", "Your Inbox", "left", m.several(n, "1 entry waits in your Inbox. It is", "entries wait in your Inbox. They are") + " not in your books yet.", n, _go("#/inbox"), seen=str(n), ids=tuple(ids))
    return Item("inbox", "Your Inbox", "done", "Nothing waits there.", 0, _go("#/inbox"), seen="0") if used else None


NO_CATEGORY = ("uncategorized", "uncategorised", "ask my accountant", "import differences")


def _no_category(db, first, last) -> Item | None:
    """What an import, or somebody in a hurry, put on an account that says
    nothing. Taken off it again, it is not counted."""
    like = [sa.func.lower(Account.name).like(f"%{word}%") for word in NO_CATEGORY]
    void = sa.orm.aliased(_T)
    q = (
        sa.select(Account.id, Account.name, sa.func.count(sa.distinct(_T.id)), sa.func.sum(_L.debit - _L.credit))
        .join(_L, _L.account_id == Account.id).join(_T, _T.id == _L.transaction_id)
        .where(sa.or_(*like), _T.date >= first, _T.date <= last, ~sa.func.coalesce(_T.source_type, "").like("%\\_void", escape="\\"),
               ~sa.exists().where(void.source_type == _T.source_type + "_void", void.source_id == _T.id))
        .group_by(Account.id, Account.name)
    )  # fmt: skip
    rows = [(i, name, n) for i, name, n, net in db.execute(q) if round(net or 0, 2)]
    if not rows:
        return None
    entries = sa.select(sa.distinct(_T.id)).join(_L, _L.transaction_id == _T.id).where(
        _L.account_id.in_([r[0] for r in rows]), _T.date >= first, _T.date <= last, ~sa.func.coalesce(_T.source_type, "").like("%\\_void", escape="\\"),
        ~sa.exists().where(void.source_type == _T.source_type + "_void", void.source_id == _T.id),
    )  # fmt: skip
    n = sum(r[2] for r in rows)
    most = max(rows, key=lambda r: r[2])[0]
    text = m.several(n, "1 entry has", "entries have") + f" no real category: {m.and_([r[1] for r in rows])}."
    return _count("no_category", "Without a category", n, text, _go(f"#/reports/account-transactions?account_id={most}&start_date={first}&end_date={last}"), ids=db.scalars(entries).all())


def _drafts(db, last) -> list[Item]:
    ids = [f"i{i}" for i in db.scalars(sa.select(Invoice.id).where(Invoice.status == InvoiceStatus.DRAFT, Invoice.date <= last))]
    ids += [f"b{i}" for i in db.scalars(sa.select(Bill.id).where(Bill.status == BillStatus.DRAFT, Bill.date <= last))]
    n, bills = sum(i[0] == "i" for i in ids), sum(i[0] == "b" for i in ids)
    if not n and not bills:
        return []
    what = m.and_([w for w in (n and m.several(n, "1 invoice", "invoices"), bills and m.several(bills, "1 bill", "bills")) if w])
    one = n + bills == 1
    text = f"{what} {'is a draft and is' if one else 'are drafts and are'} not in your books. Post {'it' if one else 'them'} or delete {'it' if one else 'them'}."
    return [_count("drafts", "Drafts", n + bills, text, _go("#/invoices" if n else "#/bills"), ids=ids)]


# -- customers and vendors -----------------------------------------------------


def _not_sent(db, last) -> Item | None:
    """In the books, and the customer has not got it as far as the app knows:
    not emailed, not marked as sent, not with Stripe. Late or not: one nobody
    sent is one nobody pays."""
    from app.edition.reminders import _with_stripe

    mailed = sa.exists().where(EmailLog.entity_type == "invoice", EmailLog.status == "sent", EmailLog.entity_id == Invoice.id)
    q = sa.select(Invoice.id, Invoice.invoice_number, Invoice.due_date, Customer.name).join(Customer, Customer.id == Invoice.customer_id)
    q = q.where(Invoice.status == InvoiceStatus.OPEN, Invoice.balance_due > 0, Invoice.date <= last, Invoice.is_sales_receipt.is_(False), ~mailed)
    with_stripe = _with_stripe(db)
    rows = [r for r in db.execute(q.order_by(Invoice.due_date, Invoice.id)) if r.id not in with_stripe]
    if not rows:
        return None
    n, late = len(rows), sum(r.due_date is not None and r.due_date < m.today() for r in rows)
    named = [f"{r.invoice_number} to {r.name}" for r in rows[:3]] + ([f"{n - 3} more"] if n > 3 else [])
    text = m.several(n, "1 invoice was never sent", "invoices were never sent") + f": {m.and_(named)}."
    if late:
        text += " It is late already." if n == 1 else f" {m.several(late, '1 of them is', 'of them are')} late already."
    it = "it" if n == 1 else "one"
    text += f" Email {'it' if n == 1 else 'them'}. If you gave {it} to the customer by hand, open it and press \"Mark Sent\"."
    return _count("not_sent", "Invoices not sent", n, text, _go(f"#/invoices/{rows[0].id}" if n == 1 else "#/invoices"), ids=[r.id for r in rows])


def _bills_due(db, last) -> Item | None:
    from app.services.contact_balances import home_amount

    open_ = (Bill.status.in_((BillStatus.UNPAID, BillStatus.PARTIAL)), Bill.balance_due > 0, Bill.due_date <= last, Bill.due_date < m.today())
    rows = db.execute(sa.select(Bill.id, Bill.balance_due, Bill.exchange_rate, Bill.on_hold).where(*open_)).all()
    due = [home_amount(r.balance_due, r.exchange_rate) for r in rows if not r.on_hold]
    if not due:
        return None
    held = len(rows) - len(due)
    text = m.several(len(due), "1 bill is", "bills are") + f" past the day to pay: {m.dollars(sum(due))}." + (f" {m.several(held, '1 more is', 'more are')} on hold." if held else "")
    return _count("bills_due", "Bills to pay", len(due), text, _go("#/bills"), sum(due), ids=[r.id for r in rows if not r.on_hold])


def _not_applied(db, month: str) -> Item | None:
    """Upstream says the same before it closes a period."""
    from app.routes.settings import closing_date_unapplied
    from app.services.cash_basis import company_basis

    found = closing_date_unapplied(m.ends(month)[1], db)
    received, paid = Decimal(found["received"]), Decimal(found["paid"])
    said = [w for w in (
        f"{m.dollars(received)} from customers is not applied to an invoice" if received > 0 else "",
        f"{m.dollars(paid)} paid to vendors is not applied to a bill" if paid > 0 else "",
    ) if w]  # fmt: skip
    if not said:
        return None
    text = m.and_(said) + "."
    if company_basis(db) == "cash":
        text += " Your reports count it in the month it is dated in. Once the month is locked it stays there, also when it is applied later."
    return _count("not_applied", "Payments without an invoice or bill", len(said), text, _go("#/payments" if received > 0 else "#/bills"), max(received, 0) + max(paid, 0), ids=_not_applied_ids(db, m.ends(month)[1]))


def _not_applied_ids(db, last) -> list:
    """Which payments they are: another one of the same amount is another."""
    from app.models.transactions import BASIS_CASH, READ_CASH
    from app.services import system_accounts
    from app.services.cash_basis import reading
    from app.services.closing_date import get_closing_date

    accounts = [a.id for a in (system_accounts.find(db, r) for r in (system_accounts.UNAPPLIED_INCOME_ROLE, system_accounts.UNAPPLIED_EXPENSE_ROLE)) if a is not None]
    q = sa.select(_T.source_type, _T.source_id, sa.func.sum(_L.credit - _L.debit)).join(_T, _T.id == _L.transaction_id)
    q = q.where(_L.basis == BASIS_CASH, _L.account_id.in_(accounts), _L.recognizes_invoice_id.is_(None), _L.recognizes_bill_id.is_(None), _T.date <= last)
    if closed := get_closing_date(db):
        q = q.where(_T.date > closed)
    sums: dict = {}
    for kind, i, net in db.execute(q.group_by(_T.source_type, _T.source_id), execution_options=reading(READ_CASH)):
        key = f"{(kind or '').split('_v')[0]}:{i}"  # a voided one and its void are nothing together
        sums[key] = sums.get(key, 0) + Decimal(str(net or 0))
    return sorted(k for k, v in sums.items() if v)


def _undeposited(db, last) -> Item | None:
    """Customers' money that is still not in the bank today: a few days on the
    way at the end of a month are as they should be."""
    from app.services.undeposited_funds import waiting_balance, waiting_items

    rows = [line for line, entry in waiting_items(db) if entry.date <= last]
    if not rows:
        return None
    amount = min(sum(Decimal(str(line.debit)) for line in rows), waiting_balance(db))
    text = m.several(len(rows), "1 payment you received is", "payments you received are") + f" not deposited yet: {m.dollars(amount)}."
    return _count("undeposited", "Money to deposit", len(rows), text, _go("#/deposits"), amount, ids=[line.id for line in rows])


def _repeating(db, last) -> Item | None:
    """One that has a card in the Inbox is counted there."""
    from app.services.memorized_service import schedule_rows

    due = schedule_rows(db, min(last, m.today()), due_only=True)
    if not due:
        return None
    P = store.proposals
    with store.read() as c:
        cards = set() if c is None else {s for (s,) in c.execute(sa.select(P.c.subject).where(P.c.state.in_(store.OPEN), P.c.subject.isnot(None)))}
    due = [r for r in due if r["kind"] != "invoice" or schedules.key_of(r["id"], r["next_date"].isoformat()) not in cards]
    names = [r["name"] for r in due[:3]] + ([f"{len(due) - 3} more"] if len(due) > 3 else [])
    text = due and f"Due and not entered: {m.and_(names)}."
    return _count("repeating", "Repeating entries", len(due), text, _go("#/memorized"), ids=[f"{r['kind']}{r['id']}:{r['next_date']}" for r in due])


def _receipts(db, month: str, marks: Marks) -> Item | None:
    without = receipts.missing(db, month, marks)
    n = len(without)
    text = m.several(n, "1 payment or bill has", "payments and bills have") + f" no receipt, from {m.dollars(receipts.limit())} up."
    return _count("receipts", "Receipts", n, text, None, ids=[p.key for p in without])  # the page has them below


# -- owed, for information -----------------------------------------------------


def _sales_tax(db, first, last) -> Item | None:
    """No day: the app does not know how often this company files."""
    from app.routes.reports.payables_tax import sales_tax_report

    owed = Decimal(str((sales_tax_report(first, last, None, db).get("ledger") or {}).get("balance") or 0)).quantize(Decimal("0.01"))
    if owed <= 0:
        return None
    return _count("sales_tax", "Sales tax", 1, f"You owed the state {m.dollars(owed)} on {m.day(last, long=True)}.", _go("#/sales-tax"), owed, "info")


def _payroll_taxes(db, last) -> Item | None:
    from app.services import books_check

    ids = books_check._payroll_liability_accounts(db)
    owed = books_check._balance(db, ids, last, False)
    if owed <= 0:
        return None
    return _count("payroll_taxes", "Payroll taxes", 1, f"Your books show {m.dollars(owed)} of payroll taxes and deductions not paid yet on {m.day(last, long=True)}.",
                  _go(f"#/reports/balance-sheet?as_of_date={last}"), owed, "info")  # fmt: skip


# -- whether the books agree with themselves -----------------------------------

_agreed: dict = {}  # {(company and state, month): the answer}


def agrees(db, month: str, state: tuple) -> dict:
    """Upstream's Books Check, of the month's last day and of today: about half
    of it cannot look back. Its own summary does not say what it skipped."""
    from app.services.books_check import books_check
    from app.services.terminology import terms_from_db

    state = (*state[:2], *state[3:])  # the same for every role
    at = (state[0], month)
    if at in _agreed and _agreed[at][0] == state:
        return _agreed[at][1]
    last, today = m.ends(month)[1], m.today()
    then = {r["key"]: r for r in books_check(db, last)["rows"]} if last < today else {}
    now = {r["key"]: r for r in books_check(db)["rows"]}
    then = then or now
    names = {k: r["name"] for k, r in {**then, **now}.items()}

    def those(rows, status):
        return {k for k, r in rows.items() if r["status"] == status}

    wrong, wrong_now = those(then, "difference"), those(now, "difference")
    back, skipped = those(then, "not_checked"), {k for k in names if all(k not in rows or rows[k]["status"] == "not_checked" for rows in (then, now))}
    n, on = len(names), m.day(last, long=True)
    if wrong or wrong_now:
        said = [f"{names[k]} ({on})" for k in sorted(wrong)] + [f"{names[k]} (today)" for k in sorted(wrong_now - wrong)]
        text = m.several(len(said), "1 check found a difference: ", "checks found a difference: ") + f"{'; '.join(said)}."
    elif skipped or back - skipped:
        text = "No difference was found."
    else:
        text = f"All {n} checks agree."
    if back - skipped:
        text += f" {len(back - skipped)} of {n} checks cannot look back to {on}: they were made for today."
    if skipped:
        text += f" {len(skipped)} of {n} could not be made at all."
    answer = {"ok": not wrong and not wrong_now and not skipped, "differences": len(wrong | wrong_now), "not_checked": len(skipped), "sentence": terms_from_db(db).text(text)}
    _agreed[at] = state, answer
    return answer
