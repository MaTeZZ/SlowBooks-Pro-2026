"""Moving over from QuickBooks Desktop: two traps, said before anything is imported.

1. The lists file (IIF) brings today's balances, posted as one entry, "Opening
   balances (IIF import)". The report Transaction Detail by Account brings the
   transactions those balances are made of. With both, every balance is in the
   books twice, and nothing said so. Now both imports say it, whichever comes
   first, until the entry is void.
2. A report exported with QuickBooks' account numbers shown calls its accounts
   "6000 · Rent", a name no account here has. Its headings are read without the
   number when that finds the right accounts for certain; else the person reads
   which box to untick in QuickBooks.

QuickBooks Online's import (Migrate Data) is another one: its export carries no
lists file, and it brings its own opening balances. It is not touched here.
"""

import logging
import re
from decimal import Decimal

from sqlalchemy import or_

from app import database
from app.models.accounts import Account
from app.models.transactions import Transaction
from app.routes import iif as iif_routes
from app.seed.chart_of_accounts import CHART_OF_ACCOUNTS
from app.services import iif_import, qb_ledger_import, qb_report_import
from app.services.account_names import AmbiguousAccount, account_path
from app.services.bank_register import date_text
from app.services.entry_text import header_text
from app.services.two_tense import TwoTense
from app.services.voids import TRANSACTION_KEYED_VOIDS

log = logging.getLogger(__name__)

# How the two sentences begin. The page (edition.js, EditionQuickBooks) shows a
# warning that begins like this above everything else, and asks before Import.
BEFORE = "This would count the same money twice."
AFTER = "The same money is in your books twice now."

UNTICK = (
    "In QuickBooks Desktop, open Edit > Preferences > Accounting > Company Preferences, "
    'untick "Use account numbers", export the report again and use that file. '
    "You can tick the box again afterwards."
)


# -- the same money twice ------------------------------------------------------


def _voided(db):
    return db.query(Transaction.source_id).filter(
        Transaction.source_type.in_(TRANSACTION_KEYED_VOIDS), Transaction.source_id.isnot(None)
    )


def _opening(db) -> list:
    """The lists' opening balances that stand. An older version could post them more than once."""
    return (
        db.query(Transaction)
        .filter(Transaction.source_type == "iif_import", Transaction.reference == "IIF-OPENING", Transaction.id.notin_(_voided(db)))
        .order_by(Transaction.id)
        .all()
    )


def _report_is_in(db) -> bool:
    """Whether transactions of a Transaction Detail report stand in the books.
    An accountant's adjustments alone are not the history."""
    return (
        db.query(Transaction.id)
        .filter(
            Transaction.source_type == qb_ledger_import.SOURCE_TYPE,
            Transaction.is_adjusting.isnot(True),
            Transaction.id.notin_(_voided(db)),
        )
        .first()
        is not None
    )


def _nothing_else(db, opening: list) -> bool:
    """Whether the books are empty once these are void."""
    return (
        db.query(Transaction.id)
        .filter(
            Transaction.id.notin_([t.id for t in opening]),
            Transaction.id.notin_(_voided(db)),
            or_(Transaction.source_type.is_(None), Transaction.source_type.notlike("%void")),
        )
        .first()
        is None
    )


def _named(opening: list) -> tuple[str, str]:
    names = [f'"{header_text(t)}" of {date_text(t.date)}' for t in opening]
    if len(names) == 1:
        return f"The entry {names[0]} holds", "that entry"
    return f"The entries {', '.join(names[:-1])} and {names[-1]} hold", "each of them"


def twice(db, opening: list) -> TwoTense:
    """For the report: before it is imported, and after."""
    entry, it = _named(opening)
    what = f"{entry} the balances from your QuickBooks lists, and this report brings the transactions behind them."
    do = f"go to Journal Entries, open {it} and press Void."
    if _nothing_else(db, opening):
        then = "Then look at the Trial Balance: every amount must be zero. After that, do the dry run again."
    else:
        then = "After the import, the Trial Balance must match the one in QuickBooks."
    done = f"{AFTER} {what} To put it right, {do} Then the Trial Balance must match the one in QuickBooks."
    return TwoTense(f"{BEFORE} {what} Before you import, {do} {then}", done, done)


def _report_before_the_day(rows, header_at, cols, day) -> bool:
    """Whether the report holds anything the balances of that day could be made of.
    One that only goes on from there is no copy."""
    lines, *_ = qb_ledger_import.parse_ledger(rows, header_at, cols)
    return any(ln["date"] <= day for ln in lines)


# -- account numbers in front of the names -------------------------------------

_NUMBERED = re.compile(r"(\d{1,7}) · (\S.*)")
_IN_A_SENTENCE = re.compile(r"(?:^|[\s'\"])\d{1,7} · \S")
_STARTERS = {(a["account_number"], a["name"]) for a in CHART_OF_ACCOUNTS}


def _headings(rows, header_at, cols):
    """(row, column, is a total, name) of every account heading, as parse_ledger finds them."""
    first = cols["Type"]
    for n in range(header_at + 1, len(rows)):
        row = rows[n]
        if first < len(row) and row[first].strip():
            continue
        at = next((i for i, c in enumerate(row[:first]) if c.strip()), None)
        if at is not None:
            text = row[at].strip()
            yield n, at, text.startswith("Total "), text.removeprefix("Total ")


def _found(db, path: str):
    try:
        return iif_import._find_account(db, path) or qb_ledger_import._parent_of_other_section(db, path)
    except AmbiguousAccount:
        return None  # the import refuses the name and says which ones it could be


def _certain(db, path: str, number: str | None, acct) -> bool:
    """Whether the name without its number means this account and no other:
    it sits at exactly that place, or has that number too; and the number is
    not the one of another account of theirs (one of the two was renamed)."""
    if number is None or acct.account_number == number:
        return True
    want = qb_ledger_import._other_section_target(path) or path
    known = iif_import._WELL_KNOWN_ACCOUNTS.get(want.lower())
    if account_path(acct).lower() != want.lower() and not (known and acct.account_number == known):
        return False
    if acct.account_number is None:
        return True  # its number was taken when the lists came in, and they said so
    other = db.query(Account).filter(Account.account_number == number).first()
    # the starter chart's own numbers say nothing about QuickBooks'
    return other is None or (other.account_number, other.name) in _STARTERS


def without_numbers(db, rows, header_at, cols):
    """(the rows, whether numbers were left in front of the names). All of the
    file's headings or none, so what comes in is what the same report brings
    when it is exported without numbers."""
    changed, seen = list(rows), False
    for n, at, total, name in _headings(rows, header_at, cols):
        m = _NUMBERED.fullmatch(name)
        if m is None:
            continue
        seen = True
        if m[2].startswith("Total ") or m[2].upper() == "TOTAL":
            return rows, True
        changed[n] = [*rows[n]]
        changed[n][at] = ("Total " if total else "") + m[2]
    if not seen:
        return rows, False
    old, new = (qb_ledger_import.parse_ledger(r, header_at, cols)[0] for r in (rows, changed))
    if len(old) != len(new):
        return rows, True
    came_from: dict[str, str] = {}
    for was, now in zip(old, new, strict=True):
        if came_from.setdefault(now["path"], was["path"]) != was["path"]:
            return rows, True  # two accounts with one name
    for now, was in came_from.items():
        if was == now:
            continue
        if _found(db, was) is not None:
            return rows, True  # made with the number in its name by an earlier import
        acct, m = _found(db, now), _NUMBERED.fullmatch(was.split(":")[-1])
        if acct is not None and not _certain(db, now, m and m[1], acct):
            return rows, True
    return changed, False


# -- put in the place of upstream's --------------------------------------------


def install() -> None:
    """Four of upstream's names; each calls the one it stands for."""
    ledger = qb_ledger_import.import_ledger_report
    if getattr(ledger, "_ours", False):
        return
    report, opening_entry, validate = qb_report_import.import_qb_report, iif_import._create_opening_balance_entry, iif_routes.validate_iif

    def import_ledger_report(db, rows, header_at, cols, adjusting_only=False, **rest):
        rows, numbered = without_numbers(db, rows, header_at, cols)
        # an accountant's adjustments are not what the balances are made of
        opening = [] if adjusting_only else _opening(db)
        if opening and not _report_before_the_day(rows, header_at, cols, max(t.date for t in opening)):
            opening = []
        said = twice(db, opening) if opening else None  # as the books are before the import
        result = ledger(db, rows, header_at, cols, adjusting_only=adjusting_only, **rest)
        # nothing in the books from this file, and nothing to come: nothing twice
        if said and (result["journals"] or result["duplicates_skipped"] or result.get("problems")):
            result["warnings"].insert(0, said)
        notes = result.get("problem_notes") or {}
        if numbered and "missing_account" in notes:
            notes["missing_account"] = (
                "This report has QuickBooks' account numbers in front of the names, so these accounts were not found. "
                f"Do not make them here: they may be in your chart already, without the number. {UNTICK}"
            )
        return result

    def import_qb_report(db, *args, **asked):
        """The other reports name an account they do not find; with a number in front, that is why."""
        result = report(db, *args, **asked)
        if result.get("detected") != "ledger" and any(_IN_A_SENTENCE.search(str(s)) for s in (*result["errors"], *result["warnings"])):
            where = "errors" if result["errors"] else "warnings"
            result[where] = [f"This report has QuickBooks' account numbers in front of the names. {UNTICK}", *result[where]]
        return result

    def create_opening_balance_entry(db, balances):
        result = opening_entry(db, balances)
        if result.get("created") and _report_is_in(db):
            entry, it = _named([db.get(Transaction, result["transaction_id"])])
            result["warning"] = (
                f"{AFTER} {entry} the balances from this file, and your books already had the transactions behind them from a QuickBooks report. "
                f"To put it right, go to Journal Entries, open {it} and press Void. Then the Trial Balance must match the one in QuickBooks."
            )
        return result

    def validate_iif(content):
        answer = validate(content)
        try:
            if answer["valid"] and any(iif_import._parse_decimal(r.get("OBAMOUNT", "")) != Decimal("0") for r in iif_import.parse_iif(content)["ACCNT"]):
                with database.SessionLocal() as db:
                    # the balances come with the first lists only, void or not
                    before = db.query(Transaction.id).filter(Transaction.source_type == "iif_import", Transaction.reference == "IIF-OPENING").first()
                    if before is None and _report_is_in(db):
                        answer["warnings"].insert(
                            0,
                            f"{BEFORE} Your books already have the transactions from a QuickBooks report, and this file also brings the balances they add up to. "
                            'You can import it for its lists. Right after that, go to Journal Entries, open the entry "Opening balances (IIF import)" of today and press Void.',
                        )
        except Exception:  # what upstream found is told either way
            log.exception("The lists could not be compared with the books")
        return answer

    import_ledger_report._ours = True
    qb_ledger_import.import_ledger_report = import_ledger_report
    qb_report_import.import_qb_report = import_qb_report
    iif_import._create_opening_balance_entry = create_opening_balance_entry
    iif_routes.validate_iif = validate_iif
