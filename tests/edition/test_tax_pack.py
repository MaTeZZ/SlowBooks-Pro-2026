"""The tax pack: what is in it, what it says is open, and what it never holds."""

import csv
import io
import zipfile
from decimal import Decimal as D

import pypdfium2
import pytest
import sqlalchemy as sa

from app.edition.tax import pack, season
from app.routes.reports import package
from tests.edition.tax_books import TODAY, Workshop
from tests.edition.test_tax_season import as_role

PACK = "/api/edition/tax/2026/pack"


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(season, "today", lambda: TODAY)


@pytest.fixture
def full(client, seed_accounts, db_session):
    shop = Workshop(client, db_session).everybody().payroll(months=(1, 12))
    shop.files("accountant", "accountant")
    return shop


def opened(answer) -> tuple[zipfile.ZipFile, dict, str]:
    """(the zip, {csv: its rows}, the words of the paper)"""
    assert answer.status_code == 200, answer.text
    z = zipfile.ZipFile(io.BytesIO(answer.content))
    assert z.testzip() is None
    sheets = {}
    for name in z.namelist():
        if name.endswith(".csv") and "/" not in name:
            raw = z.read(name)
            assert raw.startswith(b"\xef\xbb\xbf"), "Excel reads it as another alphabet without the mark"
            sheets[name] = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    paper = pypdfium2.PdfDocument(z.read("Start here.pdf"))
    words = "\n".join(paper[i].get_textpage().get_text_range() for i in range(len(paper)))
    return z, sheets, " ".join(words.split())


def everything(z: zipfile.ZipFile, words: str) -> str:
    return words + "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if not n.endswith(".pdf"))


def test_one_file_for_the_accountant(full):
    answer = full.client.post(PACK, json={"books": True})
    assert answer.headers["content-type"] == "application/zip" and answer.headers["cache-control"] == "private, no-store"
    assert 'filename="Tax pack 2026 Harbor Light Woodworks.zip"' in answer.headers["content-disposition"]
    z, sheets, words = opened(answer)
    names = z.namelist()
    assert names[0] == "Start here.pdf"
    assert set(sheets) == {"contractors.csv", "contractor-payments.csv", "w2.csv", "941.csv", "940.csv", "questions.csv"}
    assert {"Books 2026/README.txt", "Books 2026/trial-balance_2026-01-01_2026-12-31.csv"} <= set(names)
    assert "Harbor Light Woodworks" in words and "EIN 12-3456789" in words and "by admin with PraxeumBooks" in words
    assert "Nothing in this pack has been sent to the IRS" in words
    for name in {n.split("/")[0] + ("/" if "/" in n else "") for n in names}:
        assert name in words, f"the paper does not say what {name} is"


def test_the_books_are_the_apps_own_package(full, monkeypatch):
    made, _ = package.build_package(full.db, season.date(2026, 1, 1), season.date(2026, 12, 31))
    own = zipfile.ZipFile(io.BytesIO(made))
    monkeypatch.setattr(package, "build_package", lambda *a, **k: (made, {}))
    z, *_ = opened(full.client.post(PACK, json={"books": True}))
    assert {n.removeprefix("Books 2026/"): z.read(n) for n in z.namelist() if "/" in n} == {n: own.read(n) for n in own.namelist()}
    z, *_ = opened(full.client.post(PACK, json={"books": False}))
    assert not [n for n in z.namelist() if "/" in n]


def test_the_sums_and_the_payments_behind_them(full):
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    counted = {}
    for row in sheets["contractor-payments.csv"]:
        if row["Counted"] == "yes":
            counted[row["Name"]] = counted.get(row["Name"], D(0)) + D(row["Amount"])
    assert counted == {r["Name"]: D(r["Amount"]) for r in sheets["contractors.csv"]}
    assert [r["What"] for r in sheets["contractor-payments.csv"] if r["Counted"] != "yes"] == ["Business Visa"]
    by = {r["Name"]: r for r in sheets["contractors.csv"]}
    assert (by["Nora Finch"]["Form"], by["Nora Finch"]["Box"], by["Nora Finch"]["State"], by["Nora Finch"]["Left out"]) == ("1099-NEC", "1a", "ready", "300.00")
    assert {n: by[n]["State"] for n in ("Tomas Reed", "Cobalt Supply Inc", "Ada Finch")} == {"Tomas Reed": "not complete", "Cobalt Supply Inc": "to decide", "Ada Finch": "below the limit"}
    assert "4,200.00" in words and "No Form W-9 on file." in words


def test_payroll_is_the_pages_own(full):
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    page = full.get("2026/forms/941?period=Q4")
    mine = [r for r in sheets["941.csv"] if r["Quarter"] == "Q4" and r["Part"] != "Tax by payday"]
    assert [(r["Line"], r["Value"]) for r in mine] == [(ln["line"], ln["value"] or "") for ln in page["lines"] if ln["state"] != "blank"]
    assert {r["State"] for r in mine if r["Line"] == "13"} == {"open"}
    assert [(r["Name"], r["SSN"]) for r in sheets["w2.csv"]] == [(p["name"], f"ends in {p['last4']}" if p["last4"] else "") for p in full.get("2026/forms/w2")["people"]]
    lena = next(r for r in sheets["w2.csv"] if r["Name"] == "Lena Ortiz")
    assert lena["1: Wages, tips, other compensation"] == "10000.00"
    assert {r["Form"] for r in sheets["940.csv"]} == {"940", "W-3"}
    assert all(t in words for t in ("W-2 figures", "Form W-3", "Form 941", "Form 940", "10,000.00", "SSN ends in 9999"))
    # four quarters share a row, so it does not say the month of one
    assert "for the pay period with the 12th of the quarter's last month" in words and "including: Mar" not in words


def test_one_column_holds_every_code_of_box_12(full):
    benefit = {"code": "401K", "name": "401(k)", "kind": "both", "category": "pretax", "calc_method": "fixed_amount", "rate": {"employee_rate": 100, "employer_rate": 0},
               "reduces_federal": True, "reduces_state": True, "w2_box12_employee": "D"}  # fmt: skip
    code = full.post("/api/benefits/codes", **benefit)["id"]
    full.post("/api/benefits/enrollments", employee_id=full.people[0], benefit_code_id=code)
    full.pay(6)
    _, sheets, _ = opened(full.client.post(PACK, json={"books": False}))
    lena, sam = (next(r for r in sheets["w2.csv"] if r["Name"].startswith(n)) for n in ("Lena", "Sam"))
    assert (lena["12a.code: Box 12a: code"], lena["12a.amount: Box 12a: amount"], sam["12a.amount: Box 12a: amount"]) == ("D", "100.00", "")


def test_it_says_what_is_open(full):
    full.say(("company", "withheld_24", "no"), (f"vendor:{full.vendors['Mill Yard']}", "sort_1099", "unknown"))
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    by = {(r["About"], r["Question"]): r for r in sheets["questions.csv"]}
    said = by["The company", "Did you hold back 24% tax from what you paid a contractor in 2026?"]
    assert (said["Answer"], said["State"], said["Who can say"]) == ("No", "answered", "the client")
    mill = by["Mill Yard", "What did you pay Mill Yard for?"]
    assert (mill["Answer"], mill["State"]) == ("I don't know", "open")
    assert "Only the client can say" in words and "Questions for the accountant" in words and "(The client does not know.)" in words
    assert "Did you hold back" not in words
    n = sum(r["State"] == "open" for r in sheets["questions.csv"])
    assert f"{n} questions without an answer: see page 2." in words
    assert "Ask Tomas Reed for a Form W-9." in words


def test_tax_numbers_are_cut_short(full):
    z, sheets, words = opened(full.client.post(PACK, json={"books": True}))
    whole = everything(z, words)
    for secret in ("219-09-9999", "219099999", "123-45-6789", "123456789", "98-7654321", "987654321"):
        assert secret not in whole, secret
    assert {r["Tax number"] for r in sheets["contractors.csv"]} == {"", "ends in 6789", "ends in 4321"}


def test_whole_tax_numbers_take_the_password_and_leave_a_trace(full, db_session):
    for body in ({}, {"password": "wrong-pass"}):
        said = full.client.post(PACK, json={"full_tins": True, "books": False, **body})
        assert said.status_code == 403 and said.headers["x-edition-password"] == "ask"
    right = {"full_tins": True, "books": False, "password": "test-password-123"}
    z, sheets, words = opened(full.client.post(PACK, json=right))
    by = {r["Name"]: r for r in sheets["contractors.csv"]}
    assert (by["Nora Finch"]["Tax number"], by["Nora Finch"]["Kind"]) == ("123-45-6789", "SSN or ITIN")
    assert by["Pablo Wen"]["Tax number"] == "98-7654321" and by["Ada Finch"]["Tax number"] == "ends in 4321"  # no form, no number
    assert "keep it safe" in words
    assert "219-09-9999" not in everything(z, words) and "219099999" not in everything(z, words)
    rows = db_session.execute(sa.text("SELECT record_id, username, new_values FROM audit_log WHERE action = 'EXPORT' AND table_name = 'vendors'")).all()
    assert {r.record_id for r in rows} == {full.vendors[n] for n in ("Nora Finch", "Pablo Wen", "Mill Yard", "Cobalt Supply Inc")}
    assert all(r.username == "admin" and "6789" not in r.new_values and "4321" not in r.new_values for r in rows)
    assert full.client.post(PACK, json={**right, "password": None}).status_code == 403, "asked for every time"


def test_a_bookkeepers_pack_has_no_payroll(full):
    other = as_role(full.client, "bookkeeper")
    z, sheets, words = opened(other.post(PACK, json={"books": True}))
    assert set(sheets) == {"contractors.csv", "contractor-payments.csv", "questions.csv"}
    assert "an administrator has to make it" in words
    for secret in ("Ortiz", "Boyd", "941.csv"):
        assert secret not in everything(z, words), secret
    for role in ("readonly", "accountant"):
        assert as_role(full.client, role).post(PACK, json={}).status_code == 403


def test_a_name_cannot_do_harm_in_a_spreadsheet_or_a_file_name(client, seed_accounts, db_session):
    shop = Workshop(client, db_session)
    bad = '=HYPERLINK("http://x")'
    shop.vendor(bad, company="<b>Bold</b> & Co", tax_id="012345678")
    shop.bill(bad, "2500.00", number="+15551234567")
    shop.bill(bad, "10.00", "2026-04-03", number="0044")
    shop.put("/api/settings", company_name='A/B: "Best" <Shop>?')
    answer = client.post(PACK, json={"books": False})
    _, sheets, words = opened(answer)
    (row,) = sheets["contractors.csv"]
    assert row["Name"] == "'" + bad and row["Tax number"] == "ends in 5678"
    assert [r["Number"] for r in sheets["contractor-payments.csv"]] == ["'+15551234567", "no. 0044"]
    assert "<b>Bold</b> & Co" in words
    assert "filename*=UTF-8''Tax%20pack%202026%20A%20B%20Best%20Shop.zip" in answer.headers["content-disposition"]
    _, sheets, _ = opened(client.post(PACK, json={"books": False, "full_tins": True, "password": "test-password-123"}))
    assert sheets["contractors.csv"][0]["Tax number"] == "012 345 678", "a spreadsheet drops the first zero of a plain number"


def test_a_company_with_nothing(client, seed_accounts):
    _, sheets, words = opened(client.post(PACK, json={"books": False}))
    assert sheets["contractors.csv"] == [] and "Nobody was paid enough for a 1099" in words and "Nothing. Every question has an answer." in words
    assert "payroll" not in words.lower().replace("the payroll forms", "")


def test_the_desktop_window_gets_it_too(full):
    answer = full.client.post(PACK, json={"books": False}, headers={"X-PraxeumBooks-Desktop": "1"})
    assert answer.headers["content-disposition"].startswith("inline;")


def test_many_people_fit_on_the_page(full):
    """Nine people: three sheets of W-2s, each figure under its person."""
    forms = [({"name": f"Person {n}", "last4": "0000", "missing": []}, season._payroll().w2(full.db, 2026, full.people[n % 2], {})) for n in range(9)]
    p = season._payroll()
    sheets = pack._sheets({"w2": forms, "w3": p.w3(full.db, 2026, {}), "941": [p.form_941(full.db, 2026, q, {}) for q in (1, 2, 3, 4)], "940": p.form_940(full.db, 2026, {})})
    assert [len(s["names"]) for s in sheets] == [4, 4, 1, 1, 4, 1]
    row = next(r for r in sheets[0]["rows"] if r["line"] == "1")
    assert [c["value"] for c in row["cells"]] == ["10,000.00", "6,000.00", "10,000.00", "6,000.00"]
    assert not [r for s in sheets for r in s["rows"] if r["line"].split(".")[0] in ("EIN", "Address")]
