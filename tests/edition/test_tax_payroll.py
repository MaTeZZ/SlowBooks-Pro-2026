"""The figures of Forms 941, 940, W-2 and W-3, against made-up companies whose
right answers are worked out by hand here, or added up a second way straight
from the paychecks in the database."""

import calendar
import json
import random
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.edition.tax import payroll
from app.edition.tax.payroll_books import Answers, YearNotChecked, state_code
from app.edition.tax.shapes import Line, money
from app.models.payroll import PayStub
from app.services.tax_forms import form_941

YEAR = 2026
CALM = {
    ("company", "legal_name_ok"): "yes",
    ("company", "paid_elsewhere"): ["none"],
    ("company", "form_941_or_944"): "941",
    ("company", "tip_items"): ["none"],
    ("company", "family"): ["none"],
    ("company", "sick_pay"): "no",
    ("company", "retirement_plan"): ["none"],
    ("company", "exempt_wages"): ["none"],
    ("company", "sut_paid_on_time"): "yes",
    ("quarter:1", "small_before"): "no",
}


@pytest.fixture(autouse=True)
def after_new_year(monkeypatch, seed_accounts):
    monkeypatch.setattr(payroll, "_today", lambda: date(2027, 1, 11))


class Company:
    def __init__(self, client, db, state="TX", **settings):
        self.client, self.db, self.n = client, db, 0
        self.set(
            company_name="Example Co",
            company_address1="1 Test St",
            company_address2="Suite 9",
            company_city="Anytown",
            company_state=state,
            company_zip="12345",
            company_tax_id="123456789",
            **settings,
        )

    def _ok(self, answer):
        assert answer.status_code in (200, 201), answer.text
        self.db.expire_all()
        return answer.json()

    def set(self, **settings):
        self._ok(self.client.put("/api/settings", json=settings))

    def hire(self, first, yearly=None, hourly=None, works="TX", **more) -> int:
        body = {
            "first_name": first,
            "last_name": "Example",
            "pay_type": "hourly" if hourly else "salary",
            "pay_rate": hourly or yearly,
            "pay_frequency": "monthly",
            "filing_status": "single",
            "work_state": works,
            **more,
        }
        return self._ok(self.client.post("/api/employees", json=body))["id"]

    def benefit(self, code, who, own=0, company=0, **more):
        body = {
            "code": code,
            "name": more.pop("name", code),
            "kind": "both",
            "category": "pretax",
            "calc_method": "fixed_amount",
            "rate": {"employee_rate": own, "employer_rate": company},
            "reduces_federal": True,
            "reduces_state": True,
            **more,
        }
        made = self._ok(self.client.post("/api/benefits/codes", json=body))["id"]
        self._ok(self.client.post("/api/benefits/enrollments", json={"employee_id": who, "benefit_code_id": made}))
        return made

    def item(self, name, **more) -> int:
        return self._ok(self.client.post("/api/payroll/earnings-types", json={"name": name, "calc_method": "typed", **more}))["id"]

    def run(self, month, *stubs, day=None, process=True, year=YEAR) -> int:
        last = calendar.monthrange(year, month)[1]
        body = {
            "period_start": f"{year}-{month:02d}-01",
            "period_end": f"{year}-{month:02d}-{last}",
            "pay_date": f"{year}-{month:02d}-{day or last:02d}",
            "stubs": [s if isinstance(s, dict) else {"employee_id": s} for s in stubs],
        }
        made = self._ok(self.client.post("/api/payroll", json=body))["id"]
        if process:
            self._ok(self.client.post(f"/api/payroll/{made}/process"))
        return made

    def opening(self, who, as_of, *quarters):
        self._ok(self.client.put(f"/api/employees/{who}/opening-ytd", json={"year": YEAR, "as_of": as_of, "quarters": list(quarters), "reason": "entered late"}))

    def paid(self, columns, months=range(1, 13)) -> D:
        """The sum of these columns over the processed paychecks paid in
        these months, by the database alone."""
        rows = self.db.execute(text(f"SELECT r.pay_date, {columns} FROM pay_stubs s JOIN pay_runs r ON r.id = s.pay_run_id WHERE lower(r.status) = 'processed'")).all()
        return sum((D(str(v)) for day, v in rows if int(str(day)[5:7]) in months and str(day)[:4] == str(YEAR)), D(0)).quantize(D("0.01"))


TAXES = "s.federal_tax + s.ss_tax + s.employer_ss_tax + s.medicare_tax + s.employer_medicare_tax"


def full_quarter(quarter, gross, federal_tax=0, pretax=0, futa=0, fica=None, **more):
    """A quarter of an old payroll that took the right taxes."""
    fica = gross if fica is None else fica
    ss, medicare = money(D(fica) * D("0.062")), money(D(fica) * D("0.0145"))
    row = dict(gross=gross, federal_tax=federal_tax, pretax_deductions=pretax, ss_wages=fica, ss_tax=str(ss), employer_ss_tax=str(ss), medicare_wages=fica)
    row.update(medicare_tax=str(medicare), employer_medicare_tax=str(medicare), futa_wages=futa, futa_tax=0, net=0)
    return {"quarter": quarter, **row, **more}


def levels(form, level) -> list[str]:
    return [words for lv, words in form.checks if lv == level]


def exact(form, line, value, part=None):
    row = form.get(line, part)
    assert row is not None, line
    assert (row.value, row.state) == (value if isinstance(value, str) else D(value), "exact"), (line, row)


# -- the five people of app-map.md -----------------------------------------------


@pytest.fixture
def five(client, db_session):
    """Ann with a 401(k) and a health plan before tax, Bob over both limits,
    Hal with overtime, Nev in Nevada, Mary who moved from Nevada to
    California after January."""
    c = Company(client, db_session, "CA")
    c.ann, c.bob = c.hire("Ann", 60000, works="CA"), c.hire("Bob", 264000, works="CA")
    c.hal = c.hire("Hal", hourly=18.37, works="CA")
    c.nev, c.mary = c.hire("Nev", 36000, works="NV"), c.hire("Mary", 48000, works="NV")
    c.benefit("K401", c.ann, 250, w2_box12_employee="D")
    c.benefit("S125", c.ann, 120, reduces_fica=True)
    for month in range(1, 13):
        c.run(month, c.ann, c.bob, {"employee_id": c.hal, "hours": 173.5, "overtime_hours": 7.25}, c.nev, {"employee_id": c.mary, "work_state": "NV" if month == 1 else "CA"})
    return c


def test_941_of_the_five(five):
    # by the month: Ann 5,000 less 120 less 250; Bob 22,000; Nev 3,000; Mary
    # 4,000; Hal 166.25 x 18.37 + 7.25 x 27.555 = 3,253.79
    hal = D("3253.79")
    by_quarter = {1: (66000, 0), 2: (66000, 0), 3: (22000 * 2 + 8500, 0), 4: (0, 64000)}  # Bob: 184,500 is full in September, 200,000 in October
    answers = {**CALM, ("company", "deposit_schedule"): "monthly"}
    for quarter, (bob, high) in by_quarter.items():
        months = range(3 * quarter - 2, 3 * quarter + 1)
        f = payroll.form_941(five.db, YEAR, quarter, answers)
        assert (f.form, f.year, f.period, f.edition) == ("941", 2026, f"Q{quarter}", "Rev. March 2026")
        exact(f, "EIN", "12-3456789")
        exact(f, "Address.suite", "Suite 9")
        exact(f, "1", "5")
        wages = 3 * (D(4630) + 22000 + 3000 + 4000 + hal)
        ss = 3 * (D(4880) + 3000 + 4000 + hal) + bob
        medicare = 3 * (D(4880) + 22000 + 3000 + 4000 + hal)
        exact(f, "2", wages)
        exact(f, "3", five.paid("s.federal_tax", months))
        exact(f, "5a.1", ss)
        exact(f, "5a.2", money(ss * D("0.124")))
        assert f.get("5b.1").state == "blank"
        exact(f, "5c.1", medicare)
        exact(f, "5c.2", money(medicare * D("0.029")))
        fica = money(ss * D("0.124")) + money(medicare * D("0.029"))
        if high:
            exact(f, "5d.1", D(high))
            exact(f, "5d.2", D("576.00"))
            fica += D("576.00")
        else:
            assert f.get("5d.1").state == "blank"
        exact(f, "5e", fica)
        six = fica + five.paid("s.federal_tax", months)
        exact(f, "6", six)
        # the employees' share as it was taken, less the share of the wages
        taken = five.paid("s.ss_tax + s.medicare_tax", months)
        cents = money(taken - ss * D("0.062") - medicare * D("0.0145") - high * D("0.009"))
        assert abs(cents) <= D("0.08")
        assert (f.value("7") or 0) == cents
        exact(f, "12", six + cents)
        assert f.value("10") == f.value("12")

        # Part 2: each month as it was paid, the cents on the last pay day
        paid = [five.paid(TAXES, [m]) for m in months]
        shown = [f.value(f"16.month{n}") for n in (1, 2, 3)]
        assert shown[:2] == paid[:2] and abs(shown[2] - paid[2]) <= D("0.08")
        assert sum(shown) == f.value("12") == f.value("16.total") == sum(tax for _day, tax in f.days)
        assert [day for day, _tax in f.days] == [date(YEAR, m, calendar.monthrange(YEAR, m)[1]) for m in months]
        exact(f, "16.2", "X")
        assert f.get("16.1").state == f.get("16.3").state == "blank"
        assert not levels(f, "stop") and not levels(f, "warn")
        # the app's own print has the same but for the cents of line 7
        app = form_941.compute_941(five.db, YEAR, quarter)
        assert app["total_wages"] == wages and app["month_liability"][:2] == paid[:2]
        assert {line for line, *_ in f.differs} <= {"7", "12", "16, month 3"}
        assert all(abs(theirs - f.value(line.replace(", month ", ".month"))) <= D("0.08") for line, theirs, _why in f.differs)


def test_schedule_b_of_the_five(five):
    f = payroll.form_941(five.db, YEAR, 1, {**CALM, ("company", "deposit_schedule"): "semiweekly"})
    exact(f, "16.3", "X")
    assert f.get("16.month1").state == "blank"
    part = "Schedule B (Form 941)"
    exact(f, "B.1.31", five.paid(TAXES, [1]), part)
    exact(f, "B.2.28", five.paid(TAXES, [2]), part)
    exact(f, "B.1", five.paid(TAXES, [1]), part)
    assert f.value("B.1") + f.value("B.2") + f.value("B.3") == f.value("B.total") == f.value("12")


def test_deposits_and_what_is_left(five):
    twelve = payroll.form_941(five.db, YEAR, 2, CALM).value("12")
    open_ = payroll.form_941(five.db, YEAR, 2, CALM)
    assert [open_.get(n).state for n in ("13", "14", "15a", "16.2", "16.3")] == ["ask"] * 5
    assert (open_.get("13").key, open_.get("13").about) == ("deposits", "quarter:2")

    def paid(amount):
        return payroll.form_941(five.db, YEAR, 2, {**CALM, ("quarter:2", "deposits"): str(amount)})

    exact(paid(twelve - 100), "14", D(100))
    assert paid(twelve - 100).get("15a").state == "blank"
    exact(paid(twelve + 7), "15a", D(7))
    assert paid(twelve).get("14").state == paid(twelve).get("15a").state == "blank"
    assert payroll.form_941(five.db, YEAR, 2, {**CALM, ("quarter:2", "deposits"): "lots"}).get("13").state == "ask"


def test_940_of_the_five(five):
    f = payroll.form_940(five.db, YEAR, CALM)
    # app-map.md section 2, checked by hand
    exact(f, "3", "447045.48" and D("447045.48"))
    exact(f, "4", D("1440.00"))
    # over 7,000: Ann 51,560, Bob 257,000, Hal 32,045.48, Nev 29,000, Mary 41,000
    exact(f, "5", D(51560) + 257000 + 12 * D("3253.79") - 7000 + 29000 + 41000)
    exact(f, "6", D("412045.48"))
    exact(f, "7", D("35000.00"))
    exact(f, "8", D("210.00"))
    # California: 7,000 each for Ann, Bob and Hal, and 3,000 of Mary's
    exact(f, "CA.wages", D("24000.00"), "Schedule A (Form 940)")
    exact(f, "CA.rate", ".015")
    exact(f, "CA.reduction", D("360.00"))
    exact(f, "NV", "X")
    assert f.get("NV.wages") is None  # no reduction rate there
    exact(f, "11", D("360.00"))
    exact(f, "12", D("570.00"))
    exact(f, "16a", D("210.00"))
    assert f.get("16b").state == f.get("16c").state == "blank"
    exact(f, "16d", D("360.00"))
    exact(f, "17", D("570.00"))
    exact(f, "1b", "X")
    exact(f, "2", "X")
    assert f.get("1a").state == f.get("9").state == f.get("10").state == "blank"
    assert not levels(f, "stop") and not levels(f, "warn")
    said = {line: app for line, app, _why in f.differs}
    # what is left between the app's own print and the form: the states, and the cents of line 8
    assert said["11"] == D("525.00") and set(said) == {"8", "11", "12"}


def test_940_with_open_questions_is_no_exact_form(five):
    f = payroll.form_940(five.db, YEAR, {})
    assert (f.get("9").state, f.get("9").key) == ("ask", "exempt_wages")
    assert (f.get("10").state, f.get("10").key) == ("ask", "sut_paid_on_time")
    assert f.value("12") == D("570.00") and f.get("12").state == "proposal"
    assert f.get("11").state == "proposal"
    # tips or an insurer's sick pay would be in it too
    assert (f.value("3"), f.get("3").state) == (D("447045.48"), "proposal")
    exact(payroll.form_940(five.db, YEAR, CALM), "3", D("447045.48"))


def test_w2s_of_the_five(five):
    ann = payroll.w2(five.db, YEAR, five.ann, CALM)
    exact(ann, "1", D(60000 - 12 * 370))
    exact(ann, "3", D(60000 - 12 * 120))
    exact(ann, "5", D(60000 - 12 * 120))
    assert ann.value("4") == 12 * money(D(4880) * D("0.062"))
    assert ann.value("6") == 12 * money(D(4880) * D("0.0145"))
    assert (ann.value("12a.code"), ann.value("12a.amount")) == ("D", D(3000))
    exact(ann, "13.2", "X")
    exact(ann, "16", D(60000 - 12 * 370))
    assert ann.get("15.id").key == "state_id" and ann.get("15.id").about == "state:CA"

    bob = payroll.w2(five.db, YEAR, five.bob, CALM)
    exact(bob, "3", D(184500))
    exact(bob, "4", D("11439.00"))
    exact(bob, "5", D(264000))
    exact(bob, "6", D(264000) * D("0.0145") + D("576.00"))
    assert bob.get("13.2").state == "blank"

    nev = payroll.w2(five.db, YEAR, five.nev, CALM)
    assert nev.get("15").state == "blank" and nev.get("16") is None  # Nevada has no income tax
    mary = payroll.w2(five.db, YEAR, five.mary, CALM)
    exact(mary, "16", D(44000), "CA")
    assert [row.value for row in mary.lines if row.line == "15.state"] == ["CA"]

    hal = payroll.w2(five.db, YEAR, five.hal, CALM)
    row = hal.get("12a.amount")
    assert (hal.value("12a.code"), row.value, row.state, row.key, row.about) == ("TT", 12 * D("66.59"), "proposal", "overtime_ok", f"employee:{five.hal}")
    sure = payroll.w2(five.db, YEAR, five.hal, {**CALM, (f"employee:{five.hal}", "overtime_ok"): "801.10"})
    exact(sure, "12a.amount", D("801.10"))
    # corrected on purpose, or a pay run came after the answer: the page cannot tell, so it says both
    assert "You said $801.10 for the overtime half (code TT). The paychecks come to $799.08." in levels(sure, "warn")
    same = payroll.w2(five.db, YEAR, five.hal, {**CALM, (f"employee:{five.hal}", "overtime_ok"): "799.08"})
    assert not [words for words in levels(same, "warn") if "overtime" in words]
    none = payroll.w2(five.db, YEAR, five.hal, {**CALM, (f"employee:{five.hal}", "overtime_ok"): "0"})
    assert none.get("12a").state == "blank" and none.get("12a.code") is None


def test_w3_of_the_five_agrees_with_the_four_941s(five):
    answers = {**CALM, ("state:CA", "state_id"): "123-4567-8"}
    f = payroll.w3(five.db, YEAR, answers)
    exact(f, "c", "5")
    exact(f, "1", D("442605.48"))
    exact(f, "2", five.paid("s.federal_tax"))
    exact(f, "3", D(58560) + 184500 + 12 * D("3253.79") + 36000 + 48000)
    exact(f, "4", five.paid("s.ss_tax"))
    exact(f, "5", D(58560) + 264000 + 12 * D("3253.79") + 36000 + 48000)
    exact(f, "6", five.paid("s.medicare_tax"))
    exact(f, "12a", D(3000))
    exact(f, "15.state", "CA")
    exact(f, "15.id", "123-4567-8")
    # Ann 55,560, Bob, Hal and eleven months of Mary; not Nevada
    exact(f, "16", D(55560) + 264000 + 12 * D("3253.79") + 44000)
    exact(f, "17", five.paid("s.state_tax"))
    assert len(levels(f, "ok")) == 4 and not levels(f, "stop")
    quarters = [payroll.form_941(five.db, YEAR, n, CALM) for n in (1, 2, 3, 4)]
    assert sum(q.value("2") for q in quarters) == f.value("1")
    assert sum(q.value("3") for q in quarters) == f.value("2")
    assert sum(q.value("5a.1") for q in quarters) == f.value("3")
    assert sum(q.value("5c.1") for q in quarters) == f.value("5")


def test_a_941_that_does_not_match_the_w3_is_a_stop(five, monkeypatch):
    real = payroll._quarter

    def off(b, n):
        q = real(b, n)
        q.wages += 10 if n == 3 else 0
        return q

    monkeypatch.setattr(payroll, "_quarter", off)
    assert any("Line 2 of the four" in words for words in levels(payroll.w3(five.db, YEAR, CALM), "stop"))


# -- the small ones ---------------------------------------------------------------


def test_health_deduction_before_tax(client, db_session):
    """Two paychecks of 500.00 with 40.00 for a Section 125 plan: 920.00 on
    line 2, and on the app's own print since 2.34.0."""
    c = Company(client, db_session)
    who = c.hire("Lee", 6000)
    c.benefit("S125", who, 40, reduces_fica=True)
    c.run(1, who)
    c.run(2, who)
    f = payroll.form_941(db_session, YEAR, 1, CALM)
    exact(f, "2", D(920))
    exact(f, "5a.1", D(920))
    assert "2" not in {line for line, *_ in f.differs}
    exact(f, "16.1", "X")  # little tax: no days, no months
    assert f.get("16.month1").state == "blank"
    n = payroll.form_940(db_session, YEAR, CALM)
    exact(n, "3", D(1000))
    exact(n, "4", D(80))
    exact(n, "7", D(920))
    exact(n, "8", D("5.52"))
    assert n.get("5").state == n.get("16a").state == n.get("11").state == "blank"
    assert n.get("4a").value == "X" and n.get("4e").state == "blank"
    exact(n, "1a", "TX")
    assert n.get("total") is None  # one state without a reduction: no Schedule A


def test_what_the_company_pays_into_benefits_is_on_lines_3_and_4(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Lee", 120000)
    c.benefit("K401", who, 250, 100, w2_box12_employee="D")
    c.benefit("HEALTH", who, 0, 300, w2_box12_employer="DD")
    c.benefit("KIDS", who, 50, reduces_fica=True, name="Child care account")
    c.run(1, who)
    n = payroll.form_940(db_session, YEAR, CALM)
    exact(n, "3", D(10400))
    exact(n, "4", D(450))  # 100 and 300 from the company, 50 of Lee's own
    exact(n, "5", D(2950))  # 10,000 less 50 less 7,000; the 401(k) is taxed
    exact(n, "7", D(7000))
    assert (n.get("4a").state, n.get("4c").state, n.get("4d").state) == ("exact", "exact", "proposal")
    assert [(line, app) for line, app, _why in n.differs] == [("4a-4e", "4a, 4c")]  # the app's own print knows no child care
    care = payroll.w2(db_session, YEAR, who, CALM).get("10")
    assert (care.value, care.state) == (D(50), "proposal")


@pytest.mark.parametrize("typed", ["NV", "California", "CA"])
def test_credit_reduction_goes_by_the_state_worked_in(client, db_session, typed):
    c = Company(client, db_session, typed)
    cal, nev = c.hire("Cal", 120000, works="CA"), c.hire("Nev", 120000, works="NV")
    c.run(1, cal, nev)
    f = payroll.form_940(db_session, YEAR, CALM)
    exact(f, "Address.state", "CA" if typed != "NV" else "NV")
    exact(f, "CA.wages", D(7000))
    exact(f, "11", D("105.00"))
    exact(f, "12", D("189.00"))


def test_line_8_is_the_wages_times_the_rate(client, db_session):
    """Rounded paychecks add up to something else: app-map.md B9."""
    c = Company(client, db_session)
    people = [c.hire(f"R{n}", 12 * pay) for n, pay in enumerate((1234.56, 987.65, 777.77))]
    for month in range(1, 13):
        c.run(month, *people)
    f = payroll.form_940(db_session, YEAR, CALM)
    exact(f, "7", D(21000))
    exact(f, "8", D("126.00"))
    assert next(row for row in f.differs if row[0] == "8")[1] == c.paid("s.futa_tax") != D("126.00")


def test_a_void_run_and_a_draft_are_on_no_form(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Val", 24000)
    c.run(1, who)
    wrong = c.run(2, {"employee_id": who, "gross_override": 9999})
    assert payroll.form_941(db_session, YEAR, 1, CALM).value("2") == D(11999)
    c._ok(client.post(f"/api/payroll/{wrong}/void", json={"confirm": True}))
    c.run(3, who, process=False)
    f = payroll.form_941(db_session, YEAR, 1, CALM)
    exact(f, "2", D(2000))
    assert [day for day, _tax in f.days] == [date(2026, 1, 31)]
    exact(payroll.form_940(db_session, YEAR, CALM), "3", D(2000))
    exact(payroll.w2(db_session, YEAR, who, CALM), "1", D(2000))
    assert payroll.notes(db_session, YEAR) == ["The pay run for March 31, 2026 is still a draft. It is on no form until you process it, or discard it."]


def test_pay_day_decides_the_year(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Val", 24000)
    c.run(1, who, year=2025)
    c.run(2, who)
    exact(payroll.form_940(db_session, YEAR, CALM), "3", D(2000))
    with pytest.raises(YearNotChecked):
        payroll.form_941(db_session, 2025, 1, CALM)


def test_no_payroll_at_all(client, db_session):
    c = Company(client, db_session)
    assert payroll.has_payroll(db_session, YEAR) is False
    assert payroll.questions(db_session, YEAR) == payroll.w2_people(db_session, YEAR) == payroll.overtime(db_session, YEAR) == payroll.notes(db_session, YEAR) == []
    f = payroll.form_941(db_session, YEAR, 4, CALM)
    exact(f, "1", "0")
    exact(f, "2", D("0.00"))
    exact(f, "12", D("0.00"))
    exact(f, "16.1", "X")
    assert all(f.get(n).state == "blank" for n in ("3", "5a.1", "5b.1", "5c.1", "5e", "6", "7", "8", "13", "14"))
    assert "No pay in this quarter" in levels(f, "warn")[0]
    n = payroll.form_940(db_session, YEAR, CALM)
    exact(n, "c", "X")
    assert all(n.get(x).state == "blank" for x in ("1a", "3", "7", "8", "9", "10", "11", "13", "17"))
    who = c.hire("Val", 24000)
    with pytest.raises(LookupError):
        payroll.w2(db_session, YEAR, who, CALM)


# -- tips ---------------------------------------------------------------------------


@pytest.fixture
def cafe(client, db_session):
    c = Company(client, db_session)
    c.tia = c.hire("Tia", hourly=12)
    c.cook = c.hire("Coo", hourly=20)
    c.tips, c.bonus = c.item("Tips taken home", non_cash=True), c.item("Bonus")
    for month in (1, 2, 3):
        c.run(month, {"employee_id": c.tia, "hours": 160, "earnings": [{"earnings_type_id": c.tips, "amount": 500}, {"earnings_type_id": c.bonus, "amount": 80}]}, {"employee_id": c.cook, "hours": 160})
    return c


def test_tips_have_their_own_lines(cafe):
    answers = {**CALM, ("company", "tip_items"): [str(cafe.tips)]}
    f = payroll.form_941(cafe.db, YEAR, 1, answers)
    # 160 x 12 + 80, and 160 x 20, three times; the tips apart
    exact(f, "2", D(3 * (2500 + 3200)))
    exact(f, "5a.1", D(3 * (2000 + 3200)))
    exact(f, "5b.1", D(1500))
    exact(f, "5b.2", D("186.00"))
    exact(f, "5c.1", D(3 * 5700))
    assert next(row for row in f.differs if row[0] == "5a.1")[1] == D(3 * 5700)

    w = payroll.w2(cafe.db, YEAR, cafe.tia, answers)
    exact(w, "1", D(7500))
    exact(w, "3", D(6000))
    exact(w, "5", D(7500))
    exact(w, "7", D(1500))
    assert (w.value("12a.code"), w.value("12a.amount")) == ("TP", D(1500))
    assert (w.get("14b").state, w.get("14b").key) == ("ask", "tip_occupation")
    known = payroll.w2(cafe.db, YEAR, cafe.tia, {**answers, (f"employee:{cafe.tia}", "tip_occupation"): ["102", "999", "000"]})
    assert (known.value("14b"), known.value("14b.2")) == ("102", "000")
    total = payroll.w3(cafe.db, YEAR, answers)
    exact(total, "3", D(6000 + 9600))
    exact(total, "7", D(1500))
    assert len(levels(total, "ok")) == 4


def test_wages_are_no_exact_figure_until_tips_are_settled(cafe):
    open_ = {k: v for k, v in CALM.items() if k[1] != "tip_items"}
    f = payroll.form_941(cafe.db, YEAR, 1, open_)
    assert (f.get("5a.1").state, f.get("5a.1").key) == ("proposal", "tip_items")
    assert (f.get("5b.1").state, f.get("5b.1").key) == ("ask", "tip_items")
    # a tip that never reached the payroll would be in it too
    assert (f.value("2"), f.get("2").state) == (D(3 * 5700), "proposal")
    w = payroll.w2(cafe.db, YEAR, cafe.tia, open_)
    assert (w.get("3").state, w.get("7").state) == ("proposal", "ask")
    asked = next(q for q in payroll.questions(cafe.db, YEAR, open_) if q.key == "tip_items")
    assert asked.suggested == [str(cafe.tips)] and [v for v, _ in asked.choices] == ["none", str(cafe.bonus), str(cafe.tips), "missing"]


def test_tips_outside_payroll_stop_the_forms(cafe):
    f = payroll.form_941(cafe.db, YEAR, 1, {**CALM, ("company", "tip_items"): ["missing"]})
    assert any("tips are not in payroll" in words for words in levels(f, "stop"))
    assert {f.get(n).state for n in ("2", "5a.1", "5c.1", "5e", "12")} == {"proposal"}
    assert f.get("5b.1").state == "ask"


def test_wages_fill_the_wage_base_before_tips(client, db_session):
    """Wages of 15,000 and tips of 600 a month: 15,600 x 11 = 171,600, so
    12,900 are left of 184,500 in December. All of it is wages."""
    c = Company(client, db_session)
    who, tips = c.hire("Max", 180000), c.item("Tips")
    for month in range(1, 13):
        c.run(month, {"employee_id": who, "earnings": [{"earnings_type_id": tips, "amount": 600}]})
    answers = {**CALM, ("company", "tip_items"): [str(tips)]}
    f = payroll.form_941(db_session, YEAR, 4, answers)
    exact(f, "5a.1", D(30000 + 12900))
    exact(f, "5b.1", D(1200))
    w = payroll.w2(db_session, YEAR, who, answers)
    exact(w, "3", D(184500 - 6600))
    exact(w, "7", D(6600))
    assert w.value("12a.amount") == D(7200)  # code TP: all tips, also over the base
    assert not levels(w, "stop")


# -- overtime -------------------------------------------------------------------------


def test_double_time_counts_with_half(client, db_session):
    """FS-2026-13, question 16: 10 hours at two times 20.00 are 100.00."""
    c = Company(client, db_session)
    dot, both = c.hire("Dot", hourly=20), c.hire("Bo", hourly=20)
    c.run(1, {"employee_id": dot, "regular_hours": 160, "doubletime_hours": 10}, {"employee_id": both, "regular_hours": 160, "overtime_hours": 10, "doubletime_hours": 4})
    found = {row["employee_id"]: row for row in payroll.overtime(db_session, YEAR)}
    assert found[dot]["amount"] == D("100.00")
    assert found[both]["amount"] == D("140.00")


def test_overtime_that_must_be_asked(client, db_session):
    c = Company(client, db_session)
    sal, typed, plain, boss = c.hire("Sal", 48000), c.hire("Ty", hourly=20), c.hire("Pat", hourly=20), c.hire("Bea", 90000)
    c.run(1, {"employee_id": sal, "hours": 180, "overtime_hours": 8}, {"employee_id": typed, "gross_override": 900}, {"employee_id": plain, "hours": 160}, boss)
    found = {row["employee_id"]: row for row in payroll.overtime(db_session, YEAR)}
    assert set(found) == {sal, typed}
    assert found[sal]["amount"] is None and "salary" in found[sal]["unsure"][0]
    assert found[typed]["amount"] is None and "without hours" in found[typed]["unsure"][0]
    w = payroll.w2(db_session, YEAR, sal, CALM)
    assert (w.value("12a.code"), w.get("12a.amount").state, w.get("12a.amount").key) == ("TT", "ask", "overtime_ok")
    assert {q.about for q in payroll.questions(db_session, YEAR, CALM) if q.key == "overtime_ok"} == {f"employee:{sal}", f"employee:{typed}"}


def test_overtime_on_a_public_job_is_asked(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Pru", hourly=20)
    c.run(1, {"employee_id": who, "regular_hours": 160, "overtime_hours": 10})
    stub = db_session.query(PayStub).one()
    stub.detail_json = json.dumps({**json.loads(stub.detail_json), "note:prevailing:1": "Job 7"})
    db_session.flush()
    row = payroll.overtime(db_session, YEAR)[0]
    assert row["amount"] is None and "prevailing wage" in row["unsure"][0]


def test_overtime_as_a_pay_item(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Ida", hourly=30)
    ot = c.item("Overtime", calc_method="hours_multiplier", multiplier=1.5)
    half = c.item("Overtime premium", calc_method="hours_multiplier", multiplier=0.5)
    holiday = c.item("Holiday", calc_method="hours_multiplier", multiplier=2)
    c.run(1, {"employee_id": who, "hours": 160, "earnings": [{"earnings_type_id": ot, "hours": 6}, {"earnings_type_id": half, "hours": 2}, {"earnings_type_id": holiday, "hours": 8}]})
    row = payroll.overtime(db_session, YEAR)[0]
    assert row["amount"] == D(90 + 30)  # 6 and 2 hours at half of 30.00
    assert "Holiday" in " ".join(row["unsure"])


def test_only_hours_over_forty_count(client, db_session):
    """California pays the ninth hour of a day extra. Five days of nine hours
    are 45 hours: 5 over 40. Three days of ten are 30: none."""
    c = Company(client, db_session, "CA")
    who = c.hire("Cal", hourly=20, works="CA")

    def day(on, regular, extra):
        made = c._ok(client.post("/api/time-entries", json={"employee_id": who, "date": on, "hours_regular": regular, "hours_overtime": extra}))["id"]
        c._ok(client.post(f"/api/time-entries/{made}/approve", json={}))

    for n in range(5, 10):
        day(f"2026-01-{n:02d}", 8, 1)
    for n in range(19, 22):
        day(f"2026-01-{n:02d}", 8, 2)
    c.run(1, {"employee_id": who, "use_time_entries": True})
    row = payroll.overtime(db_session, YEAR)[0]
    assert row["amount"] == D("50.00")  # not 11 hours: 110.00
    assert "5.00 hours over 40" in " ".join(row["unsure"])


# -- a mid-year switch ------------------------------------------------------------------


def test_switch_in_june(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Opal", 48000)
    c.opening(who, "2026-05-31", full_quarter(1, 12000, 900, 600, 7000), full_quarter(2, 8000, 600, 400))
    c.run(6, who)
    answers = {**CALM, ("company", "deposit_schedule"): "monthly"}
    old = 600 + 2 * D(496) + 2 * D(116)
    f = payroll.form_941(db_session, YEAR, 2, answers)
    exact(f, "2", D(8000 - 400 + 4000))
    exact(f, "5a.1", D(12000))
    exact(f, "5c.1", D(12000))
    exact(f, "12", old + c.paid(TAXES))
    # April and May are the old payroll's: their split is not in the books
    assert [(f.get(f"16.month{n}").state, f.get(f"16.month{n}").about) for n in (1, 2)] == [("ask", "month:4"), ("ask", "month:5")]
    exact(f, "16.month3", c.paid(TAXES))
    asked = {q.about for q in payroll.questions(db_session, YEAR, answers) if q.key == "old_payroll_tax"}
    assert asked == {"month:4", "month:5"}
    told = {**answers, ("month:4", "old_payroll_tax"): "1000", ("month:5", "old_payroll_tax"): str(old - 1000)}
    f = payroll.form_941(db_session, YEAR, 2, told)
    exact(f, "16.month1", D(1000))
    exact(f, "16.month2", old - 1000)
    assert "adds up to line 12" in levels(f, "ok")[0]
    wrong = payroll.form_941(db_session, YEAR, 2, {**told, ("month:5", "old_payroll_tax"): "5"})
    assert wrong.get("16.month1").state == "ask" and "old payroll come to $1,005.00" in levels(wrong, "stop")[0]

    n = payroll.form_940(db_session, YEAR, CALM)
    assert n.value("3") == D(24000) and n.value("7") == D(7000) and n.value("8") == D(42)
    assert n.value("5") == D(17000) and n.get("5").state == "proposal"  # what was over 7,000 and what was exempt is not known
    w3 = payroll.w3(db_session, YEAR, CALM)
    exact(w3, "1", D(20000 - 1000 + 4000))
    exact(w3, "3", D(24000))
    assert len(levels(w3, "ok")) == 4
    assert "old payroll" in payroll.notes(db_session, YEAR)[0]
    # the first quarter is the old payroll's: its figures, but no questions
    first = payroll.form_941(db_session, YEAR, 1, CALM)
    exact(first, "2", D(11400))
    assert (first.get("13").state, first.get("13").key, first.get("16.2").key) == ("ask", None, None)
    assert "old payroll" in levels(first, "warn")[0]
    assert {q.about for q in payroll.questions(db_session, YEAR, CALM) if q.key == "deposits"} == {"quarter:2"}


def test_switch_after_the_first_month_needs_no_question(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Opal", 96000)
    c.opening(who, "2026-04-30", full_quarter(1, 24000, 3000, futa=7000), full_quarter(2, 8000, 1000))
    c.run(5, who)
    c.run(6, who)
    answers = {**CALM, ("company", "deposit_schedule"): "monthly"}
    f = payroll.form_941(db_session, YEAR, 2, answers)
    exact(f, "16.month1", 1000 + 2 * D(496) + 2 * D(116))
    assert f.value("16.month1") + f.value("16.month2") + f.value("16.month3") == f.value("12")
    assert not any(q.key == "old_payroll_tax" for q in payroll.questions(db_session, YEAR, answers))
    days = payroll.form_941(db_session, YEAR, 2, {**CALM, ("company", "deposit_schedule"): "semiweekly"})
    assert days.get("B.old").state == "ask"


def test_an_hourly_person_from_an_old_payroll_is_asked_about_overtime(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Hol", hourly=20)
    c.opening(who, "2026-03-31", full_quarter(1, 9000, 500, futa=7000))
    c.run(4, {"employee_id": who, "regular_hours": 160, "overtime_hours": 10})
    row = payroll.overtime(db_session, YEAR)[0]
    assert row["amount"] is None and "100.00" in row["how"]


def test_old_payroll_in_several_states_with_california(client, db_session):
    c = Company(client, db_session, "NV")
    who = c.hire("Mo", 48000, works="NV")
    rows = [{"state": "CA", "wages": 3000}, {"state": "NV", "wages": 9000}]
    c.opening(who, "2026-03-31", full_quarter(1, 12000, 900, futa=7000, states=rows))
    f = payroll.form_940(db_session, YEAR, CALM)
    row = f.get("CA.wages")
    assert (row.value, row.state) == (D(1750), "proposal")
    assert f.get("11").state == f.get("12").state == "proposal"


# -- family -----------------------------------------------------------------------------


@pytest.fixture
def shop(client, db_session):
    """A sole proprietor whose child works beside another employee."""
    c = Company(client, db_session, entity_type="sole_proprietor")
    c.kid, c.eve = c.hire("Kim", 12000), c.hire("Eve", 36000)
    for month in (1, 2, 3):
        c.run(month, c.kid, c.eve)
    return c


def family(shop, kind):
    return {**CALM, ("company", "family"): [f"employee:{shop.kid}"], (f"employee:{shop.kid}", "family"): kind}


def test_child_under_18(shop):
    f = payroll.form_941(shop.db, YEAR, 1, family(shop, "child_under_18"))
    exact(f, "2", D(12000))  # income tax wages stay
    assert (f.value("5a.1"), f.get("5a.1").state) == (D(9000), "proposal")
    assert f.value("5c.1") == D(9000)
    # what was taken from the child: 3 x (62.00 + 14.50)
    assert "$229.50" in levels(f, "stop")[0] and "941-X" in levels(f, "stop")[0]
    eve = 3 * 2 * (D("186.00") + D("43.50"))
    assert f.value("12") == eve + shop.paid("s.federal_tax")
    assert sum(tax for _day, tax in f.days) == f.value("12")
    w = payroll.w2(shop.db, YEAR, shop.kid, family(shop, "child_under_18"))
    exact(w, "1", D(3000))
    assert all(w.get(n).state == "blank" for n in ("3", "4", "5", "6", "7"))
    n = payroll.form_940(shop.db, YEAR, family(shop, "child_under_18"))
    assert (n.value("3"), n.value("4"), n.value("5"), n.value("7")) == (D(12000), D(3000), D(2000), D(7000))
    exact(n, "4e", "X")
    exact(n, "8", D(42))
    assert len(levels(payroll.w3(shop.db, YEAR, family(shop, "child_under_18")), "ok")) == 4


@pytest.mark.parametrize("kind", ["child_18_20", "spouse", "parent"])
def test_family_free_of_unemployment_tax_only(shop, kind):
    exact(payroll.form_941(shop.db, YEAR, 1, family(shop, kind)), "5a.1", D(12000))
    exact(payroll.form_940(shop.db, YEAR, family(shop, kind)), "7", D(7000))
    exact(payroll.form_940(shop.db, YEAR, family(shop, "no")), "7", D(10000))


def test_family_is_asked_once_and_only_where_it_matters(shop):
    open_ = {k: v for k, v in CALM.items() if k[1] != "family"}
    assert payroll.form_941(shop.db, YEAR, 1, open_).get("5a.1").state == "proposal"
    assert payroll.form_940(shop.db, YEAR, open_).get("7").key == "family"
    assert [q.about for q in payroll.questions(shop.db, YEAR, open_) if q.key == "family"] == ["company"]
    picked = {**open_, ("company", "family"): [f"employee:{shop.kid}"]}
    assert [q.about for q in payroll.questions(shop.db, YEAR, picked) if q.key == "family"] == ["company", f"employee:{shop.kid}"]
    f = payroll.form_941(shop.db, YEAR, 1, picked)
    assert (f.get("5a.1").state, f.get("5a.1").about) == ("proposal", f"employee:{shop.kid}")
    turned = payroll.form_941(shop.db, YEAR, 1, family(shop, "child_birthday"))
    assert (turned.value("5a.1"), turned.get("5a.1").state) == (D(12000), "proposal")
    shop.set(entity_type="s_corp")
    assert not [q for q in payroll.questions(shop.db, YEAR, open_) if q.key == "family"]
    exact(payroll.form_941(shop.db, YEAR, 1, family(shop, "child_under_18")), "5a.1", D(12000))
    shop.set(entity_type="general_partnership")
    asked = next(q for q in payroll.questions(shop.db, YEAR, picked) if q.about == f"employee:{shop.kid}")
    assert "spouse" not in dict(asked.choices)
    f = payroll.form_940(shop.db, YEAR, family(shop, "spouse"))
    assert (f.value("7"), f.get("7").state) == (D(10000), "proposal")


# -- Form 940, lines 9 and 10 ---------------------------------------------------------------


@pytest.fixture
def officers(client, db_session):
    """Jill 44,000 and Tom 22,000, officers their state leaves out, and Jack
    16,000. Texas taxes the first 9,000."""
    c = Company(client, db_session, entity_type="c_corp")
    c.jill, c.tom, c.jack = (c.hire(n, 12 * pay) for n, pay in (("Jill", 11000), ("Tom", 5500), ("Jack", 4000)))
    for month in (1, 4, 7, 10):
        c.run(month, c.jill, c.tom, c.jack)
    return c


def test_everybody_free_of_state_tax(officers):
    f = payroll.form_940(officers.db, YEAR, {**CALM, ("company", "exempt_wages"): ["all"]})
    exact(f, "8", D("126.00"))
    exact(f, "9", D("1134.00"))  # 21,000 x 0.054
    exact(f, "12", D("1260.00"))
    assert f.get("10").state == f.get("11").state == f.get("1a").state == "blank"
    # January: 7,000 + 5,500 + 4,000 at 6%
    exact(f, "16a", D("990.00"))
    exact(f, "16b", D("270.00"))  # 1,500 of Tom's and 3,000 of Jack's
    assert f.get("16d").state == "blank"


def test_two_officers_free_of_state_tax(officers):
    picked = [f"employee:{officers.jill}", f"employee:{officers.tom}"]
    f = payroll.form_940(officers.db, YEAR, {**CALM, ("company", "exempt_wages"): picked})
    # the credit is 5.4% of the 9,000 the state taxes: 1,134.00 - 486.00
    assert (f.value("10"), f.get("10").state) == (D("648.00"), "proposal")
    assert (f.value("12"), f.get("12").state) == (D("774.00"), "proposal")
    assert f.get("9").state == "blank" and f.value("1a") == "TX"


def test_an_exempt_officer_lowers_schedule_a(client, db_session):
    c = Company(client, db_session, "CA")
    boss, hand = c.hire("Boss", 120000, works="CA"), c.hire("Hand", 120000, works="CA")
    c.run(1, boss, hand)
    f = payroll.form_940(db_session, YEAR, {**CALM, ("company", "exempt_wages"): [f"employee:{boss}"]})
    exact(f, "CA.wages", D(7000))
    exact(f, "11", D("105.00"))
    assert f.value("10") == D("378.00")  # 14,000 less California's 7,000, x 0.054


def test_late_state_tax_leaves_line_10_open(officers):
    f = payroll.form_940(officers.db, YEAR, {**CALM, ("company", "sut_paid_on_time"): "no"})
    assert {f.get(n).state for n in ("10", "12", "14", "17")} == {"ask"}
    assert any("paid late" in words for words in levels(f, "stop"))
    exact(f, "8", D("126.00"))


def test_who_may_not_need_form_940(client, db_session):
    c = Company(client, db_session, company_type="nonprofit")
    who = c.hire("Lee", 6000)
    c.run(1, who)
    c.run(2, who)
    f = payroll.form_940(db_session, YEAR, CALM)
    assert any("501(c)(3)" in words for words in levels(f, "stop"))
    assert any("less than $1,500" in words for words in levels(f, "warn"))
    c.set(company_type="business")
    c.run(3, who)
    f = payroll.form_940(db_session, YEAR, CALM)  # 1,500.00 in the quarter
    assert not levels(f, "stop") and not levels(f, "warn")


def test_no_work_state_is_said(client, db_session):
    c = Company(client, db_session, "CA")
    c.run(1, c.hire("Noa", 120000, works=""))
    f = payroll.form_940(db_session, YEAR, CALM)
    assert f.get("1a").state == "ask" and f.get("12").state == "proposal"
    assert any("work state missing" in words for words in levels(f, "stop"))


# -- line 16 and Form 944 -----------------------------------------------------------------------


def test_a_day_of_100000_makes_a_semiweekly_depositor(client, db_session):
    c = Company(client, db_session)
    big = c.hire("Big", 4200000)
    c.run(1, big)
    f = payroll.form_941(db_session, YEAR, 1, {**CALM, ("company", "deposit_schedule"): "monthly"})
    assert f.days[0][1] > 100000
    exact(f, "16.3", "X")
    assert any("next business day" in words for words in levels(f, "warn"))


def test_a_small_quarter_before_counts(client, db_session):
    c = Company(client, db_session)
    low, high = c.hire("Low", 12000), c.hire("Hi", 120000)
    c.run(3, low)
    c.run(4, high)
    c.run(7, high)
    exact(payroll.form_941(db_session, YEAR, 1, CALM), "16.1", "X")
    second = payroll.form_941(db_session, YEAR, 2, CALM)
    assert second.value("12") > 2500
    exact(second, "16.1", "X")
    assert payroll.form_941(db_session, YEAR, 3, CALM).get("16.2").key == "deposit_schedule"


def test_944_filers_are_told(cafe):
    answers = {**CALM, ("company", "form_941_or_944"): "944"}
    assert any("Form 944" in words for words in levels(payroll.form_941(cafe.db, YEAR, 1, answers), "stop"))
    exact(payroll.w3(cafe.db, YEAR, answers), "b.payer", "944")


def test_taxes_that_are_not_the_rates_are_a_stop(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Val", 24000)
    c.run(1, who)
    db_session.execute(text("UPDATE pay_stubs SET ss_tax = 90"))
    db_session.expire_all()
    f = payroll.form_941(db_session, YEAR, 1, CALM)
    assert any("$34.00 less was taken than 6.2%" in words for words in levels(f, "stop"))
    assert f.get("7").state == "ask" and f.get("12").state == "proposal"
    assert any("Box 4 is not 6.2%" in words for words in levels(payroll.w2(db_session, YEAR, who, CALM), "stop"))


def test_sick_pay_from_an_insurer(cafe):
    answers = {**CALM, ("company", "sick_pay"): "yes"}
    f = payroll.form_941(cafe.db, YEAR, 1, answers)
    assert f.get("8").state == "ask" and {f.get(n).state for n in ("2", "5a.1", "5c.1", "12")} == {"proposal"}
    assert any("sick pay" in words for words in levels(f, "stop"))
    assert payroll.w3(cafe.db, YEAR, answers).get("14").state == "ask"


# -- W-2 details ------------------------------------------------------------------------------------


def test_more_than_one_form_for_one_person(client, db_session):
    c = Company(client, db_session, "CA")
    who = c.hire("Zoe", 120000, works="CA")
    for code in ("D", "E", "G", "S"):
        c.benefit(f"B{code}", who, 100, w2_box12_employee=code)
    c.benefit("BDD", who, 0, 300, w2_box12_employer="DD")
    for month, state in ((1, "CA"), (2, "OR"), (3, "ID"), (4, "NV")):
        c.run(month, {"employee_id": who, "work_state": state})
    w = payroll.w2(db_session, YEAR, who, CALM)
    codes = {(row.part, row.line): row.value for row in w.lines if row.line.endswith(".code")}
    assert codes == {("", "12a.code"): "D", ("", "12b.code"): "E", ("", "12c.code"): "G", ("", "12d.code"): "S", ("Form 2 of 2", "12a.code"): "DD"}
    assert [(row.part, row.value) for row in w.lines if row.line == "15.state"] == [("CA", "CA"), ("ID", "ID"), ("Form 2 of 2, OR", "OR")]
    f = payroll.w3(db_session, YEAR, CALM)
    exact(f, "c", "2")
    assert ("c", "1") in [(line, app) for line, app, _why in f.differs]
    exact(f, "15.state", "X")
    assert f.get("15.id").state == "blank"
    exact(f, "12a", D(4 * 4 * 100))
    exact(f, "16", D(3 * (10000 - 400)))


def test_state_tax_of_the_state_somebody_lives_in(client, db_session):
    """Pennsylvania and New Jersey agree that the tax goes where one lives."""
    c = Company(client, db_session, "PA")
    joe, pam = c.hire("Joe", 60000, works="PA", residence_state="NJ"), c.hire("Pam", 60000, works="PA")
    c.run(1, joe, pam)
    w = payroll.w2(db_session, YEAR, joe, CALM)
    exact(w, "15.state", "NJ")
    exact(w, "16", D(5000))
    assert w.get("15.id").about == "state:NJ"
    assert ("15.state", "PA") in [(line, app) for line, app, _why in w.differs]
    assert "15.state" not in [line for line, *_ in payroll.w2(db_session, YEAR, pam, CALM).differs]
    exact(payroll.w3(db_session, YEAR, CALM), "15.state", "X")
    assert {q.about for q in payroll.questions(db_session, YEAR, CALM) if q.key == "state_id"} == {"state:NJ", "state:PA"}
    exact(payroll.form_940(db_session, YEAR, CALM), "1a", "PA")  # unemployment tax stays where the work is


def test_what_is_missing_for_a_w2(client, db_session):
    c = Company(client, db_session)
    bare = c.hire("Bea", 24000)
    full = c.hire("Ann", 24000, ssn="219-09-9999", address1="7 Fake Ave", city="Waco", state="TX", zip="76701")
    c.run(1, bare, full)
    people = {p["employee_id"]: p for p in payroll.w2_people(db_session, YEAR)}
    assert people[full]["missing"] == [] and people[full]["has_full_ssn"] and people[full]["last4"] == "9999"
    assert len(people[bare]["missing"]) == 2
    everything = json.dumps([payroll.w2(db_session, YEAR, full, CALM).plain(), payroll.w3(db_session, YEAR, CALM).plain(), list(people.values())])
    assert "219-09" not in everything and "219099" not in everything


def test_health_cover_of_an_s_corporation_owner(client, db_session):
    c = Company(client, db_session, entity_type="s_corp")
    who = c.hire("Own", 60000, scorp_shareholder=True)
    c.run(1, who)
    assert any("S corporation" in words for words in levels(payroll.w2(db_session, YEAR, who, CALM), "warn"))
    cover = c.item("Health cover", non_cash=True, subject_ss=False, subject_medicare=False, subject_futa=False, subject_suta=False)
    c.run(2, {"employee_id": who, "earnings": [{"earnings_type_id": cover, "amount": 700}]})
    w = payroll.w2(db_session, YEAR, who, CALM)
    exact(w, "1", D(10700))
    exact(w, "3", D(10000))
    assert not any("S corporation" in words for words in levels(w, "warn"))
    n = payroll.form_940(db_session, YEAR, CALM)
    assert (n.value("3"), n.value("4"), n.value("5"), n.value("7")) == (D(10700), D(700), D(3000), D(7000))


def test_retirement_plan_without_an_own_deduction(five):
    answers = {k: v for k, v in CALM.items() if k[1] != "retirement_plan"}
    asked = next(q for q in payroll.questions(five.db, YEAR, answers) if q.key == "retirement_plan")
    assert f"employee:{five.ann}" not in dict(asked.choices) and "Ann" in asked.help
    assert payroll.w2(five.db, YEAR, five.nev, answers).get("13.2").state == "ask"
    exact(payroll.w2(five.db, YEAR, five.nev, {**answers, ("company", "retirement_plan"): [f"employee:{five.nev}"]}), "13.2", "X")


# -- the questions and the shapes -----------------------------------------------------------------------


def every_form(db, answers):
    out = [payroll.form_941(db, YEAR, n, answers) for n in (1, 2, 3, 4)]
    out += [payroll.form_940(db, YEAR, answers), payroll.w3(db, YEAR, answers)]
    return out + [payroll.w2(db, YEAR, p["employee_id"], answers) for p in payroll.w2_people(db, YEAR)]


@pytest.mark.parametrize("company", ["five", "cafe", "shop", "officers"])
def test_every_open_line_has_its_question(company, request):
    """And once all are answered, only what no question can settle is open."""
    c = request.getfixturevalue(company)
    answers = {}
    for _round in range(4):
        asked = {(q.about, q.key): q for q in payroll.questions(c.db, YEAR, answers)}
        for form in every_form(c.db, answers):
            for row in form.lines:
                assert row.key is None or (row.about, row.key) in asked, row
                assert row.state != "proposal" or row.note, row
        for where, q in asked.items():
            assert q.kind in ("yesno", "choice", "money", "text", "many") and q.needed_for, q
            answers.setdefault(where, q.suggested or {"yesno": "no" if q.key == "sick_pay" else "yes", "choice": q.choices and q.choices[0][0], "money": "0", "text": "77", "many": q.choices and [q.choices[0][0]]}[q.kind])
    left = {row.line for form in every_form(c.db, answers) for row in form.lines if row.state in ("ask", "proposal")}
    left = {line for line in left if not line.startswith("14a.")}  # the state's insurance: the state decides, nobody is asked
    assert left <= {"a", "contact", "phone", "email", "f.address1", "f.city", "f.state", "f.zip"}, left


def test_unanswered_is_not_answered(five):
    """"I don't know" leaves a line open like no answer at all."""
    f = payroll.form_940(five.db, YEAR, {**CALM, ("company", "exempt_wages"): "unknown", ("company", "sut_paid_on_time"): ""})
    assert f.get("9").state == f.get("10").state == "ask"


def test_answers_as_people_type_them():
    a = Answers({("company", "x"): "$1,234.5", ("company", "y"): "abc", ("company", "z"): "-4", ("company", "n"): "NaN"})
    assert a.money("x") == D("1234.50")
    assert a.money("y") is a.money("z") is a.money("n") is a.money("missing") is None
    assert [state_code(x) for x in ("California", "ca", " Nevada ", "", None, "Bavaria")] == ["CA", "CA", "NV", "", "", "BAVARIA"]


def test_shapes(five):
    f = payroll.form_941(five.db, YEAR, 1, CALM).plain()
    assert json.loads(json.dumps(f)) == f
    two = next(row for row in f["lines"] if row["line"] == "2")
    assert two["value"] == "110651.37" and two["state"] == "exact"
    assert f["days"][0][0] == "2026-01-31" and "." in f["days"][0][1]
    for state, value in (("ask", D(1)), ("blank", "x"), ("exact", None), ("proposal", None), ("sure", D(1))):
        with pytest.raises(ValueError):
            Line("1", "x", value, state)


def test_nothing_is_written(five):
    before = five.db.execute(text("SELECT count(*) FROM audit_log")).scalar()
    every_form(five.db, CALM)
    payroll.questions(five.db, YEAR, CALM)
    assert not five.db.dirty and not five.db.new
    assert five.db.execute(text("SELECT count(*) FROM audit_log")).scalar() == before


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_made_up_year_worked_out_a_second_way(client, db_session, seed):
    """Pay, tips and deductions by chance. The limits are taken here from the
    year's running totals at the end of each quarter, not paycheck by paycheck."""
    dice = random.Random(seed)
    c = Company(client, db_session, "NV")
    tips, bonus, cover = c.item("Tips", non_cash=True), c.item("Bonus"), c.item("Cover", non_cash=True, subject_ss=False, subject_medicare=False, subject_futa=False, subject_suta=False)
    people = [c.hire(f"P{n}", 12000, works=dice.choice(["CA", "NV", "OR"])) for n in range(4)]
    health = {who: D(dice.randrange(0, 9000)) / 100 for who in people}
    for n, (who, amount) in enumerate(health.items()):
        if amount:
            c.benefit(f"H{n}", who, float(amount), reduces_fica=True)
    top = {who: dice.choice([900, 5000, 30000]) for who in people}
    rows = []  # (month, who, cash, tips, cover, state)
    for month in range(1, 13):
        stubs = []
        for who in people:
            if dice.random() < 0.15:
                continue
            cash, tip, extra = (D(dice.randrange(low, high)) / 100 for low, high in ((top[who] * 60, top[who] * 100), (1, 90000), (1, 40000)))
            state = dice.choice(["CA", "NV", "OR"])
            stubs.append({"employee_id": who, "gross_override": float(cash), "work_state": state, "earnings": [{"earnings_type_id": tips, "amount": float(tip)}, {"earnings_type_id": bonus, "amount": 10}, {"earnings_type_id": cover, "amount": float(extra)}]})
            rows.append((month, who, cash + 10, tip, extra, state))
        if stubs:
            c.run(month, *stubs)
    answers = {**CALM, ("company", "tip_items"): [str(tips)], ("company", "deposit_schedule"): "monthly"}

    def total(until, who, what):
        return sum((what(r) for r in rows if r[1] == who and r[0] <= until), D(0))

    def grown(quarter, what, low=D(0), high=None):
        """What each person's running total grew by, between two limits."""
        out = D(0)
        for who in people:
            ends = [total(until, who, what) for until in (3 * quarter - 3, 3 * quarter)]
            kept = [max(low, x if high is None else min(x, D(high))) for x in ends]
            out += kept[1] - kept[0]
        return out

    def fica(r):
        return r[2] + r[3] - health[r[1]]

    line_2 = line_5ab = D(0)
    for quarter in (1, 2, 3, 4):
        f = payroll.form_941(db_session, YEAR, quarter, answers)
        months = range(3 * quarter - 2, 3 * quarter + 1)
        assert f.value("2") == sum((fica(r) + r[4] for r in rows if r[0] in months), D(0))
        assert (f.value("5a.1") or 0) + (f.value("5b.1") or 0) == grown(quarter, fica, high=184500)
        assert (f.value("5c.1") or 0) == grown(quarter, fica)
        assert (f.value("5d.1") or 0) == grown(quarter, fica, low=D(200000))
        assert abs(f.value("12") - c.paid(TAXES, months)) <= D("0.10")
        assert not levels(f, "stop"), f.checks
        line_2, line_5ab = line_2 + f.value("2"), line_5ab + (f.value("5a.1") or 0) + (f.value("5b.1") or 0)
        if f.get("16.2").value:
            assert sum(f.value(f"16.month{n}") or 0 for n in (1, 2, 3)) == f.value("12")

    n = payroll.form_940(db_session, YEAR, answers)
    everything = sum((r[2] + r[3] + r[4] for r in rows), D(0))
    exempt = sum((health[r[1]] + r[4] for r in rows), D(0))
    taxed = sum((min(total(12, who, fica), D(7000)) for who in people), D(0))
    california = D(0)
    for who in people:
        before = D(0)
        for r in (r for r in rows if r[1] == who):
            if r[5] == "CA":
                california += min(before + fica(r), D(7000)) - min(before, D(7000))
            before += fica(r)
    assert (n.value("3"), n.value("4"), n.value("7")) == (everything, exempt, taxed)
    assert n.value("8") == money(taxed * D("0.006"))
    assert (n.value("CA.wages") or 0, n.value("11") or 0) == (california, money(california * D("0.015")))
    assert n.value("12") == n.value("8") + (n.value("11") or 0)
    if n.value("17"):
        assert sum(n.value(x) or 0 for x in ("16a", "16b", "16c", "16d")) == n.value("12")

    w3 = payroll.w3(db_session, YEAR, answers)
    assert len(levels(w3, "ok")) == 4 and not levels(w3, "stop")
    assert w3.value("1") == line_2 and w3.value("3") + (w3.value("7") or 0) == line_5ab
    assert w3.value("16") == sum((fica(r) + r[4] for r in rows if r[5] != "NV"), D(0))


def test_the_name_in_settings_is_the_trade_name_when_the_person_says_so(client, db_session):
    co = Company(client, db_session)
    co.run(1, co.hire("Ann", 60000))
    said = {**CALM, ("company", "legal_name_ok"): "Ann Example"}

    def trade(**more):
        form = payroll.form_941(db_session, YEAR, 1, said | {("company", k): v for k, v in more.items()})
        return form.value("Name"), form.value("Trade name"), form.get("Trade name").state

    asked = [q for q in payroll.questions(db_session, YEAR, said) if q.key == "trade_name"]
    assert [q.text for q in asked] == ["Do you do business as Example Co?"] and [v for v, _ in asked[0].choices] == ["yes", "none"]
    assert trade() == ("Ann Example", "Example Co", "proposal")
    assert trade(trade_name="yes") == ("Ann Example", "Example Co", "exact")
    assert trade(trade_name="none") == ("Ann Example", None, "blank")
    # the name in Settings is the legal one: there is nothing to ask
    assert not [q for q in payroll.questions(db_session, YEAR, CALM) if q.key == "trade_name"]


def test_what_the_state_took_for_insurance_is_in_box_14a(client, db_session):
    """California takes disability insurance from the pay. Nobody else says it
    on the W-2, so it is there with its name and the sum of the paychecks."""
    c = Company(client, db_session, state="CA")
    who, other = c.hire("Sam", yearly=60000, works="CA"), c.hire("Ora", yearly=48000, works="OR")
    for month in (1, 2, 3):
        c.run(month, who, other)
    for person, names in ((who, ["CA SDI"]), (other, ["OR Paid Leave", "OR statewide transit tax"])):
        form = payroll.w2(db_session, YEAR, person, CALM)
        rows = [ln for ln in form.lines if ln.line.startswith("14a")]
        assert [ln.label for ln in rows] == [f"Other: {n}" for n in names]
        assert {ln.state for ln in rows} == {"proposal"} and "Many states want it here" in rows[0].note
        taken = db_session.execute(text("SELECT SUM(state_other_employee) FROM pay_stubs WHERE employee_id = :i"), {"i": person}).scalar()
        assert sum(ln.value for ln in rows) == money(taken) > 0


def test_box_14a_when_the_paychecks_do_not_say_it_line_by_line_and_from_the_old_payroll(client, db_session):
    c = Company(client, db_session, state="CA")
    who = c.hire("Sam", yearly=60000, works="CA")
    c.opening(who, "2026-03-31", full_quarter(1, 15000, states=[{"state": "CA", "wages": 15000, "withholding": 500, "other_employee": 195}]))
    c.run(4, who)
    stub = db_session.query(PayStub).one()
    stub.detail_json = "{}"
    db_session.commit()
    rows = {ln.label: ln.value for ln in payroll.w2(db_session, YEAR, who, CALM).lines if ln.line.startswith("14a")}
    assert rows == {"Other: CA insurance and leave": money(stub.state_other_employee), "Other: CA insurance and leave, old payroll": D("195.00")}
    c.opening(who := c.hire("Ora", yearly=60000, works="CA"), "2026-03-31", full_quarter(1, 15000, states=[{"state": "CA", "wages": 15000, "withholding": 500}]))
    c.run(5, who)
    assert "What your old payroll took for it is not in this sum." in payroll.w2(db_session, YEAR, who, CALM).get("14a.CA SDI").note


def test_a_local_tax_without_a_place_is_asked_for_and_not_called_none(client, db_session):
    c = Company(client, db_session)
    who = c.hire("Kim", yearly=60000, works="KY", local_tax_rate="2.0")
    c.run(1, who)
    form = payroll.w2(db_session, YEAR, who, CALM)
    assert (form.get("19").value, form.get("19").state) == (D("100.00"), "proposal")
    assert form.get("18").state == form.get("20").state == "ask"
    assert form.get("14a").state == "blank"  # Kentucky takes nothing else
    total = payroll.w3(db_session, YEAR, CALM)
    assert total.value("19") == D("100.00") and total.get("18").state == "ask"


# -- nothing is sure that the books do not say -------------------------------------


def test_an_old_payroll_without_the_state_leaves_box_17_open(client, db_session):
    c = Company(client, db_session, "CA")
    amy = c.hire("Amy", 60000, works="CA")
    c.opening(amy, "2026-06-30", full_quarter(1, 15000, 1800, futa=7000), full_quarter(2, 15000, 1800))
    for month in range(7, 13):
        c.run(month, amy)
    w, total = payroll.w2(db_session, YEAR, amy, CALM), payroll.w3(db_session, YEAR, CALM)
    exact(w, "1", D(60000))
    assert (w.value("16", "CA"), w.get("16", "CA").state) == (D(60000), "proposal")
    here = c.paid("s.state_tax")
    assert w.get("17", "CA").state == total.get("17").state == "ask" and f"${here:,.2f}" in w.get("17", "CA").note
    assert any("January to June" in words for words in levels(w, "stop"))
    assert any("no state wages" in words for words in payroll.notes(db_session, YEAR, CALM))

    # typed for one quarter only: the other one does not disappear
    state = {"states": [{"state": "CA", "wages": 15000, "withholding": 700}]}
    db_session.execute(text("DELETE FROM pay_stubs"))
    db_session.execute(text("DELETE FROM pay_runs"))
    c.opening(amy, "2026-06-30", full_quarter(1, 15000, 1800, futa=7000), full_quarter(2, 15000, 1800, **state))
    w = payroll.w2(db_session, YEAR, amy, CALM)
    assert (w.value("16", "CA"), w.get("16", "CA").state) == (D(30000), "proposal")
    assert w.get("17", "CA").state == "ask" and "January to March" in w.get("17", "CA").note
    c.opening(amy, "2026-06-30", full_quarter(1, 15000, 1800, futa=7000, **state), full_quarter(2, 15000, 1800, **state))
    w = payroll.w2(db_session, YEAR, amy, CALM)
    exact(w, "16", D(30000), "CA")
    exact(w, "17", D(1400), "CA")


@pytest.mark.parametrize("name, how, paid", [("Overtime", {}, {"amount": 300}), ("OT", {"calc_method": "flat", "flat_amount": 90}, {}), ("Overtime hours", {"calc_method": "hours_rate"}, {"hours": 10})])
def test_overtime_by_any_kind_of_pay_item_is_asked(client, db_session, name, how, paid):
    c = Company(client, db_session)
    amy, item = c.hire("Amy", hourly=20), c.item(name, **how)
    c.run(1, {"employee_id": amy, "hours": 173, "earnings": [{"earnings_type_id": item, **paid}]})
    w = payroll.w2(db_session, YEAR, amy, CALM)
    assert (w.value("12a.code"), w.get("12a.amount").state, w.get("12a.amount").key) == ("TT", "ask", "overtime_ok")
    assert [q.about for q in payroll.questions(db_session, YEAR, CALM) if q.key == "overtime_ok"] == [f"employee:{amy}"]


def test_benefits_without_a_letter_are_a_proposal(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.benefit("K1", amy, 250, name="401(k) deferral")
    c.benefit("H1", amy, 100, 50, name="Health savings account", reduces_fica=True)
    c.benefit("L1", amy, 0, 20, name="Group term life over 50,000", kind="benefit", category="posttax", reduces_federal=False, reduces_state=False, employer_taxable=True)
    c.benefit("M1", amy, 60, 200, name="Medical plan", reduces_fica=True)
    c.benefit("X1", amy, 10, 0, name="401(k) loan", kind="deduction", category="posttax", reduces_federal=False, reduces_state=False)
    for month in range(1, 13):
        c.run(month, amy)
    w = payroll.w2(db_session, YEAR, amy, CALM)
    found = [(w.value(f"12{x}.code"), w.value(f"12{x}.amount"), w.get(f"12{x}.amount").state) for x in "abc"]
    assert found == [("C", D(240), "proposal"), ("D", D(3000), "proposal"), ("W", D(1800), "proposal")] and w.get("12d.code") is None
    assert (w.value("13.2"), w.get("13.2").state) == ("X", "proposal")
    total = payroll.w3(db_session, YEAR, CALM).get("12a")
    assert (total.value, total.state) == (D(3000), "proposal")
    db_session.execute(text("UPDATE benefit_codes SET w2_box12_employee = 'D' WHERE code = 'K1'"))
    db_session.expire_all()
    exact(payroll.w3(db_session, YEAR, CALM), "12a", D(3000))


def test_what_an_old_payroll_deferred_is_in_box_12(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    plan = c.benefit("401K", amy, 250, name="401(k)", w2_box12_employee="D")
    quarters = full_quarter(1, 15000, 1500, pretax=750, futa=7000), full_quarter(2, 15000, 1500, pretax=750)
    c.opening(amy, "2026-06-30", *quarters)
    w = payroll.w2(db_session, YEAR, amy, CALM)  # before the first pay run here
    assert (w.value("12a.code"), w.value("12a.amount"), w.get("12a.amount").state) == ("D", D(1500), "proposal")
    for month in range(7, 13):
        c.run(month, amy)
    for row in (payroll.w2(db_session, YEAR, amy, CALM).get("12a.amount"), payroll.w3(db_session, YEAR, CALM).get("12a")):
        assert (row.value, row.state) == (D(3000), "proposal")
    db_session.execute(text(f"INSERT INTO payroll_opening_benefits (opening_id, benefit_code_id, employee_amount, employer_amount) SELECT id, {plan}, 1500, 0 FROM payroll_opening_balances"))
    db_session.expire_all()
    exact(payroll.w2(db_session, YEAR, amy, CALM), "12a.amount", D(3000))


def test_too_much_social_security_tax_is_no_rounding(client, db_session):
    c = Company(client, db_session)
    amy, ben = c.hire("Amy", 180000), c.hire("Ben", 60000)
    for month in range(1, 13):
        c.run(month, amy, ben)
    c.run(12, {"employee_id": amy, "gross_override": 30000, "supplemental": True})  # neither run counts the other
    f = payroll.form_941(db_session, YEAR, 4, CALM)
    assert f.get("7").state == "ask" and "$840.00 more" in f.get("7").note
    assert {f.get(n).state for n in ("10", "12")} == {"proposal"} and f.get("5a.1").state == "exact"
    assert len(levels(f, "stop")) == 1
    assert payroll.w2(db_session, YEAR, amy, CALM).get("4").state == payroll.w3(db_session, YEAR, CALM).get("4").state == "proposal"
    exact(payroll.w2(db_session, YEAR, ben, CALM), "4", D(3720))
    exact(payroll.form_941(db_session, YEAR, 2, CALM), "12", c.paid(TAXES, (4, 5, 6)))


def test_a_bonus_is_no_pay_period(client, db_session):
    c = Company(client, db_session)
    amy, ben, dan = c.hire("Amy", 60000), c.hire("Ben", 60000), c.hire("Dan", 60000)
    for month in range(1, 13):
        c.run(month, amy, *([ben] if month < 4 else []), *([dan] if month > 10 else []))

    def bonus(start, end, *who):
        stubs = [{"employee_id": i, "gross_override": 1000, "supplemental": True} for i in who]
        made = c._ok(client.post("/api/payroll", json={"period_start": start, "period_end": end, "pay_date": "2026-12-18", "run_type": "bonus", "stubs": stubs}))["id"]
        c._ok(client.post(f"/api/payroll/{made}/process"))

    bonus("2026-01-01", "2026-12-31", amy, ben, dan)
    for quarter, count in ((1, "2"), (2, "1"), (3, "1"), (4, "2")):
        exact(payroll.form_941(db_session, YEAR, quarter, CALM), "1", count)
    bonus("2026-12-01", "2026-12-31", ben)
    one = payroll.form_941(db_session, YEAR, 4, CALM).get("1")
    assert (one.value, one.state) == ("2", "proposal") and "Ben Example had only a bonus" in one.note


def test_100000_in_one_month_counts_from_then_on(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 120000)
    for day in (9, 16, 23, 30):
        c.run(1, {"employee_id": amy, "gross_override": 110000, "supplemental": True}, day=day)
    for month in range(4, 7):
        c.run(month, amy)
    monthly = {**CALM, ("company", "deposit_schedule"): "monthly"}
    for quarter in (1, 2):
        f = payroll.form_941(db_session, YEAR, quarter, monthly)
        exact(f, "16.3", "X")
        assert "January" in f.get("16.3").note and f.get("16.2").state == "blank" and f.get("B.total").value == f.value("12")
    assert any("next business day" in words for words in levels(payroll.form_941(db_session, YEAR, 1, monthly), "warn"))
    assert not any("next business day" in words for words in levels(payroll.form_941(db_session, YEAR, 2, monthly), "warn"))


@pytest.mark.parametrize("key", ["tip_items", "sick_pay"])
def test_an_open_question_leaves_no_figure_sure_that_it_can_change(client, db_session, key):
    c = Company(client, db_session)
    amy = c.hire("Amy", hourly=20)
    c.run(12, {"employee_id": amy, "hours": 173})
    open_ = {k: v for k, v in CALM.items() if k[1] != key}
    lines = [
        (payroll.form_941(db_session, YEAR, 4, open_), ("2", "5a.1", "5a.2", "5c.1", "5e", "6", "10", "12")),
        (payroll.w2(db_session, YEAR, amy, open_), ("1", "3", "5")),
        (payroll.w3(db_session, YEAR, open_), ("1", "3", "5")),
        (payroll.form_940(db_session, YEAR, open_), ("3", "7", "8", "12")),
    ]
    for form, names in lines:
        for name in names:
            assert (form.get(name).state, form.get(name).key) == ("proposal", key), (form.form, name)
    exact(payroll.form_941(db_session, YEAR, 4, open_), "3", c.paid("s.federal_tax"))
    exact(payroll.form_941(db_session, YEAR, 4, CALM), "2", D(3460))


def test_line_10_waits_for_whose_pay_was_free(client, db_session):
    c = Company(client, db_session)
    c.run(1, c.hire("Amy", 60000))
    ten = payroll.form_940(db_session, YEAR, {k: v for k, v in CALM.items() if k[1] != "exempt_wages"}).get("10")
    assert (ten.state, ten.key) == ("ask", "exempt_wages")


def test_an_old_payroll_without_social_security_wages(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.opening(amy, "2026-06-30", *({"quarter": n, "gross": 15000, "federal_tax": 1800, "net": 0} for n in (1, 2)))
    for month in range(7, 13):
        c.run(month, amy)
    f = payroll.form_941(db_session, YEAR, 1, CALM)
    exact(f, "2", D(15000))
    assert {f.get(n).state for n in ("4", "5a.1", "5a.2", "5c.1", "5c.2")} == {"ask"} and f.get("12").state == "proposal"
    w, total = payroll.w2(db_session, YEAR, amy, CALM), payroll.w3(db_session, YEAR, CALM)
    for form in (w, total):
        assert {form.get(n).state for n in ("3", "4", "5", "6")} == {"ask"}
    assert "$30,000.00" in w.get("3").note and levels(w, "stop")
    assert any("cannot be compared" in words for words in levels(total, "stop"))
    n = payroll.form_940(db_session, YEAR, CALM)
    assert {n.get(x).state for x in ("4", "5", "7", "8", "12")} == {"proposal"} and levels(n, "stop")
    assert f.value("16.1") == "X" and f.get("16.1").state == "proposal"  # under $2,500 only without them
    assert payroll.form_941(db_session, YEAR, 3, CALM).get("12").state == "exact"  # nothing is missing there
    # unless the pay comes near the wage base: then they decide what counts
    c.run(9, {"employee_id": amy, "gross_override": 140000, "supplemental": True})
    third = payroll.form_941(db_session, YEAR, 3, CALM)
    assert third.get("5a.1").state == "ask" and third.get("12").state == "proposal"


def test_a_pay_item_free_of_state_tax_alone(client, db_session):
    c = Company(client, db_session, "CA")
    amy, ben = c.hire("Amy", 60000, works="CA"), c.hire("Ben", 60000, works="CA")
    item = c.item("Officer pay", subject_suta=False)
    officer = {"employee_id": amy, "gross_override": 0, "earnings": [{"earnings_type_id": item, "amount": 5000}]}
    c.run(1, officer)
    c.run(2, officer)
    f = payroll.form_940(db_session, YEAR, CALM)
    assert (f.value("9"), f.get("9").state, f.get("11").state) == (D(378), "proposal", "blank")
    assert (f.value("12"), f.get("12").state) == (D(420), "proposal") and "Officer pay" in f.get("9").note
    c.run(3, ben)
    c.run(4, ben)
    f = payroll.form_940(db_session, YEAR, CALM)
    assert f.get("9").state == "blank" and (f.value("10"), f.get("10").state) == (D(378), "proposal")
    assert (f.value("CA.wages"), f.value("11"), f.get("11").state) == (D(7000), D(105), "proposal")


def test_the_quarter_before_that_the_books_do_not_have(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 90000)
    for month in (1, 2, 3, 7, 8, 9):
        c.run(month, amy)
    monthly = {**{k: v for k, v in CALM.items() if k[1] != "small_before"}, ("company", "deposit_schedule"): "monthly"}
    exact(payroll.form_941(db_session, YEAR, 3, monthly), "16.1", "X")  # nothing was due for the second quarter
    f = payroll.form_941(db_session, YEAR, 1, monthly)
    assert (f.get("16.1").state, f.get("16.1").key, f.get("16.2").state) == ("ask", "small_before", "proposal")
    for said in ({}, {("quarter:1", "small_before"): "yes"}):  # an answer can still be changed
        assert [q.about for q in payroll.questions(db_session, YEAR, {**monthly, **said}) if q.key == "small_before"] == ["quarter:1"]
    exact(payroll.form_941(db_session, YEAR, 1, {**monthly, ("quarter:1", "small_before"): "yes"}), "16.1", "X")
    exact(payroll.form_941(db_session, YEAR, 1, {**monthly, ("quarter:1", "small_before"): "no"}), "16.2", "X")
    c.run(12, {"employee_id": amy, "gross_override": 30000, "supplemental": True}, year=2025)  # enough by itself
    exact(payroll.form_941(db_session, YEAR, 1, monthly), "16.2", "X")


def test_the_health_cover_of_an_owner_is_a_fringe_benefit(client, db_session):
    c = Company(client, db_session)
    amy, free = c.hire("Amy", 60000, scorp_shareholder=True), dict(subject_ss=False, subject_medicare=False, subject_futa=False, subject_suta=False)
    cover = c.item("Owner cover", non_cash=True, shareholders_only=True, **free)
    c.run(1, {"employee_id": amy, "earnings": [{"earnings_type_id": cover, "amount": 500}]})
    f = payroll.form_940(db_session, YEAR, CALM)
    assert (f.get("4a").state, f.get("4e").state) == ("proposal", "blank")  # it does not say what for
    health = c.item("S corp health", non_cash=True, shareholders_only=True, **free)
    c.run(2, {"employee_id": amy, "earnings": [{"earnings_type_id": health, "amount": 500}]})
    f = payroll.form_940(db_session, YEAR, CALM)
    assert (f.get("4a").state, f.get("4e").state) == ("exact", "blank")
    assert not f.differs or {line for line, *_ in f.differs} <= {"8", "12"}
    c.run(2, {"employee_id": amy, "earnings": [{"earnings_type_id": c.item("Allowance", **free), "amount": 500}]})
    assert payroll.form_940(db_session, YEAR, CALM).get("4e").state == "proposal"


def test_while_the_year_runs_every_form_says_so(client, db_session, monkeypatch):
    monkeypatch.setattr(payroll, "_today", lambda: date(2026, 12, 28))
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.run(11, amy)
    c.run(12, amy, process=False)
    for form in (payroll.w2(db_session, YEAR, amy, CALM), payroll.w3(db_session, YEAR, CALM), payroll.form_940(db_session, YEAR, CALM), payroll.form_941(db_session, YEAR, 4, CALM)):
        words = " ".join(levels(form, "warn"))
        assert "is not over yet" in words and "December 31, 2026 is still a draft" in words, form.form
    assert "draft" not in " ".join(levels(payroll.form_941(db_session, YEAR, 3, CALM), "warn"))


# -- an opening balance that contradicts itself -----------------------------------------


OLD = dict(quarter=1, gross=15000, federal_tax=1500, pretax_deductions=600, ss_wages=15000, ss_tax=930, employer_ss_tax=930, medicare_wages=15000, medicare_tax="217.50", employer_medicare_tax="217.50", futa_wages=7000, net=0)
OLD_STATE = dict(state="CA", wages=14400, withholding=450, suta_wages=7000, other_employee=150)


def switched(client, db, without=(), state_without=()):
    """60,000 a year in California, 200 a month into a 401(k); the first
    quarter came from an old payroll, whose fields named here were left out."""
    c = Company(client, db, "CA")
    amy = c.hire("Amy", 60000, works="CA")
    plan = c.benefit("K401", amy, 200, w2_box12_employee="D", name="401(k)")
    row = {k: v for k, v in OLD.items() if k not in without} | {"states": [{k: v for k, v in OLD_STATE.items() if k not in state_without}]}
    c._ok(client.put(f"/api/employees/{amy}/opening-ytd", json={"year": YEAR, "as_of": "2026-03-31", "quarters": [row], "benefits": [{"benefit_code_id": plan, "employee_amount": 600}]}))
    for month in range(4, 13):
        c.run(month, amy)
    answers = {**CALM, ("quarter:1", "small_before"): "no"}
    return payroll.form_941(db, YEAR, 1, answers), payroll.w2(db, YEAR, amy, answers), payroll.form_940(db, YEAR, answers), payroll.w3(db, YEAR, answers), payroll.holes(payroll.Books(db, YEAR, answers))


def test_an_opening_balance_with_everything_is_sure(client, db_session):
    f, w, n, total, holes = switched(client, db_session)
    exact(f, "2", D(14400))
    exact(f, "3", D(1500))
    exact(f, "12", D(3795))
    exact(w, "1", D(57600))
    exact(w, "16", D(57600), "CA")
    exact(n, "3", D(60000))
    assert not holes and not levels(f, "stop") and not levels(w, "stop") and not levels(total, "stop")


@pytest.mark.parametrize("without", [("gross",), ("pretax_deductions",)])
def test_pay_that_cannot_be_right_is_no_figure(client, db_session, without):
    f, w, n, total, holes = switched(client, db_session, without)
    assert f.get("2").state == w.get("1").state == total.get("1").state == n.get("3").state == n.get("4").state == "ask"
    assert all(levels(form, "stop") for form in (f, w, n))
    assert any("Line 2 of the four Forms 941 and box 1 of the W-3 cannot be compared" in words for words in levels(total, "stop"))
    assert len(holes) == 1 and "January to March" in holes[0][1]
    exact(f, "5a.1", D(15000))  # what the old payroll did say stays
    exact(f, "12", D(3795))
    exact(n, "8", D(42))


def test_pay_without_income_tax_is_to_be_checked(client, db_session):
    f, w, _n, total, _holes = switched(client, db_session, ("federal_tax",))
    assert (f.value("3"), f.get("3").state) == (D(0), "proposal") and "no federal income tax for January to March. Please check it." in f.get("3").note
    assert {f.get(n).state for n in ("6", "10", "12", "16.1")} == {"proposal"} and "unless line 12" in f.get("16.month1").note
    assert w.get("2").state == total.get("2").state == "proposal"
    exact(f, "5e", D(2295))


def test_state_tax_without_state_wages(client, db_session):
    f, w, _n, total, holes = switched(client, db_session, state_without=("wages",))
    assert w.get("16", "CA").state == total.get("16").state == "ask" and any("Box 16" in words for words in levels(w, "stop"))
    assert [text for _i, text in holes] == ["Amy Example's opening balance has tax for CA and no CA wages for January to March."]
    exact(f, "2", D(14400))


def test_more_pay_than_medicare_wages_is_to_be_checked(client, db_session):
    """A health plan before tax was left out: the Medicare wages tell."""
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.opening(amy, "2026-03-31", full_quarter(1, 15000, 1500, futa=7000, fica=14400))
    row = payroll.w2(db_session, YEAR, amy, CALM).get("1")
    assert (row.value, row.state) == (D(15000), "proposal") and "more pay than Medicare wages" in row.note


def test_the_wage_base_counts_pay_into_a_retirement_plan(client, db_session):
    """204,000 a year with 1,700 a month in a 401(k). Box 1 is below 184,500,
    the social security wages are not: the last quarter has 31,500 of them."""
    c = Company(client, db_session)
    amy = c.hire("Amy", 204000)
    c.benefit("K401", amy, 1700, w2_box12_employee="D")
    c.opening(amy, "2026-03-31", {"quarter": 1, "gross": 51000, "pretax_deductions": 5100, "federal_tax": 9000, "futa_wages": 7000, "net": 0})
    for month in range(4, 13):
        c.run(month, amy)
    second, last = (payroll.form_941(db_session, YEAR, n, CALM) for n in (2, 4))
    exact(second, "12", c.paid(TAXES, (4, 5, 6)))  # nothing of it can be over the base yet
    assert last.get("5a.1").state == last.get("5a.2").state == "ask" and last.get("12").state == "proposal" and levels(last, "stop")
    exact(last, "2", D(45900))
    exact(last, "5c.1", D(51000))  # Medicare tax has no base


def test_what_an_old_payroll_leaves_open_is_no_sure_zero(client, db_session):
    c = Company(client, db_session)
    rich, other = c.hire("Rich", 264000), c.hire("Olga", 264000)
    c.opening(rich, "2026-03-31", {"quarter": 1, "gross": 66000, "federal_tax": 9000, "futa_wages": 7000, "net": 0})
    c.opening(other, "2026-03-31", full_quarter(1, 66000, 9000, futa=7000))
    for month in range(4, 13):
        c.run(month, rich, other)
    first, last = (payroll.form_941(db_session, YEAR, n, CALM) for n in (1, 4))
    assert last.get("5d.1").state == last.get("5d.2").state == "ask" and "64,000.00" in last.get("5d.1").note  # Olga's, and Rich has as much
    for line in ("5e", "12"):
        assert last.get(line).state == first.get(line).state == "proposal"
        assert last.get(line).note.startswith("May be too high or too low: Rich") and first.get(line).note.startswith("Too low: Rich")
    assert first.get("5d.1").state == "blank"  # nobody can have come to 200,000 by then


def test_the_sums_of_an_old_payroll_that_says_nothing_are_open(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.opening(amy, "2026-03-31", {"quarter": 1, "gross": 15000, "federal_tax": 1500, "net": 0})
    f = payroll.form_941(db_session, YEAR, 1, CALM)
    assert f.get("5a.1").state == f.get("5e").state == "ask" and f.get("5e").note.startswith("Too low") and f.get("5d.1").state == "blank"


def test_a_940_with_no_wages_from_the_old_payroll_is_open_and_not_empty(client, db_session):
    c = Company(client, db_session, "CA")
    amy = c.hire("Amy", 60000, works="CA")
    c.opening(amy, "2026-03-31", full_quarter(1, 15000, 900, states=[{"state": "CA", "wages": 15000, "withholding": 300}]))
    f = payroll.form_940(db_session, YEAR, CALM)
    assert {f.get(n).state for n in ("1a", "2", "7", "8", "9", "10", "11", "12", "13", "14", "15a", "17")} == {"ask"}
    assert "no pay that counts for this tax" in f.get("7").note
    exact(f, "3", D(15000))


def test_pay_into_a_retirement_plan_counts_for_unemployment_tax(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.opening(amy, "2026-03-31", full_quarter(1, 8000, 500, pretax=2000, futa=6000, fica=8000))
    f = payroll.form_940(db_session, YEAR, CALM)
    assert (f.value("7"), f.get("7").state, f.get("8").state) == (D(6000), "proposal", "proposal") and levels(f, "stop")
    assert not any("same either way" in (row.note or "") for row in f.lines)
    c.opening(amy, "2026-03-31", full_quarter(1, 8000, 500, pretax=2000, futa=7000, fica=8000))
    exact(payroll.form_940(db_session, YEAR, CALM), "7", D(7000))


# -- overtime by the week, and by any name ------------------------------------------------


class Hours(Company):
    def day(self, who, on, hours, how="approve", week=None):
        """Hours of one day, over eight as overtime, as California pays them."""
        body = {"employee_id": who, "date": on, "hours_regular": min(hours, 8), "hours_overtime": max(0, hours - 8)} if week is None else {"employee_id": who, "date": on, "hours_overtime": hours}
        made = self._ok(self.client.post("/api/time-entries", json=body))["id"]
        if how:
            self._ok(self.client.post(f"/api/time-entries/{made}/{how}", json={}))

    def period(self, who, start, end):
        made = self._ok(self.client.post("/api/payroll", json={"period_start": start, "period_end": end, "pay_date": end, "stubs": [{"employee_id": who, "use_time_entries": True}]}))["id"]
        self._ok(self.client.post(f"/api/payroll/{made}/process"))


def test_four_long_days_a_week_are_not_over_forty(client, db_session):
    """Days that change from week to week: 40 hours in each week from Monday
    to Sunday, and more in some seven days in a row."""
    c = Hours(client, db_session, "CA")
    who = c.hire("Rota", hourly=20, works="CA", pay_frequency="weekly")
    for n in (7, 9, 10, 11):
        c.day(who, f"2026-01-{n:02d}", 10)
    c.day(who, "2026-01-08", 10, how="reject")  # and never happened
    c.day(who, "2026-01-08", 10, how=None)  # nobody has approved it
    c.period(who, "2026-01-05", "2026-01-11")
    for n in (12, 13, 14, 16):
        c.day(who, f"2026-01-{n}", 10)
    c.period(who, "2026-01-12", "2026-01-18")
    row = payroll.overtime(db_session, YEAR, CALM)[0]
    assert row["amount"] == D(0) and "0.00 hours over 40 in a week among 16.00 hours" in row["unsure"][0] and "Monday to Sunday" in row["unsure"][1]
    # the day the week starts on changes the sum here, so it is asked
    asked = {q.key: q for q in payroll.questions(db_session, YEAR, CALM)}
    assert asked["week_start"].suggested == "Monday" and asked["week_start"].owner
    friday = {**CALM, ("company", "week_start"): "Friday"}  # January 9 to 15 are then one week, of 60 hours
    row = payroll.overtime(db_session, YEAR, friday)[0]
    assert row["amount"] == D(120) and not any("Monday to Sunday" in text for text in row["unsure"])


def test_a_week_that_two_paychecks_share_counts_once(client, db_session):
    c = Hours(client, db_session, "CA")
    who = c.hire("Semi", hourly=20, works="CA", pay_frequency="semi_monthly")
    for n, hours in ((6, 12), (7, 12), (12, 8), (13, 8), (14, 8), (15, 8)):
        c.day(who, f"2026-01-{n:02d}", hours)
    c.period(who, "2026-01-01", "2026-01-15")
    c.day(who, "2026-01-16", 8)
    c.day(who, "2026-01-17", 8, week="over forty")
    c.period(who, "2026-01-16", "2026-01-31")
    assert payroll.overtime(db_session, YEAR, CALM)[0]["amount"] == D(80)  # the Saturday, not the two long days


@pytest.mark.parametrize("name", ["Time & a half", "Time-and-a-half", "Holiday time-and-a-half", "Holiday time and a half", "OT1.5 pay", "O.T.", "OT2", "Time and 1/2", "1.5x", "Dbl time", "Extra hours at 1.5"])
def test_overtime_by_its_other_names(client, db_session, name):
    c = Company(client, db_session)
    amy, item = c.hire("Amy", hourly=20), c.item(name)
    c.run(1, {"employee_id": amy, "hours": 160, "earnings": [{"earnings_type_id": item, "amount": 150}]})
    assert payroll.w2(db_session, YEAR, amy, CALM).get("12a.amount").key == "overtime_ok"


def test_a_pay_item_nobody_understands_is_asked_about_once(client, db_session):
    c = Company(client, db_session)
    amy, ben, boss = c.hire("Amy", hourly=20), c.hire("Ben", hourly=20), c.hire("Bea", 90000)
    storm, bonus = c.item("Storm work", calc_method="hours_multiplier", multiplier=1.5), c.item("Bonus")
    c.run(1, {"employee_id": amy, "hours": 160, "earnings": [{"earnings_type_id": storm, "hours": 5}]}, {"employee_id": ben, "hours": 160, "earnings": [{"earnings_type_id": bonus, "amount": 90}]}, boss)
    asked = [q for q in payroll.questions(db_session, YEAR, CALM) if q.key == "overtime_items"]
    assert [v for v, _ in asked[0].choices] == ["none", str(storm)] and asked[0].owner and len(asked) == 1
    row = payroll.w2(db_session, YEAR, amy, CALM).get("12a.amount")
    assert (row.state, row.key) == ("ask", "overtime_items") or row.key == "overtime_ok" and row.value is None  # never a zero
    assert payroll.w2(db_session, YEAR, ben, CALM).get("12a").state == "blank"
    said = {**CALM, ("company", "overtime_items"): [str(storm)]}
    assert payroll.w2(db_session, YEAR, amy, said).value("12a.amount") == D(50)
    none = {**CALM, ("company", "overtime_items"): ["none"]}
    assert payroll.w2(db_session, YEAR, amy, none).get("12a").state == "blank" and not payroll.overtime(db_session, YEAR, none)


# -- box 12 by name ------------------------------------------------------------------------


def after_tax(c, who, code, name):
    return c.benefit(code, who, 150, name=name, kind="deduction", category="posttax", reduces_federal=False, reduces_state=False)


def test_an_ira_of_the_employees_own_is_not_in_box_12(client, db_session):
    c = Company(client, db_session, "CA")
    amy, ben = c.hire("Amy", 60000, works="CA"), c.hire("Ben", 60000, works="CA")
    for n, name in enumerate(("CalSavers Roth IRA", "OregonSaves", "Illinois Secure Choice Roth")):
        after_tax(c, amy, f"I{n}", name)
    mine = after_tax(c, ben, "R4", "Roth account")
    c.run(1, amy, ben)
    w = payroll.w2(db_session, YEAR, amy, CALM)
    assert w.get("12a").state == w.get("13.2").state == "blank"
    assert not [q for q in payroll.questions(db_session, YEAR, CALM) if q.key.startswith("box12") and not q.key.endswith(f":{mine}")]
    # a Roth without a word about the plan is a question, and "none" is an answer to it
    row = payroll.w2(db_session, YEAR, ben, CALM).get("12a.amount")
    assert (row.value, row.state, row.key) == (D(150), "proposal", f"box12:{mine}")
    q = next(q for q in payroll.questions(db_session, YEAR, CALM) if q.key == f"box12:{mine}")
    assert q.suggested == "AA" and q.choices[-1][0] == "none"
    for value, box, plan in (("none", "blank", "blank"), ("AA", "exact", "exact")):
        said = {**CALM, ("company", q.key): value}
        w = payroll.w2(db_session, YEAR, ben, said)
        assert ((w.get("12a.amount") or w.get("12a")).state, w.get("13.2").state) == (box, plan)
    exact(payroll.w3(db_session, YEAR, {**CALM, ("company", q.key): "AA"}), "12a", D(150))


@pytest.mark.parametrize("name, category, letter", [("SIMPLE IRA", "pretax", "S"), ("Roth SIMPLE IRA", "posttax", "S"), ("SIMPLE 401(k)", "pretax", "D"), ("Roth 401(k)", "posttax", "AA"), ("Roth 403(b)", "posttax", "BB"), ("Roth IRA", "posttax", None)])
def test_the_letter_of_a_name(name, category, letter):
    from types import SimpleNamespace

    from app.edition.tax.payroll_books import _letter

    pre = category == "pretax"
    assert _letter(SimpleNamespace(code="X", name=name, category=category, reduces_federal=pre, reduces_fica=False, employer_taxable=False), True) == letter


# -- $100,000 ---------------------------------------------------------------------------------


def test_the_100000_of_a_semiweekly_depositor_come_within_a_few_days(client, db_session):
    """Pub. 15 (2026), section 11: $95,000 on a Tuesday and $10,000 on the
    Wednesday are two periods. For who pays once a month they are one."""
    c = Company(client, db_session)
    amy = c.hire("Amy", 120000)
    for day in (16, 30):
        c.run(1, {"employee_id": amy, "gross_override": 200000, "supplemental": True}, day=day)

    def of(schedule):
        return payroll.form_941(db_session, YEAR, 1, {**CALM, **({("company", "deposit_schedule"): schedule} if schedule else {})})

    f = of("semiweekly")
    assert 50000 < min(tax for _day, tax in f.days) and max(tax for _day, tax in f.days) < 100000 < f.value("12")
    exact(f, "16.3", "X")
    assert f.get("16.3").note is None and not any("next business day" in words for words in levels(f, "warn"))
    f = of("monthly")
    exact(f, "16.3", "X")
    assert "January 30, 2026" in f.get("16.3").note and any("It had to be paid the next business day." in words for words in levels(f, "warn"))
    assert any("if you send the tax once a month" in words for words in levels(of(None), "warn"))
    c.run(2, {"employee_id": amy, "gross_override": 450000, "supplemental": True}, day=4)
    assert any("By February 4, 2026" in words for words in levels(of("semiweekly"), "warn"))


def test_the_old_payrolls_tax_of_the_month_counts_too(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 120000)
    c.opening(amy, "2026-03-15", full_quarter(1, 184500, 60000, futa=7000))
    c.run(3, {"employee_id": amy, "gross_override": 150000, "supplemental": True})
    old = 60000 + 2 * (D("11439.00") + D("2675.25"))
    monthly = {**CALM, ("company", "deposit_schedule"): "monthly", ("month:1", "old_payroll_tax"): "10000", ("month:2", "old_payroll_tax"): "10000", ("month:3", "old_payroll_tax"): str(old - 20000)}
    f = payroll.form_941(db_session, YEAR, 1, monthly)
    assert c.paid(TAXES) < 100000 < c.paid(TAXES) + old - 20000
    exact(f, "16.3", "X")
    assert f.get("16.2").state == "blank" and "In March the tax, with that of your old payroll" in f.get("16.3").note and any("In March" in words for words in levels(f, "warn"))
    c.run(4, {"employee_id": amy, "gross_override": 20000, "supplemental": True})
    exact(payroll.form_941(db_session, YEAR, 2, monthly), "16.3", "X")  # and from then on
    calm = {**monthly, ("month:1", "old_payroll_tax"): str(old - 20000), ("month:3", "old_payroll_tax"): "10000"}
    exact(payroll.form_941(db_session, YEAR, 1, calm), "16.2", "X")


# -- a year that is not all in the books --------------------------------------------------

AWAY = ("company", "paid_elsewhere")
OPEN_YEAR = {k: v for k, v in CALM.items() if k != AWAY}


def asked_away(db, answers=OPEN_YEAR):
    return next((q for q in payroll.questions(db, YEAR, answers) if q.key == AWAY[1]), None)


def forms(db, who, answers):
    """The four 941s, the W-2, the W-3 and the 940."""
    return [payroll.form_941(db, YEAR, n, answers) for n in (1, 2, 3, 4)], payroll.w2(db, YEAR, who, answers), payroll.w3(db, YEAR, answers), payroll.form_940(db, YEAR, answers)


def sure(form) -> set:
    """The amounts that the form has as certain."""
    return {ln.line for ln in form.lines if ln.state == "exact" and isinstance(ln.value, D)}


def test_a_switch_during_the_year_is_asked_about_once(client, db_session):
    """Both have worked here since 2023, and the first payday in the app is
    September 30: eight months are missing, and nothing else says so."""
    c = Company(client, db_session)
    pat, kim = c.hire("Pat", 60000, hire_date="2023-05-01"), c.hire("Kim", 48000, hire_date="2023-05-01")
    for month in (9, 10, 11, 12):
        c.run(month, pat, kim)
    q = asked_away(db_session)
    assert q.text == "Who was already paid in 2026 before September 30, 2026, by another payroll program or by hand?" and q.owner and q.kind == "many"
    assert [v for v, _ in q.choices] == ["none", f"employee:{kim}", f"employee:{pat}", "other"] and sorted(q.suggested) == [f"employee:{pat}", f"employee:{kim}"]
    quarters, w, total, year = forms(db_session, pat, OPEN_YEAR)
    assert not sure(w) and not sure(total) and not sure(year) and not any(sure(f) for f in quarters[:3])
    assert (w.value("1"), w.get("1").state, w.get("1").key) == (D(20000), "proposal", AWAY[1]) and "from January 1 to August 31" in w.get("1").note
    for f in quarters[:2]:  # never an exact zero to file
        assert (f.value("2"), f.get("2").state, f.get("12").state, f.get("16.1").state, f.get("1").state) == (D(0), "proposal", "proposal", "proposal", "proposal")
        assert not any("with zeros" in words for _level, words in f.checks)
    exact(quarters[3], "2", D(27000))  # October to December are all here
    assert quarters[3].get("5a.1").state == "proposal" and "yearly limits" in quarters[3].get("5a.1").note
    assert not payroll.holes(payroll.Books(db_session, YEAR, OPEN_YEAR))

    named = {**OPEN_YEAR, AWAY: [f"employee:{kim}"]}
    quarters, w, total, _year = forms(db_session, kim, named)
    assert not sure(w) and not sure(total) and not any(sure(f) for f in quarters[:3]) and levels(w, "stop")[0].startswith("Pay from January 1 to August 31 is not on this W-2.")
    exact(payroll.w2(db_session, YEAR, pat, named), "1", D(20000))
    assert [i for i, _text in payroll.holes(payroll.Books(db_session, YEAR, named))] == [kim]
    # once the old payroll's pay is entered, that is settled
    c.opening(kim, "2026-08-31", *(full_quarter(n, gross, 1000, futa=7000 if n == 1 else 0) for n, gross in ((1, 12000), (2, 12000), (3, 8000))))
    quarters, w, total, _year = forms(db_session, kim, named)
    exact(w, "1", D(48000))
    exact(total, "1", D(68000))
    exact(quarters[2], "2", D(17000))
    assert not payroll.holes(payroll.Books(db_session, YEAR, named))

    quarters, w, total, year = forms(db_session, pat, {**OPEN_YEAR, AWAY: ["none"]})
    exact(w, "1", D(20000))
    exact(year, "3", D(68000))
    assert quarters[0].get("2").state == "exact"  # Kim's old payroll had pay then


def test_a_quarter_before_the_first_pay_is_never_a_sure_zero(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000, hire_date="2026-07-01")
    for month in range(7, 13):
        c.run(month, amy)
    assert asked_away(db_session) is None  # hired for the first pay period: nothing to ask
    quarters, w, total, _year = forms(db_session, amy, OPEN_YEAR)
    exact(w, "1", D(30000))
    exact(total, "1", D(30000))
    exact(quarters[2], "2", D(15000))
    for f in quarters[:2]:
        assert not sure(f) and (f.value("2"), f.get("2").state) == (D(0), "proposal") and "no pay before July 31, 2026" in f.get("2").note
        assert not any("with zeros" in words for _level, words in f.checks)


@pytest.mark.parametrize("day, asks", [(None, True), ("2026-07-01", False), ("2026-06-10", True), ("2026-12-01", True), ("the day of the entry", True)])
def test_a_hire_date_explains_only_the_first_pay_period(client, db_session, day, asks):
    """No date, one of a month before, one after the first payday, and the
    day that the app itself proposes on the form, explain nothing."""
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000, **({"hire_date": day} if day and day[0] == "2" else {}))
    if day and day[0] != "2":
        db_session.execute(text("UPDATE employees SET hire_date = '2026-07-02', created_at = '2026-07-02 15:00:00'"))
        db_session.commit()
    for month in range(7, 13):
        c.run(month, amy)
    assert (asked_away(db_session) is not None) == asks
    assert (payroll.w2(db_session, YEAR, amy, OPEN_YEAR).get("1").state == "exact") != asks


def test_whoever_comes_later_needs_a_hire_date(client, db_session):
    c = Company(client, db_session)
    amy, ben, cid = c.hire("Amy", 60000), c.hire("Ben", 48000, hire_date="2026-06-01"), c.hire("Cid", 36000)
    for month in range(1, 13):
        c.run(month, amy, *([ben] if month > 5 else []), *([cid] if month > 8 else []))
    q = asked_away(db_session)
    assert q.choices == [("none", "Nobody"), (f"employee:{ben}", "Ben Example, first paid here on June 30, 2026"), (f"employee:{cid}", "Cid Example, first paid here on September 30, 2026")]
    assert q.suggested is None and "before the first paycheck here" in q.text
    for who, state in ((amy, "exact"), (ben, "exact"), (cid, "proposal")):
        assert payroll.w2(db_session, YEAR, who, OPEN_YEAR).get("1").state == state
    # an answer holds for those who were on the list
    said = {**OPEN_YEAR, AWAY: ["none"], ("company", f"{AWAY[1]}@"): {"of": []}}
    assert asked_away(db_session, said).value is None and payroll.w2(db_session, YEAR, cid, said).get("1").state == "proposal"
    said[("company", f"{AWAY[1]}@")] = asked_away(db_session).beside
    assert asked_away(db_session, said).value == ["none"]
    exact(payroll.w2(db_session, YEAR, cid, said), "1", D(12000))
    db_session.execute(text("UPDATE pay_runs SET status = 'VOID' WHERE pay_date > '2026-10-31'"))  # nor was it about paydays that stop later
    db_session.commit()
    db_session.expire_all()
    assert asked_away(db_session, said).value is None and payroll.w2(db_session, YEAR, amy, said).get("1").state == "proposal"


@pytest.mark.parametrize("first, asks", [("2026-01-02", False), ("2026-01-09", True)])
def test_the_first_payday_of_the_year(client, db_session, first, asks):
    """Paid every week: before January 9 there was a payday on January 2."""
    c = Company(client, db_session)
    amy, day = c.hire("Amy", 52000, pay_frequency="weekly"), date.fromisoformat(first)
    while day.year == YEAR:
        made = c._ok(client.post("/api/payroll", json={"period_start": str(day - timedelta(11)), "period_end": str(day - timedelta(5)), "pay_date": str(day), "stubs": [{"employee_id": amy}]}))["id"]
        c._ok(client.post(f"/api/payroll/{made}/process"))
        day += timedelta(7)
    assert (asked_away(db_session) is not None) == asks


def test_paydays_that_stop_or_pause_are_asked_about(client, db_session):
    """The app was not used from April to June: who paid them then?"""
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    for month in (1, 2, 3, 7, 8, 9, 10, 11, 12):
        c.run(month, amy)
    q = asked_away(db_session)
    assert "There is no payday here from April 1 to June 30." in q.help and q.choices[1][0] == f"employee:{amy}"
    quarters, w, _total, _year = forms(db_session, amy, OPEN_YEAR)
    assert not sure(w) and not sure(quarters[1])
    exact(quarters[0], "12", c.paid(TAXES, (1, 2, 3)))
    exact(payroll.form_941(db_session, YEAR, 2, CALM), "2", D(0))  # nobody was paid: the zeros are right
    for month in (10, 11, 12):
        db_session.execute(text(f"UPDATE pay_runs SET status = 'VOID' WHERE pay_date LIKE '2026-{month}%'"))
    db_session.commit()
    db_session.expire_all()
    assert "from April 1 to June 30, and none from October 1 to December 31." in asked_away(db_session).help


def test_an_opening_balance_in_one_row(client, db_session):
    """The year to August 31 on one row stands under July to September."""
    c = Company(client, db_session)
    pat = c.hire("Pat", 60000)
    c.opening(pat, "2026-08-31", full_quarter(3, 40000, 4000, futa=7000))
    for month in (9, 10, 11, 12):
        c.run(month, pat)
    quarters, w, total, year = forms(db_session, pat, CALM)
    for f in quarters[:3]:
        assert not sure(f) and "nothing under January to June" in f.get("2").note and any("its own quarter" in words for words in levels(f, "stop"))
        assert not any("with zeros" in words for _level, words in f.checks)
    exact(quarters[3], "2", D(15000))
    exact(w, "1", D(60000))
    exact(total, "1", D(60000))
    exact(year, "7", D(7000))
    holes = payroll.holes(payroll.Books(db_session, YEAR, CALM))
    assert [i for i, _text in holes] == [pat] and "enter the hire date" in holes[0][1]
    # and it may as well be that the first half is not entered at all
    assert payroll.w2(db_session, YEAR, pat, OPEN_YEAR).get("1").state == "proposal" and asked_away(db_session).choices[1][0] == f"employee:{pat}"
    c._ok(client.put(f"/api/employees/{pat}", json={"hire_date": "2026-07-01"}))
    exact(payroll.form_941(db_session, YEAR, 3, CALM), "2", D(45000))
    assert not payroll.holes(payroll.Books(db_session, YEAR, CALM))


def test_with_an_old_payroll_somebody_may_be_missing(client, db_session):
    """Whoever had left before the switch is in no opening balance. His W-2
    is nobody else's: Amy's is certain, the sums of the company are not."""
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.opening(amy, "2026-06-30", full_quarter(1, 15000, 1500, futa=7000), full_quarter(2, 15000, 1500))
    for month in range(7, 13):
        c.run(month, amy)
    q = asked_away(db_session)
    assert q.text == "Who was paid in 2026 before July 31, 2026, and that pay is not in PraxeumBooks yet?" and [v for v, _ in q.choices] == ["none", "other"]
    for said, state in ((None, "proposal"), (["other"], "proposal"), (["none"], "exact")):
        answers = OPEN_YEAR | ({AWAY: said} if said else {})
        quarters, w, total, year = forms(db_session, amy, answers)
        exact(w, "1", D(60000))
        exact(quarters[2], "2", D(15000))
        assert {quarters[0].get("2").state, quarters[1].get("12").state, total.get("1").state, total.get("c").state, year.get("3").state} == {state}
        assert "blank" not in {total.get("17").state, total.get("12a").state} or state == "exact"  # nor is an empty box certain
    assert "somebody without any pay here" in payroll.form_941(db_session, YEAR, 1, {**OPEN_YEAR, AWAY: ["other"]}).get("2").note
    assert payroll.holes(payroll.Books(db_session, YEAR, {**OPEN_YEAR, AWAY: ["other"]}))[0][0] is None


def test_a_salary_that_is_not_paid_on_every_payday_is_asked_about(client, db_session):
    """The company pays on, and Kim has no paycheck here for a while: paid by
    hand, or not at all. The books cannot tell."""
    c = Company(client, db_session)
    pat, kim, joe = c.hire("Pat", 60000), c.hire("Kim", 48000), c.hire("Joe", hourly=20)
    for month in range(1, 13):
        c.run(month, pat, *([] if month in (4, 5, 6) else [kim]), *([] if month == 9 else [{"employee_id": joe, "hours": 80}]))  # a month off, by the hour, is ordinary
    q = asked_away(db_session)
    assert [v for v, _ in q.choices] == ["none", f"employee:{kim}"] and "Kim Example has no paycheck here from April 1 to June 30." in q.help
    states = lambda who, answers: [f.get("2").state for f in forms(db_session, who, answers)[0]] + [payroll.w2(db_session, YEAR, who, answers).get("1").state]  # noqa: E731
    assert states(pat, OPEN_YEAR) == ["exact", "proposal", "exact", "exact", "exact"] and states(kim, OPEN_YEAR)[-1] == "proposal"
    assert states(kim, OPEN_YEAR | {AWAY: ["none"]}) == ["exact"] * 5  # unpaid leave
    named = OPEN_YEAR | {AWAY: [f"employee:{kim}"]}
    assert states(kim, named) == ["exact", "proposal", "exact", "exact", "proposal"]
    # no opening balance can hold what was paid after the first paycheck here
    assert payroll.holes(payroll.Books(db_session, YEAR, named)) == [(kim, "Enter what Kim Example was paid elsewhere from April 1 to June 30: as pay runs.")]


def test_somebody_whose_pay_ends_has_left(client, db_session):
    c = Company(client, db_session)
    pat, kim = c.hire("Pat", 60000), c.hire("Kim", 48000)
    for month in range(1, 13):
        c.run(month, pat, *([kim] if month < 6 else []))
    assert asked_away(db_session) is None
    exact(payroll.w2(db_session, YEAR, kim, OPEN_YEAR), "1", D(20000))


def test_one_paycheck_for_eight_months(client, db_session):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    made = c._ok(client.post("/api/payroll", json={"period_start": "2026-01-01", "period_end": "2026-08-31", "pay_date": "2026-08-31", "stubs": [{"employee_id": amy, "gross_override": 40000}]}))["id"]
    c._ok(client.post(f"/api/payroll/{made}/process"))
    for month in (9, 10, 11, 12):
        c.run(month, amy)
    quarters, _w, _total, _year = forms(db_session, amy, CALM)
    assert not any(sure(f) for f in quarters[:3]) and "January 1, 2026 to August 31, 2026" in quarters[2].get("2").note
    exact(quarters[3], "2", D(15000))


def test_what_is_taken_off_the_wages_out_of_the_ordinary(client, db_session):
    """An IRA of the employee's own that was set up as taken before tax."""
    c = Company(client, db_session, "CA")
    amy = c.hire("Amy", 60000, works="CA")
    ira = c.benefit("IRA", amy, 200, name="Traditional IRA")
    c.run(11, amy)
    c.run(12, amy)
    key = f"box12:{ira}"
    for word, state in ((None, "proposal"), ("none", "proposal"), ("S", "exact")):
        said = CALM | ({("company", key): word} if word else {})
        f, w, total = payroll.form_941(db_session, YEAR, 4, said), payroll.w2(db_session, YEAR, amy, said), payroll.w3(db_session, YEAR, said)
        assert (w.value("1"), {w.get("1").state, w.get("16", "CA").state, total.get("1").state, f.get("2").state}) == (D(9600), {state})
        exact(w, "5", D(10000))
        if word is None:
            assert w.get("1").key == key
        if word == "none":
            assert "$400.00 for Traditional IRA was taken off these wages before income tax" in w.get("1").note and "check with your accountant" in levels(w, "stop")[0]


@pytest.mark.parametrize("name, fica, letter, state", [("401(k)", False, None, "exact"), ("Company savings", False, None, "proposal"), ("Company savings", False, "D", "exact"), ("Roth savings", False, "AA", "proposal"), ("Dental", True, None, "exact"), ("Dental", False, None, "proposal"), ("401(k)", True, "D", "proposal"), ("Retiree health", True, None, "exact")])
def test_only_two_kinds_of_deductions_are_ordinary(client, db_session, name, fica, letter, state):
    c = Company(client, db_session)
    amy = c.hire("Amy", 60000)
    c.benefit("X1", amy, 100, name=name, reduces_fica=fica, **({"w2_box12_employee": letter} if letter else {}))
    c.run(12, amy)
    w, f = payroll.w2(db_session, YEAR, amy, CALM), payroll.form_941(db_session, YEAR, 4, CALM)
    assert w.get("1").state == f.get("2").state == state
    assert w.get("5").state == f.get("5c.1").state == ("proposal" if fica and state == "proposal" else "exact")


def test_an_opening_quarter_with_medicare_wages_alone_has_its_tax_checked(client, db_session):
    f, w, *_ = switched(client, db_session, ("gross", "federal_tax"))
    assert f.get("3").state == f.get("12").state == w.get("2").state == "proposal" and "no federal income tax" in w.get("2").note
