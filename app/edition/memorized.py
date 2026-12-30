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
from sqlalchemy.orm import aliased

from app.edition.cards import day, money_text
from app.models.accounts import Account, AccountType
from app.models.bills import Bill, BillStatus
from app.models.memorized import KIND_BILL, KIND_JOURNAL, MemorizedTransaction
from app.models.transactions import Transaction, TransactionLine
from app.services import memorized_service
from app.services.bank_register import voided_transaction_ids

FEW = 5
SAME = "It is the same one"
_TYPED = ("journal", "manual")
_CREDIT = aliased(TransactionLine)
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


def _long(mem, on: date) -> timedelta:
    """How long before its day the paper of this one can be dated, when it is
    to be paid on that day: not so long that it is the one before."""
    from app.services.recurring_service import advance_date

    try:
        return min(timedelta(days=45), (advance_date(on, mem.frequency, mem.interval or 1, mem.anchor_day) - on) * 3 // 4)
    except (OverflowError, ValueError):
        return timedelta(days=3 * NEAR // 2)


def _to_be_paid_then(mem, on: date, dated: date, due: date | None) -> bool:
    """Landlords date the bill of November in the middle of October, due
    November 1."""
    return due is not None and abs((due - on).days) <= 3 and on - _long(mem, on) <= dated <= on + _window(mem, on)


def _costs(mem) -> dict:
    """{account id: amount} of what a memorized journal entry spends."""
    out = {}
    for ln in mem.lines:
        account = ln.debit and ln.account
        if account is not None and account and AccountType(account.account_type) in (AccountType.EXPENSE, AccountType.COGS):
            out[account.id] = out.get(account.id, 0) + ln.debit
    return out


def _pays_from(mem) -> set:
    """The bank or card accounts a memorized journal entry takes it from."""
    return {ln.account_id for ln in mem.lines if ln.credit and ln.account is not None and ln.account.bank_kind}


def _theirs(db, mem, rows: list) -> list:
    """Of these entries the ones for this bill's vendor, also where the vendor
    was typed as a name, or stands only in the bank's words."""
    from app.edition import names
    from app.services.bank_register import payees_for

    vendor = mem.vendor
    called = [n for n in (vendor.name, vendor.company) if n] if vendor is not None else []
    payees = payees_for(db, [t for t in rows if t.vendor_id is None])
    return [t for t in rows if t.vendor_id is not None or any(names.names_it(names.said_words(f"{payees.get(t.id) or ''} {t.description or ''}"), n) for n in called)]


def _somebody_else(db, mem, t, on: date) -> bool:
    """An entry that names somebody this one does not, and lies more than a few
    days away, is another purchase in the same category."""
    from app.edition import names
    from app.services.bank_register import payees_for

    who = payees_for(db, [t]).get(t.id)
    own = names.said_words(" ".join([mem.name or "", mem.description or "", *(ln.description or "" for ln in mem.lines)]))
    return bool(who) and abs((t.date - on).days) > FEW and not names.names_it(own, who)


def already(db, mem, on: date) -> str | None:
    """What the books have that this occurrence would be a second one of."""
    near, amount = _window(mem, on), memorized_service.amount_of(mem)
    first, last = on - near, on + near
    # what these schedules entered themselves is no second one
    own = {k: {i for (i,) in db.query(MemorizedTransaction.last_document_id).filter(MemorizedTransaction.kind == k, MemorizedTransaction.last_document_id.isnot(None))} for k in (KIND_BILL, KIND_JOURNAL)}
    entries = db.query(Transaction).filter(Transaction.date.between(first, last), ~sa.func.coalesce(Transaction.source_type, "").like("%\\_void", escape="\\"))
    if mem.kind == KIND_BILL:
        bills = db.query(Bill).filter(Bill.vendor_id == mem.vendor_id, Bill.status != BillStatus.VOID, Bill.total == amount, Bill.date.between(on - _long(mem, on), last)).order_by(Bill.date, Bill.id)
        if bill := next((b for b in bills if b.id not in own[KIND_BILL] and (b.date >= first or _to_be_paid_then(mem, on, b.date, b.due_date))), None):
            return f"{bill.vendor.name} has bill {bill.bill_number or 'without a number'} for {money_text(amount)}, dated {day(bill.date)}, already."
        paid = sa.exists().where(TransactionLine.transaction_id == Transaction.id, TransactionLine.credit == amount, TransactionLine.account_id == Account.id, Account.bank_kind.isnot(None))
        found = entries.filter(sa.or_(Transaction.vendor_id == mem.vendor_id, Transaction.vendor_id.is_(None)), Transaction.source_type.in_(("expense", "bank_entry", "check")), paid)
    else:
        costs = _costs(mem)
        if not costs:
            return None
        found = entries.join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
        found = found.filter(sa.or_(*(sa.and_(TransactionLine.account_id == a, TransactionLine.debit == v) for a, v in costs.items())))
        if bank := _pays_from(mem):
            found = found.filter(sa.exists().where(_CREDIT.transaction_id == Transaction.id, _CREDIT.account_id.in_(bank), _CREDIT.credit > 0))
    rows = found.order_by(Transaction.date, Transaction.id).all()
    if mem.kind == KIND_BILL:
        rows = _theirs(db, mem, rows)
    else:  # another memorized one of the same amount is not this one
        others = {d or n for d, n in db.query(MemorizedTransaction.description, MemorizedTransaction.name).filter(MemorizedTransaction.kind == KIND_JOURNAL, MemorizedTransaction.id != mem.id)} - {mem.description or mem.name}
        rows = [t for t in rows if t.id not in own[KIND_JOURNAL] and not (t.source_type in _TYPED and t.description in others) and not _somebody_else(db, mem, t, on)]
    gone = voided_transaction_ids(db, {t.id for t in rows}) if rows else set()
    if t := next((t for t in rows if t.id not in gone), None):
        what = " ".join((t.description or "").split())[:80]
        return f"Your books have {money_text(amount)} on {day(t.date)} already{f' ({what})' if what else ''}."
    return None


def near(db, vendors, accounts, amount, on: date, due: date | None = None):
    """The memorized one that comes in these days with this amount: a bill of
    one of these vendors, or an entry that spends it in one of these accounts."""
    if not amount:
        return None
    vendors, rows = set(vendors), db.query(MemorizedTransaction).filter(MemorizedTransaction.is_active.is_(True)).order_by(MemorizedTransaction.next_date, MemorizedTransaction.id)
    for mem in rows:
        if memorized_service.has_ended(mem) or abs((mem.next_date - on).days) > _window(mem, mem.next_date).days and not _to_be_paid_then(mem, mem.next_date, on, due):
            continue
        if mem.kind == KIND_BILL and mem.vendor_id in vendors and memorized_service.amount_of(mem) == amount:
            return mem
        if mem.kind == KIND_JOURNAL and any(a in accounts and v == amount for a, v in _costs(mem).items()):
            return mem
    return None


def coming(db, text: str, amount, on: date):
    """The memorized bill that comes in these days for what this line of the
    bank paid: its vendor's name stands in the bank's words."""
    from app.edition import names

    said = names.said_words(text)
    for mem in db.query(MemorizedTransaction).filter(MemorizedTransaction.is_active.is_(True), MemorizedTransaction.kind == KIND_BILL).order_by(MemorizedTransaction.next_date, MemorizedTransaction.id):
        if not memorized_service.has_ended(mem) and mem.vendor is not None and memorized_service.amount_of(mem) == amount and abs((mem.next_date - on).days) <= _window(mem, mem.next_date).days and any(names.names_it(said, n) for n in (mem.vendor.name, mem.vendor.company) if n):
            return mem
    return None


def made_already(db, vendors, amount, on: date, due: date | None):
    """The bill a memorized one made for the day this paper is to be paid."""
    q = db.query(Bill).join(MemorizedTransaction, MemorizedTransaction.last_document_id == Bill.id)
    q = q.filter(MemorizedTransaction.kind == KIND_BILL, Bill.vendor_id.in_(vendors), Bill.status != BillStatus.VOID, Bill.total == amount)
    for bill in q.order_by(Bill.date.desc()):
        mem = db.query(MemorizedTransaction).filter(MemorizedTransaction.kind == KIND_BILL, MemorizedTransaction.last_document_id == bill.id).first()
        if abs((bill.date - on).days) <= _window(mem, bill.date).days or _to_be_paid_then(mem, bill.date, on, due):
            return bill
    return None


def entered(db, account_id, costs: set, amount, on: date):
    """The memorized journal entry that is in the books for this already: it
    names nobody, so only its accounts and its amount can tell."""
    out = aliased(TransactionLine)
    q = db.query(Transaction).join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
    q = q.filter(Transaction.source_type.in_(_TYPED), Transaction.date.between(on - timedelta(days=NEAR), on + timedelta(days=NEAR)))
    q = q.filter(TransactionLine.account_id.in_(costs), TransactionLine.debit == amount)
    q = q.filter(sa.exists().where(out.transaction_id == Transaction.id, out.account_id == account_id, out.credit == amount))
    rows = q.order_by(Transaction.date, Transaction.id).all()
    ours = {n for (n,) in db.query(MemorizedTransaction.description).filter(MemorizedTransaction.kind == KIND_JOURNAL)} | {n for (n,) in db.query(MemorizedTransaction.name).filter(MemorizedTransaction.kind == KIND_JOURNAL)}
    gone = voided_transaction_ids(db, {t.id for t in rows}) if rows else set()
    return next((t for t in rows if t.id not in gone and (t.description in ours or abs((t.date - on).days) <= FEW)), None)


def the_same_one(memorized_id: int, occurrence: date) -> date | None:
    """"It is the same one": the next date moves on by one, and nothing is
    entered. None when this is not its next date any more."""
    from app import database

    with database.SessionLocal() as db:
        mem = db.get(MemorizedTransaction, memorized_id)
        if mem is None or mem.next_date != occurrence:
            return None
        try:
            memorized_service.claim_occurrence(db, mem, occurrence)
        except HTTPException:
            return None
        db.commit()
        return mem.next_date


def _run(db, as_of=None, skipped=None):
    mark = _by_itself.set(True)
    try:
        return _enter_due(db, as_of, skipped=skipped)
    finally:
        _by_itself.reset(mark)


def _one(db, mem, on=None, occurrence=None):
    of = occurrence or mem.next_date
    there = None
    if _by_itself.get():
        # Upstream's claim first, taken back after the look: a run that has
        # read cannot wait its turn on SQLite, and would call the company file
        # busy because somebody pressed Enter now at that moment.
        look = db.begin_nested()
        try:
            memorized_service.claim_occurrence(db, mem, of)
            there = already(db, mem, of)
        finally:
            look.rollback()
    if there:
        raise HTTPException(409, f"{there} If that is the same one, press \"{SAME}\" in your Inbox, and the next one goes on. If you want both, press Enter now: that enters the one of {day(of)} beside it.")
    return _enter(db, mem, on, occurrence)


def install() -> None:
    memorized_service.enter_due_memorized, memorized_service.enter_memorized = _run, _one
