"""Planted tax IDs and bank numbers reach no AI connection, by any route (release check 4)."""

import json
import re

import pytest

from app.main import app

SSN, EIN, ROUTING, ACCOUNT = "536-90-4399", "98-7654321", "021000021", "000987654321"
PLANTED = [SSN, SSN.replace("-", ""), EIN, EIN.replace("-", ""), ROUTING, ACCOUNT]


@pytest.fixture
def planted(client, seed_accounts):
    """A company with fake numbers wherever the API takes one."""
    def make(path, body):
        made = client.post(path, json=body)
        assert made.status_code in (200, 201), (path, made.text)
        return made.json()

    make("/api/vendors", {"name": "Acme Supply", "tax_id": EIN, "notes": f"W-9: {SSN}", "is_1099_vendor": True})
    make("/api/vendors", {"name": "Bolt", "tax_id": EIN.replace("-", ""), "account_number": ACCOUNT})
    make("/api/customers", {"name": "Bee Co", "tax_id": EIN, "notes": f"wire to routing no. {ROUTING}, acct # {ACCOUNT}"})
    person = {"first_name": "Ann", "last_name": "Lee", "pay_rate": 20, "ssn": SSN, "notes": f"SSN {SSN}"}
    ann = make("/api/employees", person)
    make("/api/employees", {**person, "first_name": "Bo", "ssn": SSN.replace("-", ""), "notes": None})
    make(f"/api/employees/{ann['id']}/bank-accounts", {"routing_number": ROUTING, "account_number": ACCOUNT})
    # changed once, so the change log holds the old and the new number
    first = client.get("/api/vendors").json()[0]
    assert client.put(f"/api/vendors/{first['id']}", json={"tax_id": EIN.replace("-", "")}).status_code == 200
    client.put("/api/settings", json={"company_tax_id": EIN})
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


def test_the_rest_of_an_answer_is_untouched(planted, unauthed_client):
    ai = _token(planted)
    mine = planted.get("/api/accounts")
    theirs = unauthed_client.get("/api/accounts", headers=ai)
    assert json.loads(theirs.text) == json.loads(mine.text)
    small = unauthed_client.get("/api/whoami", headers={**ai, "Accept-Encoding": "identity"})
    assert small.status_code == 200
    assert small.headers["content-length"] == str(len(small.content))


def test_words_say_what_a_number_is():
    from app.edition.masking import HIDDEN, hide

    for told in ("Routing: 021000021", "EIN 98 7654321", "Acct # 0009876543", "account number is 12345678"):
        assert HIDDEN in hide(told), told
    for kept in ("Invoice 100234567", "paid in 12345678 parts", "account 1000 Checking", "call 555-010-1234", "check no. 1234567"):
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
