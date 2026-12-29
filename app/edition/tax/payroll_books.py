"""What the year's payroll in the books says, one row per paycheck.

Only processed runs and opening balances, by pay date. An opening balance has
a quarter and no pay days. Upstream's own reading of a paycheck
(stub_taxable_wages) is used throughout; its forms are only compared with.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property

from app.edition.tax import facts
from app.edition.tax.elsewhere import Elsewhere, months_of
from app.edition.tax.shapes import money
from app.models.payroll import PayRun, PayRunStatus, PayRunType, PayStub
from app.models.time_entries import TimeEntry, TimeEntryStatus
from app.services import earnings_types, prevailing, settings_service
from app.services.local_tax import stub_total
from app.services.payroll_opening import openings_for_year
from app.services.payroll_service import (
    FUTA_WAGE_BASE,
    MEDICARE_ADDITIONAL_RATE,
    MEDICARE_ADDITIONAL_THRESHOLD,
    MEDICARE_RATE,
    SS_RATE,
    ss_wage_base,
    stub_taxable_wages,
)
from app.services.state_tax import list_states
from app.services.tax_forms import form_940 as upstream_940
from app.services.tax_forms import form_941 as upstream_941
from app.services.tax_forms import w2_w3
from app.services.w2_box12 import box12_opening_notes

ZERO = Decimal("0")
CHECKED_YEAR = facts.YEAR

HALF = Decimal("0.5")
_OVERTIME = re.compile(
    r"\bover[ -]?time\b|\bo[./]? ?t(?=\W|\d|$)|\bdouble\b|\bdbl\b|\b(double|half)[ -]?time\b|\btime[ -]*(and|&|\+|n)[ -]*((a|one)[ -]*)?(half|1/2|½)|"
    r"\b1[.,]5\b|\b1[.,]5 ?x|\bx ?1[.,]5|\b1½|\b1 1/2\b|\bextra hours?\b", re.I,
)  # fmt: skip
# Pay with a name that says what it is, and that it is no overtime.
_OTHER_PAY = re.compile(
    r"bonus|commission|\btips?\b|gratuit|holiday|vacation|\bpto\b|time off|sick|\bleave\b|jury|bereave|mileage|reimburs|allowance|stipend|per diem|\bcar\b|vehicle|phone|travel|meal|housing|moving|"
    r"health|insurance|severance|referral|award|\bgift|retro|back pay|advance|piece|salary|regular|training", re.I,
)  # fmt: skip
# States that pay overtime by the day too: such hours are not over 40 in a week by themselves.
_BY_THE_DAY = frozenset(("AK", "CA", "CO", "NV"))
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

NO_ANSWER = (None, "", "unknown", [])

# Wages there are not taxed as income: boxes 15 to 17 stay empty.
NO_INCOME_TAX = frozenset(("AK", "FL", "NV", "NH", "SD", "TN", "TX", "WA", "WY"))

# The pay of a family member and the taxes the law leaves out (Pub. 15 (2026)
# section 3): (social security and Medicare, federal unemployment tax).
FAMILY = {
    "no": (False, False),
    "child_under_18": (True, True),
    "child_18_20": (False, True),
    "child_birthday": (False, False),
    "spouse": (False, True),
    "parent": (False, True),
}


class YearNotChecked(ValueError):
    """The rules of this year were not checked: no figures for it."""


def d(value) -> Decimal:
    return Decimal(str(value or 0))


def spoken(day: date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _details(stub) -> dict:
    """The lines printed on the pay stub, by name."""
    try:
        lines = json.loads(stub.detail_json or "{}")
    except ValueError:
        return {}
    return lines if isinstance(lines, dict) else {}


def _taxed_by(stub) -> str:
    """The state whose income tax is on the paycheck: its lines name it."""
    named = [k[:2] for k in _details(stub) if re.fullmatch(r"[A-Z]{2} income tax", k)]
    return named[0] if len(named) == 1 else ""


def _tax(stub) -> Decimal:
    """What a paycheck owes the IRS on Form 941."""
    return d(stub.federal_tax) + d(stub.ss_tax) + d(stub.medicare_tax) + d(stub.employer_ss_tax) + d(stub.employer_medicare_tax)


def quarter_of(day: date) -> int:
    return (day.month - 1) // 3 + 1


def _deposit_period(day: date) -> tuple:
    """The days whose tax a semiweekly depositor sends together: Wednesday to
    Friday, Saturday to Tuesday, and never across the end of a quarter
    (Pub. 15 (2026), section 11)."""
    first = 2 if day.weekday() in (2, 3, 4) else 5
    return day - timedelta((day.weekday() - first) % 7), quarter_of(day)


def state_code(text) -> str:
    """ "California", "ca" and "CA" are CA; anything else as it was typed."""
    text = (text or "").strip()
    names = {s["name"].upper(): s["code"] for s in list_states()}
    return names.get(text.upper(), text.upper())


class Answers:
    def __init__(self, given: dict | None):
        self.given = given or {}

    def get(self, key: str, about: str = "company"):
        value = self.given.get((about, key))
        return None if value in NO_ANSWER else value

    def yes(self, key: str, about: str = "company") -> bool | None:
        value = self.get(key, about)
        if value is None:
            return None
        return str(value).strip().lower() in ("yes", "true", "1")

    def money(self, key: str, about: str = "company") -> Decimal | None:
        value = self.get(key, about)
        if value is None:
            return None
        try:
            amount = Decimal(str(value).replace(",", "").replace("$", "").strip())
        except ArithmeticError:
            return None
        return money(amount) if amount.is_finite() and amount >= 0 else None

    def many(self, key: str, about: str = "company") -> list[str] | None:
        """The boxes ticked; [] when the answer was "none of them"."""
        value = self.get(key, about)
        if value is None:
            return None
        picked = value if isinstance(value, (list, tuple)) else [value]
        return [str(v) for v in picked if str(v) != "none"]


@dataclass
class Pay:
    """One paycheck, or one quarter of an opening balance."""

    employee_id: int | None
    quarter: int
    day: date | None  # None: an opening balance
    until: date | None = None  # and the last day it covers
    stub: object = None
    income_wages: Decimal = ZERO  # W-2 box 1
    ss_wages: Decimal = ZERO  # up to the wage base, without tips
    ss_tips: Decimal = ZERO
    medicare_wages: Decimal = ZERO
    high_wages: Decimal = ZERO  # above $200,000
    tips: Decimal = ZERO
    income_tax: Decimal = ZERO
    employee_ss: Decimal = ZERO
    employee_medicare: Decimal = ZERO
    employer_fica: Decimal = ZERO
    # taken although the law leaves this person out
    wrongly_taken: Decimal = ZERO
    # an opening balance with pay, and no social security or Medicare wages
    unsaid: bool = False
    most: Decimal = ZERO  # what may count toward the wage base of it at the most

    @property
    def off(self) -> Decimal:
        """Social security and Medicare tax taken from the pay beyond the
        rates (below zero: too little)."""
        due = (self.ss_wages + self.ss_tips) * SS_RATE + self.medicare_wages * MEDICARE_RATE + self.high_wages * MEDICARE_ADDITIONAL_RATE
        return self.employee_ss + self.employee_medicare - due

    @property
    def tax(self) -> Decimal:
        """What this paycheck owes the IRS on Form 941."""
        return self.income_tax + self.employee_ss + self.employee_medicare + self.employer_fica


@dataclass
class Futa:
    """The year's federal unemployment figures."""

    total: Decimal = ZERO  # line 3
    exempt: Decimal = ZERO  # line 4
    gifts: Decimal = ZERO  # the part of both that the company paid into benefits
    kinds: dict = field(default_factory=dict)  # "4a" -> True when only a guess
    taxable: Decimal = ZERO  # line 7
    by_state: dict = field(default_factory=dict)  # taxable wages
    by_employee: dict = field(default_factory=dict)
    by_quarter: dict = field(default_factory=dict)
    states: set = field(default_factory=set)  # every state with pay
    paid: dict = field(default_factory=dict)  # everything paid, by quarter
    guessed: list = field(default_factory=list)  # sentences: why not exact
    unsaid: list = field(default_factory=list)  # and why the tax may be another one
    free: Decimal = ZERO  # the part of line 7 that the books have as free of state tax
    free_items: list = field(default_factory=list)  # the pay items it is of
    credit_state_guessed: list = field(default_factory=list)
    no_state: Decimal = ZERO

    def tick(self, benefit, code, cafeteria=False) -> None:
        box, guess = benefit_kind(benefit, code)
        # what lowers social security wages is a cafeteria plan or an HSA
        guess = guess and not (cafeteria and box == "4a")
        self.kinds[box] = self.kinds.get(box, True) and guess


class Books:
    def __init__(self, db, year: int, answers: dict | None = None):
        if year != CHECKED_YEAR:
            raise YearNotChecked(f"The rules of {year} were not checked. This page has figures for {CHECKED_YEAR} only.")
        self.db, self.year, self.answers = db, year, Answers(answers)
        self._lacking: dict = {}
        self._weeks: dict = {}
        self._off_wages: dict = {}

    @cached_property
    def settings(self) -> dict:
        return settings_service.get_all_settings(self.db)

    @cached_property
    def stubs(self) -> list:
        found = w2_w3._year_stubs(self.db, self.year)
        return sorted(found, key=lambda s: (s.pay_run.pay_date, s.id))

    @cached_property
    def drafts(self) -> list:
        """The year's pay runs that nobody has processed yet."""
        found = self.db.query(PayRun).filter(PayRun.status == PayRunStatus.DRAFT, PayRun.pay_date >= date(self.year, 1, 1), PayRun.pay_date <= date(self.year, 12, 31))
        return found.order_by(PayRun.pay_date, PayRun.id).all()

    @cached_property
    def openings(self) -> dict:
        return openings_for_year(self.db, self.year)

    @cached_property
    def people(self) -> dict:
        """{employee id: the employee} for everybody paid in the year."""
        found = {s.employee_id: s.employee for s in self.stubs if s.employee is not None}
        found.update({k: o.employee for k, o in self.openings.items() if o.employee is not None})
        return dict(sorted(found.items(), key=lambda kv: (kv[1].last_name, kv[1].first_name, kv[0])))

    @cached_property
    def elsewhere(self) -> Elsewhere:
        """Whose pay of the year may not be all in the books."""
        from app.edition.tax import payroll

        return Elsewhere(self, payroll._today())  # the one clock of these forms

    def stubs_of(self, employee_id: int) -> list:
        return [s for s in self.stubs if s.employee_id == employee_id]

    # -- tips ----------------------------------------------------------------

    @cached_property
    def pay_items(self) -> dict[int, str]:
        """The company's own pay items used in the year: {id: name}."""
        return {ln.earnings_type_id: ln.name for s in self.stubs for ln in s.earnings}

    @cached_property
    def tip_items(self) -> set[int]:
        picked = self.answers.many("tip_items") or []
        return {int(i) for i in picked if i.isdigit()} & set(self.pay_items)

    @property
    def tips_open(self) -> bool:
        return self.answers.get("tip_items") is None

    @property
    def tips_missing(self) -> bool:
        """The company has tips that never reached its payroll."""
        return "missing" in (self.answers.many("tip_items") or [])

    # -- family --------------------------------------------------------------

    @cached_property
    def owner_kind(self) -> str:
        """ "sole", "partners", "unknown", or "" when no family rule applies."""
        info = settings_service.entity_info(self.settings)
        if info["nonprofit"]:
            return ""
        return {"Schedule C": "sole", "Form 1065": "partners", "": "unknown"}.get(info["return_form"], "")

    @cached_property
    def relatives(self) -> list[int] | None:
        """The employees picked as family; None: not answered yet."""
        if not self.owner_kind:
            return []
        picked = self.answers.many("family")
        if picked is None:
            return None
        ids = [int(p.split(":")[1]) for p in picked if p.startswith("employee:") and p.split(":")[1].isdigit()]
        return [i for i in self.people if i in ids]

    def family(self, employee_id) -> str | None:
        """How this person is related to the owner; None: still to be asked."""
        if employee_id not in (self.relatives or []):
            return "no"
        kind = self.answers.get("family", f"employee:{employee_id}")
        if self.owner_kind == "partners" and kind in ("spouse", "parent"):
            return None  # a partnership has neither
        return kind if kind in FAMILY else None

    @property
    def family_open(self) -> bool:
        return self.relatives is None or any(self.family(i) is None for i in self.relatives)

    # -- every paycheck ------------------------------------------------------

    @cached_property
    def pays(self) -> list[Pay]:
        """In pay order: the wage base and the $200,000 fill up as they did."""
        events = []
        for employee_id, opening in self.openings.items():
            events += [((opening.as_of, 0, row.quarter), employee_id, opening, row) for row in opening.quarters]
        events += [((s.pay_run.pay_date, 1, s.id), s.employee_id, None, s) for s in self.stubs]
        base = ss_wage_base(self.year)
        ss_before: dict = {}
        medicare_before: dict = {}
        out = []
        for _order, employee_id, opening, row in sorted(events, key=lambda e: e[0]):
            if opening is not None:
                pay = self._old_quarter(employee_id, opening, row)
                ss, medicare, room = pay.ss_wages, pay.medicare_wages, None
                pay.most = medicare
                pay.unsaid = bool(pay.income_wages or pay.tax) and (not medicare or not ss and ss_before.get(employee_id, ZERO) < base)
                if pay.unsaid:  # without a gross nobody knows how much it was
                    pay.most = max(d(row.gross), medicare) or Decimal("Infinity")
            else:
                pay, ss = self._paycheck(row)
                medicare = pay.most = pay.medicare_wages
                room = max(ZERO, base - ss_before.get(employee_id, ZERO))
            if room is not None:
                # wages first, then tips, up to the base (i941, line 5b)
                tips = min(pay.ss_tips, ss)
                pay.ss_wages = min(ss - tips, room)
                pay.ss_tips = min(tips, room - pay.ss_wages)
            paid = medicare_before.get(employee_id, ZERO)
            pay.high_wages = max(ZERO, paid + medicare - max(paid, MEDICARE_ADDITIONAL_THRESHOLD))
            ss_before[employee_id] = ss_before.get(employee_id, ZERO) + ss
            medicare_before[employee_id] = paid + medicare
            if FAMILY[self.family(employee_id) or "no"][0]:
                self._leave_out(pay)
            out.append(pay)
        return out

    def _old_quarter(self, employee_id, opening, row) -> Pay:
        return Pay(
            employee_id=employee_id,
            quarter=row.quarter,
            day=None,
            until=opening.as_of,
            income_wages=max(ZERO, d(row.gross) - d(row.pretax_deductions)),
            ss_wages=d(row.ss_wages),
            medicare_wages=d(row.medicare_wages),
            income_tax=d(row.federal_tax),
            employee_ss=d(row.ss_tax),
            employee_medicare=d(row.medicare_tax),
            employer_fica=d(row.employer_ss_tax) + d(row.employer_medicare_tax),
        )

    def _paycheck(self, stub) -> tuple[Pay, Decimal]:
        """(the paycheck, its social security wages before the wage base)"""
        wages = stub_taxable_wages(stub)
        tips = [ln for ln in stub.earnings if ln.earnings_type_id in self.tip_items]
        pay = Pay(
            employee_id=stub.employee_id,
            quarter=quarter_of(stub.pay_run.pay_date),
            day=stub.pay_run.pay_date,
            stub=stub,
            income_wages=wages["federal"],
            ss_tips=sum((d(ln.amount) for ln in tips if ln.subject_ss), ZERO),
            medicare_wages=wages["medicare"],
            tips=sum((d(ln.amount) for ln in tips), ZERO),
            income_tax=d(stub.federal_tax),
            employee_ss=d(stub.ss_tax),
            employee_medicare=d(stub.medicare_tax),
            employer_fica=d(stub.employer_ss_tax) + d(stub.employer_medicare_tax),
        )
        return pay, wages["ss"]

    @staticmethod
    def _leave_out(pay: Pay) -> None:
        pay.wrongly_taken = pay.employee_ss + pay.employee_medicare
        pay.ss_wages = pay.ss_tips = pay.medicare_wages = pay.high_wages = ZERO
        pay.employee_ss = pay.employee_medicare = pay.employer_fica = ZERO
        pay.unsaid = False

    def in_quarter(self, quarter: int) -> list[Pay]:
        return [p for p in self.pays if p.quarter == quarter]

    def of(self, employee_id: int) -> list[Pay]:
        return [p for p in self.pays if p.employee_id == employee_id]

    # -- when the tax was due --------------------------------------------------

    def big_days(self, quarter: int) -> tuple[date | None, list[tuple[date, bool]]]:
        """(since when the business is a semiweekly depositor because its tax
        had come to $100,000, the days of the year up to the end of this
        quarter whose tax was due the next business day, each with whether
        that is certain). A monthly depositor's tax adds up over the calendar
        month, a semiweekly depositor's within one deposit period, and after
        such a day the count begins anew. Who reaches it is a semiweekly
        depositor from then on and all through the next year (Pub. 15 (2026),
        section 11)."""
        said, most = self.answers.get("deposit_schedule"), facts.of("deposit.next_day")
        by_day: dict = {}
        for day, tax in [(s.pay_run.pay_date, _tax(s)) for s in self.year_before] + [(p.day, p.tax) for p in self.pays if p.day and p.quarter <= quarter]:
            by_day[day] = by_day.get(day, ZERO) + tax
        since, days, month, period = None, [], {}, {}
        for day in sorted(by_day):
            semiweekly = since is not None or said == "semiweekly" and day.year == self.year
            m, p = (day.year, day.month), _deposit_period(day)
            month[m], period[p] = month.get(m, ZERO) + by_day[day], period.get(p, ZERO) + by_day[day]
            if (period[p] if semiweekly else month[m]) < most:
                continue
            if day.year == self.year:
                days.append((day, semiweekly or period[p] >= most or said == "monthly"))
            since = since or (None if semiweekly else day)
            month[m] = period[p] = ZERO
        return since, days

    @cached_property
    def year_before(self) -> list:
        return w2_w3._year_stubs(self.db, self.year - 1)

    def small_before(self, quarter: int) -> bool | None:
        """Whether line 12 of the Form 941 before this quarter's was under
        $2,500, for a quarter before it without pay in the books, by them or
        else by the answer."""
        known = self._small_by_books(quarter)
        return self.answers.yes("small_before", f"quarter:{quarter}") if known is None else known

    def asks_small_before(self, quarter: int) -> bool:
        """Also once it is answered: an answer can be changed."""
        return not (quarter > 1 and self.in_quarter(quarter - 1)) and self._small_by_books(quarter) is None

    def _small_by_books(self, quarter: int) -> bool | None:
        """None when the books do not reach back that far."""
        if any(p.quarter < quarter for p in self.pays):  # a quarter without pay, after one with pay
            return None if self.elsewhere.quarter(quarter - 1) else True
        last = [s for s in self.year_before if s.pay_run.pay_date.month > 9] if quarter == 1 else []
        if sum((_tax(s) for s in last), ZERO) >= facts.of("deposit.small"):
            return False
        return True if len({s.pay_run.pay_date.month for s in last}) == 3 else None

    def on_the_payroll(self, day: date) -> tuple[set[int], set[int]]:
        """(whom line 1 of Form 941 counts: paid for a pay period with this
        day in it; who had only a bonus for such a time). The period of a
        bonus says what it is for, not who was at work."""
        stubs = (
            self.db.query(PayStub)
            .join(PayRun, PayStub.pay_run_id == PayRun.id)
            .filter(PayRun.status == PayRunStatus.PROCESSED, PayRun.period_start <= day, PayRun.period_end >= day, PayStub.employee_id.isnot(None))
        )
        paid, bonus = set(), set()
        for s in stubs:
            if upstream_941._wages_paid(s) > 0:
                run = s.pay_run
                if run.run_type != PayRunType.BONUS:
                    paid.add(s.employee_id)
                elif (run.period_end - run.period_start).days <= 31:
                    bonus.add(s.employee_id)
        return paid, bonus - paid

    # -- unemployment --------------------------------------------------------

    @cached_property
    def futa(self) -> Futa:
        quarters = (1, 2, 3, 4)
        out = Futa(by_quarter=dict.fromkeys(quarters, ZERO), paid=dict.fromkeys(quarters, ZERO))
        filled: dict = {}

        def take(employee_id, wages, quarter, states: list, free=ZERO) -> None:
            before = filled.get(employee_id, ZERO)
            amount = min(wages, max(ZERO, FUTA_WAGE_BASE - before))
            filled[employee_id] = before + wages
            out.taxable += amount
            out.by_quarter[quarter] += amount
            out.by_employee[employee_id] = out.by_employee.get(employee_id, ZERO) + amount
            out.free += amount * free  # the share the state does not tax
            amount -= amount * free
            if not states:
                out.no_state += amount
                return
            for state, share in states:
                key = (state, employee_id)
                out.by_state[key] = out.by_state.get(key, ZERO) + amount * share

        for employee_id, opening in self.openings.items():
            self._old_futa(out, employee_id, opening, take)
        for stub in self.stubs:
            everything = d(stub.gross_pay) + earnings_types.non_cash_total(stub)
            subject = stub_taxable_wages(stub)
            wages = subject["futa"]
            if FAMILY[self.family(stub.employee_id) or "no"][1]:
                wages = ZERO
                if everything:
                    out.kinds["4e"] = False
            gifts = self._not_wages(out, stub, everything - wages)
            out.gifts += gifts
            out.paid[quarter_of(stub.pay_run.pay_date)] += everything
            out.total += everything + gifts
            out.exempt += everything - wages + gifts
            state = w2_w3._stub_state(stub, None).strip()
            if state and everything:
                out.states.add(state)
            free = max(ZERO, wages - subject["suta"]) / wages if wages else ZERO
            out.free_items += [ln.name for ln in stub.earnings if free and not ln.subject_suta and ln.subject_futa and ln.name not in out.free_items]
            take(stub.employee_id, wages, quarter_of(stub.pay_run.pay_date), [(state, Decimal(1))] if state else [], free)
        return out

    def _old_futa(self, out: Futa, employee_id, opening, take) -> None:
        """The old payroll says how much counted, not where it was earned or
        why something did not count."""
        name = opening.employee.full_name if opening.employee else f"Employee {employee_id}"
        left_out = FAMILY[self.family(employee_id) or "no"][1]
        gross = sum((d(q.gross) for q in opening.quarters), ZERO)
        counted = ZERO if left_out else sum((d(q.futa_wages) for q in opening.quarters), ZERO)
        out.total += gross
        if counted < FUTA_WAGE_BASE:
            out.exempt += max(ZERO, gross - counted)
            if gross > counted:
                before_tax = sum((d(q.pretax_deductions) for q in opening.quarters), ZERO)
                out.kinds.setdefault("4a" if before_tax >= gross - counted and not left_out else "4e", not left_out)
        for b in opening.benefits:
            if d(b.employer_amount) and not b.benefit_code.employer_taxable:
                out.gifts += d(b.employer_amount)
                out.total += d(b.employer_amount)
                out.exempt += d(b.employer_amount)
                out.tick(b.benefit_code, b.benefit_code)
        before_tax = sum((d(q.pretax_deductions) for q in opening.quarters), ZERO)
        # pay into a retirement plan counts, as it does for Medicare tax
        counts = sum((d(q.medicare_wages) for q in opening.quarters), ZERO) or gross - before_tax
        if not left_out and counted < min(counts, FUTA_WAGE_BASE):
            out.unsaid.append(f"{name}'s opening balance has {'no' if not counted else 'less'} pay that counts for this tax{'' if not counted else ' than it seems'}. The old payroll's report says how much counted.")
        elif before_tax:
            out.guessed.append(f"{name}'s opening balance does not say which part of the deductions was free of unemployment tax.")
        home = ((opening.employee.work_state if opening.employee else None) or "").strip().upper()
        for row in opening.quarters:
            out.paid[row.quarter] += d(row.gross)
            places = {s.state: d(s.wages) for s in opening.states if s.quarter == row.quarter and d(s.wages)}
            out.states |= set(places) or ({home} if home and d(row.gross) else set())
            whole = sum(places.values(), ZERO)
            shares = [(st, w / whole) for st, w in places.items()] or ([(home, Decimal(1))] if home else [])
            if d(row.futa_wages) and not left_out and len(places) != 1:
                why = "several states" if places else "no state"
                out.credit_state_guessed.append(f"{name}'s opening balance has {why} in quarter {row.quarter}.")
            take(employee_id, ZERO if left_out else d(row.futa_wages), row.quarter, shares)

    @cached_property
    def _owners_health(self) -> set[int]:
        """The pay items, not paid in money, that are only for somebody who
        owns more than 2% of an S corporation: the app has them for the
        health cover."""
        return upstream_940._shareholder_health_types(self.db)

    def _not_wages(self, out: Futa, stub, exempt: Decimal) -> Decimal:
        """What the company paid into benefits: part of line 3 and of line 4.
        Also ticks the boxes that say what was exempt."""
        gifts = ZERO
        for b in stub.benefits:
            own, company = d(b.employee_amount), d(b.employer_amount)
            if company and not b.employer_taxable:
                gifts += company
                out.tick(b, b.benefit_code)
            if own and b.category == "pretax" and b.reduces_fica:
                out.tick(b, b.benefit_code, cafeteria=True)
                exempt -= own
            if company and b.employer_taxable and not b.employer_subject_futa:
                out.tick(b, b.benefit_code)
                exempt -= company
        for ln in stub.earnings:
            if not ln.subject_futa and d(ln.amount) and exempt > 0:
                # why a pay item is free of this tax is not in the books: only
                # one for owners alone that says health in its name is certain
                health, owners = ln.non_cash and _HEALTH.search(ln.name), ln.non_cash and ln.earnings_type_id in self._owners_health
                box = "4a" if health or owners else "4e"
                out.kinds[box] = out.kinds.get(box, True) and not (health and owners)
                exempt -= d(ln.amount)
        if exempt > 0:
            out.kinds["4e"] = False
        return gifts

    # -- overtime ------------------------------------------------------------

    @cached_property
    def overtime(self) -> dict[int, dict]:
        """{employee id: what we know of the extra half} for everybody whose
        books show, or may hide, overtime."""
        out = {}
        for employee_id, employee in self.people.items():
            row = self._overtime(employee_id, employee)
            if row is not None:
                out[employee_id] = row
        return out

    def _overtime(self, employee_id, employee) -> dict | None:
        total, unsure, how, unknown, seen = ZERO, [], [], False, False
        self._sheets = []  # (hours over 40 by the time sheets, hours paid as overtime) of the paychecks that go by them
        hourly = _by_the_hour(employee)
        for stub in self.stubs_of(employee_id):
            found = self._extra_half(stub, hourly)
            if found is None:
                continue
            seen = True
            amount, words, doubts = found
            unknown |= amount is None
            total += amount or ZERO
            how += [w for w in words if w not in how]
            unsure += [w for w in doubts if w not in unsure]
        differ = [hours for hours in self._sheets if hours[0] < hours[1]]
        if differ:
            counted, over = (sum(hours, ZERO) for hours in zip(*differ, strict=True))
            unsure.insert(0, f"The time sheets show {counted:.2f} hours over 40 in a week among {over:.2f} hours paid as overtime. Only those are in this figure.")
        weeks = bool(self._sheets) and self._week_matters(employee_id)
        if weeks and self.week_start is None:
            unsure.append("This goes by weeks from Monday to Sunday. With another first day of the work week it is another sum: see the question.")
        if hourly and employee_id in self.openings:
            seen = unknown = True
            unsure.append("The pay from before you started here does not say what was overtime.")
        if not seen:
            return None
        said = " ".join(how)
        if unknown and total:
            said = f"The paychecks we can work out come to {total:,.2f}. {said}"
        return {
            "employee_id": employee_id,
            "name": employee.full_name,
            "amount": None if unknown else money(total),
            "how": said.strip(),
            "unsure": unsure,
            "weeks": weeks,  # whether it hangs on the day the work week starts
        }

    def _extra_half(self, stub, hourly: bool) -> tuple[Decimal | None, list, list] | None:
        """(the half of time-and-a-half, how, what to look at) of one
        paycheck; the amount is None when it cannot be worked out; None when
        nothing on it looks like overtime."""
        over = d(stub.overtime_hours) + d(stub.doubletime_hours)
        items = [ln for ln in stub.earnings if ln.calc_method == "hours_multiplier" and (self._is_overtime(ln) or d(ln.multiplier) >= Decimal("1.5") and not self._no_overtime(ln))]
        cash = d(stub.gross_pay) - earnings_types.total_of(stub)
        typed = hourly and cash > 0 and not d(stub.hours) and stub.pay_run.run_type != PayRunType.BONUS
        if typed:
            return None, [], ["A paycheck was typed in as an amount, without hours."]
        # overtime paid as an amount, or at a rate of its own: how much of it
        # is the extra half is nowhere
        named = [ln for ln in stub.earnings if ln not in items and self._is_overtime(ln) and d(ln.amount) and not ln.non_cash]
        if named:
            return None, [], [f"{ln.name} was paid as an amount of its own. The app does not know which part of it is the extra half." for ln in named]
        if not over and not items:
            return None
        total, how, unsure = ZERO, [], []
        for ln in items:
            if self._is_overtime(ln):
                times = d(ln.multiplier)
                extra = times if times < 1 else times - 1  # 0.5 pays the half alone
                total += money(d(ln.hours) * d(ln.rate) * min(extra, HALF))
                how.append(f"Half the pay rate for each hour of {ln.name}.")
            else:
                unsure.append(f"{ln.name} pays extra for each hour and is not in this figure. Add half the pay rate for its hours over 40 in a week.")
        if not over:
            # what is left out is known to be there: no figure, and not a zero
            return (total if how else None, how, unsure) if how or unsure else None
        if not hourly:
            return None, [], ["This person has a salary and overtime hours."]
        if stub.union_wages or any(k.startswith(prevailing.NOTE_PREFIX) for k in _details(stub)):
            return None, [], ["This person is paid by union rates or by the prevailing wage of a public job."]
        weighted = d(stub.regular_hours) + d(stub.overtime_hours) * Decimal("1.5") + d(stub.doubletime_hours) * 2
        counted = self._over_forty(stub)
        if counted is not None:
            self._sheets.append((counted, over))
            over = min(over, counted)
        elif w2_w3._stub_state(stub, None).strip() in _BY_THE_DAY:
            unsure.append("Without time sheets the app cannot tell overtime by the day from hours over 40 in a week. Only the second kind counts.")
        total += money(cash / weighted * over / 2)
        how.append("Half the pay rate for each hour of overtime and double time.")
        if len(stub.earnings) > len([ln for ln in stub.earnings if ln.non_cash]) + len(items):
            unsure.append("Bonuses, commissions or shift extras in the same week make the half a little higher.")
        return total, how, unsure

    def _over_forty(self, stub) -> Decimal | None:
        """How many of the overtime hours on this paycheck are over 40 in a
        work week by the time sheets; None without any."""
        if not any(r.pay_run_id == stub.pay_run.id for r in self._time.get(stub.employee_id, [])):
            return None
        return self._by_week(stub.employee_id, self.week_start or 0).get(stub.pay_run.id, ZERO)

    def _by_week(self, employee_id: int, start: int) -> dict:
        """{pay run: overtime hours that are over 40 in a week which begins on
        this weekday}. Each week counts once, also when two paychecks share
        it: its hours over 40, and no more than were paid as overtime."""
        if (employee_id, start) not in self._weeks:
            weeks: dict = {}
            for r in self._time.get(employee_id, []):
                weeks.setdefault((r.date.toordinal() - 1 - start) // 7, []).append(r)
            out: dict = {}
            for rows in weeks.values():
                left = max(ZERO, sum((d(r.hours_regular) + d(r.hours_overtime) + d(r.hours_doubletime) for r in rows), ZERO) - 40)
                for r in sorted(rows, key=lambda r: (r.date, r.id), reverse=True):
                    hours = min(left, d(r.hours_overtime) + d(r.hours_doubletime))
                    out[r.pay_run_id] = out.get(r.pay_run_id, ZERO) + hours
                    left -= hours
            self._weeks[employee_id, start] = {run: hours for run, hours in out.items() if run and hours}
        return self._weeks[employee_id, start]

    @cached_property
    def week_start(self) -> int | None:
        """The first day of the company's work week, 0 for Monday; None: not said."""
        day = self.answers.get("week_start")
        return WEEKDAYS.index(day) if day in WEEKDAYS else None

    def _week_matters(self, employee_id: int) -> bool:
        return any(self._by_week(employee_id, start) != self._by_week(employee_id, 0) for start in range(1, 7))

    @property
    def asks_week_start(self) -> bool:
        return any(row["weeks"] for row in self.overtime.values())

    # A pay item of its own can be overtime under any name.

    @cached_property
    def odd_items(self) -> dict[int, str]:
        """Pay items of people paid by the hour whose names do not say what they are."""
        lines = [ln for s in self.stubs if _by_the_hour(s.employee) for ln in s.earnings if d(ln.amount) and not ln.non_cash and ln.earnings_type_id not in self.tip_items]
        return {ln.earnings_type_id: ln.name for ln in lines if not _OVERTIME.search(ln.name) and not _OTHER_PAY.search(ln.name)}

    def _is_overtime(self, line) -> bool:
        return bool(_OVERTIME.search(line.name)) or str(line.earnings_type_id) in (self.answers.many("overtime_items") or [])

    def _no_overtime(self, line) -> bool:
        """Whether somebody said so."""
        return line.earnings_type_id in self.odd_items and self.answers.get("overtime_items") is not None and not self._is_overtime(line)

    def maybe_overtime(self, employee_id: int) -> list[str]:
        """The pay items of this person that still may be overtime."""
        if self.answers.get("overtime_items") is not None:
            return []
        return list(dict.fromkeys(ln.name for s in self.stubs_of(employee_id) for ln in s.earnings if ln.earnings_type_id in self.odd_items and d(ln.amount) and _by_the_hour(s.employee)))

    @cached_property
    def _time(self) -> dict[int, list]:
        out: dict = {}
        ids = [s.employee_id for s in self.stubs if d(s.overtime_hours) or d(s.doubletime_hours)]
        # hours that were refused, or not approved yet, or brought in as history, were not worked for this pay
        for row in self.db.query(TimeEntry).filter(TimeEntry.employee_id.in_(set(ids)), TimeEntry.status == TimeEntryStatus.APPROVED, TimeEntry.source.is_(None)):
            out.setdefault(row.employee_id, []).append(row)
        return out

    # -- W-2 -----------------------------------------------------------------

    @cached_property
    def w2s(self) -> dict[int, dict]:
        """Upstream's W-2 of everybody who gets one."""
        return {w["employee_id"]: w for w in w2_w3.compute_all_w2(self.db, self.year)}

    def state_lines(self, employee_id: int) -> list[dict]:
        """Boxes 15 to 17 by the state whose income tax was taken. Upstream
        goes by the state worked in, also where two states agree that the tax
        belongs to the one the person lives in."""
        found: dict = {}
        opening, person = self.openings.get(employee_id), self.people.get(employee_id)
        for row in opening.states if opening else ():
            of = found.setdefault(row.state, [ZERO, ZERO])
            of[0] += d(row.wages)
            of[1] += d(row.withholding)
        home = (person.work_state or "").strip().upper() if person else ""
        for q in self._without_state(opening) if home else ():  # most likely earned where the person works
            found.setdefault(home, [ZERO, ZERO])[0] += max(ZERO, d(q.gross) - d(q.pretax_deductions))
        for stub in self.stubs_of(employee_id):
            state = _taxed_by(stub) or w2_w3._stub_state(stub, None).strip()
            if state:
                row = found.setdefault(state, [ZERO, ZERO])
                row[0] += stub_taxable_wages(stub)["state"]
                row[1] += d(stub.state_tax)
        return [
            {"state": st, "box16_state_wages": money(wages), "box17_state_income_tax": money(tax)}
            for st, (wages, tax) in sorted(found.items())
            if tax or (wages or st in self.no_state_wages(employee_id)) and st not in NO_INCOME_TAX
        ]

    @staticmethod
    def _without_state(opening) -> list:
        """The quarters of an opening balance with pay and no line of a state."""
        told = {r.quarter for r in opening.states if d(r.wages) or _state_sums(r)} if opening else set()
        return [q for q in opening.quarters if (d(q.gross) or d(q.medicare_wages) or d(q.federal_tax)) and q.quarter not in told] if opening else []

    def no_state_wages(self, employee_id: int) -> dict[str, str]:
        """{state: what an opening balance lacks that has the state's tax, and
        no wages for it}"""
        opening, found = self.openings.get(employee_id), {}
        for r in opening.states if opening else ():
            if _state_sums(r) and not d(r.wages) and r.state not in NO_INCOME_TAX:
                found.setdefault(r.state, []).append(r)
        return {st: f"{self.people[employee_id].full_name}'s opening balance has tax for {st} and no {st} wages for {_quarters(rows)}." for st, rows in found.items()}

    def state_gap(self, employee_id: int) -> str | None:
        """Why the state boxes of the W-2 lack what the old payroll took."""
        opening = self.openings.get(employee_id)
        missing = self._without_state(opening)
        if not missing or not self.state_lines(employee_id):
            return None
        return f"{self.people[employee_id].full_name}'s opening balance has no state wages and state tax for {_quarters(missing)}."

    def state_doubt(self, employee_id: int) -> str | None:
        """An opening balance with wages in a state that taxes them, and no
        tax: left out, or really none."""
        opening = self.openings.get(employee_id)
        none = sorted({r.state for r in opening.states if d(r.wages) and not d(r.withholding) and r.state not in NO_INCOME_TAX}) if opening else []
        return f"{self.people[employee_id].full_name}'s opening balance has wages in {', '.join(none)} and no state tax taken from them. Please check it." if none else None

    # -- what an opening balance contradicts itself about: every field of it that was
    # left out is a zero, and only the other fields can tell

    def wage_gap(self, employee_id: int | None = None, quarter: int | None = None) -> str | None:
        """Whose pay from the old payroll is not all there, for line 2 and box 1."""
        said = []
        for i, opening in self._opened(employee_id):
            name, rows = self.people[i].full_name, [q for q in opening.quarters if quarter in (None, q.quarter)]
            none = [q for q in rows if _gross_missing(q)]
            if none:
                said.append(f"{name}'s opening balance has no gross pay, or less than its other figures need, for {_quarters(none)}.")
            own, typed = _own_pretax(opening), sum((d(q.pretax_deductions) for q in opening.quarters), ZERO)
            bare = [q for q in opening.quarters if d(q.gross) and not d(q.pretax_deductions)] or [q for q in opening.quarters if d(q.gross)]
            if own > typed and (short := [q for q in bare if q in rows]):
                said.append(f"{name}'s opening balance has ${own:,.2f} of benefits taken before tax, and ${typed:,.2f} of pre-tax deductions. Look at {_quarters(short)}.")
        return " ".join(said) or None

    def wage_doubt(self, employee_id: int | None = None, quarter: int | None = None) -> str | None:
        """More pay than Medicare wages: a deduction is missing, or the pay
        was free of that tax."""
        rows = {i: [q for q in o.quarters if quarter in (None, q.quarter) and ZERO < d(q.medicare_wages) < d(q.gross) - d(q.pretax_deductions)] for i, o in self._opened(employee_id)}
        said = [f"{self.people[i].full_name}'s opening balance has more pay than Medicare wages for {_quarters(found)}, and no pre-tax deduction that explains it. Please check it." for i, found in rows.items() if found]
        return " ".join(said) or None

    def tax_doubt(self, employee_id: int | None = None, quarter: int | None = None) -> str | None:
        """Pay without federal income tax: left out, or really none."""
        rows = {i: [q for q in o.quarters if quarter in (None, q.quarter) and (d(q.gross) or d(q.medicare_wages) or d(q.ss_wages)) and not d(q.federal_tax)] for i, o in self._opened(employee_id)}
        said = [f"{self.people[i].full_name}'s opening balance has pay and no federal income tax for {_quarters(found)}. Please check it." for i, found in rows.items() if found]
        return " ".join(said) or None

    def _opened(self, employee_id: int | None = None) -> list:
        return [(i, o) for i, o in self.openings.items() if employee_id in (None, i) and i in self.people]

    def fica_gap(self, employee_id: int | None = None, quarter: int | None = None) -> str | None:
        """Whose old payroll's social security and Medicare wages are missing."""
        return self._lacks([p for p in self.pays if p.unsaid and employee_id in (None, p.employee_id) and quarter in (None, p.quarter)])

    def base_gap(self, quarter: int) -> str | None:
        """The same of earlier quarters, when they decide how much of this one
        is above the wage base."""
        return self._lacks([p for p in self.pays if p.unsaid and p.quarter < quarter and self._may_pass(p.employee_id, quarter, ss_wage_base(self.year))])

    def high_gap(self, quarter: int) -> str | None:
        """And when they decide what is above $200,000."""
        return self._lacks([p for p in self.pays if p.unsaid and p.quarter <= quarter and self._may_pass(p.employee_id, quarter, MEDICARE_ADDITIONAL_THRESHOLD)])

    def _lacks(self, pays) -> str | None:
        rows: dict = {}
        for p in pays:
            rows.setdefault(p.employee_id, []).append(p)
        said = [f"{self.people[i].full_name}'s opening balance has no social security or Medicare wages for {_quarters(his)}." for i, his in rows.items()]
        return " ".join(said) or None

    def _may_pass(self, employee_id: int, quarter: int, limit) -> bool:
        """Whether this person's wages can have come over a limit by the end
        of a quarter with pay. By the wages these taxes count, not by box 1:
        pay into a retirement plan is in them."""
        his = [p for p in self.of(employee_id) if p.quarter <= quarter]
        return sum((p.most for p in his), ZERO) > limit and any(p.quarter == quarter for p in his)

    # -- box 12 ----------------------------------------------------------------

    def by_name(self, employee_id: int) -> dict[str, tuple[Decimal, list[str], list[str]]]:
        """{letter: (amount, the names it only goes by, the questions about
        them)} of benefits that belong in box 12 going by their name or by
        what they lower, and that have no letter. Those that somebody said a
        letter for have no name here."""
        out: dict = {}
        for code, named, own, amount in self._unlettered(employee_id):
            guess = _letter(named, own)
            if not guess:
                continue
            key = code and f"box12:{code.id}"
            word = self.answers.get(key) if key else None
            if word == "none":
                continue
            total, names, keys = out.get(word or guess, (ZERO, [], []))
            if not word:
                names = names + ([named.name] if named.name not in names else [])
                keys = keys + ([key] if key and key not in keys else [])
            out[word or guess] = total + amount, names, keys
        return out

    def _unlettered(self, employee_id: int) -> list[tuple]:
        """(the benefit, its line, whether the employee paid it, amount)"""
        lines = [ln for s in self.stubs_of(employee_id) for ln in s.benefits]
        lines += list(self.openings[employee_id].benefits) if employee_id in self.openings else []
        out = []
        for ln in lines:
            code = ln.benefit_code
            for own, amount in ((True, d(ln.employee_amount)), (False, d(ln.employer_amount))):
                if amount and not (code and (code.w2_box12_employee if own else code.w2_box12_employer)):
                    out.append((code, ln if hasattr(ln, "code") else code, own, amount))
        return out

    @cached_property
    def unlettered(self) -> dict[int, tuple[str, str]]:
        """{benefit: (its name, the letter it seems to have)}, to be asked about."""
        out: dict = {}
        for i in self.people:
            for code, named, own, _amount in self._unlettered(i):
                if code and (letter := _letter(named, own)):
                    out.setdefault(code.id, (named.name, letter))
        return out

    def odd_deductions(self, employee_id: int | None = None, quarter: int | None = None) -> list[tuple[str, str | None, bool]]:
        """(a sentence, the question about it, whether it also lowers social
        security and Medicare wages) for what was taken off the taxed wages
        and is none of the two ordinary cases: a retirement plan of the
        company, which lowers the wages of income tax alone, and what lowers
        the wages of all these taxes."""
        if (employee_id, quarter) in self._off_wages:
            return self._off_wages[employee_id, quarter]
        sums: dict = {}
        for s in self.stubs if employee_id is None else self.stubs_of(employee_id):
            if quarter in (None, quarter_of(s.pay_run.pay_date)):
                lines = [b for b in s.benefits if b.category == "pretax" and d(b.employee_amount)]
                typed = d(s.pretax_deductions) - sum((d(b.employee_amount) for b in lines), ZERO)
                if typed > 0:
                    sums["typed", None] = sums.get(("typed", None), ZERO) + typed
                for b in lines:
                    self._odd(sums, b.benefit_code, b, d(b.employee_amount))
        for _i, opening in self._opened(employee_id):
            if quarter is None or any(q.quarter == quarter and d(q.pretax_deductions) for q in opening.quarters):
                for b in opening.benefits:
                    if b.benefit_code and b.benefit_code.category == "pretax" and d(b.employee_amount):
                        self._odd(sums, b.benefit_code, b.benefit_code, d(b.employee_amount))
        out = []
        for (kind, name), amount in sums.items():
            took = f"${amount:,.2f} for {name} was taken off these wages before "
            if kind == "typed":
                out.append((f"${amount:,.2f} was typed on a pay run as taken before tax. The books do not say for what. Please check it with your accountant.", None, False))
            elif kind == "fica":
                out.append((f"{took}income tax, social security and Medicare tax. By its name it is for retirement. Please check with your accountant whether that is right.", None, True))
            elif kind == "none":
                out.append((f"{took}income tax, and you said that it is no plan of the company. Please check with your accountant whether that is right.", None, False))
            elif kind == "odd":
                out.append((f"{took}income tax alone. Please check with your accountant whether that is right.", None, False))
            else:
                out.append((f"{took}income tax. Say first what this benefit is.", kind, False))
        self._off_wages[employee_id, quarter] = out
        return out

    def _odd(self, sums: dict, code, named, amount: Decimal) -> None:
        name = f"{named.code} {named.name}"
        letter = code and code.w2_box12_employee
        if named.reduces_fica:
            kind = "fica" if letter in RETIREMENT_LETTERS or _PLAN.search(name) and not _HEALTH.search(name) else None
        elif not named.reduces_federal:
            return
        else:
            key = code and f"box12:{code.id}"
            word = letter or key and self.answers.get(key)
            sure = re.search(r"40[13]|457|\b(simple|sep|sarsep)\b", name, re.I) and not re.search(r"\broth\b", name, re.I)
            if word:
                kind = "none" if word == "none" else None if word in RETIREMENT_LETTERS - ROTH_LETTERS else "odd"
            else:
                kind = None if sure else key if key and _letter(named, True) else "odd"
        if kind:
            sums[kind, named.name] = sums.get((kind, named.name), ZERO) + amount

    def old_deferral(self, employee_id: int) -> Decimal:
        """What the old payroll took before income tax and not before social
        security tax, as a retirement plan does, and its opening balance does
        not name a benefit for."""
        opening = self.openings.get(employee_id)
        if opening is None:
            return ZERO
        taken = ZERO
        for q in opening.quarters:
            if d(q.medicare_wages):
                taken += min(d(q.pretax_deductions), max(ZERO, d(q.medicare_wages) - max(ZERO, d(q.gross) - d(q.pretax_deductions))))
        named = sum((d(b.employee_amount) for b in opening.benefits if b.benefit_code and b.benefit_code.category == "pretax" and not b.benefit_code.reduces_fica), ZERO)
        return money(max(ZERO, taken - named))

    def old_benefits_missing(self, employee_id: int) -> bool:
        """A benefit of box 12 applies to this person, and the opening
        balance has no amount for it."""
        if employee_id not in self.openings:
            return False
        if employee_id not in self._lacking:  # asked for the person's form, for the W-3 and for the count
            self._lacking[employee_id] = bool(box12_opening_notes(self.db, self.year, employee_id))
        return self._lacking[employee_id]

    def premiums(self, employee_id: int) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
        """What the states took from the pay besides income tax: {"CA SDI":
        sum} by the names on the pay stubs, and {"CA": sum} of a local tax for
        which the books name no place. Taxes of a named place are left to
        boxes 18 to 20."""
        found, local = {}, {}
        for stub in self.stubs_of(employee_id):
            rest = d(stub.state_other_employee) - stub_total(stub)
            if rest <= 0:
                continue
            state = w2_w3._stub_state(stub, None).strip()
            named = {}
            for label, amount in _details(stub).items():
                if re.match(r"[A-Z]{2} ", label) and not label.endswith("(employer)") and not re.fullmatch(r"[A-Z]{2} income tax", label):
                    named[label] = d(amount)
            if sum(named.values(), ZERO) != rest:  # the stub does not say it line by line
                named = {f"{state} insurance and leave".strip(): rest}
            for label, amount in named.items():
                into, name = (local, label[:2]) if label.endswith(" local income tax") else (found, label.removesuffix(" (employee)"))
                into[name] = into.get(name, ZERO) + amount
        for row in self.openings[employee_id].states if employee_id in self.openings else ():
            if d(row.other_employee):
                name = f"{row.state} insurance and leave, old payroll"
                found[name] = found.get(name, ZERO) + d(row.other_employee)
        return found, local


def _gross_missing(q) -> bool:
    """A quarter of an opening balance with less gross pay than its other
    fields can go with."""
    taxes = (q.federal_tax, q.ss_tax, q.medicare_tax, q.employer_ss_tax, q.employer_medicare_tax)
    return d(q.gross) < max(d(v) for v in (q.ss_wages, q.medicare_wages, q.futa_wages, q.pretax_deductions)) or not d(q.gross) and any(d(t) for t in taxes)


def _own_pretax(opening) -> Decimal:
    """What the old payroll took before income tax, by its benefits."""
    return sum((d(b.employee_amount) for b in opening.benefits if b.benefit_code and b.benefit_code.category == "pretax" and b.benefit_code.reduces_federal), ZERO)


def _state_sums(row) -> bool:
    return any(d(v) for v in (row.withholding, row.other_employee, row.suta_wages))


def _by_the_hour(employee) -> bool:
    return employee is not None and employee.pay_type is not None and employee.pay_type.value == "hourly"


def _quarters(rows) -> str:
    """ "January to June", "July to September" of rows with a quarter."""
    return months_of(sorted({r.quarter for r in rows}))


_HEALTH = re.compile(r"health|medical|dental|vision|insurance", re.I)
# An IRA of the employee's own, and the programs of the states that are one:
# no plan of the company, and nothing for box 12.
_IRA = re.compile(r"\bira\b|cal ?savers|\b\w+ ?saves\b|secure ?(choice|savings)|ct ?savings|retire ?(path|ready)|ri ?savers", re.I)
_PLAN = re.compile(r"\b(40[13]|457)\b|\b40[13]\(?k|\b40[13]k|retire|pension|\b(simple|sep|sarsep|ira)\b|deferral", re.I)


def _letter(benefit, own: bool) -> str | None:
    """The box 12 letter of a benefit without one, for the employee's own
    amounts or the company's (General Instructions for Forms W-2 and W-3
    (2026), box 12)."""
    name = f"{benefit.code} {benefit.name}"
    if re.search(r"\bh\.?s\.?a\b|health savings", name, re.I):
        return "W"
    if not own:
        return "C" if benefit.employer_taxable and re.search(r"\blife\b|\bgtl\b", name, re.I) else None
    if re.search(r"\bloan\b", name, re.I):
        return None
    roth, plan = bool(re.search(r"\broth\b", name, re.I)), bool(_PLAN.search(name))
    lowers = benefit.category == "pretax" and benefit.reduces_federal and not benefit.reduces_fica
    if not lowers and not (roth and benefit.category != "pretax"):
        return None
    # a SIMPLE or a SEP has its letter also when it is a Roth
    if not re.search(r"40[13]|457", name):
        if re.search(r"\bsimple\b", name, re.I):
            return "S"
        if re.search(r"\b(sar)?sep\b", name, re.I):
            return "F"
        if _IRA.search(name):
            return "S" if lowers else None  # of all IRAs only the company's own lowers the wages
    if "403" in name:
        return "BB" if roth else "E"
    if "457" in name:
        return "EE" if roth else "G"
    if roth:
        return "AA"
    # nothing else lowers income tax wages alone, whatever it is called
    return "D" if plan or not re.search(r"\b(health|dental|vision|medical|cafeteria|care|fsa)\b", name, re.I) else None


# Box 12 letters of retirement plans.
ROTH_LETTERS = frozenset(("AA", "BB", "EE"))
RETIREMENT_LETTERS = frozenset(("D", "E", "F", "G", "H", "S", "Y")) | ROTH_LETTERS
_BY_NAME = (
    ("4d", re.compile(r"\b(dependen[ct]|child|day) ?care\b|\bdc ?fsa\b", re.I)),
    ("4c", re.compile(r"401|403|457|retire|pension|profit.sharing|\b(simple|sep|ira)\b", re.I)),
    ("4b", re.compile(r"\blife\b", re.I)),
)


# What a letter of box 12 stands for, to choose from.
LETTERS = {
    "D": "A 401(k)", "AA": "A Roth 401(k)", "S": "A SIMPLE IRA of the company", "E": "A 403(b)", "BB": "A Roth 403(b)", "F": "A SEP that people pay into from their pay",
    "G": "A 457(b)", "EE": "A Roth 457(b)", "W": "A health savings account (HSA)", "C": "Life insurance over $50,000 that the company pays",
}  # fmt: skip


def benefit_kind(benefit, code) -> tuple[str, bool]:
    """(the box of Form 940 line 4, whether only the name says so)"""
    letters = {code.w2_box12_employee, code.w2_box12_employer} if code else set()
    if letters & RETIREMENT_LETTERS:
        return "4c", False
    if "C" in letters:
        return "4b", False
    if letters & {"W", "DD"}:
        return "4a", False
    for box, words in _BY_NAME:
        if words.search(f"{benefit.code} {benefit.name}"):
            return box, True
    return "4a", True
