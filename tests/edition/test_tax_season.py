"""The Tax season page as a whole: dates by who files, what is missing, the
answers, what became of each form, reminders, and who may see what."""

import json
from datetime import date

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.edition import gatekeeper, policy, store
from app.edition.tax import facts, season
from app.main import app
from app.models.banking import BankTransaction
from app.models.payroll import PayRun
from tests.edition.tax_books import TODAY, Workshop

YEAR = "/api/edition/tax/2026"


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(season, "today", lambda: TODAY)


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Workshop(client, db_session)


@pytest.fixture
def full(shop):
    return shop.everybody().payroll(months=range(7, 13))


def as_role(client, role) -> TestClient:
    """Somebody else of this company, signed in."""
    made = client.post("/api/users", json={"username": role, "password": "another-pass-123", "role": role})
    assert made.status_code in (200, 201), made.text
    other = TestClient(app)
    assert other.post("/api/auth/login", json={"username": role, "password": "another-pass-123"}).status_code == 200
    return other


def items(shop) -> list:
    return [(d["item"], d["date"]) for d in shop.get("2026")["dates"]]


# -- the dates -----------------------------------------------------------------


def test_pay_from_before_the_app_is_asked_about_once(full):
    """The first payday here is July 31, and nobody has a hire date."""
    full.files("accountant", "accountant")
    q = next(q for q in full.get("2026")["questions"] if q["key"] == "paid_elsewhere")
    assert q["owner"] and not q["accountant"] and q["value"] is None and "before July 31, 2026" in q["text"]
    assert next(q["key"] for q in full.get("2026")["questions"] if q["about"] == "company" and q["value"] is None and "w2" in q["needed_for"]) == "paid_elsewhere"  # payroll's first
    lena, sam = (f"employee:{i}" for i in full.people)
    full.say(("company", "paid_elsewhere", [lena, "other"]))
    listed = {c["key"]: c for c in full.get("2026")["checklist"]}
    assert listed["opening"]["go"] == lena and listed["opening"]["text"] == "Enter what Lena Ortiz was paid elsewhere from January 1 to June 30: under Employees, Opening YTD."
    assert listed["others"]["go"] == "#/employees"
    # somebody without a hire date who comes later was not asked about
    full.people.append(full.post("/api/employees", first_name="Nia", last_name="Wood", pay_type="salary", pay_rate=36000, pay_frequency="monthly", filing_status="single", work_state="CA")["id"])
    run = full.post("/api/payroll", period_start="2026-12-01", period_end="2026-12-31", pay_date="2026-12-31", stubs=[{"employee_id": full.people[-1]}])
    full.post(f"/api/payroll/{run['id']}/process")
    q = next(q for q in full.get("2026")["questions"] if q["key"] == "paid_elsewhere")
    assert q["value"] is None and [name for _v, name in q["choices"]][1:3] == ["Sam Boyd", "Lena Ortiz"]
    full.say(("company", "paid_elsewhere", ["none"]))
    assert next(q for q in full.get("2026")["questions"] if q["key"] == "paid_elsewhere")["value"] == ["none"] and not {"opening", "others"} & {c["key"] for c in full.get("2026")["checklist"]}
    full.say(("company", "paid_elsewhere", "unknown"))  # goes along to the accountant
    assert q["text"] in full.get("2026")["for_accountant"]


def test_whose_w2_has_an_open_question_is_said_on_the_page(full):
    full.files("me", "me")
    assert full.get("2026")["asked_on_w2"] == []
    full.say(("company", "family", [f"employee:{full.people[1]}"]))
    assert full.get("2026")["asked_on_w2"] == [{"employee_id": full.people[1], "name": "Sam Boyd", "n": 1}]
    full.files(payroll="accountant")
    assert full.get("2026")["asked_on_w2"] == []


def test_nobody_said_who_files_yet(full):
    seen = full.get("2026")
    assert seen["who_files"] == {"contractors": None, "payroll": None} and seen["has"] == {"contractors": True, "payroll": True}
    assert seen["questions"] == [] and not [d for d in seen["dates"] if d["mine"] or d["late"]]


def test_an_accountant_files(full):
    full.files("accountant", "accountant")
    seen = full.get("2026")
    first, *others = seen["dates"]
    assert (first["item"], first["date"], first["mine"]) == ("pack", "2027-01-15", True) and "not a legal date" in first["more"]
    assert not first["late"], "our own advice is not late before the day it is for"
    # the government's dates, for whoever wants to look
    assert [(d["item"], d["date"]) for d in others] == [
        ("941:Q4", "2027-02-01"), ("940", "2027-02-01"), ("w2", "2027-02-01"), ("nec", "2027-02-01"),
    ]  # fmt: skip
    assert not any(d["mine"] or d["late"] for d in others)
    # only what the accountant cannot find out alone
    assert seen["questions"] and all(q["owner"] for q in seen["questions"])


def test_i_file_myself(full):
    full.files("me", "me")
    full.say(("company", "deposit_schedule", "monthly"))
    assert items(full) == [
        ("bso", "2027-01-04"), ("iris", "2027-01-04"), ("order", "2027-01-08"), ("deposit", "2027-01-15"),
        ("941:Q4", "2027-02-01"), ("940", "2027-02-01"), ("w2", "2027-02-01"), ("nec", "2027-02-01"),
    ]  # fmt: skip
    by = {d["item"]: d for d in full.get("2026")["dates"]}
    assert all(by[i]["safer"] == "2027-01-29" for i in ("941:Q4", "940", "w2", "nec")) and by["bso"]["safer"] is None
    assert by["deposit"]["late"] and not by["bso"]["late"]  # January 20: one is the law's day, one is our advice
    assert not any(ch.isdigit() for ch in by["bso"]["more"]), "Social Security's own words could not be read: no number of days"
    assert by["bso"]["link"]["url"].startswith("https://www.ssa.gov/") and "disaster" in by["941:Q4"]["link"]["url"]
    assert any(not q["owner"] for q in full.get("2026")["questions"])


def test_the_payday_decides_when_the_deposit_is_due(full):
    full.files(payroll="me")
    full.say(("company", "deposit_schedule", "semiweekly"))
    assert ("deposit:2027-01-06", "2027-01-06") in items(full)  # paid on December 31
    full.say(("company", "deposit_schedule", "unknown"))
    assert not [i for i, _ in items(full) if i.startswith("deposit")]


def test_every_payday_since_the_last_deposit_has_its_own_day(full, monkeypatch):
    """Publication 509 for 2026, table 2: December 19 to 22 is due December
    28, 23 to 25 on the 30th."""
    for start, paid in ((14, 18), (19, 24), (20, 23), (21, 22)):
        run = full.post("/api/payroll", period_start=f"2026-12-{start}", period_end=f"2026-12-{paid}", pay_date=f"2026-12-{paid}", stubs=[{"employee_id": full.people[0]}])
        full.post(f"/api/payroll/{run['id']}/process")
    monkeypatch.setattr(season, "today", lambda: date(2026, 12, 28))
    full.files(payroll="me")
    full.say(("company", "deposit_schedule", "semiweekly"))
    due = {d["date"]: d for d in full.get("2026")["dates"] if d["item"].startswith("deposit")}
    assert list(due) == ["2026-12-28", "2026-12-30", "2027-01-06"]
    assert due["2026-12-30"]["title"] == "Pay the payroll tax for the paydays of December 23, 2026 and December 24, 2026"
    assert {"deposit:2026-12-28", "deposit:2026-12-30", "deposit:2027-01-06"} <= set(reminded(full))
    full.mark("deposit:2026-12-28", "filed")
    assert "deposit:2026-12-28" not in reminded(full) and "deposit:2026-12-30" in reminded(full)
    full.mark("deposit:2026-12-29", "filed", status=404)


def test_a_misc_form_has_two_days(full, monkeypatch):
    full.files("me")
    full.say((f"vendor:{full.vendors['Pier 9 Storage']}", "sort_1099", "misc:1"))

    def misc(day):
        monkeypatch.setattr(season, "today", lambda: day)
        return next(d for d in full.get("2026")["dates"] if d["item"] == "misc")

    now = misc(TODAY)
    assert now["date"] == "2027-03-01" and "On paper. Online you have until March 31, 2027." == now["more"]
    # the day for paper is no reason to say "late" while online is open
    now = misc(date(2027, 3, 2))
    assert (now["date"], now["late"]) == ("2027-03-31", False) and "The day for paper was March 1, 2027." in now["more"]
    assert not misc(date(2027, 3, 31))["late"] and misc(date(2027, 4, 1))["late"]


def test_the_earlier_day_counts_until_everybody_is_settled(shop):
    """One settled rent does not take away the day of the others' 1099-NEC."""
    shop.vendor("Landlord Lou", vendor_1099_type="MISC")
    shop.bill("Landlord Lou", "9000.00", account=shop.rent)
    shop.files("me")
    shop.say((f"vendor:{shop.vendors['Landlord Lou']}", "sort_1099", "misc:1"))
    assert "nec" not in dict(items(shop)) and "misc" in dict(items(shop))
    shop.vendor("Handy Hal", is_1099_vendor=False)
    shop.bill("Handy Hal", "9000.00")
    assert ("nec", "2027-02-01") in items(shop)
    shop.say((f"vendor:{shop.vendors['Handy Hal']}", "sort_1099", "none:corporation"))
    assert "nec" not in dict(items(shop))
    shop.say((f"vendor:{shop.vendors['Landlord Lou']}", "sort_1099", "none:corporation"))
    assert not {"nec", "misc"} & set(dict(items(shop)))
    # rent and work: two forms, so both days
    shop.vendor("Mara Quill", vendor_1099_type="NEC")
    shop.bill("Mara Quill", "3000.00", account=shop.rent)
    shop.bill("Mara Quill", "4000.00")
    assert {"nec", "misc", "misc:copies"} <= set(dict(items(shop)))


def test_with_ten_forms_paper_is_no_way_out(shop, monkeypatch):
    monkeypatch.setattr(season, "today", lambda: date(2026, 12, 28))
    for name in ("Pier 9 Storage", "Quarry House", "Zed Yards"):
        shop.vendor(name, vendor_1099_type="MISC")
        shop.bill(name, "3000.00", account=shop.rent)
    shop.files("me")
    for vendor in shop.vendors.values():
        shop.say((f"vendor:{vendor}", "sort_1099", "misc:1"))
    few = {d["item"]: d for d in shop.get("2026")["dates"]}
    assert "order" in few and "can go on paper instead" in few["iris"]["more"]
    checks = " ".join(text for _, text in shop.get("2026/forms/1096?period=misc")["checks"])
    assert "Mail it with the red forms" in checks

    # forms made elsewhere count: every place says the same
    shop.say(("company", "other_forms", "8"))
    seen = shop.get("2026")
    many = {d["item"]: d for d in seen["dates"]}
    assert any("paper is not allowed" in w for w in seen["warnings"]) and "order" not in many
    assert many["misc"]["date"] == "2027-03-31" and many["misc"]["more"] == "Online."
    made = shop.get("2026/forms/1096?period=misc")
    assert [level for level, _ in made["checks"]] == ["warn", "stop"] and "Mail it" not in json.dumps(made)
    # 45 days from December 28 is before March 31, and after February 1
    assert "accountant" not in many["iris"]["more"]
    shop.vendor("Nell", vendor_1099_type="NEC")
    shop.bill("Nell", "3000.00")
    said = next(d["more"] for d in shop.get("2026")["dates"] if d["item"] == "iris")
    assert "after February 1, 2027" in said and "an accountant, or a company that files 1099s for others" in said and "on paper instead" not in said


def test_a_company_with_nothing_to_file(shop):
    seen = shop.get("2026")
    assert (seen["dates"], seen["checklist"], seen["questions"], seen["warnings"]) == ([], [], [], [])
    assert shop.client.get("/api/edition/count").json()["reminders"] == 0


def test_another_year_has_no_figures(full):
    seen = full.get("2027")
    assert seen["supported"] is False and not seen["dates"]
    for path in ("contractors", "forms/941", "forms/940", "forms/w2", "dates.ics"):
        full.get(f"2025/{path}", status=404)
    assert full.client.post("/api/edition/tax/2027/pack", json={}).status_code == 404


# -- what is missing -----------------------------------------------------------


def test_the_list_of_what_is_missing(full):
    by = {c["key"]: c for c in full.get("2026")["checklist"]}
    w9 = by["w9"]
    assert (w9["n"], w9["text"], w9["go"]) == (1, "Ask Tomas Reed for a Form W-9.", f"#/vendors/{full.vendors['Tomas Reed']}")
    assert "one page" in w9["more"] and "W-9 on file to Yes" in w9["more"] and w9["link"]["url"] == "https://www.irs.gov/pub/irs-pdf/fw9.pdf"
    assert by["sort"]["n"] == 4 and by["sort"]["go"] == "#/tax-season/contractors"
    assert by["employees"]["n"] == 1 and by["employees"]["text"].startswith("Sam Boyd: ") and by["employees"]["go"] == f"employee:{full.people[1]}"
    assert by["reconcile"]["n"] == 3 and "ein" not in by and "company" not in by


def test_the_companys_own_gaps(full):
    full.put("/api/settings", company_tax_id="12-345", company_zip="", company_phone="")
    by = {c["key"]: c["text"] for c in full.get("2026")["checklist"]}
    assert "nine digits" in by["ein"] and by["company"] == "Your company has no ZIP code, no telephone number in Settings."


def test_what_is_not_in_the_books_yet(full, db_session):
    """A draft pay run, a draft invoice, and a line on the bank page."""
    who = full.post("/api/customers", name="Late Customer")["id"]
    for status, day in (("draft", "2026-12-30"), ("open", "2026-12-30"), ("draft", "2027-01-02")):
        full.post("/api/invoices", customer_id=who, date=day, status=status, lines=[{"description": "x", "quantity": 1, "rate": 10}])
    full.post("/api/payroll", period_start="2026-09-01", period_end="2026-09-30", pay_date="2026-09-30", stubs=[{"employee_id": full.people[0]}])
    bank = full.post("/api/banking/accounts", name="Checking", account_id=full.ids["1000"])["id"]
    db_session.add(BankTransaction(bank_account_id=bank, date=date(2026, 9, 2), amount=-12, payee="X", match_status="unmatched"))
    db_session.commit()
    by = {c["key"]: c for c in full.get("2026")["checklist"]}
    assert by["draft"]["text"] == "A pay run of 2026 is still a draft. Finish or delete it."
    assert by["draft_invoice"]["text"] == "An invoice of 2026 is still a draft. It is not in the books. Post it or delete it." and by["draft_invoice"]["go"] == "#/invoices"
    assert by["bank"]["text"] == "One line on your bank page has no category yet."


def test_a_statement_that_does_not_exist_yet_is_not_asked_for(full, monkeypatch):
    monkeypatch.setattr(season, "today", lambda: date(2026, 12, 31))
    seen = full.get("2026")
    nora = full.get(f"2026/forms/nec?who={full.vendors['Nora Finch']}")
    assert nora["checks"][0] == ["warn", "The year is not over yet. The figures change with the next payment."]
    assert "reconcile" not in {c["key"] for c in seen["checklist"]} and seen["not_over"] is True
    monkeypatch.setattr(season, "today", lambda: date(2027, 1, 1))
    seen = full.get("2026")
    assert "reconcile" in {c["key"] for c in seen["checklist"]} and seen["not_over"] is False


def test_tips_that_are_not_in_payroll_are_something_to_do(full):
    full.files("accountant", "accountant")
    full.say(("company", "tip_items", ["missing"]))
    by = {c["key"]: c for c in full.get("2026")["checklist"]}
    assert by["tips"]["text"] == "Enter the tips on a pay run. Without them the payroll figures are too low." and by["tips"]["go"] == "#/payroll"
    full.put("/api/settings", feature_payroll="false")  # the page of pay runs is closed then
    by = {c["key"]: c for c in full.get("2026")["checklist"]}
    assert by["tips"]["go"] == "#/settings" and "turned off" in by["tips"]["more"]
    assert "tips" not in {c["key"] for c in as_role(full.client, "bookkeeper").get(YEAR).json()["checklist"]}


def test_somebody_marked_who_got_too_little_is_said(shop):
    assert shop.get("2026")["below"] is None
    shop.vendor("Pia Lund")
    shop.bill("Pia Lund", "1500.00")
    seen = shop.get("2026")
    assert seen["below"] == "1 contractor was paid less than $2,000, so no 1099 is needed." and not any(seen["has"].values())


# -- answers -------------------------------------------------------------------


def test_the_owner_is_asked_what_no_accountant_finds_in_the_books(full):
    full.files("accountant", "accountant")
    seen = full.get("2026")
    assert {"deposits", "futa_deposits", "state_id", "deposit_schedule", "sut_paid_on_time", "legal_name_ok"} <= {q["key"] for q in seen["questions"]}
    # and what is left is said, with what he does not know
    assert "Which form do you send the IRS for payroll tax?" in seen["for_accountant"]
    n = len(seen["for_accountant"])
    full.say(("company", "futa_deposits", "unknown"), ("company", "withheld_24", "no"))
    left = full.get("2026")["for_accountant"]
    assert len(left) == n + 1 and any("federal unemployment tax" in t for t in left)
    full.files("accountant", "payroll_company")
    assert "deposits" not in {q["key"] for q in full.get("2026")["questions"]}


def _keys(shop, **where) -> list[str]:
    return [q["key"].split(":")[0] for q in shop.get("2026")["questions"] if all(q[k] == v for k, v in where.items())]


def test_what_only_the_owner_can_know_is_asked_first(full):
    full.files("accountant", "accountant")
    owners, his = _keys(full, accountant=False), _keys(full, accountant=True)
    assert _keys(full) == owners + his
    assert owners.index("sort_1099") < owners.index("tip_items") < owners.index("sick_pay") < owners.index("retirement_plan")
    assert his == ["deposit_schedule", "deposits", "deposits", "state_id", "sut_paid_on_time", "exempt_wages", "futa_deposits", "legal_name_ok"]
    full.files("accountant", "me")  # nothing of it is left to anybody
    assert not [q for q in full.get("2026")["questions"] if q["accountant"]] and _keys(full).index("deposit_schedule") > _keys(full).index("retirement_plan")


def test_the_rest_is_left_to_the_accountant_with_one_press(full, db_session):
    full.say(("company", "rest_to_accountant", "yes"), status=422)  # nobody files yet
    full.files("accountant", "accountant")
    before = full.get("2026")
    his = [q for q in before["questions"] if q["accountant"]]
    full.say(("company", "deposit_schedule", "monthly"))
    full.say(("company", "rest_to_accountant", "yes"))
    now = full.get("2026")
    by = {(q["about"], q["key"]): q for q in now["questions"]}
    assert by["company", "deposit_schedule"]["value"] == "monthly" and not by["company", "deposit_schedule"]["left"]
    assert all((q["value"], q["left"]) == ("unknown", True) for q in now["questions"] if q["accountant"] and q["key"] != "deposit_schedule")
    assert {q["text"] for q in his if q["key"] != "deposit_schedule"} <= set(now["for_accountant"])
    # what only the owner can know stays open, also when it comes up later
    assert by["company", "tip_items"]["value"] is None and by["company", "sick_pay"]["value"] is None
    full.vendor("Late Lou", is_1099_vendor=False)
    full.expense("Late Lou", "4000.00")
    late = next(q for q in full.get("2026")["questions"] if q["about"] == f"vendor:{full.vendors['Late Lou']}")
    assert late["value"] is None and late["text"] not in full.get("2026")["for_accountant"]
    # and what he may know is under it, also when it comes up later
    full.say(("company", "deposit_schedule", None))
    assert next(q for q in full.get("2026")["questions"] if q["key"] == "deposit_schedule")["left"]
    # a form asks it no more, and the pack has it among its open questions
    asked = {q["key"]: q["value"] for q in full.get("2026/forms/941?period=Q3")["questions"]}
    assert asked["deposits"] == "unknown"
    # answered later, it is taken back for this one
    full.say(("quarter:3", "deposits", "1200"))
    by = {(q["about"], q["key"]): q for q in full.get("2026")["questions"]}
    assert (by["quarter:3", "deposits"]["value"], by["quarter:3", "deposits"]["left"], by["quarter:4", "deposits"]["left"]) == ("1200.00", False, True)
    # who files changes: then it is asked again
    full.files(payroll="me")
    assert next(q for q in full.get("2026")["questions"] if q["about"] == "quarter:4")["value"] is None
    full.files(payroll="accountant")
    full.say(("company", "rest_to_accountant", None))
    assert not [q for q in full.get("2026")["questions"] if q["left"]]


def test_a_bookkeeper_leaves_only_what_he_was_asked(full):
    full.files("accountant", "accountant")
    other = as_role(full.client, "bookkeeper")
    assert [q["key"] for q in other.get(YEAR).json()["questions"] if q["accountant"]] == ["legal_name_ok"]
    assert other.put(f"{YEAR}/answers", json={"answers": [{"about": "company", "key": "rest_to_accountant", "value": "yes"}]}).status_code == 200
    assert next(q for q in other.get(YEAR).json()["questions"] if q["key"] == "legal_name_ok")["left"]
    assert not [q for q in full.get("2026")["questions"] if q["left"]]  # the payroll forms want it as well
    full.say(("quarter:3", "deposits", "5"))
    taken = other.put(f"{YEAR}/answers", json={"answers": [{"about": "quarter:3", "key": "deposits", "value": None}]})
    assert taken.status_code == 404 and season.answers(2026)["quarter:3", "deposits"] == "5.00"


HALF = "\ud83d"


def test_half_a_character_is_refused_and_an_old_one_breaks_nothing(full, monkeypatch):
    """JSON carries half an emoji; no page and no paper can."""
    url = f"{YEAR}/answers"
    for one in ({"about": "company", "key": "legal_name_ok", "value": HALF}, {"about": HALF, "key": "x", "value": "y"}, {"about": "company", "key": "tip_items", "value": [HALF]}):
        said = full.client.put(url, content=json.dumps({"answers": [one]}), headers={"Content-Type": "application/json"})
        assert said.status_code == 422 and "is broken" in said.json()["detail"], one
    said = full.client.post(f"{YEAR}/marks", content=json.dumps({"item": "nec", "state": "filed", "note": HALF}), headers={"Content-Type": "application/json"})
    assert said.status_code == 422 and season.answers(2026) == {}
    # kept by a version that took it
    with store.write() as c:
        c.execute(sa.insert(store.tax_answers).values(year=2026, about="company", key="legal_name_ok", value=json.dumps(f"Harbor {HALF}Light"), by="x", at=store.now()))
    full.db.commit()
    assert season.answers(2026)["company", "legal_name_ok"] == "Harbor Light"
    for path in ("2026", "2026/forms/941?period=Q1", "2026/forms/w3"):
        full.get(path)
    full.pack()


def test_only_what_is_asked_can_be_answered(full):
    full.say(("company", "favourite_colour", "blue"), status=404)
    full.say(("vendor:999", "sort_1099", "nec"), status=404)
    full.say((f"vendor:{full.vendors['Mill Yard']}", "sort_1099", "misc:99"), status=422)
    full.say(("company", "withheld_24", "maybe"), status=422)
    full.say(("company", "who_files_contractors", "my dog"), status=422)
    full.say(("company", "pay_app_account", ["1"]), status=422)
    full.say(("company", "withheld_24", ["yes"]), status=422)
    full.say(("company", "withheld_24", 1), status=422)
    full.say(("company", "legal_name_ok", "x" * 201), status=422)
    assert season.answers(2026) == {}


def test_one_answer_brings_up_the_next(full):
    nora = f"vendor:{full.vendors['Nora Finch']}"
    full.say((nora, "withheld_24", "5.00"), status=404)
    full.say(("company", "withheld_24", "yes"), (nora, "withheld_24", "5"))
    assert season.answers(2026)[nora, "withheld_24"] == "5.00"
    full.say((nora, "withheld_24", "-5"), status=422)
    full.say((nora, "withheld_24", "NaN"), status=422)
    full.say((nora, "withheld_24", None))
    assert (nora, "withheld_24") not in season.answers(2026)


def test_what_was_said_is_not_in_the_evidence(full, db_session):
    full.say(("company", "legal_name_ok", "Secret Name"))
    rows = db_session.execute(sa.text("SELECT event, actor, data FROM edition_evidence")).all()
    assert [r.event for r in rows] == ["tax_answer"] and rows[0].actor == "admin" and "Secret" not in rows[0].data


# -- marks ---------------------------------------------------------------------


def test_filed_and_then_the_books_changed(full):
    full.files("me", "me")
    full.mark("nec", "filed", note=" ABC-1 ")
    full.mark("941:Q4", "filed")
    kept = full.get("2026")["marks"]
    assert (kept["nec"]["state"], kept["nec"]["note"], kept["nec"]["by"], kept["nec"]["changed"]) == ("filed", "ABC-1", "admin", [])
    full.bill("Nora Finch", "100.00", "2026-12-30")
    seen = full.get("2026")
    assert seen["marks"]["nec"]["changed"] == [{"line": "Nora Finch, box 1a", "before": "4200.00", "now": "4300.00"}]
    assert [w for w in seen["warnings"] if "changed after you filed the 1099-NECs" in w and "4,200.00 then, 4,300.00 now" in w]
    page = full.get(f"2026/forms/nec?who={full.vendors['Nora Finch']}")
    assert page["mark"]["changed"] == [{"line": "1a", "before": "4200.00", "now": "4300.00"}] and page["item"] is None
    assert full.get(f"2026/forms/nec?who={full.vendors['Tomas Reed']}")["mark"]["changed"] == []


def test_a_pay_run_taken_back_after_the_941_was_filed(full, db_session):
    full.files(payroll="me")
    full.mark("941:Q4", "filed")
    full.mark("w2", "filed")
    before = full.get("2026/forms/941?period=Q4")
    assert before["item"] == "941:Q4" and before["mark"]["changed"] == [] and before["links"]
    run = db_session.query(PayRun).filter(PayRun.pay_date == date(2026, 12, 31)).one().id
    assert full.client.post(f"/api/payroll/{run}/void", json={"confirm": True}).status_code == 200
    db_session.expire_all()
    after = full.get("2026/forms/941?period=Q4")
    wages = next(c for c in after["mark"]["changed"] if c["line"] == "2")
    assert (wages["before"], wages["now"]) == ("24000.00", "16000.00")
    lena = full.get(f"2026/forms/w2?who={full.people[0]}")["mark"]["changed"]
    assert {"line": "1", "before": "30000.00", "now": "25000.00"} in lena


def test_the_pack_was_handed_over(full):
    full.files("accountant", "accountant")
    full.mark("pack", "handed", status=422)  # there is none yet
    full.pack()
    assert full.get("2026")["marks"]["pack"]["made"]["changed"] is False and full.get("2026")["marks"]["pack"]["state"] is None
    full.mark("pack", "handed")
    pack = full.get("2026")["marks"]["pack"]
    assert pack["state"] == "handed" and pack["made"] is None and set(pack["parts"]) == {"contractors", "payroll"} and not full.get("2026")["warnings"]
    assert "pack" not in reminded(full)
    full.bill("Tomas Reed", "50.00")
    (said,) = full.get("2026")["warnings"]
    assert "after you made the tax pack that your accountant has" in said and "Make a new one. 1099-NEC, Tomas Reed, box 1a: 2,950.00 then, 3,000.00 now" in said
    # the Inbox says it too, and can be asked to wait
    (due,) = full.client.get("/api/edition/inbox").json()["reminders"]
    assert due == {"item": "pack", "title": "Your accountant has an old tax pack. Make a new one", "date": "2027-02-01", "late": False}
    full.mark("pack", "later", until="2027-01-27")
    assert reminded(full) == [] and full.get("2026")["marks"]["pack"]["state"] == "handed"
    # a new one, given as well: all is said and done
    full.pack()
    assert full.get("2026")["warnings"] and full.get("2026")["marks"]["pack"]["made"]["changed"] is False
    full.mark("pack", "handed")
    assert not full.get("2026")["warnings"] and reminded(full) == []


def test_the_figures_are_those_of_the_pack_not_of_the_press(full):
    """Between making the file and saying "given", the books move on."""
    full.files("accountant", "accountant")
    full.pack()
    full.expense("Nora Finch", "900.00")
    assert full.get("2026")["marks"]["pack"]["made"]["changed"] is True
    full.mark("pack", "handed")
    seen = full.get("2026")
    assert seen["marks"]["pack"]["changed"] == [{"line": "1099-NEC, Nora Finch, box 1a", "before": "4200.00", "now": "5100.00"}]
    assert "Make a new one" in seen["warnings"][0]


def test_a_pack_of_december_is_old_in_january(full, monkeypatch):
    """Also when nothing changed since: it says on every page that the year
    was not over. While the year runs, each payment is no reason to ask."""
    monkeypatch.setattr(season, "today", lambda: date(2026, 12, 28))
    full.files("accountant", "accountant")
    full.pack()
    full.mark("pack", "handed")
    assert reminded(full) == [] and not full.get("2026")["warnings"]
    full.expense("Nora Finch", "5.00", on="2026-12-28")
    assert reminded(full) == [] and "Make a new one after December 31, 2026." in full.get("2026")["warnings"][0]
    full.pack()
    full.mark("pack", "handed")
    monkeypatch.setattr(season, "today", lambda: date(2027, 1, 1))
    assert reminded(full) == ["pack"]
    assert full.get("2026")["warnings"] == ["The tax pack that your accountant has was made before the year was over. Make a new one."]
    full.pack()
    full.mark("pack", "handed")
    assert reminded(full) == [] and not full.get("2026")["warnings"]


def test_given_by_mistake_is_taken_back(full):
    full.files("accountant", "accountant")
    full.pack()
    made = full.get("2026")["marks"]["pack"]["made"]
    full.mark("pack", "handed")
    full.mark("pack", "open")
    pack = full.get("2026")["marks"]["pack"]
    assert pack["state"] is None and pack["parts"] == {} and pack["made"] == made
    full.mark("pack", "handed")
    assert full.get("2026")["marks"]["pack"]["state"] == "handed"


def test_a_bookkeeper_gives_the_contractor_part_only(full):
    full.files("accountant", "accountant")
    other = as_role(full.client, "bookkeeper")
    full.pack(other)
    assert other.post(f"{YEAR}/marks", json={"item": "pack", "state": "handed"}).status_code == 200
    pack = full.get("2026")["marks"]["pack"]
    assert pack["state"] is None and pack["parts"].keys() == {"contractors"} and pack["parts"]["contractors"]["by"] == "bookkeeper"
    assert "pack" in reminded(full), "the payroll part is still to be given"
    assert "pack" not in [r["item"] for r in other.get("/api/edition/inbox").json()["reminders"]]
    kept = season.marks(2026)
    assert "given:payroll" not in kept and not [k for k in kept["given:contractors"]["figures"] if not k.startswith("1099")]
    # a full pack made and given by the administrator settles both
    full.pack()
    assert other.post(f"{YEAR}/marks", json={"item": "pack", "state": "handed"}).status_code == 200
    assert "made:payroll" in season.marks(2026) and full.get("2026")["marks"]["pack"]["state"] is None
    full.mark("pack", "handed")
    assert full.get("2026")["marks"]["pack"]["state"] == "handed" and "pack" not in reminded(full)
    # and he cannot take the payroll part back
    assert other.post(f"{YEAR}/marks", json={"item": "pack", "state": "open"}).status_code == 200
    assert set(season.marks(2026)) == {"made:contractors", "given:payroll"}


def test_what_is_payrolls_an_administrator_marks(full, db_session):
    full.files("me", "me")
    full.mark("941:Q4", "filed", note="CONF-778899")
    other = as_role(full.client, "bookkeeper")
    for state in ("open", "not_needed", "filed"):
        said = other.post(f"{YEAR}/marks", json={"item": "941:Q4", "state": state})
        assert said.status_code == 403 and said.json()["detail"] == "An administrator says that."
    later = {"state": "later", "until": "2027-01-27"}
    assert other.post(f"{YEAR}/marks", json={"item": "941:Q4", **later}).status_code == 409, "never over what is filed"
    assert full.get("2026")["marks"]["941:Q4"]["note"] == "CONF-778899"
    assert other.post(f"{YEAR}/marks", json={"item": "940", **later}).status_code == 200
    seen = {d["item"]: d["admin"] for d in other.get(YEAR).json()["dates"]}
    assert seen["941:Q4"] and seen["bso"] and not seen["nec"] and not seen["iris"]
    # what is taken back stays in the evidence
    full.mark("941:Q4", "open")
    (row,) = [json.loads(r.data) for r in db_session.execute(sa.text("SELECT data FROM edition_evidence WHERE event = 'tax_mark'")) if "was" in r.data]
    assert row["was"]["941:Q4"]["note"] == "CONF-778899" and row["was"]["941:Q4"]["figures"]["2"] == "24000.00"


def test_the_warning_names_what_was_sent(full):
    full.files("me")
    full.say((f"vendor:{full.vendors['Pier 9 Storage']}", "sort_1099", "misc:1"))
    full.mark("misc:copies", "filed")
    full.bill("Pier 9 Storage", "400.00", account=full.rent)
    told = [w for w in full.get("2026")["warnings"] if "changed" in w]
    assert told == ["The figures changed after you sent the 1099-MISC copies. It may need a correction: ask your accountant. Pier 9 Storage, box 1: 9,600.00 then, 10,000.00 now."]


def test_a_mark_is_taken_back(full):
    full.mark("940", "filed")
    full.mark("940", "open")
    assert full.get("2026")["marks"] == {}
    full.mark("1040", "filed", status=404)
    full.mark("940", "later", status=422)


# -- reminders -----------------------------------------------------------------


def reminded(shop) -> list:
    seen = shop.client.get("/api/edition/inbox").json()["reminders"]
    count = shop.client.get("/api/edition/count").json()
    assert count["reminders"] == len(seen) and count["waiting"] == count["ready"] + count["needs_you"] >= len(seen)
    return [r["item"] for r in seen]


def test_the_inbox_reminds(full, monkeypatch):
    def on(day):
        monkeypatch.setattr(season, "today", lambda: day)
        return reminded(full)

    assert on(date(2026, 12, 15)) == [] and on(date(2026, 12, 31)) == []
    assert on(date(2027, 1, 2)) == ["start"]
    full.files("accountant", "accountant")
    assert on(date(2026, 12, 31)) == [] and on(date(2027, 1, 2)) == ["pack"]
    full.mark("pack", "later", until="2027-01-25")
    assert on(date(2027, 1, 24)) == [] and on(date(2027, 1, 25)) == ["pack"]
    full.pack()
    full.mark("pack", "handed")
    assert on(date(2027, 1, 26)) == []
    full.files("me", "me")
    assert on(date(2027, 1, 17)) == ["bso", "iris", "order"]
    assert on(date(2027, 1, 18)) == ["bso", "iris", "order", "941:Q4", "940", "w2", "nec"]
    full.mark("941:Q4", "filed")
    full.mark("bso", "not_needed")
    late = {r["item"]: r["late"] for r in season.reminders(full.db)}
    assert "941:Q4" not in late and "bso" not in late and not any(late.values())
    monkeypatch.setattr(season, "today", lambda: date(2027, 2, 2))
    assert all(r["late"] for r in season.reminders(full.db))
    assert on(date(2027, 5, 1)) == []


def test_a_reminder_has_no_amount(full):
    full.files("me", "me")
    for r in full.client.get("/api/edition/inbox").json()["reminders"]:
        assert set(r) == {"item", "title", "date", "late"} and "$" not in r["title"]


def test_the_inbox_opens_when_the_dates_cannot_be_worked_out(full, monkeypatch):
    def broken(*_):
        raise RuntimeError("no")

    monkeypatch.setattr(season, "reminders", broken)
    assert reminded(full) == []


def test_the_minutes_count_does_not_read_the_books_again(full, monkeypatch):
    """Only when something was saved since."""
    read = []
    real = season._due
    monkeypatch.setattr(season, "_due", lambda *a: read.append(1) or real(*a))
    assert reminded(full) == reminded(full) == ["start"] and len(read) == 1
    full.files("accountant", "accountant")
    assert reminded(full) == ["pack"] and len(read) == 2
    full.bill("Nora Finch", "1.00")
    assert reminded(full) == ["pack"] and len(read) == 3


def test_payroll_or_not(shop):
    """Asked in two ways, one of them quick."""
    assert season.has_payroll(shop.db, 2026) is season._payroll().has_payroll(shop.db, 2026) is False
    shop.payroll(months=(3,))
    shop.db.expire_all()
    assert season.has_payroll(shop.db, 2026) is season._payroll().has_payroll(shop.db, 2026) is True
    assert season.has_payroll(shop.db, 2025) is False


def test_the_calendar_file(full):
    full.files("me", "me")
    answer = full.client.get(f"{YEAR}/dates.ics")
    assert answer.headers["content-type"].startswith("text/calendar") and "Tax season 2026.ics" in answer.headers["content-disposition"]
    text = answer.text
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n")) and "\n" not in text.replace("\r\n", "")
    whole = text.replace("\r\n ", "")
    assert whole.count("BEGIN:VEVENT") == whole.count("END:VEVENT") == len(full.get("2026")["dates"])
    assert "DTSTART;VALUE=DATE:20270129" in whole and "At the latest February 1\\, 2027." in whole


# -- who sees what -------------------------------------------------------------


@pytest.mark.parametrize("role", ["bookkeeper", "readonly", "accountant"])
def test_everybody_else_gets_the_dates_and_the_contractors(full, role):
    full.files("me", "me")
    full.say(("company", "deposit_schedule", "monthly"))
    full.mark("941:Q4", "filed")
    full.bill("Nora Finch", "100.00")
    other = as_role(full.client, role)
    seen = other.get(YEAR).json()
    assert {"941:Q4", "940", "w2", "nec"} <= {d["item"] for d in seen["dates"]}
    assert {"deposit_schedule", "sick_pay"}.isdisjoint(q["key"] for q in seen["questions"])
    assert "employees" not in {c["key"] for c in seen["checklist"]} and seen["marks"]["941:Q4"]["changed"] == []
    for secret in ("24000", "20,000", "Ortiz", "Boyd", "123-45-6789", "98-7654321"):
        assert secret not in json.dumps(seen), secret
    for form in ("941", "940", "w2", "w3", f"w2?who={full.people[0]}"):
        assert other.get(f"{YEAR}/forms/{form}").status_code == 403, form
    people = other.get(f"{YEAR}/contractors").json()["people"]
    assert "6789" in [p["tin"] for p in people] and "123-45" not in json.dumps(people)
    page = other.get(f"{YEAR}/forms/nec", params={"who": full.vendors["Nora Finch"]}).json()
    assert next(ln["value"] for ln in page["lines"] if ln["line"] == "TIN" and ln["part"] == "Recipient") == "ends in 6789"
    assert "123-45" not in json.dumps(page)

    may = role == "bookkeeper"
    said = other.put(f"{YEAR}/answers", json={"answers": [{"about": "company", "key": "withheld_24", "value": "no"}]})
    assert said.status_code == (200 if may else 403)
    for key, value in (("who_files_payroll", "accountant"), ("deposit_schedule", "monthly")):
        assert other.put(f"{YEAR}/answers", json={"answers": [{"about": "company", "key": key, "value": value}]}).status_code in (403, 404)
    assert other.post(f"{YEAR}/marks", json={"item": "nec", "state": "filed"}).status_code == (200 if may else 403)
    assert other.post(f"{YEAR}/pack", json={"full_tins": True, "password": "another-pass-123"}).status_code == 403


@pytest.mark.parametrize("label", ["AI assistant (Claude Code)", "My own script"])
def test_no_token_gets_anything(full, client, label):
    made = client.post("/api/tokens", json={"label": label, "role": "bookkeeper", "allow_payroll": True, "allow_tax_forms": True, "allow_backups": True})
    assert made.status_code in (200, 201), made.text
    token = {"Authorization": f"Bearer {made.json()['token']}"}
    with TestClient(app) as nobody:
        for path in ("", "/contractors", "/forms/941", f"/forms/nec?who={full.vendors['Nora Finch']}", "/dates.ics"):
            assert nobody.get(f"{YEAR}{path}", headers=token).status_code == 403, path
        assert nobody.put(f"{YEAR}/answers", headers=token, json={"answers": [{"about": "company", "key": "withheld_24", "value": "no"}]}).status_code == 403
        assert nobody.post(f"{YEAR}/pack", headers=token, json={}).status_code == 403
        assert nobody.post(f"{YEAR}/marks", headers=token, json={"item": "nec", "state": "filed"}).status_code == 403
        assert nobody.get("/api/edition/inbox", headers=token).json()["reminders"] == []


def test_no_ai_may_read_any_route_of_it():
    paths = {r[2] for r in gatekeeper._table(app) if str(r[2]).startswith("/api/edition/tax")}
    assert len(paths) == 7 and not any(policy.may_read(p) for p in paths)
    assert not any(policy.rule(m, p) for m in ("PUT", "POST") for p in paths)


def test_signed_out_gets_nothing(unauthed_client):
    assert unauthed_client.get(YEAR).status_code == 401


def test_the_tables_are_not_in_an_accountants_copy(full):
    """store.forget_in_copy drops whatever starts with edition_."""
    assert {store.tax_answers.name, store.tax_marks.name} == {"edition_tax_answers", "edition_tax_marks"}
    full.files("me")
    raw = full.db.connection().connection.driver_connection.cursor()
    try:
        store.forget_in_copy(raw)
        assert not raw.execute("SELECT name FROM sqlite_master WHERE name LIKE 'edition%'").fetchall()
    finally:
        full.db.rollback()


def test_an_accountants_copy_shows_the_figures_and_asks_nothing(full, monkeypatch):
    """What the client answered stays with the client."""
    monkeypatch.setattr(season.accountants_copy, "mode", lambda: {"copy_id": "x"})
    seen = full.get("2026")
    assert seen["copy"] is True and seen["has"] == {"contractors": True, "payroll": True}
    assert (seen["dates"], seen["questions"], seen["checklist"], seen["warnings"], seen["marks"]) == ([], [], [], [], {})
    assert [p["name"] for p in full.get("2026/contractors")["people"] if p["asks_sort"]]


def test_a_number_that_cannot_be_is_no_form(full):
    for form in ("nec", "misc", "w2"):
        full.get(f"2026/forms/{form}?who=999999999999999999999999", status=404)


def test_the_page_reads_the_books_once(full, monkeypatch):
    """A big company waits for each reading."""
    full.files("me", "me")
    for item in ("941:Q4", "940", "w2", "nec"):
        full.mark(item, "filed")
    read = []
    real = season.contractors.people
    monkeypatch.setattr(season.contractors, "people", lambda *a: read.append(1) or real(*a))
    full.get("2026")
    assert len(read) == 1


def test_the_facts_are_shown_with_their_day(shop):
    assert shop.get("2026")["checked"] == facts.CHECKED.isoformat()
