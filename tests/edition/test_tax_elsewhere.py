"""Companies by chance whose whole year is known, and of which the app gets a
part: a switch or a pause during the year, people who come and go, opening
balances that are whole, partial, in one row or missing, hire dates that are
right, missing or only the day of the entry. Whatever a form then has as
certain has to be what the whole year says. PAY_SEEDS=100-300 runs more."""

import calendar
import os
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.edition.tax import payroll
from app.edition.tax.shapes import money
from tests.edition.test_tax_payroll import AWAY, OPEN_YEAR, YEAR, Company

BASE, FUTA = D(184500), D(7000)
TIMES = {"monthly": 12, "semi_monthly": 24, "biweekly": 26, "weekly": 52}


@pytest.fixture(autouse=True)
def after_new_year(monkeypatch, seed_accounts):
    monkeypatch.setattr(payroll, "_today", lambda: date(2027, 1, 11))


def quarter(day) -> int:
    return (day.month - 1) // 3 + 1


def paydays(freq, r) -> list[tuple]:
    """(first day, last day, payday) of every pay period that is paid in the year."""
    if freq in ("monthly", "semi_monthly"):
        months = [(2025, 12), *((YEAR, m) for m in range(1, 13))]
        last = {ym: calendar.monthrange(*ym)[1] for ym in months}
        parts = [(1, None)] if freq == "monthly" else [(1, 15), (16, None)]
        out = [(date(*ym, a), end := date(*ym, b or last[ym]), end) for ym in months for a, b in parts]
    else:
        days = 7 if freq == "weekly" else 14
        start = date(2025, 12, 1) + timedelta(r.randrange(days))
        out = [(a := start + timedelta(days * n), a + timedelta(days - 1), a + timedelta(days + 4)) for n in range(58)]
    return [p for p in out if p[2].year == YEAR]


class Known:
    """A company of which everything is known."""

    def __init__(self, client, db, seed):
        self.client, self.db, self.r = client, db, random.Random(seed)
        r = self.r
        self.c = Company(client, db)
        self.freq = r.choice(["monthly", "monthly", *TIMES])
        every = paydays(self.freq, r)
        kind = r.choice(["whole", "switch", "switch", "new", "seasonal", "gap", "stops"])
        a, b = sorted(r.sample(range(1, len(every)), 2))
        self.paid = {"new": every[a:], "seasonal": every[a:b]}.get(kind, every)  # by whomever
        self.here = {"switch": every[a:], "gap": every[:a] + every[b:], "stops": every[:a]}.get(kind, self.paid)
        self.year, self.missing, self.runs = defaultdict(lambda: defaultdict(D)), set(), defaultdict(list)
        self.each: dict = {}
        self.count = 0
        for n in range(r.randint(1, 3)):
            self.person(n, new=kind == "new")
        for period, who in sorted(self.runs.items(), key=lambda x: x[0][2]):
            made = self.c._ok(client.post("/api/payroll", json={"period_start": str(period[0]), "period_end": str(period[1]), "pay_date": str(period[2]), "stubs": [{"employee_id": i} for i in who]}))["id"]
            self.c._ok(client.post(f"/api/payroll/{made}/process"))
        self.add_up()

    def person(self, n, new):
        r, first = self.r, self.here[0]
        start = 0 if r.random() < 0.6 else r.randrange(len(self.paid))
        his = self.paid[start : r.choice([len(self.paid), r.randint(start + 1, len(self.paid))])]
        hired = self.paid[start][0] if start or new else date(2023, 5, 1)
        step = money(D(r.choice([26000, 60000, 300000])) / TIMES[self.freq])
        here = [p for p in his if p in self.here]
        if len(here) > 3 and r.random() < 0.25:  # the company pays on, and this person is not paid here for a while
            a, b = sorted(r.sample(range(1, len(here)), 2))
            skipped, here = here[a:b], here[:a] + here[b:]
            if r.random() < 0.4:  # not at all: unpaid leave
                his = [p for p in his if p not in skipped]
        away = [p for p in his if p not in here]
        self.count += 1
        if away == his and r.random() < 0.5:  # had left, and nobody has entered him
            self.missing.add("other")
            self.each[f"nobody {n}"] = [(p[2], step, money(step / 10)) for p in his]
            return
        who = self.c.hire(f"P{n}", float(step * TIMES[self.freq]), pay_frequency=self.freq)
        entered, said = max(first[0], hired), r.choice(["right", "missing", "day of the entry"])
        self.db.execute(text("UPDATE employees SET created_at = :e, hire_date = :h WHERE id = :i"), {"e": f"{entered} 12:00:00", "h": {"right": str(hired), "missing": None}.get(said, str(entered)), "i": who})
        self.db.commit()
        rows = self.old_payroll([p for p in away if p[2] < first[2]], step)
        whole = sum((q["gross"] for q in rows.values()), D(0))
        way = r.choice(["whole", "partial", "one row", "none"])
        if way == "one row" and rows:
            rows = {max(rows): {f: sum((q[f] for q in rows.values()), D(0)) for f in rows[max(rows)]}}
        rows = {q: row for q, row in rows.items() if way in ("whole", "one row") or way == "partial" and r.random() < 0.5}
        if rows:
            body = {"year": YEAR, "as_of": str(first[2] - timedelta(1)), "quarters": [{"quarter": q, "futa_tax": 0, "net": 0, "pretax_deductions": 0, **{f: str(v) for f, v in row.items()}} for q, row in rows.items()]}
            self.c._ok(self.client.put(f"/api/employees/{who}/opening-ytd", json=body))
        if sum((q["gross"] for q in rows.values()), D(0)) != whole or any(p[2] >= first[2] for p in away):
            self.missing.add(f"employee:{who}" if rows or away != his else "other")
        self.each[who] = [(p[2], step, money(step / 10)) for p in away]
        for p in here:
            self.runs[p].append(who)

    @staticmethod
    def old_payroll(periods, step) -> dict:
        out: dict = {}
        ss = futa = D(0)
        for p in periods:
            row = out.setdefault(quarter(p[2]), defaultdict(D))
            now, counts = min(step, BASE - ss), min(step, FUTA - futa)
            ss, futa = ss + now, futa + counts
            for field, amount in (("gross", step), ("federal_tax", money(step / 10)), ("ss_wages", now), ("medicare_wages", step), ("futa_wages", counts)):
                row[field] += amount
            for side in ("", "employer_"):
                row[f"{side}ss_tax"] += money(now * D("0.062"))
                row[f"{side}medicare_tax"] += money(step * D("0.0145"))
        return out

    def add_up(self):
        for who, day, gross, tax in self.db.execute(text("SELECT s.employee_id, r.pay_date, s.gross_pay, s.federal_tax FROM pay_stubs s JOIN pay_runs r ON r.id = s.pay_run_id")):
            self.each[who].append((date.fromisoformat(str(day)[:10]), D(str(gross)), D(str(tax))))
        self.of = {}
        for who, pays in self.each.items():
            his = self.of[who] = defaultdict(D)
            for day, gross, tax in sorted(pays):
                ss, futa = min(gross, BASE - his["ss"]), min(gross, FUTA - his["futa"])
                for into in (his, self.year[quarter(day)], self.year["all"]):
                    for name, amount in (("gross", gross), ("tax", tax), ("ss", ss), ("futa", futa)):
                        into[name] += amount


# 2044 and 2065: somebody's own gap lies over a break of the company
@pytest.mark.parametrize("seed", [*range(*map(int, os.environ.get("PAY_SEEDS", "0-14").split("-"))), 2044, 2065])
def test_nothing_is_certain_that_the_whole_year_contradicts(client, db_session, seed):
    k = Known(client, db_session, seed)
    if not k.runs:
        return
    for answers in (OPEN_YEAR, {**OPEN_YEAR, AWAY: sorted(k.missing) or ["none"]}):
        wrong = []

        def look(form, whose, **true):
            for line, value in true.items():
                row = form.get(line.strip("_").replace("_", "."))
                if row.state == "exact" and D(str(row.value)) != money(value) or row.state == "blank" and money(value):
                    wrong.append((form.form, form.period, whose, row.line, row.value, value))

        for n in (1, 2, 3, 4):
            t = k.year[n]
            look(payroll.form_941(db_session, YEAR, n, answers), n, _2=t["gross"], _3=t["tax"], _5a_1=t["ss"], _5c_1=t["gross"])
        t = k.year["all"]
        look(payroll.form_940(db_session, YEAR, answers), "", _3=t["gross"], _7=t["futa"], _8=t["futa"] * D("0.006"))
        look(payroll.w3(db_session, YEAR, answers), "", _1=t["gross"], _2=t["tax"], _3=t["ss"], _5=t["gross"], c=D(k.count))
        for person in payroll.w2_people(db_session, YEAR):
            t = k.of[person["employee_id"]]
            look(payroll.w2(db_session, YEAR, person["employee_id"], answers), person["name"], _1=t["gross"], _2=t["tax"], _3=t["ss"], _5=t["gross"])
        assert not wrong
    if not k.missing:  # and with everything here, the answer makes all of it certain
        assert payroll.w3(db_session, YEAR, answers).get("1").state == "exact"
