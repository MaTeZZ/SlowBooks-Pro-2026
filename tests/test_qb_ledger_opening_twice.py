"""The lists IIF posts QuickBooks' balances of today as opening balances, and
Transaction Detail by Account holds the transactions they are made of: with
both, every balance sheet account is doubled. The report's import says so
until the opening entry is voided. Invented books."""

from decimal import Decimal

from app.models.accounts import Account
from app.models.transactions import Transaction, TransactionLine
from app.services.iif_import import import_all
from app.services.qb_ledger_import import OPENING_TWICE
from tests.qb_ledger_files import build, grand, heading, row, send, total

LISTS = (
    "!ACCNT\tNAME\tACCNTTYPE\tOBAMOUNT\n"
    "ACCNT\tHarbor Bank\tBANK\t100.00\n"
    "ACCNT\tOwner Money\tEQUITY\t-100.00\n"
)
REPORT = build(
    [
        heading("Harbor Bank"),
        row("Deposit", "01/05/2026", "", "", "Start", "Owner Money", debit="100.00"),
        total("Harbor Bank", "100.00", "0.00"),
        heading("Owner Money"),
        row("Deposit", "01/05/2026", "", "", "Start", "Harbor Bank", credit="100.00"),
        total("Owner Money", "0.00", "100.00"),
        grand("100.00", "100.00"),
    ]
)


def _bank(db) -> Decimal:
    lines = (
        db.query(TransactionLine)
        .join(Account, Account.id == TransactionLine.account_id)
        .filter(Account.name == "Harbor Bank")
    )
    return sum((ln.debit - ln.credit for ln in lines), Decimal("0"))


def test_the_report_says_the_opening_balances_count_twice(
    client, db_session, seed_accounts
):
    import_all(db_session, LISTS)
    assert OPENING_TWICE in send(client, REPORT)["warnings"]
    assert _bank(db_session) == Decimal("200.00")
    opening = db_session.query(Transaction).filter_by(reference="IIF-OPENING").one()
    assert client.post(f"/api/journal/{opening.id}/void").status_code == 200
    db_session.expire_all()
    assert _bank(db_session) == Decimal("100.00")
    assert OPENING_TWICE not in send(client, REPORT)["warnings"]


def test_lists_without_balances_give_no_warning(client, db_session, seed_accounts):
    import_all(db_session, LISTS.replace("-100.00", "0").replace("100.00", "0"))
    assert OPENING_TWICE not in send(client, REPORT)["warnings"]
