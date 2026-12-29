"""The figures of Forms 941, 940, W-2 and W-3 for 2026, line by line.

Upstream's forms (app/services/tax_forms) stay as they are; where they print
something else than the form asks for, `differs` says so. Nothing here writes.

Rules: Instructions for Form 941 (Rev. March 2026), Schedule B (Rev. March
2024), Form 940 and Schedule A (2026), General Instructions for Forms W-2 and
W-3 (2026), Pub. 15 (2026).
"""

import re
from calendar import month_name
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.edition.tax import elsewhere, facts
from app.edition.tax.occupations import OCCUPATIONS
from app.edition.tax.payroll_books import (
    FAMILY,
    LETTERS,
    NO_INCOME_TAX,
    WEEKDAYS,
    ZERO,
    Books,
    YearNotChecked,
    benefit_kind,
    d,
    quarter_of,
    spoken,
    state_code,
)
from app.edition.tax.shapes import TICK, Form, Line, Question, money
from app.models.payroll import Employee
from app.services import earnings_types
from app.services.payroll_service import (
    MEDICARE_ADDITIONAL_RATE,
    MEDICARE_RATE,
    SS_RATE,
    ss_wage_base,
    stub_taxable_wages,
)
from app.services.tax_forms import form_940 as upstream_940
from app.services.tax_forms import form_941 as upstream_941
from app.services.tax_forms import state_sui, w2_w3
from app.services.w2_box12 import DEFERRED_COMPENSATION, RETIREMENT_PLAN, box12_opening_notes

__all__ = ["YearNotChecked", "form_940", "form_941", "has_payroll", "notes", "overtime", "questions", "w2", "w2_people", "w3"]

SMALL = facts.of("deposit.small")  # Form 941, line 16
NEXT_DAY = facts.of("deposit.next_day")
FUTA_RATE = facts.of("futa.rate")
STATE_CREDIT = facts.of("futa.excluded")
SMALL_EMPLOYER = facts.of("futa.employer")  # who must file Form 940
FUTA_BY_QUARTER = facts.of("futa.quarters")  # Form 940, Part 5
SCHEDULE_B = "Schedule B (Form 941)"
SCHEDULE_A = "Schedule A (Form 940)"
EMPTY = "Zero: leave it empty."
LAST_DAY = facts.long_date(facts.of("due.suta"))
OLD_PAYROLL = "All pay of this quarter came from your old payroll. Its own Form 941 has this."


@dataclass(frozen=True)
class Doubt:
    """Why a figure is not certain, and the question that settles it."""

    text: str
    key: str | None = None
    about: str = "company"
    # a part of the figure is known to be missing: it is no figure at all
    missing: bool = False
    # with what is missing, a zero may be none: it is not left empty
    raises: bool = False


class Sheet:
    """Fills a Form."""

    def __init__(self, *form):
        self.form = Form(*form)
        # what makes every amount uncertain, from here on
        self.standing: list = []

    def put(self, line, label, value, *doubts, note=None, part="", zero=False, sure=False):
        """`value`, certain unless there is a doubt. A zero is left empty.
        `sure`: an amount that the standing doubts are not about, or that has
        them from another line."""
        if isinstance(value, Decimal) and not sure and self.standing:
            doubts, zero = (*self.standing, *doubts), True  # no zero is to be left empty for certain
        lack = next((x for x in doubts if x and x.missing), None)
        if lack:
            known = f" Without it the figure comes to {said(value)}." if isinstance(value, Decimal) and value else ""
            return self.ask(line, label, lack.text + known, lack.key, lack.key and lack.about, part)
        if isinstance(value, Decimal):
            value = money(value)
            if not value and not zero:
                more = next((x for x in doubts if x and x.raises), None)
                if more:
                    return self.ask(line, label, more.text, more.key, more.key and more.about, part)
                return self.blank(line, label, note or EMPTY, part)
        doubts = [x for x in doubts if x]
        texts = list(dict.fromkeys([x.text for x in doubts] + ([note] if note else [])))
        asked = next((x for x in doubts if x.key), None)
        self.form.lines.append(
            Line(line, label, value, "proposal" if doubts else "exact", " ".join(texts) or None, asked and asked.key, asked and asked.about, part)
        )

    def ask(self, line, label, note, key=None, about=None, part=""):
        self.form.lines.append(Line(line, label, None, "ask", note, key, about or (key and "company"), part))

    def blank(self, line, label, note, part=""):
        self.form.lines.append(Line(line, label, None, "blank", note, None, None, part))

    def tick(self, line, label, on, *doubts, note=None, part=""):
        if on:
            self.put(line, label, TICK, *doubts, note=note, part=part)
        else:
            self.blank(line, label, note or "Leave this box empty.", part)

    def check(self, level, text):
        self.form.checks.append((level, text))

    def differs(self, line, app_value, ours, why):
        if app_value != ours:
            self.form.differs.append((line, app_value, why))


def said(amount) -> str:
    return f"${money(amount):,.2f}"


def _names(names) -> str:
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _today() -> date:
    return date.today()


# -- the employer -------------------------------------------------------------


def _employer(f: Sheet, b: Books, ein: str, name: str, address: str, trade: str | None = None) -> None:
    s = b.settings
    where = "Enter it in Settings, Company."
    digits = re.sub(r"\D", "", s.get("company_tax_id") or "")
    if len(digits) == 9 and not digits.startswith("00"):
        f.put(ein, "Employer identification number (EIN)", f"{digits[:2]}-{digits[2:]}")
    else:
        f.ask(ein, "Employer identification number (EIN)", f"An EIN has nine digits. {where}")

    kept = (s.get("company_name") or "").strip()
    legal = b.answers.get("legal_name_ok")
    label = "Name (not your trade name)" if trade else "Employer's name"
    help_ = "Use the legal name, as on the IRS letter that gave you the EIN."
    if legal is None and kept:
        f.put(name, label, kept, Doubt(help_, "legal_name_ok"))
    elif legal is None or str(legal).lower() == "no" or (str(legal).lower() == "yes" and not kept):
        f.ask(name, label, help_, "legal_name_ok")
    else:
        f.put(name, label, kept if str(legal).lower() == "yes" else str(legal))
    if trade:
        # the name in Settings, when the legal name is another one
        used = b.answers.get("trade_name")
        if kept and _other_legal_name(b) and used != "none":
            f.put(trade, "Trade name (if any)", kept, None if used else Doubt("Say first if you do business under this name.", "trade_name"))
        else:
            f.blank(trade, "Trade name (if any)", "Only if you do business under another name.")

    for tail, key, words in (
        ("street", "company_address1", "Number and street"),
        ("suite", "company_address2", "Suite or room number"),
        ("city", "company_city", "City"),
        ("state", "company_state", "State"),
        ("zip", "company_zip", "ZIP code"),
    ):
        value = (s.get(key) or "").strip()
        value = state_code(value) if tail == "state" else value
        if value:
            f.put(f"{address}.{tail}", words, value)
        elif tail == "suite":
            f.blank(f"{address}.{tail}", words, "Only if you have one.")
        else:
            f.ask(f"{address}.{tail}", words, where)


def _other_legal_name(b: Books) -> bool:
    legal = str(b.answers.get("legal_name_ok") or "yes")
    return legal.lower() not in ("yes", "no") and legal.strip() != (b.settings.get("company_name") or "").strip()


# -- what may still change a figure --------------------------------------------


def _tip_doubt(b: Books, pays) -> Doubt | None:
    if not pays:
        return None
    if b.tips_missing:
        return Doubt("Tips are still missing in your payroll.", "tip_items")
    if b.tips_open:
        return Doubt("Say first which of your pay items are tips." if b.pay_items else "Say first if anybody got tips.", "tip_items")
    if b.tip_items and any(p.day is None for p in pays):
        return Doubt("The pay from before you started here may hold tips.")
    return None


def _tip_gap(b: Books, pays) -> Doubt | None:
    """Tips that are nowhere in the books, or may be, as opposed to counted
    as wages."""
    return _tip_doubt(b, pays) if b.tips_missing or b.tips_open else None


def _family_doubt(b: Books, pays, taken=True) -> Doubt | None:
    ids = {p.employee_id for p in pays}
    if not ids:
        return None
    if b.relatives is None:
        return Doubt("Say first if a member of your family is on the payroll.", "family")
    for i in b.relatives:
        if i not in ids:
            continue
        kind, name = b.family(i), b.people[i].full_name
        if kind is None:
            return Doubt(f"Say how {name} is related to you.", "family", f"employee:{i}")
        if kind == "child_birthday":
            return Doubt(f"{name}'s taxes change on the birthday. Ask your accountant.", "family", f"employee:{i}")
    names = [b.people[p.employee_id].full_name for p in pays if p.wrongly_taken]
    if taken and names:
        return Doubt(f"Worked out as if nothing had been taken from {_names(dict.fromkeys(names))}'s pay.")
    return None


def _sick_doubt(b: Books, pays) -> Doubt | None:
    answer = b.answers.yes("sick_pay")
    if pays and answer is None:
        return Doubt("Say first if an insurance company paid sick pay.", "sick_pay")
    if pays and answer:
        return Doubt("Sick pay from an insurance company is not in this figure.", "sick_pay")
    return None


_REPORT = "Take it from the old payroll's report and enter it under Employees: open the person, Opening YTD."


def _lack(text: str | None) -> Doubt | None:
    """What an opening balance does not say, for a line that is made of it."""
    return Doubt(f"{text} {_REPORT}", missing=True) if text else None


def _fica_doubts(b: Books, quarter: int) -> list:
    """The same for the sums it goes into. What is missing in this quarter
    makes them too low; wages missing in an earlier one can have filled the
    wage base or passed $200,000, which makes them lower or higher."""
    own, before = b.fica_gap(quarter=quarter), b.base_gap(quarter)
    return [own and Doubt(f"Too low: {own}", raises=True), before and Doubt(f"May be too high or too low: {before} It decides what is over the wage base now.", raises=True)]


def _check_doubt(text: str | None) -> Doubt | None:
    return Doubt(text) if text else None


def _elsewhere(said: tuple[str, bool] | None) -> Doubt | None:
    """Pay that is, or may be, not in the books at all."""
    return Doubt(said[0], elsewhere.KEY) if said else None


def _odd(b: Books, *of, **scope) -> tuple[list, list]:
    """What was taken off the wages out of the ordinary: (the doubts about
    the wages of income tax, those about the wages of all these taxes)"""
    found = b.odd_deductions(*of, **scope)
    return [Doubt(text, key) for text, key, _all in found], [Doubt(text, key) for text, key, all_ in found if all_]


def _off(b: Books, pays) -> list[str]:
    """Whose paychecks have more or less social security and Medicare tax than
    the rates, and not only by rounding."""
    out, off, few = [], {}, {}
    for p in pays:
        if p.unsaid:
            continue  # said as missing
        off[p.employee_id] = off.get(p.employee_id, ZERO) + p.off
        few.setdefault(p.employee_id, []).append(p)
    for i, amount in off.items():
        if abs(amount) > _rounding(few[i]):
            out.append(f"{b.people[i].full_name}: {said(abs(amount))} {'more' if amount > 0 else 'less'} was taken than 6.2% and 1.45% of the wages.")
    return out


def _off_doubt(b: Books, pays) -> Doubt | None:
    found = _off(b, pays)
    return Doubt(f"{' '.join(found)} That is no rounding. It has to be put right first.") if found else None


def _wrongly_taken(f: Sheet, b: Books, pays) -> None:
    for i in dict.fromkeys(p.employee_id for p in pays if p.wrongly_taken):
        took = sum((p.wrongly_taken for p in pays if p.employee_id == i), ZERO)
        f.check(
            "stop",
            f"{b.people[i].full_name}: {said(took)} of social security and Medicare tax was taken from pay that is free of both. "
            "Give this money back, and have Forms 941 that were already filed corrected (Form 941-X). Talk to your accountant before you file.",
        )


# -- Form 941 -------------------------------------------------------------------


@dataclass
class Quarter:
    """The lines of one quarter that are only arithmetic."""

    pays: list
    wages: Decimal  # line 2
    income_tax: Decimal  # line 3
    ss_wages: Decimal  # 5a
    ss_tips: Decimal  # 5b
    medicare_wages: Decimal  # 5c
    high_wages: Decimal  # 5d
    employee: Decimal  # social security and Medicare tax taken from pay
    employer: Decimal

    @property
    def ours(self) -> bool:
        """Whether the app paid anybody in this quarter; otherwise it is the
        old payroll's quarter, and its Form 941 was the old payroll's too."""
        return any(p.day for p in self.pays)

    @property
    def fica(self) -> list[Decimal]:
        """Column 2 of lines 5a to 5d."""
        return [
            money(self.ss_wages * SS_RATE * 2),
            money(self.ss_tips * SS_RATE * 2),
            money(self.medicare_wages * MEDICARE_RATE * 2),
            money(self.high_wages * MEDICARE_ADDITIONAL_RATE),
        ]

    @property
    def before(self) -> Decimal:  # line 6
        return self.income_tax + sum(self.fica, ZERO)

    @property
    def cents(self) -> Decimal:  # line 7: the employees' share alone (Pub. 15, section 13)
        share = (self.ss_wages + self.ss_tips) * SS_RATE + self.medicare_wages * MEDICARE_RATE + self.high_wages * MEDICARE_ADDITIONAL_RATE
        return money(self.employee - share)

    @property
    def total(self) -> Decimal:  # line 12
        return self.before + self.cents


def _quarter(b: Books, quarter: int) -> Quarter:
    pays = b.in_quarter(quarter)

    def add(*names) -> Decimal:
        return sum((getattr(p, n) for p in pays for n in names), ZERO)

    return Quarter(
        pays,
        add("income_wages"),
        add("income_tax"),
        add("ss_wages"),
        add("ss_tips"),
        add("medicare_wages"),
        add("high_wages"),
        add("employee_ss", "employee_medicare"),
        add("employer_fica"),
    )


def form_941(db, year: int, quarter: int, answers: dict | None = None) -> Form:
    if quarter not in (1, 2, 3, 4):
        raise ValueError(f"quarter must be 1 to 4, got {quarter!r}")
    return _form_941(Books(db, year, answers), quarter)


def _form_941(b: Books, quarter: int) -> Form:
    q = _quarter(b, quarter)
    app = upstream_941.compute_941(b.db, b.year, quarter)
    f = Sheet("941", b.year, f"Q{quarter}", "Form 941, Employer's Quarterly Federal Tax Return", "Rev. March 2026")
    _employer(f, b, "EIN", "Name", "Address", "Trade name")
    _part_1(f, b, quarter, q, app)
    _deposits(f, b, quarter, q)
    _part_2(f, b, quarter, q)
    f.blank("17", "If your business has closed or you stopped paying wages", "Only on your last Form 941 ever.")
    f.blank("18", "If you're a seasonal employer and you don't have to file a return for every quarter of the year", "Only if you pay nobody for whole quarters every year.")
    f.blank("Part 4", "May we speak with your third-party designee?", "Your choice. Name your accountant here if the IRS may ask there.")
    f.blank("Part 5", "Sign here", "You sign, or whoever may sign for the company.")
    _checks_941(f, b, quarter, q, app)
    return f.form


def _part_1(f: Sheet, b: Books, quarter: int, q: Quarter, app: dict) -> None:
    pays = q.pays
    tips, gap, family, sick = _tip_doubt(b, pays), _tip_gap(b, pays), _family_doubt(b, pays), _sick_doubt(b, pays)
    day = ("Mar. 12", "June 12", "Sept. 12", "Dec. 12")[quarter - 1]
    old = app["line_1_opening_employees"]
    working, only_bonus = b.on_the_payroll(upstream_941.line_1_date(b.year, quarter))
    away = _elsewhere(b.elsewhere.quarter(quarter))
    piled, limits = b.elsewhere.piled(quarter), None if away else b.elsewhere.limits(quarter)
    nothing = None if away or piled else b.elsewhere.nothing_yet(quarter)
    odd, odd_all = _odd(b, quarter=quarter)
    f.standing = [x for x in (away, *(Doubt(text) for text in (piled, nothing) if text), *odd_all) if x]
    bonus = only_bonus and Doubt(f"{_names(b.db.get(Employee, i).full_name for i in sorted(only_bonus))} had only a bonus for that time and is not counted. Add who was at work then.")
    f.put(
        "1",
        f"Number of employees who received wages, tips, or other compensation for the pay period including: {day} (Quarter {quarter})",
        str(len(working)),
        old and Doubt(f"{old} more had pay before you started here. Add those who were on the payroll on {day}."),
        bonus,
        (away or piled or nothing) and f.standing[0],
    )
    f.put("2", "Wages, tips, and other compensation", q.wages, _lack(b.wage_gap(quarter=quarter)), _check_doubt(b.wage_doubt(quarter=quarter)), *odd, gap, sick, zero=True)
    untaxed = _check_doubt(b.tax_doubt(quarter=quarter))
    f.put("3", "Federal income tax withheld from wages, tips, and other compensation", q.income_tax, untaxed, zero=bool(untaxed))
    none = not (q.ss_wages or q.ss_tips or q.medicare_wages) and bool(q.wages)
    limited = limits and Doubt(limits, elsewhere.KEY)
    lack, low = _lack(b.fica_gap(quarter=quarter)), [*_fica_doubts(b, quarter), limited]
    base, high = lack or _lack(b.base_gap(quarter)), _lack(b.high_gap(quarter))
    off = _off_doubt(b, pays)
    label = "If no wages, tips, and other compensation are subject to social security or Medicare tax"
    if none and lack:
        f.ask("4", label, lack.text)
    else:
        f.tick("4", label, none, family, note="Then go to line 6." if none else "Your pay is subject to these taxes, so leave the box empty.")
    first, second, third, fourth = q.fica
    f.put("5a.1", "Taxable social security wages, column 1", q.ss_wages, base, limited, tips, family, sick)
    f.put("5a.2", "Taxable social security wages, column 2 (× 0.124)", first, base, limited, tips, family, sick)
    if tips and b.tips_open:
        f.ask("5b.1", "Taxable social security tips, column 1", tips.text, tips.key)
        f.ask("5b.2", "Taxable social security tips, column 2 (× 0.124)", tips.text, tips.key)
    elif b.tips_open and pays:
        f.ask("5b.1", "Taxable social security tips, column 1", "Did anyone get tips?", "tip_items")
        f.ask("5b.2", "Taxable social security tips, column 2 (× 0.124)", "Did anyone get tips?", "tip_items")
    elif b.tips_missing and pays and not q.ss_tips:
        f.ask("5b.1", "Taxable social security tips, column 1", tips.text, tips.key)
        f.ask("5b.2", "Taxable social security tips, column 2 (× 0.124)", tips.text, tips.key)
    else:
        over = _lack(b.base_gap(quarter)) if q.ss_tips else None
        f.put("5b.1", "Taxable social security tips, column 1", q.ss_tips, over, limited if q.ss_tips else None, tips, family)
        f.put("5b.2", "Taxable social security tips, column 2 (× 0.124)", second, over, limited if q.ss_tips else None, tips, family)
    f.put("5c.1", "Taxable Medicare wages & tips, column 1", q.medicare_wages, lack, gap, family, sick)
    f.put("5c.2", "Taxable Medicare wages & tips, column 2 (× 0.029)", third, lack, gap, family, sick)
    f.put("5d.1", "Taxable wages & tips subject to Additional Medicare Tax withholding, column 1", q.high_wages, high, limited, gap, family, sick, zero=bool(limited))
    f.put("5d.2", "Taxable wages & tips subject to Additional Medicare Tax withholding, column 2 (× 0.009)", fourth, high, limited, gap, family, sick, zero=bool(limited))
    f.put("5e", "Total social security and Medicare taxes. Add Column 2 from lines 5a, 5b, 5c, and 5d", sum(q.fica, ZERO), *low, tips, family, sick)
    f.blank("5f", "Section 3121(q) Notice and Demand—Tax due on unreported tips", "Only if the IRS sent you this notice.")
    f.put("6", "Total taxes before adjustments. Add lines 3, 5e, and 5f", q.before, *low, untaxed, tips, family, sick)
    cents = "Current quarter's adjustment for fractions of cents"
    if off:
        f.ask("7", cents, f"{off.text} The app's own paychecks come to {said(q.cents)}.")
    else:
        f.put("7", cents, q.cents, *low, tips, family, note="Rounding on the paychecks, the employees' share only." if q.cents else None)
    answer = b.answers.yes("sick_pay")
    label = "Current quarter's adjustment for sick pay"
    if answer is None and pays:
        f.ask("8", label, "Did an insurance company pay sick pay to one of your people?", "sick_pay")
    elif answer and pays:
        f.ask("8", label, "It comes from the insurance company's statement. Your accountant can help.", "sick_pay")
    else:
        f.blank("8", label, "No sick pay from an insurance company.")
    f.blank("9", "Current quarter's adjustments for tips and group-term life insurance", "Only if you could not take an employee's share of the tax out of the pay.")
    after = (*low, untaxed, off, tips, family, sick)
    f.put("10", "Total taxes after adjustments. Combine lines 6 through 9", q.total, *after)
    f.blank("11", "Qualified small business payroll tax credit for increasing research activities. Attach Form 8974", "Only with Form 8974.")
    f.put("12", "Total taxes after adjustments and nonrefundable credits. Subtract line 11 from line 10", q.total, *after, zero=True)
    f.standing = []  # the rest goes by line 12


def _deposits(f: Sheet, b: Books, quarter: int, q: Quarter) -> None:
    label = "Total deposits for this quarter, including overpayment applied from a prior quarter and overpayments applied from Form 941-X, 941-X (PR), or 944-X filed in the current quarter"
    due, over = "Balance due. If line 12 is more than line 13, enter the difference", "Overpayment. If line 13 is more than line 12, enter the difference"
    paid = b.answers.money("deposits", f"quarter:{quarter}")
    if paid is None and q.total and not q.ours:
        f.ask("13", label, OLD_PAYROLL)
    elif paid is None and q.total:
        f.ask("13", label, "All payroll tax you sent the IRS for this quarter, also when you sent it later.", "deposits", f"quarter:{quarter}")
    elif paid is None and f.form.get("12").state == "proposal":
        f.ask("13", label, "The books have no payroll tax for this quarter. See line 12.")
    else:
        f.put("13", label, paid or ZERO)
    if f.form.get("13").state == "ask":
        f.ask("14", due, "Comes from line 13.")
        f.ask("15a", over, "Comes from line 13.")
    else:
        _balance(f, "14", due, "15a", over, f.form.get("12"), paid or ZERO)
    f.blank("15b", "Check one: Apply to next return. / Send a refund.", "Only with an overpayment.")
    f.blank("15c-15e", "Routing number, type, account number", "Only for a refund. Type your bank numbers on the form itself, not here.")


def _balance(f: Sheet, due_line, due, over_line, over, twelve: Line, paid: Decimal) -> None:
    left = twelve.value - paid
    doubt = Doubt(twelve.note, twelve.key, twelve.about) if twelve.state == "proposal" else None
    small = "Under $1: nothing to pay." if ZERO < left < 1 else None
    f.put(due_line, due, max(ZERO, left), doubt, note=small, sure=True)
    f.put(over_line, over, max(ZERO, -left), doubt, sure=True)


def _quarter_months(quarter: int) -> list[int]:
    return [3 * quarter - 2, 3 * quarter - 1, 3 * quarter]


@dataclass
class When:
    """The quarter's tax by day and by month paid."""

    days: list
    months: dict  # {month: amount, or None when it has to be asked}
    old: Decimal  # tax of the old payroll, which has no days
    old_months: list  # the months to ask about
    ours: bool
    wrong: str | None = None


def _when(b: Books, quarter: int, q: Quarter) -> When:
    days: dict = {}
    for p in q.pays:
        if p.day:
            days[p.day] = days.get(p.day, ZERO) + p.tax
    months = {m: ZERO for m in _quarter_months(quarter)}
    for day, tax in days.items():
        months[day.month] += tax
    old, unplaced, ask, start = ZERO, ZERO, set(), _quarter_months(quarter)[0]
    for p in q.pays:
        if p.day or not p.tax:
            continue
        old += p.tax
        if p.until and quarter_of(p.until) == quarter and p.until.month == start:
            months[start] += p.tax  # it covers only the first month
        else:
            unplaced += p.tax
            last = p.until.month if p.until and quarter_of(p.until) == quarter else 3 * quarter
            ask |= set(range(start, last + 1))
    wrong = None
    if unplaced:
        given = {m: b.answers.money("old_payroll_tax", f"month:{m}") for m in sorted(ask)}
        if None in given.values():
            months.update({m: None for m in ask})
        elif abs(sum(given.values(), ZERO) - unplaced) > Decimal("0.05"):
            wrong = f"The months of your old payroll come to {said(sum(given.values(), ZERO))}. The opening balance has {said(unplaced)}."
            months.update({m: None for m in ask})
        else:
            for m, amount in given.items():
                months[m] += amount
    # the cents of line 7 go where the last pay was, so that all adds up
    rest = q.total - sum((p.tax for p in q.pays), ZERO)
    if days:
        last = max(days)
        days[last] += rest
        if months[last.month] is not None:
            months[last.month] += rest
    elif None not in months.values() and q.pays:
        filled = [m for m, v in months.items() if v] or [start]
        months[filled[-1]] += q.total - sum(months.values(), ZERO)
    return When(sorted((k, money(v)) for k, v in days.items()), {m: v if v is None else money(v) for m, v in months.items()}, old, sorted(ask) if unplaced else [], q.ours, wrong)


def _small_before(b: Books, quarter: int) -> bool | None:
    """Whether line 12 of the quarter before was under $2,500; None: ask."""
    if quarter > 1 and b.in_quarter(quarter - 1):
        return _quarter(b, quarter - 1).total < SMALL
    return b.small_before(quarter)


def _big_month(b: Books, quarter: int) -> int | None:
    """The first month up to this quarter in which the tax of the old payroll,
    which has no days, and of the app together came to $100,000."""
    if b.answers.get("deposit_schedule") == "semiweekly":
        return None  # then the days decide
    for n in range(1, quarter + 1):
        when = _when(b, n, _quarter(b, n))
        full = [m for m, tax in when.months.items() if when.old and tax is not None and tax >= NEXT_DAY]
        if full:
            return full[0]
    return None


def _next_day_due(b: Books, quarter: int) -> bool:
    """Whether tax of this quarter had to be paid the next business day: then
    line 12 of the quarter before does not count on line 16. After it nobody
    is a small or a monthly depositor for the rest of the year."""
    since, days = b.big_days(quarter)
    return bool(since and since.year == b.year or any(quarter_of(day) == quarter for day, _ in days) or _big_month(b, quarter))


def _schedule(b: Books, quarter: int, q: Quarter) -> tuple[str | None, str | None]:
    """(small, monthly, semiweekly or None: ask, a sentence why)"""
    (since, days), month = b.big_days(quarter), _big_month(b, quarter)
    now = any(quarter_of(day) == quarter for day, _ in days) or month in _quarter_months(quarter)
    if not now:
        if q.total < SMALL:
            return "small", None
        if _small_before(b, quarter) and (q.total < NEXT_DAY or all(p.day for p in q.pays)):
            return "small", "The quarter before was under $2,500."
    then = "That makes you a semiweekly depositor for the rest of that year and for the next one."
    if since:
        return "semiweekly", f"By {spoken(since)} the tax of one month had reached $100,000. {then}"
    if month:
        return "semiweekly", f"In {month_name[month]} the tax, with that of your old payroll, reached $100,000. {then}"
    answer = b.answers.get("deposit_schedule")
    return (answer, None) if answer in ("monthly", "semiweekly") else (None, None)


def _part_2(f: Sheet, b: Books, quarter: int, q: Quarter) -> None:
    when = _when(b, quarter, q)
    schedule, why = _schedule(b, quarter, q)
    f.form.days = when.days
    twelve = f.form.get("12")
    doubt = Doubt(twelve.note, twelve.key, twelve.about) if twelve.state == "proposal" else None
    # the quarter before is not in the books: the first box may be the right one
    unknown = schedule != "small" and q.ours and not _next_day_due(b, quarter) and _small_before(b, quarter) is None
    first = Doubt("Say first if line 12 of the form for the quarter before was under $2,500.", "small_before", f"quarter:{quarter}") if unknown else None
    old = max((sum((p.tax for p in b.in_quarter(n) if not p.day), ZERO) for n in range(1, quarter + 1)), default=ZERO)
    many = Doubt("Your old payroll had $100,000 of tax or more in a quarter. If that much came together within one month, you are a semiweekly depositor.") if schedule == "monthly" and old >= NEXT_DAY else None
    boxes = (
        ("16.1", "small", "Line 12 on this return is less than $2,500 or line 12 on the return for the prior quarter was less than $2,500, and you didn't incur a $100,000 next-day deposit obligation during the current quarter"),
        ("16.2", "monthly", "You were a monthly schedule depositor for the entire quarter"),
        ("16.3", "semiweekly", "You were a semiweekly schedule depositor for any part of this quarter"),
    )
    # a quarter is called small by its line 12: no surer than that line
    if schedule == "small":
        lacks = b.fica_gap(quarter=quarter - 1) or b.base_gap(quarter - 1) or b.tax_doubt(quarter=quarter - 1) or (b.elsewhere.quarter(quarter - 1) or [None])[0]
        first = doubt if why is None else _check_doubt(lacks and f"The quarter before may be another sum: {lacks}")
    for line, name, label in boxes:
        if name == "small" and schedule != "small" and first:
            f.ask(line, label, "Was line 12 of the form for the quarter before under $2,500?", first.key, first.about)
        elif schedule is None and name != "small" and not q.ours:
            f.ask(line, label, OLD_PAYROLL)
        elif schedule is None and name != "small":
            f.ask(line, label, "How does the IRS want your payroll tax: once a month, or a few days after each pay day?", "deposit_schedule")
        else:
            f.tick(line, label, schedule == name, first, many, note=why if schedule == name else None)
    if schedule in ("small", "semiweekly"):
        note = "Leave the months empty and fill in Schedule B." if schedule != "small" else "Leave the months empty, unless line 12 comes to $2,500 or more." if first else "Leave the months empty."
        for n in (1, 2, 3):
            f.blank(f"16.month{n}", f"Tax liability: Month {n}", note)
        f.blank("16.total", "Total liability for quarter", note)
    else:
        ifs = None if schedule else "Only if you pay once a month."
        for n, month in enumerate(_quarter_months(quarter), 1):
            _month_line(f, f"16.month{n}", f"Tax liability: Month {n}", when, month, doubt, ifs)
        f.put("16.total", "Total liability for quarter", q.total, doubt, note=ifs)
    if schedule == "semiweekly":
        _schedule_b(f, quarter, q, when, doubt)
    if when.wrong:
        f.check("stop", when.wrong)
    elif None not in when.months.values() and q.total:
        level = "ok" if sum(when.months.values(), ZERO) == q.total else "stop"
        f.check(level, "The tax of the three months adds up to line 12." if level == "ok" else "The tax of the three months does not add up to line 12.")


def _month_line(f, line, label, when: When, month: int, doubt, note=None, part="") -> None:
    if when.months[month] is None:
        text = f"Your old payroll paid people in {month_name[month]} too. Its reports say how much tax that was."
        if when.ours:
            f.ask(line, label, text, "old_payroll_tax", f"month:{month}", part)
        else:
            f.ask(line, label, text, part=part)
    else:
        f.put(line, label, when.months[month], doubt, note=" ".join(x for x in (month_name[month] + ".", note) if x), part=part)


def _schedule_b(f: Sheet, quarter: int, q: Quarter, when: When, doubt) -> None:
    if when.old:
        f.ask("B.old", "Days before you started here", f"Your old payroll's own Schedule B has them: {said(when.old)} in all.", part=SCHEDULE_B)
    for n, month in enumerate(_quarter_months(quarter), 1):
        for day, tax in when.days:
            if day.month == month and tax:
                f.put(f"B.{n}.{day.day}", f"Month {n}, day {day.day}", tax, doubt, note=spoken(day), part=SCHEDULE_B)
        _month_line(f, f"B.{n}", f"Tax liability for Month {n}", when, month, doubt, part=SCHEDULE_B)
    f.put("B.total", "Total liability for the quarter", q.total, doubt, note="The same as line 12.", part=SCHEDULE_B)


def _rounding(pays) -> Decimal:
    """The most that rounding can add up to on these paychecks: half a cent
    for each of two taxes; an old quarter stands for 14 paychecks."""
    return Decimal("0.01") * sum(1 if p.day else 14 for p in pays) + Decimal("0.01")


def _drafts(f: Sheet, b: Books, quarter: int | None = None) -> None:
    for run in b.drafts:
        if quarter in (None, quarter_of(run.pay_date)):
            f.check("warn", f"The pay run for {spoken(run.pay_date)} is still a draft. It is not in these figures.")


def _not_over(f: Sheet, b: Books) -> None:
    if _today() <= date(b.year, 12, 31):
        f.check("warn", "The year is not over yet. The figures change with the next pay run.")


def _checks_941(f: Sheet, b: Books, quarter: int, q: Quarter, app: dict) -> None:
    kind = b.answers.get("form_941_or_944")
    if kind == "944":
        f.check("stop", "You file Form 944 once a year, not Form 941. The figures are the same, but the lines have other numbers.")
    said_ = b.elsewhere.quarter(quarter)
    if said_ and said_[1]:
        f.check("stop", f"{said_[0]} {elsewhere.ENTER}")
    if text := b.elsewhere.piled(quarter):
        f.check("stop", f"{text} See Employees, Opening YTD.")
    if text := b.elsewhere.nothing_yet(quarter):
        f.check("warn", f"{text} Ask your accountant whether the IRS wants this form.")
    elif not q.pays and not said_:
        f.check("warn", "No pay in this quarter. The IRS still wants this form, with zeros, unless you are a seasonal employer or sent your last Form 941 earlier.")
    if _today() <= date(b.year, 12, 31) and quarter_of(_today()) == quarter and _today().year == b.year:
        f.check("warn", "This quarter is not over yet. The figures change with the next pay run.")
    _drafts(f, b, quarter)
    gap = b.fica_gap(quarter=quarter)
    if gap:
        f.check("stop", f"{gap} Lines 4 to 12 are not right without them.")
    if before := b.base_gap(quarter):
        f.check("stop", f"{before} They decide what is over the wage base now, on lines 5a to 12.")
    if pay := b.wage_gap(quarter=quarter):
        f.check("stop", f"{pay} Line 2 is not right without it.")
    for text in _off(b, q.pays):
        f.check("stop", f"{text} Pay it back or take it, on a pay run, before you file.")
    if q.pays and not q.ours:
        f.check("warn", "All pay of this quarter came through your old payroll. It may have sent this form already.")
    share = q.employer - (q.ss_wages + q.ss_tips) * SS_RATE - q.medicare_wages * MEDICARE_RATE
    if max(abs(share), abs(q.cents)) > _rounding(q.pays) and not gap and not _off(b, q.pays):
        f.check("stop", "The tax on the paychecks is not 6.2% and 1.45% of the wages, and rounding does not explain it. Have it looked at before you file.")
    if b.tips_missing and q.pays:
        f.check("stop", "Your tips are not in payroll, so these figures are too low. Enter them on a pay run first.")
    if b.answers.yes("sick_pay") and q.pays:
        f.check("stop", "An insurance company paid sick pay. Get its statement; lines 2, 5a, 5c and 8 change with it.")
    big = [(day, sure) for day, sure in b.big_days(quarter)[1] if quarter_of(day) == quarter]
    if big:
        on = f"By {_names(spoken(day) for day, _ in big)} the tax had reached $100,000{'' if len(big) == 1 else ' each time'}."
        f.check("warn", f"{on} It had to be paid the next business day{'' if all(sure for _, sure in big) else ', if you send the tax once a month'}.")
    month = _big_month(b, quarter)
    if month in _quarter_months(quarter) and not big:
        f.check("warn", f"In {month_name[month]} the tax, with that of your old payroll, reached $100,000. From that day on it had to be paid the next business day.")
    _wrongly_taken(f, b, q.pays)

    f.differs("2", app["total_wages"], money(q.wages), "Somebody's opening balance has more deductions than pay. The app's own print takes the difference off everybody's pay.")
    if app["social_security_wages"] != money(q.ss_wages):
        why = "The app's own print counts tips as wages. The form wants tips on line 5b." if q.ss_tips else "The app's own print counts the pay of a child of yours, which is free of this tax."
        f.differs("5a.1", app["social_security_wages"], money(q.ss_wages), why)
    f.differs("5c.1", app["medicare_wages"], money(q.medicare_wages), "The app's own print counts the pay of a child of yours, which is free of this tax.")
    cents = "The app's own print counts the rounding of both shares. The form wants the employees' share only."
    f.differs("7", app["fractions_of_cents"], q.cents, cents)
    f.differs("12", app["total_tax_liability"], q.total, cents if abs(app["total_tax_liability"] - q.total) < 1 else "Because of the lines above.")
    for n, theirs in enumerate(app["month_liability"], 1):
        row = f.form.get(f"16.month{n}")
        if row and row.value is not None:
            old = "The app's own print has the tax of your old payroll on a line of its own, without its months." if app["opening_liability"] else "Because of the lines above."
            f.differs(f"16, month {n}", theirs, row.value, cents if abs(theirs - row.value) < 1 else old)


# -- Form 940 -------------------------------------------------------------------


@dataclass
class Unemployment:
    """Lines 7 to 12 and Schedule A."""

    states: list[str]
    exempt: set  # employees no state unemployment tax was paid for
    everybody: bool  # line 9: nobody was covered by a state
    late: bool
    line_8: Decimal
    line_9: Decimal
    line_10: Decimal | None  # None: the worksheet needs figures from the state
    line_10_doubt: Doubt | None
    schedule_a: dict  # {state: (wages, rate, reduction)}
    line_11: Decimal

    @property
    def line_12(self) -> Decimal | None:
        if self.line_10 is None:
            return None
        return self.line_8 + self.line_9 + self.line_10 + self.line_11


def _unemployment(b: Books) -> Unemployment:
    futa = b.futa
    picked = b.answers.many("exempt_wages") or []
    exempt = {int(p.split(":")[1]) for p in picked if p.startswith("employee:") and p.split(":")[1].isdigit()} & set(b.people)
    working = {i for i, wages in futa.by_employee.items() if wages}
    # a pay item can be free of the state's tax: the books say that by themselves
    everybody = "all" in picked or bool(working) and working <= exempt or futa.taxable > 0 and money(futa.free) == money(futa.taxable)
    covered = set() if everybody else {st for st in futa.states if _covered(b, st, exempt)}
    late = b.answers.yes("sut_paid_on_time") is False
    ten, doubt = ZERO, None
    if futa.taxable and not everybody:
        if late:
            ten = None
        elif exempt & working or futa.free:
            ten, doubt = _worksheet(b, exempt)
    schedule = {}
    for state in sorted(covered):
        rate = upstream_940.credit_reduction_rate(b.year, state)
        if rate:
            wages = sum((w for (st, i), w in futa.by_state.items() if st == state and i not in exempt), ZERO)
            schedule[state] = (money(wages), rate, money(money(wages) * rate))
    return Unemployment(
        states=sorted(covered),
        exempt=exempt,
        everybody=everybody,
        late=late,
        line_8=money(futa.taxable * FUTA_RATE),
        line_9=money(futa.taxable * STATE_CREDIT) if everybody else ZERO,
        line_10=ten,
        line_10_doubt=doubt,
        schedule_a=schedule,
        line_11=sum((row[2] for row in schedule.values()), ZERO),
    )


def _covered(b: Books, state: str, exempt: set) -> bool:
    here = {s.employee_id for s in b.stubs if w2_w3._stub_state(s, None).strip() == state and stub_taxable_wages(s)["suta"]}
    here |= {i for (st, i), wages in b.futa.by_state.items() if st == state and wages}
    return bool(here - exempt)


def _worksheet(b: Books, exempt: set) -> tuple[Decimal, Doubt | None]:
    """Line 10 when some wages had no state unemployment tax and all of it was
    paid on time. Tax paid plus the additional credit is then 5.4% of the
    wages the state taxes, or more when the state's rate is above 5.4%."""
    taxed = ZERO
    for quarter in (1, 2, 3, 4):
        for row in state_sui.compute_sui(b.db, b.year, quarter)["employees"]:
            if row["employee_id"] not in exempt:
                taxed += row["suta_taxable_wages"]
    left = money(max(ZERO, (b.futa.taxable - taxed) * STATE_CREDIT))
    if not left:
        return ZERO, None
    return left, Doubt("Worked out for state tax rates of 5.4% or less. With a higher rate it is less: use the worksheet for line 10 in the IRS instructions.")


def form_940(db, year: int, answers: dict | None = None) -> Form:
    return _form_940(Books(db, year, answers))


def _form_940(b: Books) -> Form:
    year, futa, u = b.year, b.futa, _unemployment(b)
    app = upstream_940.compute_940(b.db, year)
    f = Sheet("940", year, None, "Form 940, Employer's Annual Federal Unemployment (FUTA) Tax Return", "2026")
    _employer(f, b, "EIN", "Name", "Address", "Trade name")
    for box, label in (("a", "Amended"), ("b", "Successor employer"), ("d", "Final: Business closed or stopped paying wages")):
        f.blank(box, label, "Only if it applies to you.")
    f.tick("c", f"No payments to employees in {year}", not futa.total, note=None if futa.total else "Then sign and send the form.")
    family = _family_doubt(b, b.pays, taken=False)
    f.standing = [x for x in (_elsewhere(b.elsewhere.year()), *_odd(b)[1]) if x]
    _states_940(f, b, u)
    _parts_2_and_3(f, b, u, family)
    _parts_4_and_5(f, b, u)
    _schedule_a(f, b, u, family)
    _checks_940(f, b, u, app)
    return f.form


def _state_doubt(b: Books) -> Doubt | None:
    if b.futa.no_state:
        return Doubt(f"{said(b.futa.no_state)} of these wages have no work state. Set it on the employee.")
    return None


def _split_doubt(b: Books) -> Doubt | None:
    """Whether the state of the old payroll's wages could change the tax."""
    states = b.futa.states
    if b.futa.credit_state_guessed and any(upstream_940.credit_reduction_rate(b.year, s) for s in states):
        return Doubt(" ".join(dict.fromkeys(b.futa.credit_state_guessed)) + " We shared it out by the wages of each state.")
    return None


def _states_940(f: Sheet, b: Books, u: Unemployment) -> None:
    one = "If you had to pay state unemployment tax in one state only, enter the state abbreviation"
    more = "If you had to pay state unemployment tax in more than one state, you are a multi-state employer"
    note = "Everybody was free of state unemployment tax." if u.everybody else "No pay in any state."
    doubt, unsaid = _state_doubt(b), _unsaid(b)
    if len(u.states) == 1:
        f.put("1a", one, u.states[0], doubt, unsaid, *f.standing)
    elif u.states:
        f.blank("1a", one, "You had more than one state: use line 1b.")
    elif b.futa.no_state and not u.everybody:
        f.ask("1a", one, doubt.text)
    elif unsaid and not u.everybody:
        f.ask("1a", one, unsaid.text)
    else:
        f.blank("1a", one, note)
    f.tick("1b", more, len(u.states) > 1, *f.standing, note=f"{_names(u.states)}. Fill in Schedule A." if len(u.states) > 1 else None)
    reduced = "If you paid wages in a state that is subject to CREDIT REDUCTION"
    if unsaid and not u.schedule_a and not u.everybody and any(upstream_940.credit_reduction_rate(b.year, s) for s in b.futa.states):
        f.ask("2", reduced, unsaid.text)
        return
    f.tick("2", reduced, bool(u.schedule_a), note=f"{_names(u.schedule_a)}. Fill in Schedule A." if u.schedule_a else None)


KINDS_940 = {"4a": "Fringe benefits", "4b": "Group-term life insurance", "4c": "Retirement/Pension", "4d": "Dependent care", "4e": "Other"}


def _parts_2_and_3(f: Sheet, b: Books, u: Unemployment, family) -> None:
    futa = b.futa
    gap, sick = _tip_gap(b, b.pays), _sick_doubt(b, b.pays)
    old = Doubt(" ".join(dict.fromkeys(futa.guessed)) + ("" if futa.unsaid else " The tax is the same either way.")) if futa.guessed else None
    unsaid, no_pay = _unsaid(b), _lack(b.wage_gap())
    free = _free_doubt(b)
    f.put("3", "Total payments to all employees", futa.total, no_pay, gap, sick, note="With what you paid into benefits. Those payments come off again on line 4." if futa.gifts else None)
    f.put("4", "Payments exempt from FUTA tax", futa.exempt, no_pay, unsaid, old, family, sick)
    for box, label in KINDS_940.items():
        guess = Doubt("The books say that it was free of this tax, not why." if box == "4e" else "Going by the name of the benefit.") if futa.kinds.get(box) else None
        f.tick(box, label, box in futa.kinds and bool(futa.exempt), guess)
    over = futa.total - futa.exempt - futa.taxable
    f.put("5", "Total of payments made to each employee in excess of $7,000", over, no_pay, unsaid, old, family, sick, gap)
    f.put("6", "Subtotal (line 4 + line 5 = line 6)", futa.total - futa.taxable, no_pay, unsaid, family, sick, gap)
    f.put("7", "Total taxable FUTA wages (line 3 – line 6 = line 7)", futa.taxable, unsaid, family, sick, gap)
    f.put("8", "FUTA tax before adjustments (line 7 × 0.006 = line 8)", u.line_8, unsaid, family, sick, gap)

    nine = "If ALL of the taxable FUTA wages you paid were excluded from state unemployment tax, multiply line 7 by 0.054"
    ten = "If SOME of the taxable FUTA wages you paid were excluded from state unemployment tax, OR you paid ANY state unemployment tax late, complete the worksheet"
    eleven = "If credit reduction applies, enter the total from Schedule A (Form 940)"
    if not futa.taxable:
        for line, label in (("9", nine), ("10", ten), ("11", eleven)):
            f.put(line, label, ZERO, unsaid)
        return
    if b.answers.get("exempt_wages") is None:
        f.ask("9", nine, "Was anybody's pay free of state unemployment tax?", "exempt_wages")
    elif u.everybody:
        f.put("9", nine, u.line_9, unsaid, family, None if "all" in (b.answers.many("exempt_wages") or []) else free)
    else:
        f.blank("9", nine, "Your state taxed at least some of the pay.")
    if u.everybody:
        f.blank("10", ten, "Empty when line 9 is filled in.")
        f.blank("11", eleven, "Empty when line 9 is filled in.")
        return
    if b.answers.get("sut_paid_on_time") is not None and b.answers.get("exempt_wages") is None:
        f.ask("10", ten, "Was anybody's pay free of state unemployment tax?", "exempt_wages")
    elif b.answers.get("sut_paid_on_time") is None:
        f.ask("10", ten, f"Is all state unemployment tax for {b.year} paid by {LAST_DAY}?", "sut_paid_on_time")
    elif u.line_10 is None:
        f.ask("10", ten, "Late state tax counts for less. The worksheet for line 10 is in the IRS instructions; your accountant can fill it in with you.")
    else:
        f.put("10", ten, u.line_10, u.line_10_doubt, free, unsaid, family)
    if _state_doubt(b) and not u.line_11:
        f.ask("11", eleven, _state_doubt(b).text)
    else:
        f.put("11", eleven, u.line_11, *_reduction_doubts(b, family))


def _reduction_doubts(b: Books, family) -> list:
    unsure = Doubt("Say first if anybody's pay was free of state unemployment tax.", "exempt_wages") if b.answers.get("exempt_wages") is None else None
    return [family, unsure, _free_doubt(b), _unsaid(b), _state_doubt(b), _split_doubt(b), _tip_gap(b, b.pays), _sick_doubt(b, b.pays)]


def _unsaid(b: Books) -> Doubt | None:
    """An opening balance that does not say all of the pay that counts."""
    return Doubt(" ".join(b.futa.unsaid), raises=True) if b.futa.unsaid else None


def _free_doubt(b: Books) -> Doubt | None:
    if not b.futa.free:
        return None
    return Doubt(f"{said(b.futa.free)} of the wages on line 7 is free of state unemployment tax in the books{f' ({_names(b.futa.free_items)})' if b.futa.free_items else ''}. Look at your state report: is it so?")


def _parts_4_and_5(f: Sheet, b: Books, u: Unemployment) -> None:
    twelve = "Total FUTA tax after adjustments (lines 8 + 9 + 10 + 11 = line 12)"
    deposited = "FUTA tax deposited for the year, including any overpayment applied from a prior year"
    due, over = "Balance due. If line 12 is more than line 13, enter the excess on line 14", "Overpayment. If line 13 is more than line 12, enter the difference"
    total = u.line_12
    rows = [row for row in (f.form.get(n) for n in ("8", "9", "10", "11")) if row.state in ("proposal", "ask")]
    # one reason for each question: lines 9 and 11 can wait for the same one
    doubts = list({row.key or row.note: Doubt(row.note, row.key, row.about, raises=row.state == "ask") for row in rows}.values())
    if total is None:
        f.ask("12", twelve, "Comes from line 10.")
    else:
        f.put("12", twelve, total, *doubts)
    if f.form.get("12").state == "ask":
        total = None  # nothing counts yet, and something is missing
    paid = b.answers.money("futa_deposits")
    if paid is None and total is None and not b.futa.taxable:
        f.ask("13", deposited, f"All federal unemployment tax you sent the IRS for {b.year}.")
    elif paid is None and b.futa.taxable:
        f.ask("13", deposited, f"All federal unemployment tax you sent the IRS for {b.year}.", "futa_deposits")
    else:
        f.put("13", deposited, paid or ZERO, sure=paid is not None)
    if total is None or (paid is None and b.futa.taxable):
        f.ask("14", due, "Comes from lines 12 and 13.")
        f.ask("15a", over, "Comes from lines 12 and 13.")
    elif not total:
        f.blank("14", due, EMPTY)
        f.put("15a", over, paid or ZERO, sure=True)
    else:
        _balance(f, "14", due, "15a", over, f.form.get("12"), paid or ZERO)
    f.blank("15b", "Check one: Apply to next return. / Send a refund.", "Only with an overpayment.")
    f.blank("15c-15e", "Routing number, type, account number", "Only for a refund. Type your bank numbers on the form itself, not here.")

    rows = [
        ("16a", "1st quarter (January 1–March 31)"),
        ("16b", "2nd quarter (April 1–June 30)"),
        ("16c", "3rd quarter (July 1–September 30)"),
        ("16d", "4th quarter (October 1–December 31)"),
        ("17", "Total tax liability for the year (lines 16a + 16b + 16c + 16d = line 17)"),
    ]
    if total is None:
        for line, label in rows:
            f.ask(line, label, "Comes from line 12.")
        return
    if total <= FUTA_BY_QUARTER:
        for line, label in rows:
            f.blank(line, label, "Only when line 12 is more than $500.")
        return
    rate = FUTA_RATE + STATE_CREDIT if u.everybody else FUTA_RATE
    parts = [money(b.futa.by_quarter[n] * rate) for n in (1, 2, 3)]
    parts.append(total - sum(parts, ZERO))
    piled = _check_doubt(b.elsewhere.piled())
    for (line, label), amount in zip(rows, [*parts, total], strict=True):
        f.put(line, label, amount, *doubts, piled if line != "17" else None)
    f.check("ok" if sum(parts, ZERO) == total else "stop", "Lines 16a to 16d add up to line 12.")
    if parts[3] < 0:
        f.check("stop", "Line 16d is below zero. Have the form looked at before you file.")


def _schedule_a(f: Sheet, b: Books, u: Unemployment, family) -> None:
    if len(u.states) < 2 and not u.schedule_a:
        return
    for state in u.states:
        f.put(state, f"{state}: you had to pay state unemployment tax there", TICK, part=SCHEDULE_A)
        if state in u.schedule_a:
            wages, rate, reduction = u.schedule_a[state]
            doubts = _reduction_doubts(b, family)
            f.put(f"{state}.wages", f"{state}: FUTA taxable wages", wages, *doubts, part=SCHEDULE_A, zero=True)
            f.put(f"{state}.rate", f"{state}: Reduction rate", str(rate).lstrip("0"), part=SCHEDULE_A)
            f.put(f"{state}.reduction", f"{state}: Credit reduction", reduction, *doubts, part=SCHEDULE_A, zero=True)
    f.put("total", "Total credit reduction", u.line_11, *_reduction_doubts(b, family), part=SCHEDULE_A, note="Goes to line 11 of Form 940." if u.line_11 else None)
    f.check("ok" if u.line_11 == sum((r[2] for r in u.schedule_a.values()), ZERO) else "stop", "Schedule A adds up to line 11.")


def _checks_940(f: Sheet, b: Books, u: Unemployment, app: dict) -> None:
    futa = b.futa
    if b.owner_kind == "" and b.settings.get("company_type") == "nonprofit":
        f.check("stop", "A charity under section 501(c)(3) does not pay this tax and does not send Form 940. Ask your accountant if you are one.")
    if ZERO < futa.total and max(futa.paid.values()) < SMALL_EMPLOYER:
        f.check("warn", "You paid less than $1,500 in every quarter. You may not need this form. It is needed if you had an employee in 20 or more weeks of this year or last year, or paid $1,500 or more in a quarter of last year.")
    for text in w2_w3.missing_work_state(b.db, b.year):
        f.check("stop", text)
    if u.late:
        f.check("stop", "State unemployment tax was or will be paid late. That makes the federal tax higher: line 10 has to be worked out.")
    elif b.answers.get("sut_paid_on_time") is None and futa.taxable:
        f.check("warn", f"Pay all state unemployment tax for {b.year} by {LAST_DAY}. Later, this tax gets higher.")
    if b.tips_missing:
        f.check("stop", "Your tips are not in payroll, so these figures are too low. Enter them on a pay run first.")
    _not_over(f, b)
    _drafts(f, b)
    if (said_ := b.elsewhere.year()) and said_[1]:
        f.check("stop", f"{said_[0]} {elsewhere.ENTER}")
    for text in [*futa.unsaid, *([gap] if (gap := b.wage_gap()) else [])]:
        f.check("stop", text)

    kin = any(FAMILY[b.family(i) or "no"][1] for i in b.people)
    counts = "The app's own print counts the pay of family members, which is free of this tax."
    old = "The app's own print splits the pay from before you started here in another way between lines 4 and 5. The tax is the same."
    f.differs("3", app["total_payments"], money(futa.total), old)
    for line, theirs in (("4", app["line_4_exempt_payments"]), ("5", app["line_5_over_wage_base"])):
        f.differs(line, theirs, money(futa.exempt if line == "4" else futa.total - futa.exempt - futa.taxable), counts if kin else old)
    boxes = ", ".join(row["box"] for row in app["line_4_boxes"]) or "none"
    ours = ", ".join(sorted(futa.kinds)) if futa.exempt and futa.kinds else "none"
    f.differs("4a-4e", boxes, ours, counts if kin else "The app's own print goes by the codes of the benefits, and this page by their names too.")
    f.differs("6", app["line_6_subtotal"], money(futa.total - futa.taxable), counts)
    f.differs("7", app["futa_taxable_wages"], money(futa.taxable), counts)
    f.differs("8", app["total_futa_tax"], u.line_8, "The app's own print adds up rounded paychecks. The form wants line 7 times 0.006.")
    if u.line_12 is not None:
        reduction = app.get("credit_reduction", ZERO)
        f.differs("11", reduction, u.line_11, "The app's own print goes by your company's state. The form goes by the state each person worked in.")
        f.differs("12", app.get("total_futa_tax_after_adjustments", app["total_futa_tax"]), u.line_12, "Because of the lines above.")


# -- Form W-2 -------------------------------------------------------------------


@dataclass
class Item:
    """One amount in box 12."""

    code: str
    amount: Decimal | None  # None: to be asked
    doubt: Doubt | None = None


def _benefit_items(b: Books, employee_id: int, w: dict) -> list[Item]:
    """Box 12 from the benefits: by their letters, and, as proposals, what has
    no letter and what the old payroll's opening balance leaves open."""
    sums = {row["code"]: row["amount"] for row in w.get("box12") or []}
    doubts: dict = {}
    if b.old_benefits_missing(employee_id):
        doubts |= dict.fromkeys(sums, ["The old payroll's amounts for it are not in the opening balance."])
    keys: dict = {}
    for code, (amount, names, asked) in b.by_name(employee_id).items():
        sums[code] = sums.get(code, ZERO) + money(amount)
        if names:
            one = f"{_names(repr(n) for n in names)} {'has' if len(names) == 1 else 'have'} no code for box 12 in the app. By name and kind it is code {code}. Say whether that is right, or set it under Benefits, W-2 box 12 code."
            doubts[code] = [*doubts.get(code, []), one]
            keys[code] = next(iter(asked), None)
    old = b.old_deferral(employee_id)
    if old:
        code = next((c for c in sums if c in DEFERRED_COMPENSATION), "D")
        sums[code] = sums.get(code, ZERO) + old
        doubts[code] = [f"With {said(old)} that the old payroll took before income tax but not before social security tax, as a retirement plan does. Its opening balance does not say for what."]
    in_order = sorted(sums, key=lambda c: (len(c), c))
    return [Item(c, sums[c], Doubt(" ".join(doubts[c]), keys.get(c)) if c in doubts else None) for c in in_order]


def _box_12(b: Books, employee_id: int, w: dict, pays) -> list[Item]:
    items = _benefit_items(b, employee_id, w)
    tips = sum((p.tips for p in pays), ZERO)
    if tips:
        items.append(Item("TP", money(tips), _tip_doubt(b, pays)))
    row, maybe = b.overtime.get(employee_id), b.maybe_overtime(employee_id)
    first = Doubt(f"Say first if {_names(repr(n) for n in maybe)} was overtime.", "overtime_items") if maybe else None
    if not row and first:
        items.append(Item("TT", None, first))
    elif row:
        about = f"employee:{employee_id}"
        settled = b.answers.money("overtime_ok", about)
        if settled is not None and first:
            items.append(Item("TT", settled, first))
        elif settled is None:
            items.append(Item("TT", row["amount"], Doubt("Our figure for the overtime half. Please confirm it.", "overtime_ok", about)))
        elif settled:
            items.append(Item("TT", settled))
    return items


def _forms_of(states: list, places: list, items: list) -> int:
    """How many W-2 forms one person needs: a form has room for two states,
    two localities and four amounts in box 12."""
    room = ((states, w2_w3.STATES_PER_FORM), (places, w2_w3.LOCALITIES_PER_FORM), (items, w2_w3.BOX12_PER_FORM))
    return max(1, *(-(-len(rows) // size) for rows, size in room))


def w2(db, year: int, employee_id: int, answers: dict | None = None) -> Form:
    """LookupError when this person has no W-2 for the year."""
    return _w2(Books(db, year, answers), employee_id)


def _w2(b: Books, employee_id: int) -> Form:
    w = b.w2s.get(employee_id)
    if w is None:
        raise LookupError(f"Employee {employee_id} has no W-2 for {b.year}")
    person, pays = b.people[employee_id], b.of(employee_id)
    f = Sheet("W-2", b.year, None, f"Form W-2, Wage and Tax Statement: {person.full_name}", str(b.year))
    last4 = f" It ends in {person.ssn_last_four}." if person.ssn_last_four else ""
    f.ask("a", "Employee's social security number", f"Look it up under Employees: open the person.{last4}" if person.has_full_ssn else f"The full number is not in the app. Take it from the person's card.{last4}")
    _employer(f, b, "b", "c", "c")
    f.blank("d", "Control number", "Not needed.")
    f.put("e.first", "Employee's first name and initial", person.first_name, note="As on the social security card.")
    f.put("e.last", "Last name", person.last_name, note="As on the social security card.")
    f.blank("e.suffix", "Suff.", "Leave it empty.")
    _home(f, person)
    f.standing = [x for x in (_elsewhere(b.elsewhere.of(employee_id)), *_odd(b, employee_id)[1]) if x]
    _wage_boxes(f, b, employee_id, w, pays)

    states, places, items = b.state_lines(employee_id), w.get("localities") or [], _box_12(b, employee_id, w, pays)
    forms = _forms_of(states, places, items)
    _more_boxes(f, b, employee_id, w, pays, items)
    _states_w2(f, b, person, states[:2], places[:2], "")
    for n in range(1, forms):
        part = f"Form {n + 1} of {forms}"
        _box_12_lines(f, items[4 * n : 4 * n + 4], part)
        _states_w2(f, b, person, states[2 * n : 2 * n + 2], places[2 * n : 2 * n + 2], part)
    if forms > 1:
        f.check("warn", f"This person needs {forms} W-2 forms. The others repeat boxes a to f and have only what is listed under them, nothing else.")
    _checks_w2(f, b, employee_id, w, pays)
    return f.form


def _home(f: Sheet, person) -> None:
    where = "Enter it under Employees: open the person."
    for tail, words in (("address1", "Employee's address"), ("address2", "Address, second line"), ("city", "City"), ("state", "State"), ("zip", "ZIP code")):
        value = (getattr(person, tail) or "").strip()
        value = state_code(value) if tail == "state" else value
        if value:
            f.put(f"f.{tail}", words, value)
        elif tail == "address2":
            f.blank(f"f.{tail}", words, "Only if there is one.")
        else:
            f.ask(f"f.{tail}", words, where)


def _wage_boxes(f: Sheet, b: Books, employee_id: int, w: dict, pays) -> None:
    tips, gap, family, sick = _tip_doubt(b, pays), _tip_gap(b, pays), _family_doubt(b, pays), _sick_doubt(b, pays)
    free = FAMILY[b.family(employee_id) or "no"][0]
    lack = _lack(b.fica_gap(employee_id))
    off = _off_doubt(b, pays)
    ss_tips = sum((p.ss_tips for p in pays), ZERO)

    def fica(box) -> Decimal:
        return ZERO if free else w[box]

    f.put("1", "Wages, tips, other compensation", w["box1_federal_wages"], _lack(b.wage_gap(employee_id)), _check_doubt(b.wage_doubt(employee_id)), *_odd(b, employee_id)[0], gap, sick)
    untaxed = _check_doubt(b.tax_doubt(employee_id))
    f.put("2", "Federal income tax withheld", w["box2_federal_tax_withheld"], untaxed, zero=bool(untaxed))
    f.put("3", "Social security wages", max(ZERO, fica("box3_ss_wages") - ss_tips), lack, tips, family, sick)
    f.put("4", "Social security tax withheld", fica("box4_ss_tax_withheld"), lack, off, gap, family)
    f.put("5", "Medicare wages and tips", fica("box5_medicare_wages"), lack, gap, family, sick)
    f.put("6", "Medicare tax withheld", fica("box6_medicare_tax_withheld"), lack, off, gap, family)
    if (b.tips_open and pays) or (b.tips_missing and not ss_tips):
        f.ask("7", "Social security tips", "Did anyone get tips?" if b.tips_open else tips.text, "tip_items")
    else:
        f.put("7", "Social security tips", ss_tips, tips, family, note=None if ss_tips else "No tips.")
    f.blank("8", "Allocated tips", "Only for large restaurants and bars that share out tips on Form 8027.")
    f.blank("9", "(no name)", "Always empty.")


def _more_boxes(f: Sheet, b: Books, employee_id: int, w: dict, pays, items) -> None:
    care, names = ZERO, []
    lines = [ln for p in pays if p.stub for ln in p.stub.benefits]
    lines += list(b.openings[employee_id].benefits) if employee_id in b.openings else []
    for ln in lines:
        named = ln if hasattr(ln, "code") else ln.benefit_code
        if benefit_kind(named, ln.benefit_code)[0] == "4d":
            care += d(ln.employee_amount) + d(ln.employer_amount)
            names += [named.name] if named.name not in names else []
    f.put("10", "Dependent care benefits", care, care and Doubt(f"Taken from {_names(names)}."), note=None if care else "Only if you helped to pay for the care of a child or relative.")
    f.blank("11", "Nonqualified plans", "Only for pay from a special deferred pay plan.")
    _box_12_lines(f, items[:4], "")

    f.blank("13.1", "Statutory employee", "Only for certain drivers, sales people and home workers.")
    about = "Is this person in a pension, SEP or other retirement plan of the company?"
    plan = b.answers.many("retirement_plan")
    guessed = next((x for x in items if x.code in RETIREMENT_PLAN and x.doubt), None)
    if w.get("box13_retirement_plan") or any(x.code in RETIREMENT_PLAN and not x.doubt for x in items):
        f.put("13.2", "Retirement plan", TICK)
    elif guessed and f"employee:{employee_id}" not in (plan or []):
        f.put("13.2", "Retirement plan", TICK, Doubt(f"Because of code {guessed.code} in box 12, which is not settled yet."))
    elif plan is None:
        f.ask("13.2", "Retirement plan", about, "retirement_plan")
    else:
        f.tick("13.2", "Retirement plan", f"employee:{employee_id}" in plan)
    sick = b.answers.yes("sick_pay")
    if sick is None:
        f.ask("13.3", "Third-party sick pay", "Did an insurance company pay sick pay to one of your people?", "sick_pay")
    elif sick:
        f.ask("13.3", "Third-party sick pay", "Tick it if the insurance company paid this person. Its statement says so.", "sick_pay")
    else:
        f.blank("13.3", "Third-party sick pay", "Leave this box empty.")

    other = [(row["label"], row["amount"]) for row in w.get("box14") or []]
    if w.get("box14_local_services_tax"):
        other.append(("LST", w["box14_local_services_tax"]))
    for label, amount in other:
        f.put(f"14a.{label}", f"Other: {label}", amount)
    premiums, _local = b.premiums(employee_id)
    before = employee_id in b.openings and not any(label.endswith("old payroll") for label in premiums)
    for label, amount in premiums.items():
        f.put(f"14a.{label}", f"Other: {label}", amount, Doubt("Taken from the pay for the state's insurance or leave. Many states want it here, by name. Your state says so."),
              before and Doubt("What your old payroll took for it is not in this sum."))  # fmt: skip
    if not other and not premiums:
        f.blank("14a", "Other", "Nothing to put here.")
    _occupations(f, b, employee_id, pays)


def _occupations(f: Sheet, b: Books, employee_id: int, pays) -> None:
    label = "Treasury Tipped Occupation Code(s)"
    if not any(p.tips for p in pays):
        f.blank("14b", label, "Only for people with tips.")
        return
    about = f"employee:{employee_id}"
    known = dict(OCCUPATIONS)
    picked = [c for c in b.answers.many("tip_occupation", about) or [] if c in known][:2]
    if not picked:
        f.ask("14b", label, "Which work were the tips for?", "tip_occupation", about)
    for n, code in enumerate(picked):
        f.put("14b" if n == 0 else "14b.2", label, code, note=known[code])


def _box_12_lines(f: Sheet, items: list[Item], part: str) -> None:
    if not items and not part:
        f.blank("12a", "See instructions for box 12", "No amounts for this box.")
    for slot, item in zip("abcd", items):
        f.put(f"12{slot}.code", f"Box 12{slot}: code", item.code, item.doubt, part=part)
        label = f"Box 12{slot}: amount for code {item.code}"
        if item.amount is None:
            doubt = item.doubt
            f.ask(f"12{slot}.amount", label, doubt.text if doubt.key == "overtime_items" else "How much was paid as the overtime half?", doubt.key, doubt.about, part)
        else:
            f.put(f"12{slot}.amount", label, item.amount, item.doubt, part=part, zero=True)


def _states_w2(f: Sheet, b: Books, person, states: list, places: list, part: str) -> None:
    gap, untaxed, bare = b.state_gap(person.id), b.state_doubt(person.id), b.no_state_wages(person.id)
    lack = _lack(gap)
    home = Doubt(f"{gap} Counted as earned in {(person.work_state or '').upper()}.") if gap and person.work_state else gap and Doubt(gap)
    asked = _tip_gap(b, b.of(person.id)), _sick_doubt(b, b.of(person.id)), *_odd(b, person.id)[0]
    for row in states:
        st = row["state"]
        head = f"{part}, {st}" if part else st
        f.put("15.state", "State", st, part=head)
        _state_id(f, b, st, head)
        f.put("16", "State wages, tips, etc.", row["box16_state_wages"], _lack(bare.get(st)), home, *asked, part=head)
        f.put("17", "State income tax", row["box17_state_income_tax"], lack, untaxed and Doubt(untaxed), part=head)
    if not states and not part:
        at = (person.work_state or "").upper()
        f.blank("15", "State, state ID number, state wages and tax", f"{at} has no income tax on pay." if at in NO_INCOME_TAX else "No state pay for this person.")
    for row in places:
        head = f"{part}, {row['box20_locality']}" if part else row["box20_locality"]
        f.put("18", "Local wages, tips, etc.", row["box18_local_wages"], part=head)
        f.put("19", "Local income tax", row["box19_local_income_tax"], part=head)
        f.put("20", "Locality name", row["box20_locality"], part=head)
    unplaced = b.premiums(person.id)[1] if not part else {}
    for state, amount in unplaced.items():
        head = f"{state}, local tax"
        f.ask("18", "Local wages, tips, etc.", "The pay that this city or county taxes. The books do not say it apart.", part=head)
        f.put("19", "Local income tax", amount, Doubt("Taken at the local rate of the person's page. More than one place needs a line each."), part=head)
        f.ask("20", "Locality name", "The books have the rate and no name. Your city or county says what to write.", part=head)
    if not places and not unplaced and not part:
        f.blank("18", "Local wages, local income tax, locality name", "No local tax for this person.")


def _state_id(f: Sheet, b: Books, state: str, part: str) -> None:
    number = b.answers.get("state_id", f"state:{state}")
    label = "Employer's state ID number"
    if number:
        f.put("15.id", label, str(number), part=part)
    else:
        f.ask("15.id", label, f"The number {state} gave you for payroll tax. It is not your EIN.", "state_id", f"state:{state}", part)


def _checks_w2(f: Sheet, b: Books, employee_id: int, w: dict, pays) -> None:
    person = b.people[employee_id]
    boxes = {n: f.form.value(n) or ZERO for n in ("3", "4", "5", "6", "7")}
    base = ss_wage_base(b.year)
    both = boxes["3"] + boxes["7"]
    slack = _rounding(pays)
    _not_over(f, b)
    _drafts(f, b)
    if (said_ := b.elsewhere.of(employee_id)) and said_[1]:
        f.check("stop", said_[0].replace("in this figure", "on this W-2"))
    for text, key, _all in b.odd_deductions(employee_id):
        if not key:
            f.check("stop", text)
    if gap := b.fica_gap(employee_id):
        f.check("stop", f"{gap} Boxes 3 to 6 are open without them.")
        boxes = dict.fromkeys(boxes, ZERO)  # nothing to compare yet
        both = ZERO
    if gap := b.state_gap(employee_id):
        f.check("stop", f"{gap} Box 17 is open without them.")
    for text in b.no_state_wages(employee_id).values():
        f.check("stop", f"{text} Box 16 is open without them.")
    if pay := b.wage_gap(employee_id):
        f.check("stop", f"{pay} Box 1 is open without it.")
    if boxes["5"] < both:
        f.check("stop", "Box 5 is less than boxes 3 and 7 together. The SSA sends such a form back.")
    if boxes["4"] and not both:
        f.check("stop", "Box 4 has tax, but boxes 3 and 7 are empty. The SSA sends such a form back.")
    if boxes["6"] and not boxes["5"]:
        f.check("stop", "Box 6 has tax, but box 5 is empty. The SSA sends such a form back.")
    if both > base:
        f.check("stop", f"Boxes 3 and 7 together are more than {said(base)}, the most for {b.year}.")
    if abs(boxes["4"] - both * SS_RATE) > slack:
        f.check("stop", "Box 4 is not 6.2% of boxes 3 and 7. Have the paychecks looked at before you file.")
    high = ZERO if b.fica_gap(employee_id) else sum((p.high_wages for p in pays), ZERO)
    if abs(boxes["6"] - boxes["5"] * MEDICARE_RATE - high * MEDICARE_ADDITIONAL_RATE) > slack:
        f.check("stop", "Box 6 is not 1.45% of box 5 (and 0.9% of the part over $200,000). Have the paychecks looked at before you file.")
    for text in _missing(person):
        f.check("warn", text)
    if b.tips_missing:
        f.check("stop", "Your tips are not in payroll. If this person had any, this W-2 is wrong. Enter them on a pay run first.")
    row = b.overtime.get(employee_id)
    settled = b.answers.money("overtime_ok", f"employee:{employee_id}")
    if row and settled is None:
        f.check("warn", " ".join(["The overtime half (code TT) is not confirmed yet.", *row["unsure"]]))
    elif row and row["amount"] not in (None, settled):  # corrected, or a pay run came after the answer
        f.check("warn", f"You said {said(settled)} for the overtime half (code TT). The paychecks come to {said(row['amount'])}.")
    if person.scorp_shareholder and not any(i.subject["federal"] and not i.subject["ss"] for s in b.stubs_of(employee_id) for i in earnings_types.non_cash_of(s)):
        f.check("warn", "This person owns more than 2% of an S corporation. If the company pays the health insurance, its cost belongs in box 1, and it is not there.")
    if person.local_tax_rate and not w.get("localities"):
        f.check("warn", "Local tax was taken at one flat rate. The app does not know the place: fill in boxes 18 and 20 by hand.")
    for text in [
        *w2_w3.missing_work_state(b.db, b.year, employee_id=employee_id),
        *w2_w3.local_opening_notes(b.db, b.year, employee_id),
        *box12_opening_notes(b.db, b.year, employee_id),
    ]:
        f.check("warn", text)
    _wrongly_taken(f, b, pays)
    states = _names([ln["state"] for ln in b.state_lines(employee_id)] or ["no state"])
    worked = [ln["state"] for ln in w2_w3._state_lines(b.stubs_of(employee_id), b.openings.get(employee_id), person, False) if ln["state"] not in NO_INCOME_TAX or ln["box17_state_income_tax"]]
    f.differs("15.state", _names(worked or ["no state"]), states, "The app's own print names the state worked in. The tax was taken for the state this person lives in.")
    if boxes["3"] != w["box3_ss_wages"] and not b.fica_gap(employee_id):
        why = "The app's own print counts tips as wages. The form wants them in box 7." if boxes["7"] else "The app's own print counts pay that is free of this tax."
        f.differs("3", w["box3_ss_wages"], boxes["3"], why)


def _missing(person) -> list[str]:
    out = []
    if not person.has_full_ssn:
        out.append("The full social security number is not in the app.")
    if not all((getattr(person, n) or "").strip() for n in ("address1", "city", "state", "zip")):
        out.append("The home address is not complete.")
    if not (person.work_state or "").strip():
        out.append("The state this person works in is missing.")
    return out


def w2_people(db, year: int) -> list[dict]:
    return _w2_people(Books(db, year))


def _w2_people(b: Books) -> list[dict]:
    return [
        {
            "employee_id": i,
            "name": person.full_name,
            "last4": person.ssn_last_four,
            "has_full_ssn": person.has_full_ssn,
            "missing": _missing(person),
        }
        for i, person in b.people.items()
        if i in b.w2s
    ]


# -- Form W-3 -------------------------------------------------------------------


def w3(db, year: int, answers: dict | None = None) -> Form:
    return _w3(Books(db, year, answers))


def _w3(b: Books) -> Form:
    year = b.year
    sheets = {i: _w2(b, i) for i in b.people if i in b.w2s}
    app = w2_w3.compute_w3(b.db, year)
    others, away = _elsewhere(b.elsewhere.others()), _elsewhere(b.elsewhere.year())
    asked_already = b.elsewhere.open  # the W-2s say the same
    f = Sheet("W-3", year, None, "Form W-3, Transmittal of Wage and Tax Statements", str(year))

    def total(line, label, boxes=None):
        rows = [row for s in sheets.values() for row in s.lines if row.line == (boxes or line)]
        doubts = [Doubt(row.note, row.key, row.about) for row in rows if row.state == "proposal"]
        asked = next((row for row in rows if row.state == "ask"), None)
        if asked:
            f.ask(line, label, asked.note, asked.key, asked.about)
        else:
            f.put(line, label, sum((row.value for row in rows if row.value), ZERO), *doubts, None if asked_already and any(x.key == elsewhere.KEY for x in doubts) else others, zero=bool(doubts or others))

    f.blank("a", "Control number", "Not needed.")
    annual = b.answers.get("form_941_or_944") == "944"
    f.put("b.payer", "Kind of Payer", "944" if annual else "941", None if b.answers.get("form_941_or_944") else Doubt("Say first which form you send for payroll tax.", "form_941_or_944"))
    if b.settings.get("company_type") == "nonprofit":
        f.put("b.employer", "Kind of Employer", "501c non-govt.", Doubt("Right for a private charity under section 501(c)."))
    else:
        f.put("b.employer", "Kind of Employer", "None apply")
    sick = b.answers.yes("sick_pay")
    if sick is None:
        f.ask("b.sick", "Third-party sick pay", "Did an insurance company pay sick pay to one of your people?", "sick_pay")
    else:
        f.tick("b.sick", "Third-party sick pay", sick)
    count, open_count = _count_forms(b)
    f.put("c", "Total number of Forms W-2", str(count), open_count and Doubt("It may change with an open question about overtime.", *open_count), others)
    f.blank("d", "Establishment number", "Not needed.")
    _employer(f, b, "e", "f", "g")
    f.blank("h", "Other EIN used this year", f"Only if you used another EIN on a form for {year}.")
    total("1", "Wages, tips, other compensation")
    total("2", "Federal income tax withheld")
    total("3", "Social security wages")
    total("4", "Social security tax withheld")
    total("5", "Medicare wages and tips")
    total("6", "Medicare tax withheld")
    total("7", "Social security tips")
    f.blank("8", "Allocated tips", "Only for large restaurants and bars.")
    f.blank("9", "(no name)", "Always empty.")
    total("10", "Dependent care benefits")
    f.blank("11", "Nonqualified plans", "Only for pay from a special deferred pay plan.")
    plans = [x for i, w in b.w2s.items() for x in _benefit_items(b, i, w) if x.code in DEFERRED_COMPENSATION]
    f.put("12a", "Deferred compensation", sum((x.amount for x in plans), ZERO), *(x.doubt for x in plans), away, zero=bool(away), note="The total of the retirement plan codes in box 12, without a letter." if plans else None)
    f.blank("12b", "(no name)", "Always empty.")
    f.blank("13", "For third-party sick pay use only", "Leave it empty.")
    if sick:
        f.ask("14", "Income tax withheld by payer of third-party sick pay", "It comes from the insurance company's statement.", "sick_pay")
    else:
        f.blank("14", "Income tax withheld by payer of third-party sick pay", "Only with sick pay from an insurance company.")
    states = sorted({row.value for s in sheets.values() for row in s.lines if row.line == "15.state"})
    if len(states) == 1:
        f.put("15.state", "State", states[0])
        _state_id(f, b, states[0], "")
    elif states:
        f.put("15.state", "State", TICK, note=f"X, because there is more than one state: {_names(states)}.")
        f.blank("15.id", "Employer's state ID number", "Leave it empty with more than one state.")
    else:
        f.blank("15.state", "State", "No state income tax.")
    total("16", "State wages, tips, etc.")
    total("17", "State income tax")
    total("18", "Local wages, tips, etc.")
    total("19", "Local income tax")
    f.ask("contact", "Employer's contact person", "The name of the person the SSA may call.")
    for line, label, key in (("phone", "Employer's telephone number", "company_phone"), ("email", "Employer's email address", "company_email")):
        value = (b.settings.get(key) or "").strip()
        if value:
            f.put(line, label, value)
        else:
            f.ask(line, label, "Enter it in Settings, Company.")
    f.blank("fax", "Employer's fax number", "Only if you have one.")

    f.check("warn", "This form goes only with W-2s sent on paper. When you file W-2s online, the SSA makes it for you.")
    _not_over(f, b)
    _drafts(f, b)
    if (said_ := b.elsewhere.year()) and said_[1]:
        f.check("stop", f"{said_[0]} {elsewhere.ENTER}")
    f.form.checks += _ties(b, f.form)
    f.differs("c", str(app["num_w2"]), str(count), "The app's own print counts people. The form wants the number of W-2 forms.")
    if f.form.get("3").state != "ask":
        f.differs("3", app["box3_ss_wages"], f.form.value("3") or ZERO, "The app's own print counts tips, or pay that is free of this tax, as wages.")
    f.differs("16", app["box16_state_wages"], f.form.value("16") or ZERO, "The app's own print also adds pay in states without an income tax.")
    return f.form


def _count_forms(b: Books) -> tuple[int, tuple | None]:
    """(the number of W-2 forms, the open overtime question it hangs on and
    whom that is about)"""
    count, hangs = 0, None
    for i, w in b.w2s.items():
        rows = b.state_lines(i), w.get("localities") or []
        items = _box_12(b, i, w, b.of(i))
        forms = _forms_of(*rows, items)
        count += forms
        open_ = [x for x in items if x.doubt and x.doubt.key in ("overtime_ok", "overtime_items")]
        if forms != _forms_of(*rows, [x for x in items if x not in open_]):
            hangs = open_[0].doubt.key, open_[0].doubt.about
    return count, hangs


def _ties(b: Books, form: Form) -> list[tuple[str, str]]:
    """The W-3 against the four Forms 941: the government compares them."""
    quarters = [_quarter(b, n) for n in (1, 2, 3, 4)]

    def box(*names) -> Decimal:
        return sum((form.value(n) or ZERO for n in names), ZERO)

    pairs = [
        ("Line 2 of the four Forms 941", sum((money(q.wages) for q in quarters), ZERO), "box 1", box("1")),
        ("Line 3", sum((money(q.income_tax) for q in quarters), ZERO), "box 2", box("2")),
        ("Lines 5a and 5b", sum((money(q.ss_wages) + money(q.ss_tips) for q in quarters), ZERO), "boxes 3 and 7", box("3", "7")),
        ("Line 5c", sum((money(q.medicare_wages) for q in quarters), ZERO), "box 5", box("5")),
    ]
    out = []
    lacks = {"box 1": b.wage_gap(), "boxes 3 and 7": b.fica_gap(), "box 5": b.fica_gap()}
    for lines, left, names, right in pairs:
        if lacks.get(names):
            out.append(("stop", f"{lines} and {names} of the W-3 cannot be compared yet. {lacks[names]}"))
        elif left == right:
            out.append(("ok", f"{lines} and {names} of the W-3 agree: {said(left)}."))
        else:
            out.append(("stop", f"{lines} say {said(left)}, {names} of the W-3 says {said(right)}. The government compares them, so have this looked at before you file."))
    return out


# -- what else to know ------------------------------------------------------------


def overtime(db, year: int, answers: dict | None = None) -> list[dict]:
    """Everybody whose books show overtime, or may hide some: what the extra
    half came to (None: it cannot be worked out), how, and what to look at."""
    return list(Books(db, year, answers).overtime.values())


def has_payroll(db, year: int) -> bool:
    b = Books(db, year)
    return bool(b.stubs or b.openings)


def december_schedule(b: Books) -> str | None:
    """How the tax of December is due: "small", "monthly", "semiweekly", or
    None when it was not said."""
    return _schedule(b, 4, _quarter(b, 4))[0]


def holes(b: Books) -> list[tuple[int | None, str]]:
    """(employee, or None for somebody without any pay here; what is missing
    of the pay that did not come through it)"""
    out = b.elsewhere.holes()
    for i in b.people:
        if i in b.openings:
            old = b.old_deferral(i)
            said_ = old and f"{b.people[i].full_name}'s opening balance does not say for what the old payroll took {said(old)} before income tax. Add the amounts under Benefits."
            out += [(i, text) for text in (b.wage_gap(i), b.fica_gap(i), b.state_gap(i), *b.no_state_wages(i).values(), b.wage_doubt(i), said_) if text]
    return out


def notes(db, year: int, answers: dict | None = None) -> list[str]:
    return _notes(Books(db, year, answers))


def _notes(b: Books) -> list[str]:
    """What the forms of this year leave out or cannot know."""
    db, year = b.db, b.year
    out = []
    for run in b.drafts:
        out.append(f"The pay run for {spoken(run.pay_date)} is still a draft. It is on no form until you process it, or discard it.")
    if b.openings:
        names = [b.people[i].full_name for i in b.people if i in b.openings]
        out.append(
            f"Part of the pay of {_names(names)} was paid by your old payroll before you started here. "
            "The totals include it, but the app does not know its pay days, its overtime or its tips."
        )
    out += [text for _i, text in holes(b)]
    out += w2_w3.missing_work_state(db, year)
    out += w2_w3.local_opening_notes(db, year)
    out += box12_opening_notes(db, year)
    return out


YES_NO = [("yes", "Yes"), ("no", "No")]
ALL_FORMS = ["941", "940", "w2", "w3"]


def questions(db, year: int, answers: dict | None = None) -> list[Question]:
    return _questions(Books(db, year, answers))


def _questions(b: Books) -> list[Question]:
    """What this company's books make necessary to ask. Some follow from an
    earlier answer, so ask again after each one."""
    if not (b.stubs or b.openings):
        return []
    out = [*_about_company(b), *_about_people(b), *_about_quarters(b)]
    for q in out:
        value = b.answers.given.get((q.about, q.key))
        q.value = None if value in (None, "") or q.key == elsewhere.KEY and value != "unknown" and b.elsewhere.open else value
    return out


def _about_company(b: Books) -> list[Question]:
    s = b.settings
    name = (s.get("company_name") or "").strip()
    everybody = [(f"employee:{i}", p.full_name) for i, p in b.people.items()]
    away, out = b.elsewhere, []
    if away.asks:
        out.append(Question(elsewhere.KEY, "company", *away.words(), "many", away.choices(), suggested=away.suggested(), needed_for=ALL_FORMS, owner=True, beside={"of": [day for i in away.unexplained for day in away.asked_of(i)]}))
    out += [
        Question(
            "legal_name_ok",
            "company",
            "What is the legal name of the business?",
            "The name on the IRS letter that gave you your EIN. If you run the business alone, it is your own name.",
            "text",
            suggested=name or None,
            needed_for=ALL_FORMS,
        )
    ]
    if name and _other_legal_name(b):
        out.append(
            Question(
                "trade_name",
                "company",
                f"Do you do business as {name}?",
                "That name is in Settings, and the legal name is another one. The IRS calls it the trade name.",
                "choice",
                [("yes", f"Yes, as {name}"), ("none", "No, only under the legal name")],
                suggested="yes",
                needed_for=["941", "940"],
            )
        )
    out.append(
        Question(
            "form_941_or_944",
            "company",
            "Which form do you send the IRS for payroll tax?",
            "Nearly everybody sends Form 941 four times a year. Form 944, once a year, is only for those the IRS wrote a letter to.",
            "choice",
            [("941", "Form 941, every quarter"), ("944", "Form 944, once a year")],
            suggested="941",
            needed_for=["941", "w3"],
        )
    )
    if b.owner_kind:
        help_ = {
            "sole": "Your child, your husband or wife, or your parent. Some payroll taxes are not due for them.",
            "partners": "A child whose parents are the only partners. Some payroll taxes are not due for the child.",
            "unknown": "It matters only if you run the business alone or with a partner, not for a corporation. Then some payroll taxes are not due for your child, your husband or wife, or your parent.",
        }[b.owner_kind]
        out.append(Question("family", "company", "Is anybody on the payroll a member of your family?", help_, "many", [("none", "No, nobody"), *everybody], needed_for=ALL_FORMS, owner=True))
    out.append(
        Question(
            "tip_items",
            "company",
            "Did anybody get tips?",
            "Tips have their own lines on the forms. Tick each pay item that is tips. A service charge that you add to the bill is not a tip.",
            "many",
            [("none", "No, no tips"), *((str(i), n) for i, n in sorted(b.pay_items.items(), key=lambda kv: kv[1])), ("missing", "Yes, but the tips are not in payroll yet")],
            suggested=[str(i) for i, n in sorted(b.pay_items.items()) if re.search(r"\btips?\b", n, re.I)] or None,
            needed_for=ALL_FORMS,
            owner=True,
        )
    )
    out.append(
        Question(
            "sick_pay",
            "company",
            "Did an insurance company pay sick pay to one of your people?",
            "For example while somebody was ill for a longer time. The insurance company sends you a statement about it in January.",
            "yesno",
            YES_NO,
            needed_for=ALL_FORMS,
            owner=True,
        )
    )
    ticked = {i for i, w in b.w2s.items() if w.get("box13_retirement_plan")}
    others = [(f"employee:{i}", p.full_name) for i, p in b.people.items() if i in b.w2s and i not in ticked]
    if others:
        known = f" Already known: {_names(b.people[i].full_name for i in b.people if i in ticked)}." if ticked else ""
        out.append(
            Question(
                "retirement_plan",
                "company",
                "Who else is in a retirement plan of the company?" if ticked else "Is anybody in a retirement plan of the company?",
                f"Also when only the company pays in: a pension, a SEP, or its part of a 401(k).{known}",
                "many",
                [("none", "Nobody else" if ticked else "Nobody"), *others],
                needed_for=["w2"],
                owner=True,
            )
        )
    if b.futa.taxable:
        out.append(
            Question(
                "exempt_wages",
                "company",
                "Was anybody's pay free of state unemployment tax?",
                "In some states this is so for officers of the company or for family. If you do not know, look at your state unemployment report: is everybody on it?",
                "many",
                [("none", "No, everybody was on the state report"), ("all", "Yes, everybody"), *everybody],
                needed_for=["940"],
            )
        )
        out.append(
            Question(
                "sut_paid_on_time",
                "company",
                f"Is all state unemployment tax for {b.year} paid by {LAST_DAY}?",
                "The last quarter counts too. If it is paid later, the federal tax gets higher.",
                "yesno",
                YES_NO,
                needed_for=["940"],
            )
        )
        out.append(Question("futa_deposits", "company", f"How much federal unemployment tax did you send the IRS for {b.year}?", "Your payments for Form 940, for example from EFTPS. Enter 0 if you sent nothing yet.", "money", needed_for=["940"]))
    for i, (name_, letter) in sorted(b.unlettered.items()):
        kinds = [letter] if letter in ("W", "C") else [letter, *(c for c in LETTERS if c not in (letter, "W", "C"))]
        out.append(Question(f"box12:{i}", "company", f"What is the benefit {name_}?", "Box 12 of the W-2 has a code for some benefits, and this one has none in the app. By its name it looks like the first of these.", "choice",
                            [*((c, f"{LETTERS[c]}: code {c}") for c in kinds), ("none", "Something else, such as an IRA of the employee's own. It does not belong in box 12")], suggested=letter, needed_for=["w2", "w3"]))  # fmt: skip
    states = sorted({ln["state"] for i in b.w2s for ln in b.state_lines(i)})
    for st in states:
        out.append(Question("state_id", f"state:{st}", f"What is your payroll tax number in {st}?", f"{st} gave it to you when you signed up as an employer there. It is on the state's letters and reports, and it is not your EIN.", "text", needed_for=["w2", "w3"]))
    return out


FAMILY_CHOICES = {
    "sole": [
        ("child_under_18", "My child, under 18 the whole year"),
        ("child_18_20", "My child, 18, 19 or 20 the whole year"),
        ("child_birthday", "My child, who turned 18 or 21 this year"),
        ("spouse", "My husband or wife"),
        ("parent", "My mother or father"),
        ("no", "Somebody else, or a child of 21 or more"),
    ],
}
FAMILY_CHOICES["unknown"] = FAMILY_CHOICES["sole"]
FAMILY_CHOICES["partners"] = [
    ("child_under_18", "A child under 18 the whole year, and the parents are the only partners"),
    ("child_18_20", "A child of 18, 19 or 20 the whole year, and the parents are the only partners"),
    ("child_birthday", "Such a child, who turned 18 or 21 this year"),
    ("no", "Anybody else"),
]


def _about_people(b: Books) -> list[Question]:
    out = []
    for i in b.relatives or []:
        out.append(
            Question(
                "family",
                f"employee:{i}",
                f"How is {b.people[i].full_name} related to you?",
                "Age and family decide which payroll taxes are due.",
                "choice",
                FAMILY_CHOICES[b.owner_kind],
                needed_for=ALL_FORMS,
                owner=True,
            )
        )
    for i, person in b.people.items():
        if any(p.tips for p in b.of(i)):
            out.append(Question("tip_occupation", f"employee:{i}", f"Which work did {person.full_name} get tips for?", "Pick one or two from the government's list.", "many", list(OCCUPATIONS), needed_for=["w2"], owner=True))
    if b.asks_week_start:
        out.append(Question("week_start", "company", "On which day does your work week start?", "Overtime counts the hours over 40 in one work week. For some of your people the day it starts on changes the sum.", "choice", [(day, day) for day in WEEKDAYS], suggested="Monday", needed_for=["w2"], owner=True))
    if b.odd_items:
        out.append(
            Question(
                "overtime_items",
                "company",
                "Was one of these pay items overtime?",
                "Tick each one that paid for hours over 40 in a week. The extra half of overtime has a place of its own on the W-2.",
                "many",
                [("none", "No, none of them"), *((str(i), name) for i, name in sorted(b.odd_items.items(), key=lambda kv: kv[1]))],
                needed_for=["w2"],
                owner=True,
            )
        )
    for i, row in b.overtime.items():
        amount = row["amount"]
        out.append(
            Question(
                "overtime_ok",
                f"employee:{i}",
                f"How much was {row['name']}'s overtime half?",
                " ".join(x for x in ("The extra half of time-and-a-half, only for hours over 40 in a week. Enter 0 if there were none.", row["how"], *row["unsure"]) if x),
                "money",
                suggested=None if amount is None else str(amount),
                needed_for=["w2"],
                owner=True,
            )
        )
    return out


def _about_quarters(b: Books) -> list[Question]:
    out, unsettled, months = [], False, {}
    for n in (1, 2, 3, 4):
        q = _quarter(b, n)
        if not q.total or not q.ours:
            continue
        out.append(Question("deposits", f"quarter:{n}", f"How much payroll tax did you send the IRS for {month_name[3 * n - 2]} to {month_name[3 * n]}?", "Your payments for Form 941, for example from EFTPS. Count what belongs to these months, also when you paid it later. Enter 0 if you sent nothing.", "money", needed_for=["941"]))
        schedule, _why = _schedule(b, n, q)
        if q.total >= SMALL and not _next_day_due(b, n) and b.asks_small_before(n):
            before = f"October to December {b.year - 1}" if n == 1 else f"{month_name[3 * n - 5]} to {month_name[3 * n - 3]}"
            out.append(Question("small_before", f"quarter:{n}", f"Was your payroll tax for {before} under $2,500?", "It is line 12 of the Form 941 for that time. Say no if you sent no such form.", "yesno", YES_NO, needed_for=["941"]))
        unsettled |= schedule is None or (schedule != "small" and _why is None)
        if schedule != "small":
            months.update({m: q for m in _when(b, n, q).old_months})
    if unsettled:
        out.insert(
            0,
            Question(
                "deposit_schedule",
                "company",
                "How often must you send payroll tax to the IRS?",
                f"Once a month if your payroll tax from July {b.year - 2} to June {b.year - 1} was $50,000 or less, or if you had no payroll then. Otherwise a few days after each pay day.",
                "choice",
                [("monthly", "Once a month"), ("semiweekly", "A few days after each pay day")],
                needed_for=["941"],
            ),
        )
    for m in sorted(months):
        out.append(
            Question(
                "old_payroll_tax",
                f"month:{m}",
                f"How much payroll tax was due on what your old payroll paid out in {month_name[m]}?",
                "Income tax, social security and Medicare, the employees' and the company's part. It is in the old payroll's tax report. Enter 0 for a month without pay.",
                "money",
                needed_for=["941"],
            )
        )
    return out
