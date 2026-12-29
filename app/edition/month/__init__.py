"""Month end: the month in short, what is left to do, and the sign-off.

Worked out anew from the books each time it is asked. Kept are only a person's
"fine as it is" and the sign-offs (store.month_marks, store.month_signoffs).
Nothing here writes to the books, and no AI has a part in it.
"""

import hashlib
import re
from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal

ALWAYS = "*"  # the month of a mark that holds for every month
_MONTH = re.compile(r"\d{4}-\d{2}\Z", re.ASCII)


class Refused(Exception):
    def __init__(self, text: str, status: int = 409):
        super().__init__(text)
        self.status = status


def today() -> date:
    return date.today()


def ends(month: str) -> tuple[date, date]:
    """The first and the last day of "2026-11"."""
    year, n = int(month[:4]), int(month[5:])
    return date(year, n, 1), date(year, n, monthrange(year, n)[1])


def checked(month: str) -> str:
    """A month that has begun, or Refused."""
    if not _MONTH.match(month) or not 1 <= int(month[5:]) <= 12 or int(month[:4]) < 1900:
        raise Refused("A month is written like 2026-11.", 422)
    if month > of(today()):
        raise Refused(f"{name(month)} has not begun yet.", 404)
    return month


def of(day: date) -> str:
    return f"{day:%Y-%m}"


def moved(month: str, by: int) -> str:
    n = int(month[:4]) * 12 + int(month[5:]) - 1 + by
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def over(month: str) -> bool:
    return ends(month)[1] < today()


# -- words ---------------------------------------------------------------------


def label(month: str) -> str:
    return f"{ends(month)[0]:%B %Y}"


def name(month: str) -> str:
    """ "November", and with its year where that is not plain."""
    return f"{ends(month)[0]:%B}" if moved(of(today()), -11) <= month <= of(today()) else label(month)


def day(on: date, long: bool = False) -> str:
    """ "Nov 9" or "November 9", with the year where it is another one."""
    words = f"{on:%B} {on.day}" if long else f"{on:%b} {on.day}"
    return words if abs((today() - on).days) < 330 else f"{words}, {on.year}"


def local(moment) -> date | None:
    """The day of a moment that was kept in UTC, on this computer's clock."""
    if isinstance(moment, str):
        try:
            if len(moment) == 10:  # a day already
                return date.fromisoformat(moment)
            moment = datetime.fromisoformat(moment)
        except ValueError:
            return None
    if moment is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone().date()


def dollars(amount) -> str:
    amount = Decimal(str(amount))
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def exact(amount) -> str:
    """An amount as it is sent and kept."""
    return f"{Decimal(str(amount)):.2f}"


def several(n: int, one: str, many: str) -> str:
    return one if n == 1 else f"{n} {many}"


def and_(words: list) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


# -- names in a key ------------------------------------------------------------


def plain(payee: str | None) -> str:
    """A payee's name as it is compared: "SHELL " and "Shell" are one."""
    return " ".join((payee or "").split()).casefold()


def hashed(payee: str | None) -> str:
    return hashlib.sha256(plain(payee).encode()).hexdigest()[:16]


# -- what only an administrator sees -------------------------------------------


def payroll_accounts(db) -> set[int]:
    """Every account a pay run has moved, the bank's apart, and the ones payroll
    is set to: what is on them is what people earn. The app shows payroll to
    an administrator alone, and so does this page."""
    import sqlalchemy as sa

    from app.models.accounts import Account
    from app.models.transactions import Transaction, TransactionLine
    from app.services import books_check, payroll_accounts as pieces

    entries = sa.select(Transaction.id).where(Transaction.source_type.in_(PAYROLL))
    ids = set(db.scalars(sa.select(TransactionLine.account_id).where(TransactionLine.transaction_id.in_(entries)).distinct()))
    try:
        ids |= {i for i in pieces.posting_accounts(db).values() if i}
    except pieces.PayrollAccountProblem:
        pass  # a choice in Settings that no longer works posts nothing either
    ids |= set(books_check._payroll_liability_accounts(db))
    # 6000 takes the wages only of a chart that has no account for them
    keep = sa.select(Account.id).where(Account.id.in_(ids), Account.bank_kind.is_(None))
    if not db.scalar(entries.limit(1)):
        keep = keep.where(sa.func.coalesce(Account.account_number, "") != "6000")
    return set(db.scalars(keep))


PAYROLL = tuple(kind + end for kind in ("payroll", "pto") for end in ("", "_void"))
