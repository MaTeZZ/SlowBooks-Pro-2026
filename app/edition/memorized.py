"""Bills and journal entries that upstream enters by itself on their dates
(Memorized Transactions), beside the same thing entered from its paper: the
landlord's bill of November, said yes to in the Inbox in October, and the
memorized rent of November 1 are one rent.

The unattended run leaves such a one alone and says why, on upstream's page
and under "Due" in the Inbox. "Enter now" there still enters it. A card for a
bill or an expense says when a memorized one is coming.
"""

from contextvars import ContextVar
from datetime import date, timedelta

import sqlalchemy as sa
from fastapi import HTTPException

from app.edition.cards import day, money_text
from app.models.accounts import Account, AccountType
from app.models.bills import Bill, BillStatus
from app.models.memorized import KIND_BILL, KIND_JOURNAL, MemorizedTransaction
from app.models.transactions import Transaction, TransactionLine
from app.services import memorized_service
from app.services.bank_register import voided_transaction_ids

NEAR = 14  # days to either side, and never more than half the time to the next one
_by_itself: ContextVar[bool] = ContextVar("edition_memorized_run", default=False)
_enter_due, _enter = memorized_service.enter_due_memorized, memorized_service.enter_memorized


def _window(mem, on: date) -> timedelta:
    from app.services.recurring_service import advance_date

    try:
        step = (advance_date(on, mem.frequency, mem.interval or 1, mem.anchor_day) - on).days
    except (OverflowError, ValueError):
        step = 2 * NEAR
    return timedelta(days=min(NEAR, max(step, 0) // 2))


def _costs(mem) -> dict:
    """{account id: amount} of what a memorized journal entry spends."""
    out = {}
    for ln in mem.lines:
        account = ln.debit and ln.account
        if account is not None and account and AccountType(account.account_type) in (AccountType.EXPENSE, AccountType.COGS):
            out[account.id] = out.get(account.id, 0) + ln.debit
    return out


def already(db, mem, on: date) -> str | None:
    """What the books have that this occurrence would be a second one of."""
    near, amount = _window(mem, on), memorized_service.amount_of(mem)
    first, last = on - near, on + near
    # what these schedules entered themselves is no second one
    own = {k: {i for (i,) in db.query(MemorizedTransaction.last_document_id).filter(MemorizedTransaction.kind == k, MemorizedTransaction.last_document_id.isnot(None))} for k in (KIND_BILL, KIND_JOURNAL)}
    entries = db.query(Transaction).filter(Transaction.date.between(first, last), ~sa.func.coalesce(Transaction.source_type, "").like("%\\_void", escape="\\"))
    if mem.kind == KIND_BILL:
        bills = db.query(Bill).filter(Bill.vendor_id == mem.vendor_id, Bill.status != BillStatus.VOID, Bill.total == amount, Bill.date.between(first, last)).order_by(Bill.date, Bill.id)
        if bill := next((b for b in bills if b.id not in own[KIND_BILL]), None):
            return f"{bill.vendor.name} has bill {bill.bill_number or 'without a number'} for {money_text(amount)}, dated {day(bill.date)}, already."
        paid = sa.exists().where(TransactionLine.transaction_id == Transaction.id, TransactionLine.credit == amount, TransactionLine.account_id == Account.id, Account.bank_kind.isnot(None))
        found = entries.filter(Transaction.vendor_id == mem.vendor_id, Transaction.source_type.in_(("expense", "bank_entry", "check")), paid)
    else:
        costs = _costs(mem)
        if not costs:
            return None
        found = entries.join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
        found = found.filter(sa.or_(*(sa.and_(TransactionLine.account_id == a, TransactionLine.debit == v) for a, v in costs.items())))
    rows = [t for t in found.order_by(Transaction.date, Transaction.id).all() if t.source_type != "journal" or t.id not in own[KIND_JOURNAL]]
    gone = voided_transaction_ids(db, {t.id for t in rows}) if rows else set()
    if t := next((t for t in rows if t.id not in gone), None):
        what = " ".join((t.description or "").split())[:80]
        return f"Your books have {money_text(amount)} on {day(t.date)} already{f' ({what})' if what else ''}."
    return None


def near(db, vendors, accounts, amount, on: date):
    """The memorized one that comes in these days with this amount: a bill of
    one of these vendors, or an entry that spends it in one of these accounts."""
    if not amount:
        return None
    vendors, rows = set(vendors), db.query(MemorizedTransaction).filter(MemorizedTransaction.is_active.is_(True)).order_by(MemorizedTransaction.next_date, MemorizedTransaction.id)
    for mem in rows:
        if memorized_service.has_ended(mem) or abs((mem.next_date - on).days) > _window(mem, mem.next_date).days:
            continue
        if mem.kind == KIND_BILL and mem.vendor_id in vendors and memorized_service.amount_of(mem) == amount:
            return mem
        if mem.kind == KIND_JOURNAL and any(a in accounts and v == amount for a, v in _costs(mem).items()):
            return mem
    return None


def _run(db, as_of=None, skipped=None):
    mark = _by_itself.set(True)
    try:
        return _enter_due(db, as_of, skipped=skipped)
    finally:
        _by_itself.reset(mark)


def _one(db, mem, on=None, occurrence=None):
    if _by_itself.get() and (there := already(db, mem, occurrence or mem.next_date)):
        raise HTTPException(409, f"{there} If that is the same one, change the next date of this one. If you want both, press Enter now.")
    return _enter(db, mem, on, occurrence)


def install() -> None:
    memorized_service.enter_due_memorized, memorized_service.enter_memorized = _run, _one
