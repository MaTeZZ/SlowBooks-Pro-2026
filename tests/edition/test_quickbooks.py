"""Moving over from QuickBooks Desktop (app/edition/quickbooks.py): balances
that would come in twice, and reports with account numbers. Made-up books."""

import csv
import io
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.edition import quickbooks as qb
from app.models.accounts import Account, AccountType
from app.models.transactions import Transaction, TransactionLine
from app.routes import iif as iif_routes
from app.services import iif_import, qb_ledger_import, qb_report_import
from app.services.accounting import create_journal_entry
from app.services.bank_register import date_text
from tests import test_qb_desktop_ledger as desktop
from tests.qb_ledger_files import URL, build, grand, heading, post, row, total

LISTS = (
    "!ACCNT\tNAME\tACCNTTYPE\tOBAMOUNT\tACCNUM\n"
    "ACCNT\tHarbor Bank\tBANK\t100.00\t10100\n"
    "ACCNT\tOwner Money\tEQUITY\t-100.00\t30100\n"
    "ACCNT\tOffice Rent\tEXP\t0\t60100\n"
    "ACCNT\tShop\tEXP\t0\t61000\n"
    "ACCNT\tShop:Tools\tEXP\t0\t61010\n"
)


def report(year=2024, bank="Harbor Bank", owner="Owner Money", amount="100.00", name="Start"):
    return build([
        heading(bank), row("Deposit", f"01/05/{year}", "", name, "", owner, debit=amount), total(bank, amount, "0.00"),
        heading(owner), row("Deposit", f"01/05/{year}", "", name, "", bank, credit=amount), total(owner, "0.00", amount),
        grand(amount, amount),
    ])  # fmt: skip


def send(client, data, dry=False, **form) -> dict:
    r = client.post(f"{URL}?dry_run={int(dry)}", files={"file": ("report.csv", io.BytesIO(data), "text/csv")}, data=form)
    assert r.status_code == 200, r.text
    return r.json()


def lists(client, text=LISTS, to="import") -> dict:
    r = client.post(f"/api/iif/{to}", files={"file": ("lists.iif", io.BytesIO(text.encode()), "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()


def said(answer) -> list[str]:
    return [w for w in answer["warnings"] if w.startswith((qb.BEFORE, qb.AFTER))]


def balance(db, name) -> Decimal:
    db.expire_all()
    lines = db.query(TransactionLine).join(Account, Account.id == TransactionLine.account_id).filter(Account.name == name)
    return sum((ln.debit - ln.credit for ln in lines), Decimal("0"))


def opening(db):
    return db.query(Transaction).filter_by(reference="IIF-OPENING", source_type="iif_import").one()


def void(client, entry):
    assert client.post(f"/api/journal/{entry.id}/void").status_code == 200


def zero(client) -> bool:
    items = client.get("/api/reports/trial-balance").json()["items"]
    return bool(items) and all(a["total_debit"] == a["total_credit"] == 0 for a in items)


def test_upstreams_names_are_there_and_the_app_calls_ours():
    for ours in (qb_ledger_import.import_ledger_report, qb_report_import.import_qb_report, iif_import._create_opening_balance_entry, iif_routes.validate_iif):
        assert ours.__module__ == "app.edition.quickbooks"
    for theirs in (iif_import._find_account, iif_import._parse_decimal, qb_ledger_import._parent_of_other_section, qb_ledger_import._other_section_target):
        assert callable(theirs)
    assert iif_import._WELL_KNOWN_ACCOUNTS["checking"] == "1000"


def test_lists_first_then_the_yearly_reports(client, db_session, seed_accounts):
    lists(client)
    look = send(client, report(), dry=True)
    [words] = said(look)
    entry = opening(db_session)
    assert look["warnings"][0] == words and look["journals"] == 1
    assert words.startswith(qb.BEFORE)
    assert f'The entry "Opening balances (IIF import)" of {date_text(entry.date)} holds' in words
    for what in ("go to Journal Entries, open that entry and press Void", "look at the Trial Balance: every amount must be zero"):
        assert what in words
    # what it asks for is what helps
    void(client, entry)
    assert zero(client)
    assert said(send(client, report(), dry=True)) == []
    assert said(send(client, report())) == []
    assert balance(db_session, "Harbor Bank") == Decimal("100.00")
    # the second year, put right already
    assert said(send(client, report(2025), dry=True)) == said(send(client, report(2025))) == []


def test_imported_all_the_same_it_says_so_until_the_entry_is_void(client, db_session, seed_accounts):
    lists(client)
    [words] = said(send(client, report()))
    assert words.startswith(qb.AFTER) and balance(db_session, "Harbor Bank") == Decimal("200.00")
    [words] = said(send(client, report(2025), dry=True))
    assert "must match the one in QuickBooks" in words and "zero" not in words, "the books hold a report already"
    assert said(send(client, report(), dry=True)), "a file that is here already is a copy of the balances too"
    void(client, opening(db_session))
    assert said(send(client, report(2025), dry=True)) == []
    assert balance(db_session, "Harbor Bank") == Decimal("100.00")


def test_a_report_with_problems_says_it_too(client, db_session, seed_accounts):
    lists(client)
    look = send(client, report(owner="Someone New"), dry=True)
    assert look["problems"] and said(look)[0].startswith(qb.BEFORE)
    done = post(client, report(owner="Someone New"), {"accounts": {"Someone New": "equity"}}).json()
    assert done["journals"] == 1 and said(done)[0].startswith(qb.AFTER)


@pytest.mark.parametrize("ends", ["dry", "real"])
def test_nothing_from_the_file_nothing_twice(client, db_session, seed_accounts, ends):
    """A file that is refused, and one that lies in a closed period."""
    lists(client)
    db_session.query(Transaction).update({"date": date(2025, 6, 1)})
    db_session.commit()
    refused = send(client, report().replace(b"01/05/2024", b"31/05/2024"), dry=ends == "dry")
    assert refused["errors"] and said(refused) == []
    assert client.put("/api/settings", json={"closing_date": "2024-12-31"}).status_code == 200
    closed = send(client, report(), dry=ends == "dry")
    assert closed["journals"] == 0 and said(closed) == []


def test_no_balances_in_the_lists_no_warning(client, db_session, seed_accounts):
    lists(client, LISTS.replace("100.00", "0"))
    assert said(send(client, report(), dry=True)) == said(send(client, report())) == []


def test_a_report_that_goes_on_from_the_balances_is_no_copy(client, db_session, seed_accounts):
    lists(client)
    day = date.today() + timedelta(days=1)
    later = report().replace(b"01/05/2024", day.strftime("%m/%d/%Y").encode())
    assert said(send(client, later, dry=True)) == []
    same_day = report().replace(b"01/05/2024", date.today().strftime("%m/%d/%Y").encode())
    assert said(send(client, same_day, dry=True))


def test_an_accountants_adjustments_are_no_copy(client, db_session, seed_accounts):
    db_session.add_all([Account(name="Harbor Bank", account_type=AccountType.ASSET), Account(name="Owner Money", account_type=AccountType.EQUITY)])
    db_session.commit()
    journal = report().replace(b"Deposit", b"Journal")
    assert send(client, journal, adjusting_only="true")["journals"] == 1
    assert said(lists(client)) == [], "nor are they the history when the lists come later"
    assert said(send(client, journal, dry=True, adjusting_only="true")) == []


def test_reports_first_then_the_lists(client, db_session, seed_accounts):
    lists(client, LISTS.replace("100.00", "0"))
    assert said(lists(client, to="validate")) == []
    send(client, report())
    look = lists(client, to="validate")
    [words] = said(look)
    assert look["valid"] and words.startswith(qb.BEFORE) and "press Void" in words
    assert said(lists(client, LISTS.replace("100.00", "0"), to="validate")) == [], "lists without balances"
    [words] = said(lists(client))
    assert words.startswith(qb.AFTER) and f'"Opening balances (IIF import)" of {date_text(opening(db_session).date)}' in words
    assert balance(db_session, "Harbor Bank") == Decimal("200.00")
    # a later import of the lists brings no balances, void or not
    assert said(lists(client, to="validate")) == said(lists(client)) == []
    assert said(send(client, report(2025), dry=True)), "the next report still says it"
    void(client, opening(db_session))
    assert said(lists(client, to="validate")) == said(lists(client)) == said(send(client, report(2025))) == []


def test_a_voided_report_is_not_in_the_books(client, db_session, seed_accounts):
    lists(client, LISTS.replace("100.00", "0"))
    send(client, report())
    void(client, db_session.query(Transaction).filter_by(source_type="qb_ledger_import").one())
    assert said(lists(client, to="validate")) == said(lists(client)) == []


def test_validate_works_when_the_books_cannot_be_read(client, seed_accounts, monkeypatch):
    monkeypatch.setattr(qb, "_report_is_in", lambda db: 1 / 0)
    assert lists(client, to="validate")["valid"]


def test_balances_an_old_version_posted_twice_are_both_named(client, db_session, seed_accounts):
    lists(client)
    first = opening(db_session)
    create_journal_entry(
        db_session, date(2025, 3, 4), "Opening balances (IIF import)",
        [{"account_id": ln.account_id, "debit": ln.debit, "credit": ln.credit} for ln in first.lines],
        source_type="iif_import", reference="IIF-OPENING",
    )  # fmt: skip
    db_session.commit()
    [words] = said(send(client, report(), dry=True))
    assert "of Mar 4, 2025 hold the balances" in words and "open each of them" in words
    void(client, first)
    [words] = said(send(client, report(), dry=True))
    assert "The entry" in words and "Mar 4, 2025" in words and date_text(first.date) not in words


# -- account numbers -----------------------------------------------------------

NUMBERS = {"bank": "10100 · Harbor Bank", "owner": "30100 · Owner Money"}


def bare(client):
    lists(client, LISTS.replace("100.00", "0"))


def accounts_of(db) -> set:
    return {ln.account.name for t in db.query(Transaction).filter_by(source_type="qb_ledger_import") for ln in t.lines}


def test_numbers_in_front_find_the_accounts_the_names_find(client, db_session, seed_accounts):
    bare(client)
    look = send(client, report(**NUMBERS), dry=True)
    assert look["journals"] == 1 and not look.get("problems") and look["warnings"] == []
    assert send(client, report(**NUMBERS))["journals"] == 1
    assert accounts_of(db_session) == {"Harbor Bank", "Owner Money"}
    # the same report without the numbers is the same report
    assert send(client, report())["duplicates_skipped"] == 1


@pytest.mark.parametrize("kept", [True, False])
def test_numbers_on_sub_accounts_and_their_other_section(client, db_session, seed_accounts, kept):
    bare(client)
    if not kept:  # as when the numbers were taken when the lists came in
        db_session.query(Account).filter(Account.name.in_(["Shop", "Tools"])).update({"account_number": None})
        db_session.commit()
    shop, tools, other = "61000 · Shop", "61010 · Tools", "61000 · Shop - Other"
    data = build([
        heading("10100 · Harbor Bank"),
        row("Check", "02/01/2024", "7", "Pine", "", tools, credit="30.00"), row("Check", "02/02/2024", "8", "Pine", "", shop, credit="5.00"),
        total("10100 · Harbor Bank", "0.00", "35.00"),
        heading(shop),
        heading(tools, 2), row("Check", "02/01/2024", "7", "Pine", "", "", debit="30.00"), total(tools, "30.00", "0.00", 2),
        heading(other, 2), row("Check", "02/02/2024", "8", "Pine", "", "", debit="5.00"), total(other, "5.00", "0.00", 2),
        total(shop, "35.00", "0.00"), grand("35.00", "35.00"),
    ])  # fmt: skip
    done = send(client, data)
    assert done["journals"] == 2 and done["errors"] == done["warnings"] == []
    assert (balance(db_session, "Tools"), balance(db_session, "Shop")) == (Decimal("30.00"), Decimal("5.00"))


def _left_alone(client, db, data):
    """Not one account taken by its name: the person reads which box to untick."""
    look = send(client, data, dry=True)
    assert any("·" in p["path"] for p in look["problems"] if p["kind"] == "missing_account")
    note = look["problem_notes"]["missing_account"]
    assert 'untick "Use account numbers"' in note and "Edit > Preferences > Accounting > Company Preferences" in note
    assert send(client, data, dry=False)["journals"] == 0 and accounts_of(db) == set()


def test_never_an_account_the_number_speaks_against(client, db_session, seed_accounts):
    """Their account 10100 was given another name here, and another one is called Harbor Bank now."""
    bare(client)
    db_session.query(Account).filter_by(account_number="10100").update({"name": "Old Bank"})
    db_session.add(Account(name="Harbor Bank", account_number="10200", account_type=AccountType.ASSET))
    db_session.commit()
    _left_alone(client, db_session, report(**NUMBERS))


def test_never_a_sub_account_that_only_has_the_same_name(client, db_session, seed_accounts):
    bare(client)
    _left_alone(client, db_session, report(bank="10100 · Harbor Bank", owner="62000 · Tools"))


def test_never_two_accounts_in_one(client, db_session, seed_accounts):
    bare(client)
    _left_alone(client, db_session, report(bank="10100 · Harbor Bank", owner="10150 · Harbor Bank"))


def test_an_account_made_with_its_number_in_the_name_stays_the_one(client, db_session, seed_accounts):
    bare(client)
    db_session.add(Account(name=NUMBERS["bank"], account_type=AccountType.ASSET))
    db_session.add(Account(name=NUMBERS["owner"], account_type=AccountType.EQUITY))
    db_session.commit()
    assert send(client, report(**NUMBERS))["journals"] == 1
    assert accounts_of(db_session) == set(NUMBERS.values())


def test_the_starter_charts_numbers_are_no_evidence(client, db_session, seed_accounts):
    """QuickBooks' 1000 and 1010 are other accounts than the ones this app starts with."""
    lists(client, "!ACCNT\tNAME\tACCNTTYPE\tACCNUM\nACCNT\tChecking\tBANK\t1010\nACCNT\tPetty Box\tBANK\t1000\n")
    assert send(client, report(bank="1010 · Checking", owner="1000 · Petty Box"))["journals"] == 1
    assert accounts_of(db_session) == {"Checking", "Petty Box"}


def test_not_in_the_chart_is_told_by_its_name(client, db_session, seed_accounts):
    look = send(client, report(**NUMBERS), dry=True)
    assert {p["path"] for p in look["problems"]} == {"Harbor Bank", "Owner Money"}
    assert "Import the lists first" in look["problem_notes"]["missing_account"]


def test_a_file_without_numbers_is_handed_on_as_it_came(db_session, seed_accounts):
    rows = [["", "Type"], ["1 Main St", ""], ["", "Check"]]
    assert qb.without_numbers(db_session, rows, 0, {"Type": 1}) == (rows, False)


def test_a_name_that_would_read_as_a_total_is_left_alone(db_session, seed_accounts):
    rows = [["", "Type"], ["6000 · Total Care", ""]]
    assert qb.without_numbers(db_session, rows, 0, {"Type": 1}) == (rows, True)


def test_the_other_reports_name_the_box_too(client, seed_accounts):
    deposit = (
        "Type,Num,Date,Name,Account,Amount\n"
        "Deposit,,01/05/2024,,1000 · Checking,100.00\n"
        ",,,Pine,4000 · Service Income,-100.00\n"
        "TOTAL,,,,,-100.00\n"
    )  # fmt: skip
    r = send(client, deposit.encode("cp1252"), dry=True)
    assert r["detected"] == "deposits" and r["deposits"] == 0
    assert 'untick "Use account numbers"' in r["errors"][0] and "1000 · Checking" in r["errors"][1]
    r = send(client, deposit.replace("1000 · ", "").replace("4000 · ", "").encode(), dry=True)
    assert r["deposits"] == 1 and r["errors"] == r["warnings"] == []


@pytest.mark.parametrize("kept_names", [True, False])
def test_a_whole_report_reads_the_same_with_and_without_numbers(client, db_session, seed_accounts, kept_names):
    """The made-up year of tests/fixtures/qb_desktop, every account with its number."""
    desktop._chart(db_session)
    plain = desktop.FIXTURE.read_bytes().decode("cp1252")
    numbers = {name: str(50000 + i * 10) for i, (name, *_) in enumerate(desktop.ACCOUNTS)}
    if kept_names:
        for name, number in numbers.items():
            db_session.query(Account).filter(Account.name == name).update({"account_number": number})
        db_session.commit()
    rows = list(csv.reader(io.StringIO(plain)))
    at, cols = qb_report_import._find_header_for(rows, qb_ledger_import.LEDGER_COLUMNS)
    n = 0
    for i, column, is_total, name in list(qb._headings(rows, at, cols)):
        if name in numbers:
            rows[i][column], n = ("Total " if is_total else "") + f"{numbers[name]} · {name}", n + 1
    assert n >= 2 * len(numbers)
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows(rows)
    done = send(client, out.getvalue().encode("cp1252"))
    assert done["journals"] > 5 and not done.get("problems") and done["errors"] == []
    again = send(client, plain.encode("cp1252"))
    assert again["journals"] == 0 and again["duplicates_skipped"] == done["journals"]
