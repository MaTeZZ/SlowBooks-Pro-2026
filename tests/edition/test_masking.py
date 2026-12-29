"""Planted tax IDs and bank numbers reach no AI connection, by any route (release check 4)."""

import json
import re

import pytest

from app.main import app

SSN, EIN, ROUTING, ACCOUNT = "536-90-4399", "98-7654321", "021000021", "000987654321"
# as a bank usually wants the company's id in a direct deposit file
ACH_ID = "1" + EIN.replace("-", "")
PLANTED = [SSN, SSN.replace("-", ""), EIN, EIN.replace("-", ""), ROUTING, ACCOUNT, ACH_ID]


@pytest.fixture
def planted(client, seed_accounts):
    """A company with fake numbers wherever the API takes one."""
    def make(path, body):
        made = client.post(path, json=body)
        assert made.status_code in (200, 201), (path, made.text)
        return made.json()

    make("/api/vendors", {"name": "Acme Supply", "tax_id": EIN, "notes": f"W-9: {SSN}", "is_1099_vendor": True})
    make("/api/vendors", {"name": "Bolt", "tax_id": EIN.replace("-", ""), "account_number": ACCOUNT, "notes": f"ACH: routing {ROUTING} account {ACCOUNT}"})
    make("/api/customers", {"name": "Bee Co", "tax_id": EIN, "notes": f"wire to routing no. {ROUTING}, acct # {ACCOUNT}"})
    person = {"first_name": "Ann", "last_name": "Lee", "pay_rate": 20, "ssn": SSN, "notes": f"SSN {SSN}"}
    ann = make("/api/employees", person)
    make("/api/employees", {**person, "first_name": "Bo", "ssn": SSN.replace("-", ""), "notes": None})
    make(f"/api/employees/{ann['id']}/bank-accounts", {"routing_number": ROUTING, "account_number": ACCOUNT})
    # changed once, so the change log holds the old and the new number
    first = client.get("/api/vendors").json()[0]
    assert client.put(f"/api/vendors/{first['id']}", json={"tax_id": EIN.replace("-", "")}).status_code == 200
    # what came with 2.34.0: the account in one list, refunds, leases, cost
    # categories, and a schedule's own words on the page of automatic emails
    line = {"description": f"Honey, wire to routing {ROUTING}", "quantity": 1, "rate": 100}
    make("/api/invoices", {"customer_id": 1, "date": "2026-12-10", "notes": f"SSN {SSN}", "lines": [line]})
    paid = make("/api/payments", {"customer_id": 1, "date": "2026-12-11", "amount": "150", "reference": f"acct # {ACCOUNT}", "allocations": [{"invoice_id": 1, "amount": "100"}]})
    bank = next(a["id"] for a in client.get("/api/accounts").json() if a["account_number"] == "1000")
    back = {"date": "2026-12-12", "amount": "20", "account_id": bank, "reference": f"account number {ACCOUNT}, EIN {EIN}"}
    make(f"/api/payments/{paid['id']}/refund", back)
    make("/api/cost-categories", {"name": f"EIN {EIN}"})
    assert client.put("/api/settings", json={"company_type": "real_estate", "feature_property_management": "true"}).status_code == 200
    make("/api/leases", {"customer_id": 1, "start_date": "2026-01-01", "monthly_rent": "1000", "notes": f"deposit in account {ACCOUNT}, SSN {SSN}"})
    settings = {"company_tax_id": EIN, "ach_bank_routing": ROUTING, "ach_company_id": ACH_ID, "ach_immediate_origin": ACH_ID}
    assert client.put("/api/settings", json=settings).status_code == 200
    return client


def _token(client, label="AI assistant (test)", role="bookkeeper", **grants):
    made = client.post("/api/tokens", json={"label": label, "role": role, **grants})
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def _reads():
    """Every GET the app describes, with 1 for each id in its address."""
    for path, ways in sorted(app.openapi()["paths"].items()):
        # /api/auth/ is the sign-in screen's: anyone may read it, nobody's data is there
        if "get" in ways and path.startswith("/api/") and not path.startswith("/api/auth/"):
            yield re.sub(r"\{[^}]+\}", "1", path)


def test_no_read_shows_a_planted_number(planted, unauthed_client):
    ai = _token(planted, allow_backups=True, allow_tax_forms=True, allow_payroll=True, allow_imports=True)
    seen_plain = files = 0
    for path in _reads():
        answer = unauthed_client.get(path, headers=ai)
        kind = answer.headers.get("content-type", "")
        assert kind.startswith("application/json") or not answer.content, (path, kind)
        files += "not as files" in answer.text or "cannot read this" in answer.text
        for number in PLANTED:
            assert number not in answer.text, f"{path} shows {number}"
        seen_plain += answer.status_code == 200
    assert seen_plain > 100 and files > 5, (seen_plain, files)


def test_the_numbers_were_there_to_be_hidden(planted, unauthed_client):
    """The same reads by a person and by an ordinary token do show them."""
    plain = _token(planted, label="receipt-service")
    for who in ({}, plain):
        ask = planted if not who else unauthed_client
        vendors = ask.get("/api/vendors", headers=who).text
        assert SSN in vendors and EIN.replace("-", "") in vendors
        settings = ask.get("/api/settings", headers=who).json()
        assert (settings["ach_bank_routing"], settings["ach_company_id"], settings["ach_immediate_origin"]) == (ROUTING, ACH_ID, ACH_ID)


def test_the_new_lists_hold_the_numbers_and_hide_them(planted, unauthed_client):
    ai, plain = _token(planted, role="readonly"), _token(planted, label="receipt-service", role="readonly")
    for path, number in (("/api/customers/1/account-history", ACCOUNT), ("/api/leases/1", SSN), ("/api/cost-categories", EIN), ("/api/payments/1", ACCOUNT)):
        theirs, mine = (unauthed_client.get(path, headers=h) for h in (plain, ai))
        assert number in theirs.text, f"{path} holds nothing to hide"
        assert mine.status_code == 200 and number not in mine.text and "hidden from AI" in mine.text, path


def test_the_rest_of_an_answer_is_untouched(planted, unauthed_client):
    ai = _token(planted)
    mine = planted.get("/api/accounts")
    theirs = unauthed_client.get("/api/accounts", headers=ai)
    assert json.loads(theirs.text) == json.loads(mine.text)
    small = unauthed_client.get("/api/whoami", headers={**ai, "Accept-Encoding": "identity"})
    assert small.status_code == 200
    assert small.headers["content-length"] == str(len(small.content))


# what must be gone stands between < and >
TOLD = """
Routing: <021000021>
EIN <98 7654321>
FEIN <987654321>
RTN <021000021>
Acct # <0009876543>
account number is <12345678>
account number <801-555-0123>
ACH: routing <021000021> account <000987654321>
acct <000987654321>
Bank account: <000987654321>
account at Chase <000987654321>
Checking account (Chase) <0009-8765-4321>
a/c <000987654321>
SSN <536.90.4399>
SSN <536–90–4399>
SSN: <536 90 4399>
social <536904399>
SSN <536-90-4399>.
IBAN <GB29 NWBK 6016 1331 9268 19>
IBAN <DE89 3704 0044 0532 0130 00>
IBAN <DE89 3704 0044 0532 0130 01>
pay to <DE89370400440532013000> today
wire <BE68 5390 0754 7034> THIS WEEK
on account since May, SSN <536904399>
routing (on check) <021000021>
ACH: routing/account <021000021>/<000987654321>
ABA <021000021>, <000987654321>
ABA <021000021> checking <000987654321> savings <000123456789>
"""
KEPT = """
Invoice 100234567
paid in 12345678 parts
account 1000 Checking
from account 1000 to account 6000, $1,234.56
call 555-010-1234
check no. 1234567
account since 2026-12-10
account opened 12-10-2026
account statement 20261210
account number changed 2026-12-10
routing slip of 2026-12-10
Dated 12-10-2026, due 01-09-2027
paid on account, invoice 100234567
on account for order no. 45001234
on account, cashier's check no. 1002345678
Paid on account, ref 100234567
EIN on file, invoice 100234567
account, PO 45001234
Account rep: Dana 801-555-0123
account 801 555 0123
account 1-801-555-0123
account phone 8015550123
account (801) 555-0123
A/C unit 12345678
PO2026001234
SO202612000145 and INV2026120001
tracking RR123456785US and 1Z999AA10123456784
part 536.90.43991 on 10.100.25.2026
"""
# more than one line, and what may stand behind a hidden number
OF_SEVERAL_LINES = (
    "Routing number: <021000021>\nAccount number:\n<000987654321>",
    "Routing <021000021>\n<000987654321>",
    "Account number:\nInvoice 12345678",
    "Routing <021000021>. Call 555 123 4567",
    "ABA <021000021>, since 20260101",
    "ABA <021000021>, invoice 12345678",
    "Tax ID <12-3456789>, permit 20261234",
)


def test_words_say_what_a_number_is():
    from app.edition.masking import HIDDEN, hide

    for told in (*TOLD.strip().splitlines(), *OF_SEVERAL_LINES):
        assert hide(re.sub("[<>]", "", told)) == re.sub("<.+?>", HIDDEN, told)
    for kept in KEPT.strip().splitlines():
        assert hide(kept) == kept
    change = {"field": "tax_id", "old": None, "new": "987654321", "record_id": 12345}
    assert hide(change) == {**change, "new": HIDDEN}


def test_an_answer_that_cannot_be_checked_is_not_sent():
    from app.edition.masking import _checked

    json_kind = [(b"content-type", b"application/json")]
    assert _checked(200, json_kind, b'{"ssn": ')[0] == 500
    assert _checked(200, json_kind, b"[" * 100_000)[0] == 500
    status, _, body = _checked(200, [(b"content-type", b"application/pdf")], SSN.encode())
    assert status == 403 and SSN.encode() not in body
