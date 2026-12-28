"""The Tax season page as a whole: who files, what is due when, what is still
missing, the questions and their answers, and what became of each form.

PraxeumBooks sends nothing to anybody. It says what there is to do, and keeps
the figures of the moment somebody says "filed", to tell when the books changed
afterwards.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa
from sqlalchemy import func

from app import database
from app.edition import documents, proposals, store
from app.edition.tax import contractors, facts
from app.edition.tax.contractors import UNKNOWN, said
from app.edition.tax.shapes import Form, Question, plain
from app.models.accounts import Account
from app.models.audit import AuditLog
from app.models.banking import BankAccount, BankTransaction, Reconciliation, ReconciliationStatus
from app.models.payroll import PayRun, PayRunStatus, PayStub
from app.models.transactions import Transaction, TransactionLine
from app.services.payroll_opening import openings_for_year
from app.services.settings_service import get_all_settings

A, M = store.tax_answers, store.tax_marks
PARTS = ("contractors", "payroll")
WHO = ("accountant", "payroll_company", "me")
DONE = ("filed", "handed", "not_needed")
SOON = timedelta(days=14)  # reminded of this long before the day
QUARTERS = ("January to March", "April to June", "July to September", "October to December")
# What can be marked: a date of the page, or one of the forms.
PAYROLL_ITEMS = ("941:Q1", "941:Q2", "941:Q3", "941:Q4", "940", "944", "w2", "bso", "deposit", "company")
ITEMS = (*PAYROLL_ITEMS, "pack", "nec", "misc", "misc:copies", "945", "iris", "order", "start")


class Refused(Exception):
    def __init__(self, text: str, status: int = 422):
        super().__init__(text)
        self.status = status


def _payroll():
    from app.edition.tax import payroll

    return payroll


def has_payroll(db, year: int) -> bool:
    """As payroll.has_payroll, without reading every paycheck for it: this is
    asked again and again."""
    run = db.query(PayStub.id).join(PayRun).filter(PayRun.status == PayRunStatus.PROCESSED, PayRun.pay_date >= date(year, 1, 1), PayRun.pay_date <= date(year, 12, 31))
    return run.first() is not None or bool(openings_for_year(db, year))


def w2s(db, year: int, given: dict) -> list[tuple[dict, Form]]:
    """Everybody's W-2, from one reading of the books."""
    p = _payroll()
    books = p.Books(db, year, given)
    return [(person, p._w2(books, person["employee_id"])) for person in p.w2_people(db, year)]


def today() -> date:
    return date.today()


def _write(db):
    """Our own tables, once the reading of the books is over: SQLite has one
    writer at a time."""
    db.rollback()
    return store.write()


# -- answers -------------------------------------------------------------------


def answers(year: int) -> dict:
    """{(about, key): value} of the year."""
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(A.c.about, A.c.key, A.c.value).where(A.c.year == year)).all()
    return {(r.about, r.key): json.loads(r.value) for r in rows}


def questions(db, year: int, given: dict, admin: bool, rows: list | None = None, made: int | None = None) -> list[Question]:
    """Every question this company's books make necessary, answered or not.
    Payroll's are an administrator's."""
    rows = contractors.people(db, year, given) if rows is None else rows
    out = {(q.about, q.key): q for q in contractors.questions(db, year, given, rows)}
    if admin and has_payroll(db, year):
        for q in _payroll().questions(db, year, given):
            same = out.get((q.about, q.key))
            q.needed_for = list(dict.fromkeys([*q.needed_for, *(same.needed_for if same else ())]))
            out[q.about, q.key] = q
    for (about, key), q in out.items():
        q.value = given.get((about, key))
    if made is None:
        made = _forms_made(db, year, given, rows)
    if 0 < made < facts.of("efile.count"):
        q = Question(
            "other_forms", "company", "How many other forms of this kind do you send, made outside PraxeumBooks?",
            "Other 1099s, 1098s or 1095s, for example. Type 0 if none. They count toward the number that must be sent online.",
            "text", value=given.get(("company", "other_forms")), needed_for=["nec", "misc", "w2"], owner=True,
        )  # fmt: skip
        out[q.about, q.key] = q
    return list(out.values())


def _value(q: Question, value):
    """The answer as it is kept, or a refusal that says what is wrong."""
    if value == UNKNOWN:
        return value
    if q.key == "other_forms" and not re.fullmatch(r"[0-9]{1,4}", str(value).strip()):
        raise Refused("Type a number, 0 if there are none.")
    choices = [str(c) for c, _ in q.choices]
    if q.kind == "yesno":
        value = ("no", "yes")[value] if isinstance(value, bool) else value
        choices = ["yes", "no"]
    if q.kind in ("yesno", "choice"):
        if value not in choices:
            raise Refused(f"That is not one of the answers to: {q.text}")
        return value
    if q.kind == "many":
        picked = [str(v) for v in value] if isinstance(value, list) else None
        if picked is None or any(v not in (*choices, "none") for v in picked):
            raise Refused(f"That is not one of the answers to: {q.text}")
        return [v for v in dict.fromkeys(picked) if v != "none"] or ["none"]  # ticked none, which is an answer
    if q.kind == "money":
        try:
            amount = Decimal(str(value).replace("$", "").replace(",", "").strip())
        except InvalidOperation:
            amount = None
        if amount is None or not amount.is_finite() or not 0 <= amount < 10**10:
            raise Refused("Type an amount, such as 120.00.")
        return str(amount.quantize(Decimal("0.01")))
    text = str(value).strip() if isinstance(value, (str, int)) else ""
    if not text or len(text) > 200:
        raise Refused("Type an answer of at most 200 characters.")
    return text


def _one_by_one(db, year: int, known: dict, value) -> dict:
    """One question about many vendors, kept as an answer for each: a vendor
    who comes later was not in it, and is asked about. Those that were ticked
    are asked what the money was for."""
    return {
        (f"vendor:{p['vendor_id']}", "sort_1099"): UNKNOWN if value == UNKNOWN else "" if str(p["vendor_id"]) in value else p["suggested"]
        for p in contractors.shops(contractors.people(db, year, known), known)
    }


def answer(db, year: int, given: list[dict], actor: str, admin: bool) -> None:
    """Keeps what a person said. Only what is asked can be answered, and one
    answer may bring up the question of the next."""
    known = answers(year)
    keep, asked = {}, None
    for one in given:
        about, key, value = one["about"], one["key"], one["value"]
        if about == "company" and key in (f"who_files_{p}" for p in PARTS):
            if key == "who_files_payroll" and not admin:
                raise Refused("An administrator says who files the payroll forms.", 403)
            if value is not None and value not in WHO:
                raise Refused("Say who files: your accountant, a payroll company, or you.")
        elif value is not None:
            find = {(q.about, q.key): q for q in asked or ()}
            if (about, key) not in find:
                asked = questions(db, year, known, admin)
                find = {(q.about, q.key): q for q in asked}
            if (about, key) not in find:
                raise Refused("This is not asked for this year, or an administrator answers it.", 404)
            value = _value(find[about, key], value)
        said_now = _one_by_one(db, year, known, value) if key == "others_1099" and value is not None else {(about, key): value}
        keep |= said_now
        known = {k: v for k, v in (known | said_now).items() if v is not None}
    with _write(db) as c:
        for (about, key), value in keep.items():
            c.execute(sa.delete(A).where(A.c.year == year, A.c.about == about, A.c.key == key))
            if value is not None:
                c.execute(sa.insert(A).values(year=year, about=about, key=key, value=json.dumps(value), by=actor, at=store.now()))
            store.note(c, "tax_answer", None, actor, year=year, about=about, key=key)  # what was asked, not what was said


def who_files(given: dict) -> dict:
    return {p: said(given, "company", f"who_files_{p}") for p in PARTS}


# -- marks ---------------------------------------------------------------------


def marks(year: int) -> dict:
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(M).where(M.c.year == year)).mappings().all()
    return {r["item"]: {**r, "figures": json.loads(r["figures"] or "{}")} for r in rows}


def mark(db, year: int, item: str, state: str, actor: str, until: date | None = None, note: str | None = None) -> None:
    if item not in ITEMS:
        raise Refused("There is no such form or date on the page.", 404)
    if state == "later" and until is None:
        raise Refused("Say until when.")
    figures = snapshot(db, year, item, answers(year)) if state in ("filed", "handed") else {}
    with _write(db) as c:
        c.execute(sa.delete(M).where(M.c.year == year, M.c.item == item))
        if state != "open":
            c.execute(sa.insert(M).values(
                year=year, item=item, state=state, until=until.isoformat() if until and state == "later" else None, note=(note or "").strip() or None,
                figures=json.dumps(figures), by=actor, at=store.now(),
            ))  # fmt: skip
        store.note(c, "tax_mark", None, actor, year=year, item=item, state=state)


def _figures(form: Form | None, name: str = "") -> dict:
    """{line: value} of what a form says."""
    out = {}
    for ln in form.lines if form else ():
        if ln.value is None:
            continue
        key = f"{name}{ln.line}"
        n = 2
        while key in out:  # a second state, a second code in box 12
            key, n = f"{name}{ln.line} ({n})", n + 1
        out[key] = str(plain(ln.value))
    return out


def snapshot(db, year: int, item: str, given: dict) -> dict:
    """The figures behind an item, as they are now."""
    form = item.split(":")[0]
    if form in ("nec", "misc", "945"):
        rows = contractors.people(db, year, given)
        if form == "945":
            return {p["name"]: str(p["withheld"]) for p in rows if p["withheld"]}
        out: dict = {}
        for p in contractors.forms_of(rows, form):  # two vendors can have one name
            key = f"{p['name']}, box {p['box'].split(':')[1]}"
            out[key] = str(Decimal(out.get(key, 0)) + p["total"])
        return out
    if item == "pack":
        parts = ["nec", "misc"]
        if has_payroll(db, year):
            parts += ["w2", "941:Q1", "941:Q2", "941:Q3", "941:Q4", "940"]
        return {f"{_NAMES[p]}, {k}": v for p in parts for k, v in snapshot(db, year, p, given).items()}
    if form == "941":
        return _figures(_payroll().form_941(db, year, int(item[-1]), given))
    if item == "940":
        return _figures(_payroll().form_940(db, year, given))
    if item == "w2":
        out = _figures(_payroll().w3(db, year, given), "Total, box ")
        for person, form_ in w2s(db, year, given):
            out |= _figures(form_, f"{person['name']}, box ")
        return out
    return {}


_NAMES = {"nec": "1099-NEC", "misc": "1099-MISC", "w2": "W-2", "940": "Form 940", "944": "Form 944", "945": "Form 945", **{f"941:Q{n}": f"Form 941, Q{n}" for n in (1, 2, 3, 4)}}


_SENT = {"w2": "filed the W-2s", "nec": "filed the 1099-NECs", "misc": "filed the 1099-MISCs", "misc:copies": "sent the 1099-MISC copies"}


def _place(line: str) -> str:
    """ "line 5a" for "5a.1"; what is no line of a form stays as it is."""
    return f"line {line.split('.')[0]}" if re.match(r"\d", line) else line


def _told(value: str | None) -> str:
    return f"{Decimal(value):,.2f}" if re.fullmatch(r"-?\d+\.\d\d", value or "") else value or "nothing"


def changed(db, year: int, item: str, given: dict, kept: dict) -> list[dict]:
    if kept["state"] not in ("filed", "handed"):
        return []
    before, now_ = kept["figures"], snapshot(db, year, item, given)
    return [{"line": k, "before": before.get(k), "now": now_.get(k)} for k in dict.fromkeys([*before, *now_]) if before.get(k) != now_.get(k)]


def shown_mark(db, year: int, item: str, given: dict, kept: dict | None) -> dict | None:
    if kept is None:
        return None
    return {**{k: kept[k] for k in ("state", "until", "note", "by", "at")}, "changed": changed(db, year, item, given, kept)}


def noted(db, year: int, event: str, actor: str, **data) -> None:
    with _write(db) as c:
        store.note(c, event, None, actor, year=year, **data)


# -- dates ---------------------------------------------------------------------


def _paid_in_december(db, year: int) -> date | None:
    return (
        db.query(func.max(PayRun.pay_date))
        .filter(PayRun.status == PayRunStatus.PROCESSED, PayRun.pay_date >= date(year, 12, 1), PayRun.pay_date <= date(year, 12, 31))
        .scalar()
    )


def _forms_made(db, year: int, given: dict, rows: list) -> int:
    """1099 and W-2 forms together, for whoever files any of them alone: from
    ten on they must be sent online. 0 when nobody has to know."""
    if "me" not in who_files(given).values():
        return 0
    n = contractors.count(rows)
    if has_payroll(db, year):
        n += int(Decimal(str(_payroll().w3(db, year, given).value("c") or 0)))
    return n


def _dates(db, year: int, given: dict, rows: list, payroll: bool, kept: dict, made: int) -> list[dict]:
    """The days that touch this company, by who files. The advice is ours, and
    says so; everything else is in facts.py with its source."""
    who, out = who_files(given), []
    advice, by_then = facts.ADVICE, facts.of("due.nec")

    def add(item, day, title, for_whom="", safer=False, more="", link=None, last=None, mine=True):
        state = kept.get(item)
        done = state is not None and state["state"] in DONE
        out.append({
            "item": item, "date": day, "safer": advice["safer"] if safer and day == by_then else None, "title": title, "for_whom": for_whom,
            "state": state and state["state"], "until": state and state["until"], "mark": state and {k: state[k] for k in ("state", "until", "note", "by", "at")},
            # our own advice is not "late" before the day it is there for
            "late": bool(mine and not done and today() > (last or day)), "more": more, "link": link, "mine": mine,
        })  # fmt: skip

    needs = [p for p in rows if p["needed"] or p["asks_sort"]]
    has = {"contractors": bool(needs), "payroll": payroll}
    nec, misc = (bool(contractors.forms_of(rows, f)) for f in ("nec", "misc"))
    nec = nec or bool(needs) and not misc  # not sorted yet: the earlier date counts
    self_1099, self_pay = (has[p] and who[p] == "me" for p in PARTS)
    if any(has[p] and who[p] == "accountant" for p in PARTS):
        add("pack", advice["pack"], "Give your accountant the tax pack", more="Our advice, so that there is time for questions. It is not a legal date.", last=by_then)
    if any(has[p] and who[p] == "payroll_company" for p in PARTS):
        add("company", advice["pack"], "Ask your payroll company whether your forms are on their way", more="Our advice. Ask for a copy of each form.", last=by_then)
    if self_1099 or self_pay:
        paper = facts.of("order.days")
        if self_pay:
            add(
                "bso", advice["sign_up"], "Sign up with Social Security", "to send the W-2s online",
                more="Our advice: start now. Social Security sends a code by mail; allow several weeks. Look there for how it goes.", link=facts.link("bso", "Social Security, Business Services Online"), last=by_then,
            )  # fmt: skip
        if self_1099:
            days = facts.of("iris.days")
            add(
                "iris", advice["sign_up"], "Sign up for the IRS filing site, IRIS", "to send the 1099s online",
                more=f"Our advice: start now. The IRS asks for up to {days} days before the code is there. Fewer than {facts.of('efile.count')} forms can go on paper instead.",
                link=facts.link("iristcc", "Apply at the IRS"), last=by_then,
            )  # fmt: skip
        if made < facts.of("efile.count"):
            add(
                "order", advice["order"], "Order the paper forms, in case a code comes too late",
                more=f"Our advice. They are free from the IRS and take up to {paper} business days. A printout from a computer is not accepted.", link=facts.link("order", "Order at the IRS"), last=by_then,
            )  # fmt: skip
    grace = f"By {facts.long_date(facts.of('due.all_paid'))} if you paid all of its tax on time and in full."
    relief = facts.link("disaster", "Disaster areas with later dates")
    if has["payroll"]:
        mine = self_pay
        schedule, last_pay = said(given, "company", "deposit_schedule"), _paid_in_december(db, year)
        if mine and last_pay and schedule == "monthly":
            add("deposit", facts.of("deposit.monthly"), "Pay the payroll tax for December", "to the IRS")
        if mine and last_pay and schedule == "semiweekly":
            due = next((due for until, due in sorted(facts.of("deposit.semiweekly").items()) if last_pay <= until and last_pay >= date(year, 12, 23)), None)
            if due:
                add("deposit", due, f"Pay the payroll tax for the payday of {facts.long_date(last_pay)}", "to the IRS")
        if said(given, "company", "form_941_or_944") == "944":
            add("944", facts.of("due.944"), "Form 944 for the year", "to the IRS", True, f"{grace} PraxeumBooks has the figures by quarter, as Form 941.", relief, mine=mine)
        else:
            add("941:Q4", facts.of("due.941"), f"Form 941 for {QUARTERS[3]}", "to the IRS", True, f"{grace} After a declared disaster there may be more time.", relief, mine=mine)
        limit = contractors._dollars(facts.of("futa.deposit"))[:-3]
        more = f"{grace} Pay your state unemployment tax for {year} by {facts.long_date(facts.of('due.suta'))} too, or Form 940 costs more. If you owe more than {limit} on it, that is also the last day to pay, online."
        add("940", facts.of("due.940"), "Form 940 for the year", "to the IRS", True, more, mine=mine)
        add("w2", facts.of("due.w2"), "W-2s", "to your employees and to Social Security", True, mine=mine)
    if has["contractors"]:
        mine = self_1099
        if nec:
            add("nec", facts.of("due.nec"), "1099-NEC", "to your contractors and to the IRS", True, mine=mine)
        if misc:
            add("misc:copies", facts.of("due.misc.copies"), "1099-MISC copies", "to the people you paid", True, mine=mine)
            add("misc", facts.of("due.misc.paper"), "1099-MISC", "to the IRS", more=f"On paper. Online you have until {facts.long_date(facts.of('due.misc.online'))}.", mine=mine)
    if any(p["withheld"] for p in rows):
        percent = facts.of("withheld.percent")
        add("945", facts.of("due.945"), f"Form 945, for the {percent}% you held back", "to the IRS", True, f"{grace} PraxeumBooks does not fill it in. Line 2 is the sum you held back.",
            facts.link("i945", "Form 945 at the IRS"), mine=who["contractors"] == "me")  # fmt: skip
    return sorted(out, key=lambda d: (not d["mine"], d["date"]))


# -- what is missing -----------------------------------------------------------


def _s(n: int, one: str, many: str) -> str:
    return one if n == 1 else many.format(n=n)


def checklist(db, year: int, given: dict, rows: list, admin: bool) -> list[dict]:
    """What an accountant would ask back for, each with the place to do it."""
    out = []

    def add(key, n, text, go):
        if n:
            out.append({"key": key, "text": text, "go": go, "n": n})

    s = get_all_settings(db)
    gaps = [w for w, k in (("street", "address1"), ("city", "city"), ("state", "state"), ("ZIP code", "zip"), ("telephone number", "phone")) if not (s.get(f"company_{k}") or "").strip()]
    needs = [p for p in rows if p["needed"] or p["asks_sort"]]
    if needs or has_payroll(db, year):
        add("ein", contractors.digits(s.get("company_tax_id")) is None, "Your own EIN is missing or does not have nine digits.", "#/settings")
        add("company", len(gaps), f"Your company has no {', no '.join(gaps)} in Settings.", "#/settings")

    asks = [p for p in rows if p["asks_sort"] and not said(given, f"vendor:{p['vendor_id']}", "sort_1099")]
    add("sort", len(asks), _s(len(asks), f"Decide whether {asks[0]['name']} gets a 1099, and which one." if asks else "", "Decide whether {n} vendors get a 1099, and which one."), "#/tax-season/contractors")
    people = [p for p in rows if p["needed"] and p["marked"]]
    for key, one, many, wanted in (
        ("w9", "Ask {name} for a Form W-9.", "Ask {n} contractors for a Form W-9.", lambda p: not p["w9"]),
        ("tin", "The tax number of {name} is missing or wrong.", "The tax numbers of {n} contractors are missing or wrong.", lambda p: not p["tin"] and p["w9"]),
        ("address", "The address of {name} is not complete.", "The addresses of {n} contractors are not complete.", lambda p: not p["address_ok"] and p["w9"]),
    ):
        found = [p for p in people if wanted(p)]
        if found:
            add(key, len(found), one.format(name=found[0]["name"]) if len(found) == 1 else many.format(n=len(found)), f"#/vendors/{found[0]['vendor_id']}" if len(found) == 1 else "#/tax-season/contractors")
    if admin and has_payroll(db, year):
        lacking = [p for p in _payroll().w2_people(db, year) if p["missing"]]
        add("employees", len(lacking), f"{lacking[0]['name']}: {' '.join(lacking[0]['missing'])}" if len(lacking) == 1 else f"{len(lacking)} employees have something missing for their W-2.", "#/employees")
    _books(db, year, add, admin)
    return out


def _books(db, year: int, add, admin: bool) -> None:
    """What is not in the books yet, or not looked at: the figures move with it."""
    end = date(year, 12, 31)
    if admin:
        drafts = db.query(func.count(PayRun.id)).filter(PayRun.status == PayRunStatus.DRAFT, PayRun.pay_date >= date(year, 1, 1), PayRun.pay_date <= end).scalar()
        add("draft", drafts, _s(drafts, f"A pay run of {year} is still a draft. Finish or delete it.", "{n} pay runs of " + str(year) + " are still drafts. Finish or delete them."), "#/payroll")
    items, papers = proposals.waiting(), documents.counts()
    waiting = items["ready"] + items["needs_you"] + papers["needs_you"]
    add("inbox", waiting, _s(waiting, "One entry waits in your Inbox. It is not in the books yet.", "{n} entries wait in your Inbox. They are not in the books yet."), "#/inbox")
    lines = db.query(func.count(BankTransaction.id)).filter(BankTransaction.match_status == "unmatched", BankTransaction.date <= end).scalar()
    add("bank", lines, _s(lines, "One line on your bank page has no category yet.", "{n} lines on your bank page have no category yet."), "#/banking")

    # accounts with money moved in the year, and how far each was reconciled
    used = {
        i: name for i, name in db.query(Account.id, Account.name)
        .join(TransactionLine, TransactionLine.account_id == Account.id).join(Transaction, Transaction.id == TransactionLine.transaction_id)
        .filter(Account.bank_kind.in_(("bank", "credit_card")), Transaction.date >= date(year, 1, 1), Transaction.date <= end).distinct()
    }  # fmt: skip
    old_way = dict(db.query(BankAccount.id, BankAccount.account_id))
    reached: dict = {}
    for account, bank_account, day in db.query(Reconciliation.account_id, Reconciliation.bank_account_id, Reconciliation.statement_date).filter(Reconciliation.status == ReconciliationStatus.COMPLETED):
        account = account or old_way.get(bank_account)
        reached[account] = max(day, reached.get(account, day))
    short = sorted(name for i, name in used.items() if reached.get(i, date.min) < end)
    add("reconcile", len(short), _s(len(short), f"{short[0] if short else ''} is not reconciled with its statement to December 31, {year}.", "{n} bank or card accounts are not reconciled with their statements to December 31, " + str(year) + "."), "#/banking")


# -- the page ------------------------------------------------------------------


def overview(db, year: int, admin: bool) -> dict:
    if year != facts.YEAR:
        return {"year": year, "supported": False, "who_files": {}, "has": {}, "dates": [], "checklist": [], "questions": [], "warnings": [], "marks": {}}
    given, kept = answers(year), marks(year)
    rows = contractors.people(db, year, given)
    payroll = has_payroll(db, year)
    who = who_files(given)
    visible = {item: shown_mark(db, year, item, given, m) if admin or item not in PAYROLL_ITEMS else {**{k: m[k] for k in ("state", "until", "note", "by", "at")}, "changed": []} for item, m in kept.items()}
    if not admin and "pack" in visible:  # its figures are payroll's too
        visible["pack"]["changed"] = [c for c in visible["pack"]["changed"] if c["line"].startswith("1099")]
    made = _forms_made(db, year, given, rows)
    asked = [q for q in questions(db, year, given, admin, rows, made) if _for_owner(q, who)]
    return {
        "year": year, "supported": True, "who_files": who, "has": {"contractors": any(p["needed"] or p["asks_sort"] or p["answer"] for p in rows), "payroll": payroll},
        "dates": _dates(db, year, given, rows, payroll, kept, made), "checklist": checklist(db, year, given, rows, admin),
        "questions": [q.plain() for q in asked], "warnings": _warnings(db, year, given, rows, payroll, visible, admin, made), "marks": visible, "checked": facts.CHECKED,
    }  # fmt: skip


def _side(q: Question) -> set:
    forms = set(q.needed_for)
    return {p for p, its in (("contractors", {"nec", "misc", "1096", "945"}), ("payroll", {"941", "940", "w2", "w3", "944"})) if forms & its}


def _for_owner(q: Question, who: dict) -> bool:
    """Whoever files the forms themselves is asked everything. For an accountant or a
    payroll company, only what they cannot find out alone; the rest goes into
    the pack. A payroll company has its own payroll records."""
    for part in _side(q):
        if who[part] == "me" or q.owner and (who[part] == "accountant" or who[part] and part == "contractors"):
            return True
    return False


def _warnings(db, year: int, given: dict, rows: list, payroll: bool, visible: dict, admin: bool, made: int) -> list[str]:
    out, who = [], who_files(given)
    for item, m in visible.items():
        if m["changed"]:
            what = "you gave your accountant the tax pack. Make a new one" if item == "pack" else f"you {_SENT.get(item) or f'filed {_NAMES.get(item, item)}'}. It may need a correction: ask your accountant"
            few = "; ".join(f"{_place(c['line'])}: {_told(c['before'])} then, {_told(c['now'])} now" for c in m["changed"][:3])
            out.append(f"The figures changed after {what}. {few[0].upper()}{few[1:]}{'; and more' if len(m['changed']) > 3 else ''}.")
    mine = [p for p, has in (("contractors", bool(rows)), ("payroll", payroll)) if has and who[p] == "me"]
    if not mine:
        return out
    most = facts.of("efile.count")
    other = said(given, "company", "other_forms")
    if made + int(other or 0) >= most:
        out.append(f"You have {most} or more 1099 and W-2 forms together. They must all be sent online; paper is not allowed.")
    if "payroll" in mine and admin:
        out += [n for n in _payroll().notes(db, year) if " is still a draft" not in n]  # a draft is on the list of what is missing
    if "contractors" in mine:
        out.append("Your state may want its own copies, and from smaller amounts. Ask your state's tax office.")
    return out


# -- reminders -----------------------------------------------------------------


_kept: dict = {}  # {company: (what it was worked out from, the reminders)}


def reminders(db, year: int = facts.YEAR) -> list[dict]:
    """What is due within two weeks or late, for the Inbox: a name and a day,
    never an amount. The menu asks for it every minute, so it is worked out
    again only when something was saved since."""
    now = today()
    if now > facts.SEASON_ENDS or now < min(facts.of("deposit.semiweekly").values()) - SOON:
        return []
    given, kept = answers(year), marks(year)
    last = db.query(AuditLog.id, AuditLog.save_id, AuditLog.timestamp).order_by(AuditLog.id.desc()).first()
    of = (now, tuple(last or ()), repr(sorted(given.items())), repr([(i, m["state"], m["until"]) for i, m in kept.items()]))
    company = database.served_company()
    if _kept.get(company, (None,))[0] != of:
        _kept[company] = of, _due(db, year, given, kept, now)
    return _kept[company][1]


def _due(db, year: int, given: dict, kept: dict, now: date) -> list[dict]:
    who = who_files(given)
    payroll = has_payroll(db, year)
    rows = contractors.people(db, year, given)
    has = {"contractors": any(p["needed"] or p["asks_sort"] for p in rows), "payroll": payroll}
    due = [d for d in _dates(db, year, given, rows, payroll, kept, _forms_made(db, year, given, rows)) if d["mine"]]
    if any(has[p] and not who[p] for p in PARTS):
        start = kept.get("start")
        due.insert(0, {"item": "start", "date": facts.ADVICE["pack"], "title": "Say who files your tax forms", "late": now > facts.of("due.nec"), "state": start and start["state"], "until": start and start["until"]})
    out = []
    for d in due:
        if d["state"] in DONE or d["date"] - SOON > now or d["state"] == "later" and (d["until"] or "") > now.isoformat():
            continue
        out.append({"item": d["item"], "title": d["title"], "date": d["date"], "late": d["late"]})
    return out


# -- a calendar file -----------------------------------------------------------


def calendar(db, year: int) -> str:
    """The dates that are still open, for any calendar program."""
    given = answers(year)
    rows = contractors.people(db, year, given)
    due = [d for d in _dates(db, year, given, rows, has_payroll(db, year), marks(year), _forms_made(db, year, given, rows)) if d["mine"] and d["state"] not in DONE]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Beeon.net//PraxeumBooks Tax season//EN"]
    for d in due:
        day = d["safer"] or d["date"]
        words = " ".join(t for t in (f"At the latest {facts.long_date(d['date'])}." if d["safer"] else "", d["more"], (d["link"] or {}).get("url", "")) if t)
        lines += [
            "BEGIN:VEVENT", f"UID:tax-{year}-{d['item'].replace(':', '-').lower()}@praxeumbooks", f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_ics(' '.join(t for t in (d['title'], d['for_whom']) if t))}", *([f"DESCRIPTION:{_ics(words)}"] if words else []),
            "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics(d['title'])}", "TRIGGER:-P7D", "END:VALARM", "END:VEVENT",
        ]  # fmt: skip
    return "".join(_folded(line) + "\r\n" for line in [*lines, "END:VCALENDAR"])


def _ics(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _folded(line: str) -> str:
    """RFC 5545: no line over 75 bytes; the rest goes on after a space."""
    out, now_ = [], ""
    for ch in line:
        if len((now_ + ch).encode()) > 74:
            out.append(now_)
            now_ = ""
        now_ += ch
    return "\r\n ".join([*out, now_])
