"""Tax season against upstream's developer sandbox: a finished 2026 whose
answers upstream worked out apart from the app (docs/sandbox.md). Every figure
of ours is held to them, line by line. Where ours is another one, the form or
its instructions decide, and the reason stands here."""

import json
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.edition.tax import contractors, facts, payroll
from app.edition.tax.shapes import money
from app.seed import sandbox_answers
from app.services import company_service, form_1099, sandbox_company

YEAR = 2026
ANSWERS = {
    ("company", "legal_name_ok"): "yes", ("company", "paid_elsewhere"): ["none"], ("company", "form_941_or_944"): "941", ("company", "tip_items"): ["none"], ("company", "family"): ["none"],
    ("company", "sick_pay"): "no", ("company", "retirement_plan"): ["none"], ("company", "exempt_wages"): ["none"], ("company", "sut_paid_on_time"): "yes", ("company", "deposit_schedule"): "monthly",
    ("quarter:1", "small_before"): "no", ("company", "withheld_24"): "no",
}  # fmt: skip


@pytest.fixture(scope="module")
def books(tmp_path_factory):
    url = f"sqlite:///{tmp_path_factory.mktemp('sandbox') / 'sandbox.db'}"
    company_service._init_company_db(url, company_name=sandbox_company.SANDBOX_NAME)
    sandbox_company._fill(url)
    engine = create_engine(url)
    with Session(engine) as db:
        yield db
    engine.dispose()


@pytest.fixture(scope="module")
def theirs():
    return json.loads(json.dumps(sandbox_answers.expected(), default=str))


@pytest.fixture(autouse=True)
def after_new_year(monkeypatch):
    monkeypatch.setattr(payroll, "_today", lambda: date(2027, 1, 11))


def of(form, line) -> D:
    """What the form has there; an empty box is a zero."""
    row = form.get(line)
    assert row is not None and row.state in ("exact", "blank"), (line, row)
    return row.value or D(0)


LINES_941 = {
    "line_1_employees": "1", "total_wages": "2", "federal_income_tax_withheld": "3", "social_security_wages": "5a.1", "social_security_tax": "5a.2", "medicare_wages": "5c.1", "medicare_tax": "5c.2",
    "additional_medicare_wages": "5d.1", "additional_medicare_tax": "5d.2", "total_fica_tax": "5e", "total_tax_before_adjustments": "6",
}  # fmt: skip


@pytest.mark.parametrize("quarter", [1, 2, 3, 4])
def test_form_941_line_by_line(books, theirs, quarter):
    want, f = theirs["form_941"][f"quarter_{quarter}"], payroll.form_941(books, YEAR, quarter, ANSWERS)
    assert {name: D(of(f, line)) for name, line in LINES_941.items()} == {name: D(want[name]) for name in LINES_941}
    # Line 7 is the employees' share alone (Pub. 15 (2026), section 13; i941 p. 11). The app and its answers have the rounding of both shares in it.
    cents = {1: "-0.03", 2: "-0.03", 3: "0", 4: "0"}[quarter]
    assert of(f, "7") == D(cents) and D(want["fractions_of_cents"]) == {1: D("-0.05"), 2: D("-0.06"), 3: D(0), 4: D("-0.01")}[quarter]
    apart = D(cents) - D(want["fractions_of_cents"])
    assert of(f, "12") == D(want["total_tax_liability"]) + apart
    # the months add up to line 12, the cents with the last payday
    months = [of(f, f"16.month{n}") for n in (1, 2, 3)]
    assert months == [D(m) + (apart if n == 2 else 0) for n, m in enumerate(want["month_liability"])] and sum(months) == of(f, "12")
    assert {line for line, *_ in f.differs} == ({"7", "12", "16, month 3"} if apart else set())


def test_form_940_line_by_line(books, theirs):
    want, f = theirs["form_940"], payroll.form_940(books, YEAR, ANSWERS)
    names = {"total_payments": "3", "line_4_exempt_payments": "4", "line_5_over_wage_base": "5", "line_6_subtotal": "6", "futa_taxable_wages": "7"}
    assert {name: of(f, line) for name, line in names.items()} == {name: D(want[name]) for name in names}
    assert (of(f, "4a"), of(f, "4c"), f.get("4b").state, f.get("4d").state, f.get("4e").state) == ("X", "X", "blank", "blank", "blank")
    # Line 8 says "line 7 x 0.006". The app and its answers add up what each paycheck was rounded to.
    assert of(f, "8") == money(D(want["futa_taxable_wages"]) * D("0.006")) == D("203.40") and D(want["total_futa_tax"]) == D("203.43")
    assert {line for line, *_ in f.differs} == {"8", "12"}


def test_every_w2_and_the_w3(books, theirs):
    want, people = theirs["w2"], payroll.w2_people(books, YEAR)
    assert {p["name"] for p in people} == set(want)
    boxes = {"box1_federal_wages": "1", "box2_federal_tax_withheld": "2", "box3_ss_wages": "3", "box4_ss_tax_withheld": "4", "box5_medicare_wages": "5", "box6_medicare_tax_withheld": "6"}
    for p in people:
        f, w = payroll.w2(books, YEAR, p["employee_id"], ANSWERS), want[p["name"]]
        assert {k: of(f, box) for k, box in boxes.items()} == {k: D(w[k]) for k in boxes}, p["name"]
        states = {st: (D(row["box16_state_wages"]), D(row["box17_state_income_tax"])) for st, row in w["states"].items()}
        assert {ln.part: (ln.value, f.get("17", ln.part).value) for ln in f.lines if ln.line == "16"} == states, p["name"]
        twelve = {f.get(f"12{slot}.code").value: f.get(f"12{slot}.amount").value for slot in "abcd" if f.get(f"12{slot}.code")}
        assert twelve.get("D", 0) == D(w.get("box12", {}).get("D", 0)) and set(twelve) <= {"D", "TT"}, p["name"]
        assert not [words for level, words in f.checks if level == "stop"]
    f, w = payroll.w3(books, YEAR, ANSWERS), theirs["w3"]
    assert {k: of(f, box) for k, box in boxes.items()} == {k: D(w[k]) for k in boxes}
    assert (of(f, "c"), of(f, "12a")) == ("5", D(w["box12a_deferred_compensation"]))
    assert [level for level, _ in payroll._ties(payroll.Books(books, YEAR, ANSWERS), f)] == ["ok"] * 4


def test_the_contractors_and_their_1096(books, theirs):
    rows = {p["name"]: p for p in contractors.people(books, YEAR, ANSWERS)}
    for form, box in (("form_1099_nec", "nec:1a"), ("form_1099_misc", "misc:1")):
        for name, w in theirs[form].items():
            p = rows.pop(name)
            assert (p["box"], p["total"], p["needed"]) == (box, D(w["total_paid"]), str(w["reportable"]).lower() in ("true", "yes")), name
            assert p["exact"] == ("Same Number" not in name), name
    # paid enough, and nobody has said that it gets none: a corporation, going by its name
    assert [(n, p["suggested"], p["asks_sort"]) for n, p in rows.items()] == [("Incorporated Insurance Corp", "none:corporation", True)]
    # "File Form 1099-NEC for each person": two vendors with one tax number are one form (i1099mec p. 8). The app makes two.
    f = contractors.form_1096(books, YEAR, ANSWERS, "nec", online_only=False)
    assert (f.value("3"), f.value("5")) == ("6", D(theirs["form_1096_for_1099_nec"]["total_amount"])) and theirs["form_1096_for_1099_nec"]["form_count"] == 7
    assert [(line, app) for line, app, _why in f.differs] == [("3", "7")]
    assert "$2,300.00" in form_1099.counted_together_notes(books, YEAR, "NEC")[0]
    f = contractors.form_1096(books, YEAR, ANSWERS, "misc", online_only=False)
    assert (f.value("3"), f.value("5"), f.differs) == ("1", D("18000.00"), [])


def test_the_apps_limits_are_the_ones_of_the_instructions():
    """i1099mec (Rev. December 2026) p. 1, 2, 5 to 8. Box 5 has none: every dollar counts."""
    assert form_1099.nec_threshold(YEAR) == facts.limit("nec:1a")
    for box in form_1099.FORM_1096_MISC_BOXES:
        assert max(form_1099.misc_threshold(box, YEAR), D("0.01")) == facts.limit(f"misc:{box}"), box
    assert form_1099.FORM_1096_MISC_BOXES == set(facts.of("1096.misc"))


def test_a_made_up_ein_is_none(books):
    """The sandbox has 00-0000001. There is no such number, on no page."""
    assert contractors.form_1096(books, YEAR, ANSWERS, "nec").get("1").state == "ask"
    assert payroll.form_940(books, YEAR, ANSWERS).get("EIN").state == "ask"
