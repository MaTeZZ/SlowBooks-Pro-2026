"""A bank's own file dropped on the Inbox: only one that names one account of
the person's is offered to the app's own import, which leaves out what is
there. Everything else is told what to do, as before."""

import pytest

from app.edition import documents
from app.models.banking import BankAccount, BankTransaction
from tests.edition.test_cards import books  # noqa: F401
from tests.edition.test_checks import known  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401


def ofx(number="000123454417", kind="BANK", more="", lines=((1, "-42.50", "SHELL OIL"), (2, "-9.00", "TIDE COFFEE"))):
    rows = "".join(f"<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>202612{n:02}<TRNAMT>{amount}<FITID>F{n}<NAME>{name}</STMTTRN>" for n, amount, name in lines)
    bank = "<BANKID>123456780" if kind == "BANK" else ""
    head = ("<BANKMSGSRSV1><STMTTRNRS><TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS><STMTRS>", "</STMTRS></STMTTRNRS></BANKMSGSRSV1>") if kind == "BANK" else ("<CREDITCARDMSGSRSV1><CCSTMTTRNRS><TRNUID>1<STATUS><CODE>0<SEVERITY>INFO</STATUS><CCSTMTRS>", "</CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1>")
    one = lambda n: f"{head[0]}<CURDEF>USD<{kind}ACCTFROM>{bank}<ACCTID>{n}{'<ACCTTYPE>CHECKING' if kind == 'BANK' else ''}</{kind}ACCTFROM><BANKTRANLIST><DTSTART>20261201<DTEND>20261231{rows}</BANKTRANLIST><LEDGERBAL><BALAMT>10.00<DTASOF>20261231</LEDGERBAL>{head[1]}"  # noqa: E731
    return ("OFXHEADER:100\r\nDATA:OFXSGML\r\nVERSION:102\r\nSECURITY:NONE\r\nENCODING:USASCII\r\nCHARSET:1252\r\nCOMPRESSION:NONE\r\nOLDFILEUID:NONE\r\nNEWFILEUID:NONE\r\n\r\n<OFX>"
            "<SIGNONMSGSRSV1><SONRS><STATUS><CODE>0<SEVERITY>INFO</STATUS><DTSERVER>20261231<LANGUAGE>ENG</SONRS></SIGNONMSGSRSV1>" + one(number) + more + "</OFX>").encode()  # fmt: skip


def drop(client, data, name="december.ofx"):
    return client.post("/api/edition/documents", files={"file": (name, data, "application/octet-stream")})


def test_a_file_that_names_an_account_goes_through_the_apps_own_import(desk, db_session):  # noqa: F811
    bank = db_session.query(BankAccount).filter_by(last_four="4417").one()
    asked = drop(desk, ofx())
    assert asked.status_code == 200 and asked.json() == {"bank_file": {"id": bank.id, "account_id": bank.account_id, "name": "Checking", "last4": "4417", "lines": 2}}
    assert db_session.query(BankTransaction).count() == 0 and desk.get("/api/edition/documents").json()["documents"] == [], "nothing is taken in before the person says so"
    for new in (2, 0):  # what the page then sends, and once more
        took = desk.post(f"/api/bank-import/import/{asked.json()['bank_file']['id']}", files={"file": ("december.ofx", ofx(), "application/octet-stream")})
        assert took.json()["imported"] == new and took.json()["skipped"] == 2 - new
    assert db_session.query(BankTransaction).count() == 2


@pytest.mark.parametrize("why, data", [
    ("an account that is not in the books", lambda: ofx("99999")), ("a card with the bank account's digits", lambda: ofx(kind="CC")),
    ("two accounts in one file", lambda: ofx(more="<BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><ACCTID>777788880021</BANKACCTFROM></STMTRS></STMTTRNRS></BANKMSGSRSV1>")),
    ("a number that is not all there", lambda: ofx("17")), ("no lines", lambda: ofx(lines=())), ("cut off", lambda: ofx()[:700]), ("a CSV names no account", lambda: b"Date,Description,Amount\n2026-12-01,SHELL,-42.50\n"),
])  # fmt: skip
def test_every_other_one_is_told_what_to_do(desk, why, data):  # noqa: F811
    answer = drop(desk, data(), "december.csv" if "CSV" in why else "december.ofx")
    assert answer.status_code == 415 and "Import file" in answer.json()["detail"], (why, answer.text)


def test_the_account_a_transfer_went_to_is_not_the_files_own():
    line = b"<STMTTRN><TRNTYPE>XFER<BANKACCTTO><ACCTID>777788880021</BANKACCTTO></STMTTRN>"
    assert documents._accounts_in(ofx().replace(b"<BANKTRANLIST>", b"<BANKTRANLIST>" + line)) == {(b"BANK", b"000123454417")}


def test_a_file_made_to_hold_up_the_app():
    """The tag a million times, and lines without end: nobody else would get
    an answer meanwhile."""
    import time

    began = time.monotonic()
    for part in (b"<BANKACCTFROM>", b"<STMTTRN>", b"<"):
        assert documents.bank_file(b"<OFX>" + part * (24_000_000 // len(part))) is None
        assert len(documents._accounts_in(b"<OFX>" + part * (3_000_000 // len(part)))) == 0
    assert time.monotonic() - began < 5


def test_two_accounts_with_these_digits(desk, known, db_session):  # noqa: F811
    db_session.add(BankAccount(name="Old checking", account_id=known["1010"], last_four="4417"))
    db_session.commit()
    assert drop(desk, ofx()).status_code == 415
