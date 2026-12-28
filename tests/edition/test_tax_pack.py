"""The tax pack: what is in it, what it says is open, and what it never holds."""

import csv
import io
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pypdfium2
import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app.edition import routes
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
    lines = [r for r in mine if r["Part"] != "Check"]
    assert [(r["What the form says"], r["Value"]) for r in lines] == [(ln["label"], ln["value"] or "") for ln in page["lines"] if ln["state"] != "blank"]
    assert {r["State"] for r in lines if r["Line or box"] == "13"} == {"open"}
    assert [r["Note"] for r in mine if r["Part"] == "Check"] == [text for level, text in page["checks"] if level != "ok"]
    # the numbers printed on the form, as the screens have them
    assert {"5a", "5c", "16"} <= {r["Line or box"] for r in lines} and not [r for r in lines if "." in r["Line or box"]]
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
    assert (lena["12a: code"], lena["12a: amount"], sam["12a: amount"]) == ("D", "100.00", "")


def test_it_says_what_is_open(full):
    full.say(("company", "withheld_24", "no"), (f"vendor:{full.vendors['Mill Yard']}", "sort_1099", "unknown"))
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    by = {(r["About"], r["Question"]): r for r in sheets["questions.csv"]}
    said = by["The company", "Did the client hold back 24% tax from what the client paid a contractor in 2026?"]
    assert (said["Answer"], said["State"], said["Who can say"]) == ("No", "answered", "the client")
    mill = by["Mill Yard", "What did the client pay Mill Yard for?"]
    assert (mill["Answer"], mill["State"]) == ("I don't know", "open")
    assert "Only the client can say" in words and "For the accountant to look into, or to ask the client" in words and "(The client does not know.)" in words
    assert "hold back" not in words
    # somebody else reads it than the one the page speaks to
    assert not [r["Question"] for r in sheets["questions.csv"] if re.search(r"\byour?\b", r["Question"], re.I)]
    assert "The client's own EIN" not in words
    n = sum(r["State"] == "open" for r in sheets["questions.csv"])
    assert f"{n} questions without an answer: see page 2." in words
    assert "Ask Tomas Reed for a Form W-9." in words


def test_words_about_the_client():
    def said(text, *names):
        return pack._to_the_accountant(text, names)

    assert said("How often must you send payroll tax to the IRS?") == "How often must the client send payroll tax to the IRS?"
    assert said("Do you do business as Thank You Printing?", "Thank You Printing") == "Does the client do business as Thank You Printing?"
    assert said("Your own EIN is missing. You paid it.") == "The client's own EIN is missing. The client paid it."
    assert said("How is Yourik related to you?", "Yourik") == "How is Yourik related to the client?"


def test_the_first_page_has_the_payers_telephone(full):
    full.put("/api/settings", company_email="ana@harbor.example")
    _, _, words = opened(full.client.post(PACK, json={"books": False}))
    first = words[: words.index("Nothing in this pack")]
    assert "555-0100" in first and "ana@harbor.example" in first


def test_what_is_wrong_is_on_the_first_page_and_in_the_tables(full):
    full.say(("company", "tip_items", ["missing"]))
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    first = words[: words.index("How to read the figures")]
    assert "Enter the tips on a pay run. Without them the payroll figures are too low." in first
    assert "Form 941 Q1, Form 941 Q4, Form 940: Your tips are not in payroll" in first
    for name in ("941.csv", "940.csv"):
        assert [r for r in sheets[name] if r["Part"] == "Check"], name
    assert any("tips are not in payroll" in r["Note"] and r["State"] == "wrong or not complete" for r in sheets["941.csv"])
    assert all("tips are not in payroll" in r["Checks"] for r in sheets["w2.csv"])


def test_a_pack_of_a_year_that_still_runs_says_so_everywhere(full, monkeypatch):
    for module in (season, season._payroll()):
        monkeypatch.setattr(module, "today" if module is season else "_today", lambda: date(2026, 12, 28))
    full.say(("company", "tip_items", ["none"]), ("company", "sick_pay", "no"), ("company", "paid_elsewhere", ["none"]))
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    first = words[: words.index("What is still open")]
    assert "Made before the year was over. Everything here can still change: ask for a new pack after December 31, 2026." in first
    # contractors, W-2, W-3, 941 and 940
    assert words.count("The year was not over when this was made.") == 5
    assert "ready" not in {r["State"] for r in sheets["contractors.csv"]} and all("year was not over" in r["What is missing"] for r in sheets["contractors.csv"])
    assert "4,200.00 *" in words and "is not reconciled" not in words and "not reconciled with" not in words
    for name in ("941.csv", "940.csv"):
        sums = [r for r in sheets[name] if re.fullmatch(r"-?\d+\.\d\d", r["Value"]) and r["Part"] != "Tax by payday" and r["Quarter"] not in ("Q1", "Q2", "Q3")]
        assert sums and all(r["State"] == "please check" and "year was not over" in r["Note"] for r in sums), name
    assert [r["State"] for r in sheets["941.csv"] if r["Quarter"] == "Q1" and r["Line or box"] == "2"] == [""], "a quarter that is over is over"
    assert all(r["Not settled"].startswith("every amount: The year was not over") for r in sheets["w2.csv"])

    monkeypatch.setattr(season, "today", lambda: date(2027, 1, 1))
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    assert "was not over" not in words and "ready" in {r["State"] for r in sheets["contractors.csv"]}


def test_the_boxes_of_a_w2_are_in_the_forms_order(full):
    """Also when the first person has nothing in box 12."""
    benefit = {"code": "401K", "name": "401(k)", "kind": "both", "category": "pretax", "calc_method": "fixed_amount", "rate": {"employee_rate": 100, "employer_rate": 0},
               "reduces_federal": True, "reduces_state": True, "w2_box12_employee": "D"}  # fmt: skip
    code = full.post("/api/benefits/codes", **benefit)["id"]
    full.post("/api/benefits/enrollments", employee_id=full.people[0], benefit_code_id=code)  # Ortiz comes after Boyd
    full.pay(6)
    _, sheets, words = opened(full.client.post(PACK, json={"books": False}))
    numbers = [int(m[0]) for name in sheets["w2.csv"][0] if (m := re.match(r"\d+", name))]
    assert numbers == sorted(numbers) and 12 in numbers
    w2 = words[words.index("W-2 figures") : words.index("Form W-3: all")]
    assert w2.index("6 Medicare tax withheld") < w2.index("12a code") < w2.index("13 Retirement plan") < w2.index("16 State wages")
    assert "Box What the form says" in w2 and not re.search(r"\b1[0-9]\.(month|state|[0-9]\b)", words)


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


def test_forty_guesses_at_once_are_not_forty_first_ones(monkeypatch):
    """Checking a password is slow on purpose: the count goes before it."""
    checked = []

    def slow(given, _hash):
        checked.append(given)
        time.sleep(0.05)
        return given == "right"

    user = SimpleNamespace(password_hash="x")
    monkeypatch.setattr(routes, "_wrong", {})
    monkeypatch.setattr(routes.database, "SessionLocal", lambda: SimpleNamespace(get=lambda *_: user, close=lambda: None))
    monkeypatch.setattr(routes.database, "served_company", lambda: "a")
    monkeypatch.setattr("app.services.auth.verify_password", slow)
    asks = SimpleNamespace(session={"user_id": 1})

    def ask(given):
        try:
            return routes._password_is_right(asks, given)
        except HTTPException as exc:
            return exc.detail

    with ThreadPoolExecutor(40) as pool:
        said = list(pool.map(ask, ["wrong"] * 29 + ["right"] + ["wrong"] * 10))
    assert len(checked) <= 10 and sum("Too many wrong passwords" in str(s) for s in said) >= 30
    # one after another: five, and a right one starts again
    monkeypatch.setattr(routes, "_wrong", {})
    assert [ask(p) for p in ("wrong", "wrong", "right", *["wrong"] * 5)] == [False, False, True, *[False] * 5]
    assert "Too many" in ask("right")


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


# -- what the books do not say goes along --------------------------------------


def test_payments_that_name_nobody_go_along(client, seed_accounts, db_session):
    shop = Workshop(client, db_session)
    shop.post("/api/journal", date="2026-05-05", description="Framing, check 88", lines=[{"account_id": shop.work, "debit": "6000", "credit": "0"}, {"account_id": shop.ids["1000"], "debit": "0", "credit": "6000"}])
    page = shop.get("2026")
    assert page["has"]["contractors"]  # not "nothing to file"
    shop.files("accountant")
    listed = next(c for c in shop.get("2026")["checklist"] if c["key"] == "unnamed")
    assert "$6,000.00" in listed["text"]
    _, sheets, words = opened(shop.pack())
    assert [(r["Date"], r["Booked as"], r["Amount"], r["What the client says"]) for r in sheets["payments-without-a-vendor.csv"]] == [("2026-05-05", "Subcontractor Costs", "6000.00", "not answered")]
    assert "Nobody was paid enough" not in words and "1 payment names no vendor, $6,000.00 in all" in words
    asked = next(q for q in shop.get("2026")["questions"] if q["key"].startswith("unnamed_1099"))
    shop.say(("company", asked["key"], "no"))
    _, sheets, words = opened(shop.pack())
    # answered, they stay in the pack: the accountant sees what was said of each
    assert [r["What the client says"] for r in sheets["payments-without-a-vendor.csv"]] == ["to nobody who needs a 1099"]
    assert "Nobody was paid enough" in words and "The client has said who got it, or that no 1099 is needed for it" in words
    shop.vendor("Nora Finch")
    row = shop.get("2026")["questions"]
    row = next(q for q in row if q["key"] == "unnamed_1099=no")["items"][0]
    shop.say(("company", "unnamed_1099=no", [f"{row['id']}={shop.vendors['Nora Finch']}"]))
    shop.post("/api/banking/transactions", account_id=shop.ids["1000"], date="2026-05-06", amount=-31, category_account_id=shop.work, payee="DEBIT CARD DUMP FEES")
    _, sheets, _ = opened(shop.pack())
    assert [r["What the client says"] for r in sheets["payments-without-a-vendor.csv"]] == ["to Nora Finch", "not asked: by its text it was paid by card"]
    assert [(r["Name"], r["Amount"]) for r in sheets["contractors.csv"]] == [("Nora Finch", "6000.00")]


def test_what_was_left_to_the_accountant_is_said_so(full):
    full.files("accountant", "accountant")
    full.say(("company", "rest_to_accountant", "yes"), ("company", "tip_items", "unknown"))
    _, sheets, words = opened(full.pack())
    by = {(r["About"], r["Question"]): r for r in sheets["questions.csv"]}
    row = next(r for (about, text), r in by.items() if about == "Quarter 1" and "payroll tax" in text)
    assert (row["Answer"], row["State"], row["Who can say"]) == ("Left to the accountant", "open", "the client or the accountant")
    assert "(The client leaves it to you.)" in words and "(The client does not know.)" in words
    first, second = (words.index(t) for t in ("Only the client can say", "For the accountant to look into"))
    assert first < words.index("Did anybody get tips?") < second < words.rindex("The client leaves it to you.")


def test_an_old_payroll_with_gaps_is_on_the_first_page(client, seed_accounts, db_session):
    shop = Workshop(client, db_session).payroll(months=())
    lena = shop.people[0]
    quarter = {"quarter": 1, "gross": 15000, "federal_tax": 1000, "ss_wages": 15000, "ss_tax": 930, "employer_ss_tax": 930, "medicare_wages": 15000, "medicare_tax": 217.5, "employer_medicare_tax": 217.5, "futa_wages": 7000, "net": 0}
    shop.put(f"/api/employees/{lena}/opening-ytd", year=2026, as_of="2026-03-31", quarters=[quarter])
    for m in (4, 5, 6):
        shop.pay(m)
    shop.files(payroll="accountant")
    gap = "Lena Ortiz's opening balance has no state wages and state tax for January to March."
    listed = next(c for c in shop.get("2026")["checklist"] if c["key"] == "opening")
    assert (listed["text"], listed["go"]) == (gap, f"employee:{lena}")
    _, sheets, words = opened(shop.pack())
    first = words[: words.index("How to read the figures")]
    assert f"{gap} Box 17 is open without them." in first
    row = next(r for r in sheets["w2.csv"] if r["Name"] == "Lena Ortiz")
    assert row["17: State income tax"] == "" and "17: State income tax: open" in row["Not settled"] and gap in row["Checks"]


def test_the_tax_of_a_payday_is_no_surer_than_line_12(full):
    full.say(("company", "tip_items", ["missing"]))
    _, sheets, _ = opened(full.pack())
    days = [r for r in sheets["941.csv"] if r["Part"] == "Tax by payday"]
    assert days and {r["State"] for r in days} == {"please check"}
