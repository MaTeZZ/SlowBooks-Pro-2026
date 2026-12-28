"""Whether everybody's year is all in the books, or was partly paid elsewhere:
by the payroll program before this one, by another one, or by hand.

One rule. The year of a person counts as complete only when the books show it:
the first paycheck here is the first one of the year; or the person was hired
so that no payday came before it; or the opening balance has the months
before it, quarter by quarter; and the company then paid on without a break,
and this person with it, as a salary is paid on every payday.
Everything else is asked of the owner once, for the whole company, and until
then, and for whoever is named, the figures that it touches are proposals.
"""

from calendar import month_name
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property

from app.models.payroll import PayRunType, PayType

KEY = "paid_elsewhere"  # the question
OTHER = "other"  # its answer for somebody who has no pay here at all
DAY = timedelta(days=1)


@dataclass(frozen=True)
class Span:
    """Days whose pay the books do not have."""

    since: date
    until: date

    @property
    def quarters(self) -> range:
        return range(_quarter(self.since), _quarter(self.until) + 1)

    def __str__(self) -> str:
        return f"{self.since:%B} {self.since.day} to {self.until:%B} {self.until.day}"


@dataclass(frozen=True)
class Payday:
    day: date
    since: date  # the first day of its pay period
    length: timedelta

    @property
    def before(self) -> date:
        """When the payday before it was, or would have been."""
        return self.day - self.length


def _quarter(day: date) -> int:
    return (day.month - 1) // 3 + 1


def _payday(stub) -> Payday:
    run = stub.pay_run
    return Payday(run.pay_date, run.period_start, run.period_end - run.period_start + DAY)


def _until(opening) -> Payday:
    """The last day of an old payroll, as if it had paid by the month."""
    return Payday(opening.as_of, opening.as_of, timedelta(days=31))


def _shift(p: Payday) -> timedelta:
    """How far a payday may lie from its day: a weekend, a holiday, or a month
    that is shorter than the one before."""
    return timedelta(days=3 if p.length <= timedelta(days=14) else 5)


def _follows(one: Payday, two: Payday) -> bool:
    """Whether no payday is missing between the two."""
    return two.day - max(one.length, two.length) - _shift(two) <= one.day


class Elsewhere:
    def __init__(self, books, today: date):
        self.b = books
        self.new_year, self.end = date(books.year, 1, 1), date(books.year, 12, 31)
        self.today = min(today, self.end)

    # -- what the books show ---------------------------------------------------

    @cached_property
    def _paydays(self) -> dict[int, list[Payday]]:
        """Everybody's paydays for a pay period. A bonus says nothing about
        who was paid when."""
        out: dict = {i: [] for i in self.b.people}
        for s in [*self.b.year_before, *self.b.stubs]:
            if s.employee_id in out and s.pay_run.run_type == PayRunType.REGULAR:
                out[s.employee_id].append(_payday(s))
        return out

    @cached_property
    def _company(self) -> list[Payday]:
        """The company's paydays here, from the last break before this year on."""
        out: list = []
        for p in sorted({p for his in self._paydays.values() for p in his}, key=lambda p: p.day):
            if out and p.day.year == self.b.year and out[-1].day.year < self.b.year and not _follows(out[-1], p):
                out = []
            out.append(p)
        return out

    @cached_property
    def first(self) -> Payday | None:
        """The first payday of the year here."""
        return next((p for p in self._company if p.day >= self.new_year), None)

    @property
    def from_the_start(self) -> bool:
        """The payday before the first one here was last year's."""
        return bool(self.first) and (self.first.before < self.new_year or self._company[0].day < self.new_year)

    @cached_property
    def _breaks(self) -> list[tuple[Payday, Span]]:
        """(the last payday before it, the days) of each time this year
        without paydays, up to today."""
        out, his = [], self._company
        for one, two in zip(his, his[1:]):
            if two.day >= self.new_year and not _follows(one, two):
                out.append((one, Span(max(one.day + DAY, self.new_year), two.before)))
        last = max([*his[-1:], *(_until(o) for o in self.b.openings.values())], key=lambda p: p.day, default=None)
        # the next run may only wait to be entered while the year goes on
        waits = timedelta(days=14) if self.today < self.end else timedelta(days=0 if last and last.length <= timedelta(days=14) else 1)
        if last and last.day + last.length + waits <= self.today:
            out.append((last, Span(last.day + DAY, self.today)))
        return out

    @cached_property
    def _skips(self) -> dict[int, list[Span]]:
        """{employee: the days} where the company paid and this person was not:
        between two paychecks of somebody with a salary, or more than a month
        of anybody. Whose pay ends has left: that is ordinary."""
        out = {}
        for i, person in self.b.people.items():
            his, salary, spans = self._paydays[i], person.pay_type == PayType.SALARY, []
            for one, two in zip(his, his[1:]):
                if two.day >= self.new_year and not _follows(one, two) and (salary or two.before - one.day > timedelta(days=31)):
                    spans.append(Span(max(one.day + DAY, self.new_year), max(two.before, one.day + DAY, self.new_year)))
            if spans:
                out[i] = spans
        return out

    def _hired(self, i: int) -> date | None:
        """The hire date, unless it says nothing. The app proposes the day on
        which somebody is entered: for those who were entered when the company
        began here, that is no date of theirs."""
        person, opening = self.b.people[i], self.b.openings.get(i)
        day, paid = person.hire_date, [p.day for p in self._paydays[i]]
        if day is None or paid and day > min(paid):
            return None
        if opening and (day > opening.as_of or day.year == self.b.year and any(n < _quarter(day) for n in self._paid_quarters(opening))):
            return None
        entered = person.created_at.date() if person.created_at else None
        if entered and abs(day - entered) <= DAY and not (self._company and day > self._company[0].day):
            return None
        return day

    @staticmethod
    def _paid_quarters(opening) -> set[int]:
        return {q.quarter for q in opening.quarters if any(float(getattr(q, f) or 0) for f in ("gross", "federal_tax", "ss_wages", "medicare_wages", "futa_wages"))}

    def _before(self, i: int, believe: bool = True) -> list[Span]:
        """The days before somebody's first paycheck here. `believe`: whether
        a hire date explains them."""
        opening, hired = self.b.openings.get(i), self._hired(i) if believe else None
        begin = max(self.new_year, hired or self.new_year)
        his = [p for p in self._paydays[i] if self._company and p.day >= self._company[0].day]
        if not his:
            days = [s.pay_run.pay_date for s in self.b.stubs_of(i)]  # nothing but a bonus
            explained = not days or opening or hired and self._company and hired > self._company[0].day
            return [] if explained else [Span(begin, max(begin, min(days) - DAY))]
        first = his[0]
        if first.day < self.new_year or first.before < self.new_year:
            return []
        if opening:
            begin = max(begin, opening.as_of + DAY)
        elif hired:
            # the company paid here on every payday since then, and not this person
            here = hired > self._company[0].day and not any(span.until >= hired and span.since <= first.day for _last, span in self._breaks)
            if hired > min(first.before, first.since - (timedelta(days=31) if here else DAY)):
                return []  # no payday came between
        return [Span(begin, first.before)] if begin <= first.before else []

    def empty(self, i: int) -> list[int]:
        """The quarters without pay of an opening balance, up to its day."""
        opening = self.b.openings.get(i)
        if opening is None:
            return []
        hired, paid, last = self._hired(i), self._paid_quarters(opening), _quarter(opening.as_of)
        his = [p for p in self._paydays[i] if p.day >= self.new_year]
        begin = date(self.b.year, 3 * last - 2, 1)
        if his[0].before < begin if his else opening.as_of - begin < timedelta(days=27):  # no payday of it had come yet
            last -= 1
        start = _quarter(hired) if hired and hired.year == self.b.year else 1
        return [n for n in range(start, last + 1) if n not in paid]

    def _spans(self, i: int, believe: bool = True) -> list[Span]:
        """The days of this person whose pay may be missing."""
        opening, empty = self.b.openings.get(i), self.empty(i)
        out = self._before(i, believe or opening is not None)
        if empty:
            until = min(opening.as_of, date(self.b.year, 3 * empty[-1] + 1, 1) - DAY if empty[-1] < 4 else self.end)
            out.append(Span(date(self.b.year, 3 * empty[0] - 2, 1), until))
        for last, span in self._breaks:  # whoever was paid until then
            his = [p for p in [*self._paydays[i], *([_until(opening)] if opening else [])] if p.day <= last.day]
            if his and _follows(max(his, key=lambda p: p.day), last):
                out.append(span)
        whole: list = []
        for s in sorted([*out, *self._skips.get(i, [])], key=lambda s: s.since):  # the company's break and his own may lie over each other
            last = whole.pop() if whole and s.since <= whole[-1].until else s
            whole.append(Span(last.since, max(last.until, s.until)))
        return whole

    @cached_property
    def unexplained(self) -> dict[int, list[Span]]:
        return {i: spans for i in self.b.people if (spans := self._spans(i))}

    @cached_property
    def switched(self) -> bool:
        """Whether there was payroll somewhere else: then somebody who had
        left by the first payday here may not be in the app at all."""
        return bool(self.b.openings or self._breaks or not self.from_the_start and any(self._before(i) for i in self.b.people))

    # -- the question and its answer ---------------------------------------------

    @property
    def asks(self) -> bool:
        return self.switched or bool(self.unexplained)

    @cached_property
    def _picked(self) -> list[str] | None:
        return self.b.answers.many(KEY)

    def asked_of(self, i: int) -> list[str]:
        """What is kept beside an answer: whose days it was about."""
        return [f"{i}:{span.since}" for span in self.unexplained.get(i, [])]

    @cached_property
    def _new(self) -> set[int]:
        """Whose missing days came up after the answer: it was not about them."""
        of = (self.b.answers.given.get(("company", f"{KEY}@")) or {}).get("of")
        if of is None or self._picked is None:
            return set()
        return {i for i in self.unexplained if f"employee:{i}" not in self._picked and not set(self.asked_of(i)) <= set(of)}

    @property
    def open(self) -> bool:
        return self.asks and (self._picked is None or bool(self._new))

    def _state(self, i: int) -> tuple[str, list[Span]] | None:
        """("open" or "lacking", the days); None: his year is complete."""
        spans = self.unexplained.get(i, [])
        if self._picked is None or i in self._new:
            return ("open", spans) if spans else None
        if f"employee:{i}" not in self._picked:
            return None
        spans = spans or self._spans(i, believe=False)
        return ("lacking", spans) if spans else None

    @cached_property
    def touched(self) -> dict[int, tuple[str, list[Span]]]:
        """{employee: what is open about his pay, or missing}"""
        return {i: said for i in self.b.people if (said := self._state(i))}

    @cached_property
    def _others(self) -> tuple[str, list[Span]] | None:
        """The same for people without any pay here."""
        open_ = self._picked is None
        if not (self.switched if open_ else OTHER in self._picked):
            return None
        ends = [o.as_of for o in self.b.openings.values()] + ([self.first.before] if self.first and not self.from_the_start and self.first.before >= self.new_year else [])
        spans = ([Span(self.new_year, max(ends))] if ends else []) + [span for _last, span in self._breaks]
        return "open" if open_ else "lacking", spans or [Span(self.new_year, self.end)]

    def choices(self) -> list[tuple[str, str]]:
        """Everybody whose pay is not positively all here; and who was named
        before, also when his is by now."""
        named = {i for i in self.b.people if f"employee:{i}" in (self._picked or [])}
        asked = {i for i in self.b.people if i not in self.b.openings and self._spans(i, believe=False)}
        out = [("none", "Nobody")]
        for i, person in self.b.people.items():
            if i in named | asked | set(self.unexplained):
                his = next((p.day for p in self._paydays[i] if p.day >= self.new_year), None)
                late = his and self.first and his > self.first.day
                out.append((f"employee:{i}", f"{person.full_name}{f', first paid here on {_long(his)}' if late else ''}"))
        return [*out, (OTHER, "Somebody who is not on this list, such as a person who had left")] if self.switched else out

    def suggested(self) -> list[str] | None:
        """Who was hired long before the first paycheck here."""
        return [f"employee:{i}" for i in self.unexplained if self._hired(i) and i not in self.b.openings and self._before(i)] or None

    def words(self) -> tuple[str, str]:
        """(the question, its help)"""
        year, breaks = self.b.year, [str(span) for _last, span in self._breaks]
        if breaks:
            days = ", and none from ".join(breaks[:3]) + (", and none at some other times" if len(breaks) > 3 else "")
            return f"Who was paid in {year} by another payroll program or by hand, and that pay is not in PraxeumBooks?", f"There is no payday here from {days}. Their tax forms need all pay of the year."
        if self._skips:
            who, days = next(iter(self._skips.items()))
            more = f" The same goes for {len(self._skips) - 1} more." if len(self._skips) > 1 else ""
            return f"Who was paid in {year} by another payroll program or by hand, and that pay is not in PraxeumBooks?", f"{self.b.people[who].full_name} has no paycheck here from {_and(map(str, days[:3]))}.{more} The tax forms need all pay of the year. Nobody is right for unpaid leave, and for somebody who had left and came back."
        if self.b.openings:
            when = f" before {_long(self.first.day)}" if self.first and not self.from_the_start else ""
            return f"Who was paid in {year}{when}, and that pay is not in PraxeumBooks yet?", "You entered what your old payroll paid. Is somebody missing, or some of the pay? Their tax forms need all pay of the year."
        if self.from_the_start:
            return f"Who was already paid in {year} before the first paycheck here, by another payroll program or by hand?", "Their tax forms need all pay of the year. Nobody is right for people who started then."
        return f"Who was already paid in {year} before {_long(self.first.day) if self.first else 'the first payday here'}, by another payroll program or by hand?", "The first payday here was then. The tax forms need all pay of the year. Nobody is right if your business had no payroll before."

    # -- what the forms say about it ----------------------------------------------

    def of(self, i: int) -> tuple[str, bool] | None:
        """(why a W-2 is not complete, whether that is certain)"""
        said = self.touched.get(i)
        if not said:
            return None
        state, spans = said
        when = _and(str(s) for s in spans)
        if state == "open":
            return f"Say first who was paid elsewhere in {self.b.year}. The books have no pay of this person from {when}.", False
        return f"Pay from {when} is not in this figure. {ENTER}", True

    def others(self) -> tuple[str, bool] | None:
        """The same for whoever has no pay here."""
        if not self._others:
            return None
        if self._others[0] == "open":
            return f"Say first who was paid elsewhere in {self.b.year}. Somebody may be missing here.", False
        return "The pay of somebody without any pay here is missing.", True

    def year(self) -> tuple[str, bool] | None:
        """The same for the company's forms of the year."""
        return self._sum(lambda spans: spans)

    def quarter(self, n: int) -> tuple[str, bool] | None:
        return self._sum(lambda spans: [s for s in spans if n in s.quarters])

    def limits(self, n: int) -> str | None:
        """Pay of earlier quarters is missing: what is above a yearly limit in
        this one hangs on it."""
        his = {p.employee_id for p in self.b.in_quarter(n)}
        names = [self.b.people[i].full_name for i, (_state, spans) in self.touched.items() if i in his and any(s.quarters[0] < n for s in spans)]
        return f"Pay from earlier in the year is not in the books for {_few(names)}. It counts toward the yearly limits of these taxes." if names else None

    def _sum(self, those) -> tuple[str, bool] | None:
        groups: dict = {}
        for i, (state, spans) in self.touched.items():
            if spans := those(spans):
                groups.setdefault((state, _and(str(s) for s in spans)), []).append(self.b.people[i].full_name)
        others = self._others if self._others and those(self._others[1]) else None
        if not groups and not others:
            return None
        lacking = {when: names for (state, when), names in groups.items() if state == "lacking"}
        if others and others[0] == "lacking":
            lacking[_and(str(s) for s in those(others[1]))] = [*lacking.get(_and(str(s) for s in those(others[1])), []), "somebody without any pay here"]
        said = [f"The pay of {_few(names)} from {when} is not in this figure." for when, names in lacking.items()]
        if any(state == "open" for state, _when in groups) or others and others[0] == "open":
            open_ = [f"The books have no pay of {_few(names)} from {when}." for (state, when), names in groups.items() if state == "open"]
            said += [f"Say first who was paid elsewhere in {self.b.year}.", *open_]
            if not open_:
                said.append("Somebody may be missing here.")
        return " ".join(said), bool(lacking)

    def nothing_yet(self, n: int) -> str | None:
        """For a quarter without pay before the first pay in the books."""
        if not self.b.pays or n >= min(p.quarter for p in self.b.pays):
            return None
        return "The books have no pay before " + (f"{_long(self.first.day)}, the first payday here." if self.first and not self.b.openings else f"{_long(date(self.b.year, 3 * min(p.quarter for p in self.b.pays) - 2, 1))}.") + " Please check that nobody was paid in these months."

    def _skipped(self, i: int) -> list[int]:
        """The empty quarters of an opening balance before one with pay, which
        may have the pay of all of them."""
        paid = self._paid_quarters(self.b.openings[i])
        return [n for n in self.empty(i) if any(q > n for q in paid)]

    def piled(self, n: int | None = None) -> str | None:
        """Whose pay of several quarters may stand under one."""
        said, groups = [], {}
        for i in self.b.openings:
            skipped = self._skipped(i) if i in self.b.people else []
            if skipped and n in (None, *skipped, *(min(q for q in self._paid_quarters(self.b.openings[i]) if q > m) for m in skipped)):
                groups.setdefault(months_of(skipped), []).append(self.b.people[i].full_name)
        for months, names in groups.items():
            said.append(f"The old payroll's pay of {_few(names)} has nothing under {months}. Each quarter's pay belongs under its own quarter.")
        for s in self.b.stubs:
            p, name = _payday(s), s.employee.full_name if s.employee else "Somebody"
            if p.length > timedelta(days=92) and s.pay_run.run_type != PayRunType.BONUS and (n is None or _quarter(max(p.since, self.new_year)) <= n <= _quarter(p.day)):
                said.append(f"One paycheck of {name} is for {_long(p.since)} to {_long(s.pay_run.period_end)}, and all of it counts on {_long(p.day)}. If it was paid out bit by bit, it belongs to the quarters of those days.")
        return " ".join([*dict.fromkeys(said)][:3]) or None

    def holes(self) -> list[tuple[int | None, str]]:
        """(employee, or None for somebody without any pay here; what to enter)"""
        out = []
        for i, person in self.b.people.items():
            if skipped := self._skipped(i) if i in self.b.openings else []:
                out.append((i, f"{person.full_name}'s opening balance has no pay for {months_of(skipped)}. Enter each quarter's pay under its own quarter: Employees, Opening YTD. If nothing was paid then, enter the hire date."))
            elif (said := self.touched.get(i)) and said[0] == "lacking":
                first = min((p.day for p in self._paydays[i] if p.day >= self.new_year), default=None)
                how = [text for text, any_ in (("under Employees, Opening YTD", any(first is None or s.since < first for s in said[1])), ("as pay runs", any(first and s.since >= first for s in said[1]))) if any_]
                out.append((i, f"Enter what {person.full_name} was paid elsewhere from {_and(str(s) for s in said[1])}: {', and '.join(how)}."))
        if self._picked and OTHER in self._picked:
            out.append((None, "Enter everybody who was paid elsewhere this year and has no pay here: Employees, then Opening YTD. After that, change your answer about who was paid elsewhere."))
        return out


# an opening balance is only for the time before somebody's first paycheck here
ENTER = "Enter it: pay from before the first paycheck here under Employees, Opening YTD, and later pay as a pay run."


def _long(day: date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def months_of(quarters: list[int]) -> str:
    """ "January to June" for quarters 1 and 2."""
    spans: list = []
    for n in quarters:
        if spans and spans[-1][1] == n - 1:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return " and ".join(f"{month_name[3 * a - 2]} to {month_name[3 * b]}" for a, b in spans)


def _and(texts) -> str:
    return ", and from ".join(texts)


def _few(names) -> str:
    names = list(names)
    if len(names) > 4:
        names = [*names[:3], f"{len(names) - 3} more"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
