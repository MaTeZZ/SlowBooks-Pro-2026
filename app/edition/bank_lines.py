"""The line on the bank page that belongs to an entry made after it.

A receipt that is entered days after the bank's own line left that line
waiting there, and whoever added it from there counted the payment twice.
After each yes the app's own matching is asked for that one line. It only
says which line and which entry are one: it never enters anything.
"""

import logging
from datetime import timedelta

from app import database
from app.edition import names, store
from app.edition.cards import day
from app.models.accounts import Account
from app.models.banking import BankAccount, BankTransaction
from app.models.transactions import Transaction, TransactionLine
from app.services import bank_matching

log = logging.getLogger("praxeumbooks.edition")


def match_later(ref: str, ids: set, of: int | None = None) -> int:
    """For the entries that this item made, by the ids of their postings. How
    many lines were found. They are in the books whatever happens here.
    `of`: the line the item was made from (bank_money.prepare)."""
    if not ids:
        return 0
    db = database.SessionLocal()
    found = []
    try:
        rows = db.query(TransactionLine).join(Account, Account.id == TransactionLine.account_id)
        rows = rows.filter(TransactionLine.transaction_id.in_(ids), Account.bank_kind.isnot(None), TransactionLine.reconciliation_id.is_(None))
        for line in rows.order_by(TransactionLine.id).all():
            for bank in db.query(BankAccount).filter(BankAccount.account_id == line.account_id, BankAccount.is_active.isnot(False)).order_by(BankAccount.id).all():
                bt = _match(db, bank, line, of)
                db.rollback() if bt is None else db.commit()
                if bt:
                    found.append(f"{day(bt.date)}, {bt.payee or bt.description or 'no name'}")
                    break
    except Exception:
        db.rollback()
        log.exception("The bank line of item %s could not be looked for", ref)
    finally:
        db.close()
    if found:
        with store.write() as c:
            for text in found:
                store.note(c, "bank_line", ref, "system", line=text)
    return len(found)


def _match(db, bank, line, of=None) -> BankTransaction | None:
    """The one line of the bank that this can be, matched by the app itself.
    Two that it could be, or an older entry it fits as well: none."""
    database.begin_write(db)  # nobody else gives the line to another entry meanwhile
    amount = (line.debit or 0) - (line.credit or 0)
    B, entry = BankTransaction, db.get(Transaction, line.transaction_id)
    if not amount or db.query(B.id).filter(B.transaction_line_id == line.id).first():
        return None
    near = timedelta(days=bank_matching.AUTO_WINDOW_DAYS)
    waiting = db.query(B).filter(B.bank_account_id == bank.id, B.match_status == "unmatched", B.amount == amount, B.date.between(entry.date - near, entry.date + near))
    rows = waiting.order_by(B.id).all()
    # a person pressed "Prepare it" beside this very line and said yes to it
    one = next((bt for bt in rows if bt.id == of), None) or _clear(db, entry, rows)
    if one is None:
        return None
    bank_matching.auto_match(db, bank, [one])
    # to an older entry instead, which was there when the line came: then nothing
    return one if one.transaction_line_id == line.id else None


# what is left of a line's text and says nobody
_NOBODY = frozenset(
    "withdrawal withdrawals withdrawl bill bills pay paid pymt epay payments charge charges sale sales merchant store check checks draft item items number num no name unknown "
    "preauthorized preauth pending posted settlement electronic electronically bank account acct contactless tap chip pin signature sig usd us date time "
    "january february march april may june july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec "
    "bank_entry credit debit entry entries misc other fee fees customer branch teller counter atm ".split()
)


def _tells(bt, mine: set) -> set:
    """The words of a line that name somebody, beside the payee's own."""
    from app.edition.statements import _names

    return {w for w in _names(f"{bt.payee or ''} {bt.description or ''}") if w not in _NOBODY and w not in mine}


def _clear(db, entry, rows: list) -> BankTransaction | None:
    """The amount and the day alone also fit another shop's line. One that
    has the name comes first, and one that names somebody else is theirs."""
    if not rows:
        return None
    from app.services.bank_register import payees_for

    payee = payees_for(db, [entry]).get(entry.id) or ""
    said = {bt.id: names.said_words(f"{bt.payee or ''} {bt.description or ''}") for bt in rows}
    ours = [bt for bt in rows if payee and names.names_it(said[bt.id], payee)]
    if not ours:
        mine = set(names.words_of(payee))
        everybody = [name for kind in ("vendor", "customer") for _, _, called in names.every(db, kind) for name in called]
        others = [name for name in everybody if names.telling(name) and not set(names.telling(name)) <= mine]
        # and one with any other telling word is somebody's who is not in the
        # books: AMAZON.COM did not pay Shell
        ours = [bt for bt in rows if not any(names.in_full(said[bt.id], name) for name in others) and not _tells(bt, mine)]
    if not ours:
        return None
    off = lambda bt: abs((bt.date - entry.date).days)  # noqa: E731
    nearest = [bt for bt in ours if off(bt) == min(map(off, ours))]
    return nearest[0] if len(nearest) == 1 else None
