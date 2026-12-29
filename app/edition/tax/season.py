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
from functools import cached_property

import sqlalchemy as sa
from sqlalchemy import func

from app import database
from app.edition import bodies, documents, proposals, store
from app.edition.tax import contractors, facts
from app.edition.tax.contractors import UNKNOWN, said
from app.edition.tax.shapes import PAYMENTS, Form, Question, plain
from app.models.accounts import Account
from app.models.audit import AuditLog
from app.models.banking import BankAccount, BankTransaction, Reconciliation, ReconciliationStatus
from app.models.invoices import Invoice, InvoiceStatus
from app.models.payroll import PayRun, PayRunStatus, PayStub
from app.models.transactions import Transaction, TransactionLine
from app.services import accountants_copy
from app.services.payroll_opening import openings_for_year
from app.services.settings_service import get_all_settings

A, M = store.tax_answers, store.tax_marks
PARTS = ("contractors", "payroll")
WHO = ("accountant", "payroll_company", "me")
DONE = ("filed", "handed", "not_needed")
SOON = timedelta(days=14)  # reminded of this long before the day
QUARTERS = ("January to March", "April to June", "July to September", "October to December")
# What can be marked: a date of the page, or one of the forms. What is about
# payroll is an administrator's to mark. A deposit of a business that pays
# within days of each payday is one for each due date: "deposit:2026-12-30".
PAYROLL_ITEMS = ("941:Q1", "941:Q2", "941:Q3", "941:Q4", "940", "944", "w2", "bso", "deposit", *(f"deposit:{day}" for day in facts.of("deposit.semiweekly").values()))
ITEMS = (*PAYROLL_ITEMS, "company", "pack", "nec", "misc", "misc:copies", "945", "iris", "order", "start")
# Questions in the order they are asked. First what only the owner can know.
OWNERS = (
    "others_1099", "sort_1099", "unnamed_1099", "earlier_1099", "also_paid", "came_back", "card_paid", "was_pay", "all_one", "pay_app_account", "withheld_small", "withheld_24", "withheld_in",
    "paid_elsewhere", "tip_items", "tip_occupation", "family", "sick_pay", "retirement_plan", "week_start", "overtime_items", "overtime_ok", "other_forms",
)  # fmt: skip
# Then what is not in the books and an accountant may know. The owner is asked
# as well, and can leave all of it to the accountant with one press.
OWNERS_TOO = ("deposit_schedule", "deposits", "old_payroll_tax", "state_id", "sut_paid_on_time", "exempt_wages", "futa_deposits", "legal_name_ok")
LEFT = ("company", "rest_to_accountant")  # the parts whose rest was left to him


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


class Case:
    """The year as the books have it at this moment. Whatever the parts of a
    page need of it is worked out once: a big company's year takes seconds."""

    def __init__(self, db, year: int, given: dict | None = None):
        self.db, self.year = db, year
        self.given = answers(year) if given is None else given
        self._quarters: dict = {}

    @cached_property
    def who(self) -> dict:
        return who_files(self.given)

    @cached_property
    def rows(self) -> list[dict]:
        return contractors.people(self.db, self.year, self.given)

    @cached_property
    def payroll(self) -> bool:
        return has_payroll(self.db, self.year)

    @property
    def has(self) -> dict:
        return {"contractors": any(p["needed"] or p["asks_sort"] for p in self.rows), "payroll": self.payroll}

    @cached_property
    def books(self):
        return _payroll().Books(self.db, self.year, self.given)

    @cached_property
    def staff(self) -> list[dict]:
        return _payroll()._w2_people(self.books)

    @cached_property
    def w2s(self) -> list[tuple[dict, Form]]:
        """Everybody's W-2."""
        return [(person, _payroll()._w2(self.books, person["employee_id"])) for person in self.staff]

    def form_941(self, quarter: int) -> Form:
        if quarter not in self._quarters:
            self._quarters[quarter] = _payroll()._form_941(self.books, quarter)
        return self._quarters[quarter]

    @cached_property
    def form_940(self) -> Form:
        return _payroll()._form_940(self.books)

    @cached_property
    def w3(self) -> Form:
        return _payroll()._w3(self.books)

    @cached_property
    def payroll_questions(self) -> list[Question]:
        return _payroll()._questions(self.books)

    @cached_property
    def payroll_notes(self) -> list[str]:
        return _payroll()._notes(self.books)

    @cached_property
    def made(self) -> int:
        """The 1099 and W-2 forms of this app together, for whoever files any
        of them alone. 0 when nobody has to know."""
        if "me" not in self.who.values():
            return 0
        n = contractors.count(self.rows)
        return n + int(Decimal(str(self.w3.value("c") or 0))) if self.payroll else n

    @property
    def together(self) -> int:
        """And with those made elsewhere: from ten on all must go online."""
        return self.made + int(said(self.given, "company", "other_forms") or 0) if self.made else 0

    @property
    def online_only(self) -> bool:
        return self.together >= facts.of("efile.count")


def today() -> date:
    return date.today()


def not_over(year: int) -> bool:
    """While the year runs, no figure of it is final."""
    return today() <= date(year, 12, 31)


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
    return {(r.about, r.key): _readable(json.loads(r.value)) for r in rows}


def _readable(value):
    """Half an emoji, kept before such text was refused, breaks every page
    and paper it comes to: it is left out."""
    if isinstance(value, list):
        return [_readable(v) for v in value]
    return bodies.HALF.sub("", value) if isinstance(value, str) else value


def questions(case: Case, admin: bool) -> list[Question]:
    """Every question this company's books make necessary, answered or not.
    Payroll's are an administrator's."""
    given = case.given
    out = {(q.about, q.key): q for q in contractors.questions(case.db, case.year, given, case.rows)}
    if admin and case.payroll:
        for q in case.payroll_questions:
            same = out.get((q.about, q.key))
            q.needed_for = list(dict.fromkeys([*q.needed_for, *(same.needed_for if same else ())]))
            out[q.about, q.key] = q
    if 0 < case.made < facts.of("efile.count"):
        q = _other_forms(given)
        out[q.about, q.key] = q
    order = (*OWNERS, *OWNERS_TOO)
    at = {q: order.index(q[1]) if q[1] in order else len(order) for q in ((about, re.split("[:=]", key)[0]) for about, key in out)}
    return sorted((_placed(case, q) for q in out.values()), key=lambda q: at[q.about, re.split("[:=]", q.key)[0]])


def _placed(case: Case, q: Question) -> Question:
    """The question with who may know it, and left to the accountant when that
    was said of the rest. Whatever only the owner can know is never under it."""
    his = {p for p in _side(q) if case.who[p] == "accountant"}
    q.accountant = (not q.owner or q.key in OWNERS_TOO) and bool(his) and "me" not in (case.who[p] for p in _side(q))
    q.owner = q.owner or q.key in OWNERS_TOO and bool(his)
    q.left = q.accountant and (q.left or q.value in (None, "")) and his <= set(case.given.get(LEFT) or ())
    if q.left:
        q.value = UNKNOWN
    return q


def _other_forms(given: dict) -> Question:
    return Question(
        "other_forms", "company", "How many other forms of this kind do you send, made outside PraxeumBooks?",
        "Other 1099s, 1098s or 1095s, for example. Type 0 if none. They count toward the number that must be sent online.",
        "text", value=given.get(("company", "other_forms")), needed_for=["nec", "misc", "w2"], owner=True,
    )  # fmt: skip


def question(case: Case, admin: bool, about: str, key: str) -> Question | None:
    """One question, when it is asked. Payroll is read only for payroll's."""
    same = (_placed(case, q) for q in contractors.questions(case.db, case.year, case.given, case.rows) if (q.about, q.key) == (about, key))
    found = next(same, None)
    if found or about.startswith("vendor:"):
        return found
    if (about, key) == ("company", "other_forms"):
        return _other_forms(case.given) if 0 < case.made < facts.of("efile.count") else None
    if not admin or not case.payroll:
        return None
    return next((_placed(case, q) for q in case.payroll_questions if (q.about, q.key) == (about, key)), None)


def _value(q: Question, value):
    """The answer as it is kept, or a refusal that says what is wrong."""
    if value == UNKNOWN:
        return value
    if q.key == "other_forms" and not re.fullmatch(r"[0-9]{1,4}", str(value).strip()):
        raise Refused("Type a number, 0 if there are none.")
    choices = [str(c) for c, _ in q.choices]
    if q.kind == PAYMENTS:
        if value == "no" or value == "yes" and "yes" in choices:  # all of them alike
            return value
        pairs = [str(v).rpartition("=")[::2] for v in value] if isinstance(value, list) else []
        if not pairs or any(i not in q.covers[1] or who not in (*choices, "no") for i, who in pairs):
            raise Refused("Choose an answer beside a payment, or one for all of them.")
        return dict(pairs)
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


def _by_payment(case: Case, q: Question, value) -> dict:
    """What an answer is kept as. One about payments is kept for each of them,
    so that a later payment is asked about; and an answer that holds only for
    what there was keeps that beside it. Both under the key with "@"."""
    about, day = q.about, today().isoformat()
    if q.covers:
        key, all_ = q.covers
        kept = contractors.words_of(case.given, about, key)
        if value is None:
            return {(about, f"{key}@"): {i: v for i, v in kept.items() if i not in all_} or None}
        if isinstance(value, dict):  # who got what
            new = {i: who if who in ("yes", "no") else f"vendor:{who}" for i, who in value.items()}
        elif isinstance(value, list):  # those that were ticked
            new = {i: "yes" if i in value else "no" for i in all_}
        else:
            new = dict.fromkeys(all_, value)
        return {(about, f"{key}@"): {**kept, **new, "at": day}}
    out = {(about, q.key): value}
    return out | {(about, f"{q.key}@"): q.beside if value is not None else None} if q.beside is not None else out


def _one_by_one(case: Case, value) -> dict:
    """One question about many vendors, kept as an answer for each: a vendor
    who comes later was not in it, and is asked about. Those that were ticked
    are asked what the money was for."""
    return {
        (f"vendor:{p['vendor_id']}", "sort_1099"): UNKNOWN if value == UNKNOWN else "" if str(p["vendor_id"]) in value else p["suggested"]
        for p in contractors.shops(case.rows, case.given)
    }


def answer(db, year: int, given: list[dict], actor: str, admin: bool) -> None:
    """Keeps what a person said. Only what is asked can be answered, and one
    answer may bring up the question of the next."""
    case, keep = Case(db, year), {}
    for one in given:
        about, key, value, asked = one["about"], one["key"], one["value"], None
        if about == "company" and key in (f"who_files_{p}" for p in PARTS):
            if key == "who_files_payroll" and not admin:
                raise Refused("An administrator says who files the payroll forms.", 403)
            if value is not None and value not in WHO:
                raise Refused("Say who files: your accountant, a payroll company, or you.")
        elif (about, key) == LEFT:
            its = PARTS if admin else PARTS[:1]  # a bookkeeper has not seen what is asked about payroll
            if value is not None and (value != "yes" or "accountant" not in (case.who[p] for p in its)):
                raise Refused("The rest can be left to an accountant who files.")
            kept = set(case.given.get(LEFT) or ())
            value = sorted(kept | set(its) if value else kept - set(its)) or None
        elif value is not None:
            asked = question(case, admin, about, key)
            if asked is None:
                raise Refused("The books or the answers have changed, and this is not asked any more. Or an administrator answers it.", 404)
            value = _value(asked, value)
        else:  # taken back
            asked = question(case, admin, about, key)
            if asked is None and not admin:
                raise Refused("This is not asked for this year, or an administrator answers it.", 404)
        said_now = _one_by_one(case, value) if key == "others_1099" and value is not None else _by_payment(case, asked, value) if asked else {(about, key): value}
        keep |= said_now
        case = Case(db, year, {k: v for k, v in (case.given | said_now).items() if v is not None})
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


def _is_payrolls(item: str, who: dict) -> bool:
    """Whether an administrator alone says what became of this."""
    return item in PAYROLL_ITEMS or item == "company" and who["payroll"] == "payroll_company"


def mark(db, year: int, item: str, state: str, actor: str, admin: bool, until: date | None = None, note: str | None = None) -> None:
    if item not in ITEMS:
        raise Refused("There is no such form or date on the page.", 404)
    if state == "later" and until is None:
        raise Refused("Say until when.")
    if state == "handed" and item != "pack":
        raise Refused("Only the tax pack is given to somebody.")
    case, kept = Case(db, year), marks(year)
    if state == "later" and (kept.get(item) or {}).get("state") in DONE:
        raise Refused("That is marked as done already.", 409)
    if state != "later" and not admin and _is_payrolls(item, case.who):
        raise Refused("An administrator says that.", 403)
    row = {"state": state, "until": until.isoformat() if until and state == "later" else None, "note": (note or "").strip() or None}
    new, gone = {}, {item}
    if item == "pack" and state in ("handed", "open"):
        # nobody but an administrator has had payroll in his hands. The figures
        # are those of the pack the accountant has, not of today: up to its
        # `until`. Its note keeps when that was made, for an Undo
        was_ = "made" if state == "handed" else "given"
        for p in PARTS if admin else PARTS[:1]:
            m = kept.get(f"{was_}:{p}")
            if m and state == "handed":
                new[f"given:{p}"] = {**row, "until": m["until"], "note": m["at"], "figures": m["figures"]}
            elif m and f"made:{p}" not in kept:  # there may be a newer one
                new[f"made:{p}"] = {"state": "made", "until": m["until"], "note": None, "figures": m["figures"], "at": m["note"]}
            gone |= {f"{was_}:{p}"} if m else set()
        if state == "handed" and not new:
            raise Refused("Make the tax pack first. Then say that you have given it to your accountant.")
    elif state != "open":
        new = {item: row | {"figures": snapshot(case, item) if state == "filed" else {}}}
    with _write(db) as c:
        # what is written over or taken back stays in the evidence, with its confirmation number
        was = {i: {k: kept[i][k] for k in ("state", "note", "by", "at", "figures")} for i in {*gone, *new} if i in kept and kept[i]["state"] in DONE}
        _keep_marks(c, year, gone, new, actor)
        store.note(c, "tax_mark", None, actor, year=year, item=item, state=state, **({"was": was} if was else {}))


def _keep_marks(c, year: int, gone, new: dict, actor: str) -> None:
    """Marks taken away, and marks in the place of what was there."""
    c.execute(sa.delete(M).where(M.c.year == year, M.c.item.in_([*gone, *new])))
    at = store.now()
    for item, row in new.items():
        c.execute(sa.insert(M).values(year=year, item=item, by=actor, **{"at": at, **row, "figures": json.dumps(row["figures"])}))


# -- the pack: made, and given to the accountant, each in its two parts. A
# bookkeeper's holds the contractors only.


def pack_made(case: Case, actor: str, admin: bool, **how) -> None:
    """Keeps the figures of a pack at the moment it is made: hours or days may
    pass until somebody hands it over and says so."""
    new = {f"made:{p}": {"state": "made", "until": today().isoformat(), "note": None, "figures": _part_of_pack(case, p)} for p in (PARTS if admin and case.payroll else PARTS[:1])}
    with _write(case.db) as c:
        _keep_marks(c, case.year, (), new, actor)
        store.note(c, "tax_pack", None, actor, year=case.year, payroll="made:payroll" in new, **how)


def _part_of_pack(case: Case, part: str) -> dict:
    forms = ("nec", "misc") if part == "contractors" else ("w2", "941:Q1", "941:Q2", "941:Q3", "941:Q4", "940") if case.payroll else ()
    return {f"{_NAMES[f]}, {k}": v for f in forms for k, v in snapshot(case, f).items()}


def pack_mark(case: Case, kept: dict, admin: bool) -> dict | None:
    """What became of the pack, for the page: which parts the accountant has,
    from whom, whether the books changed since, and whether a pack was made
    that he has not got. Changed figures of payroll are an administrator's."""
    given, made = ({p: kept[f"{word}:{p}"] for p in PARTS if f"{word}:{p}" in kept} for word in ("given", "made"))
    own = kept.get("pack")
    if not (given or made or own):
        return None
    has, his = case.has, [p for p in PARTS if case.who[p] == "accountant"]
    done = [p for p in his if p in given]
    whole = bool(done) and all(p in given for p in his if has[p])
    last = max((given[p] for p in done), key=lambda m: m["at"], default=own)
    now_: dict = {}

    def moved(p, m) -> list[dict]:
        if p not in now_:
            now_[p] = _part_of_pack(case, p)
        return _differences(m["figures"], now_[p])

    sees = PARTS if admin else PARTS[:1]
    new = [p for p in sees if p in made]
    return {
        "state": "handed" if whole else own and own["state"], "until": own and own["until"], "note": None, "by": last and last["by"], "at": last and last["at"],
        "changed": [c for p in done if p in sees for c in moved(p, given[p])],
        # made while the year ran: whatever it says, it says so on every page
        "early": not not_over(case.year) and any(given[p]["until"] <= f"{case.year}-12-31" for p in done if p in sees),
        "parts": {p: {"by": given[p]["by"], "at": given[p]["at"]} for p in done},
        # made, and not yet given: when, and whether the books changed since
        "made": {"at": max(made[p]["at"] for p in new), "changed": any(moved(p, made[p]) for p in new)} if new else None,
    }  # fmt: skip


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


def snapshot(case: Case, item: str) -> dict:
    """The figures behind an item, as they are now."""
    form = item.split(":")[0]
    if form in ("nec", "misc", "945"):
        if form == "945":
            return {p["name"]: str(p["withheld"]) for p in case.rows if p["withheld"]}
        out: dict = {}
        for p in contractors.forms_of(case.rows, form):  # two vendors can have one name
            key = f"{p['name']}, box {p['box'].split(':')[1]}"
            out[key] = str(Decimal(out.get(key, 0)) + p["total"])
        return out
    if form == "941":
        return _figures(case.form_941(int(item[-1])))
    if item == "940":
        return _figures(case.form_940)
    if item == "w2":
        out = _figures(case.w3, "Total, box ")
        for person, form_ in case.w2s:
            out |= _figures(form_, f"{person['name']}, box ")
        return out
    return {}


_NAMES = {"nec": "1099-NEC", "misc": "1099-MISC", "w2": "W-2", "940": "Form 940", "944": "Form 944", "945": "Form 945", **{f"941:Q{n}": f"Form 941, Q{n}" for n in (1, 2, 3, 4)}}


_SENT = {"w2": "filed the W-2s", "nec": "filed the 1099-NECs", "misc": "filed the 1099-MISCs", "misc:copies": "sent the 1099-MISC copies"}


def _place(line: str) -> str:
    """ "line 5a" for "5a.1"; what is no line of a form stays as it is."""
    return f"line {line.split('.')[0]}" if re.match(r"\d+[a-z]?(\.|$)", line) else line


def _told(value: str | None) -> str:
    return f"{Decimal(value):,.2f}" if re.fullmatch(r"-?\d+\.\d\d", value or "") else value or "nothing"


def _differences(before: dict, now_: dict) -> list[dict]:
    return [{"line": k, "before": before.get(k), "now": now_.get(k)} for k in dict.fromkeys([*before, *now_]) if before.get(k) != now_.get(k)]


def shown_mark(case: Case, item: str, kept: dict | None, admin: bool = True) -> dict | None:
    """A mark as the page has it, with what changed in the books since."""
    if kept is None:
        return None
    changed = _differences(kept["figures"], snapshot(case, item)) if kept["state"] == "filed" and (admin or not _is_payrolls(item, case.who)) else []
    return {**{k: kept[k] for k in ("state", "until", "note", "by", "at")}, "changed": changed}


# -- dates ---------------------------------------------------------------------


def _december_paydays(db, year: int) -> list[date]:
    found = (
        db.query(PayRun.pay_date)
        .filter(PayRun.status == PayRunStatus.PROCESSED, PayRun.pay_date >= date(year, 12, 1), PayRun.pay_date <= date(year, 12, 31))
        .distinct()
    )
    return sorted(day for (day,) in found)


def _deposits(paydays: list[date]) -> dict[date, list[date]]:
    """{when the tax is due: the paydays it is for}, for a business that pays
    within days of each payday."""
    table, out = facts.of("deposit.semiweekly"), {}
    for day in paydays:
        due = next((due for (first, last), due in table.items() if first <= day <= last), None)
        if due:
            out.setdefault(due, []).append(day)
    return out


def _iris_words(case: Case, by: date) -> str:
    """What to say about the sign-up, so that nobody waits for a code that
    comes too late."""
    days, most = facts.of("iris.days"), facts.of("efile.count")
    out = f"Our advice: start now. The IRS asks for up to {days} days before the code is there."
    late = today() + timedelta(days=days) > by
    if late:
        out += f" That may be after {facts.long_date(by)}, when the forms are due."
    if not case.online_only:
        return f"{out} Fewer than {most} forms can go on paper instead."
    if late:
        return f"{out} With {most} forms or more, paper is not allowed. Somebody who has such a code already can send them for you: an accountant, or a company that files 1099s for others. Ask now."
    return out


def _dates(case: Case, kept: dict) -> list[dict]:
    """The days that touch this company, by who files. The advice is ours, and
    says so; everything else is in facts.py with its source. `kept`: the
    marks, with the pack's as pack_mark has it."""
    year, given, rows, who, has, out = case.year, case.given, case.rows, case.who, case.has, []
    advice, by_then = facts.ADVICE, facts.of("due.nec")

    def add(item, day, title, for_whom="", safer=False, more="", link=None, last=None, mine=True):
        state = kept.get(item)
        done = state is not None and state["state"] in DONE
        out.append({
            "item": item, "date": day, "safer": advice["safer"] if safer and day == by_then else None, "title": title, "for_whom": for_whom,
            "state": state and state["state"], "until": state and state["until"], "mark": state and {k: state[k] for k in ("state", "until", "note", "by", "at")},
            # our own advice is not "late" before the day it is there for
            "late": bool(mine and not done and today() > (last or day)), "more": more, "link": link, "mine": mine,
            "admin": _is_payrolls(item, who),  # who says that it is done
        })  # fmt: skip

    needs = [p for p in rows if p["needed"] or p["asks_sort"]]
    misc = bool(contractors.forms_of(rows, "misc")) or any(p["mixed"] for p in needs)
    # Whoever is not settled as a 1099-MISC may get a 1099-NEC, whose day is
    # the earlier one. A vendor with rent and work gets both.
    nec = any(p["mixed"] or p["asks_sort"] or not p["marked"] or not (p["box"] or "").startswith("misc:") for p in needs)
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
            due = by_then if nec else facts.of("due.misc.online")
            add("iris", advice["sign_up"], "Sign up for the IRS filing site, IRIS", "to send the 1099s online", more=_iris_words(case, due), link=facts.link("iristcc", "Apply at the IRS"), last=due)
        if not case.online_only:
            add(
                "order", advice["order"], "Order the paper forms, in case a code comes too late",
                more=f"Our advice. They are free from the IRS and take up to {paper} business days. A printout from a computer is not accepted.", link=facts.link("order", "Order at the IRS"), last=by_then,
            )  # fmt: skip
    grace = f"By {facts.long_date(facts.of('due.all_paid'))} if you paid all of its tax on time and in full."
    relief = facts.link("disaster", "Disaster areas with later dates")
    if has["payroll"]:
        mine = self_pay
        paydays = _december_paydays(case.db, year) if mine else []
        schedule = _payroll().december_schedule(case.books) if paydays else None
        if paydays and schedule == "monthly":
            add("deposit", facts.of("deposit.monthly"), "Pay the payroll tax for December", "to the IRS")
        for due, days in _deposits(paydays).items() if schedule == "semiweekly" else ():
            words = " and ".join(facts.long_date(day) for day in days)
            add(f"deposit:{due}", due, f"Pay the payroll tax for the payday{'' if len(days) == 1 else 's'} of {words}", "to the IRS")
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
            paper, online = facts.of("due.misc.paper"), facts.of("due.misc.online")
            on_paper = not case.online_only and today() <= paper
            more = f"On paper. Online you have until {facts.long_date(online)}." if on_paper else "Online." if case.online_only else f"Online. The day for paper was {facts.long_date(paper)}."
            add("misc", paper if on_paper else online, "1099-MISC", "to the IRS", more=more, mine=mine)
    if any(p["withheld"] for p in rows):
        percent = facts.of("withheld.percent")
        add("945", facts.of("due.945"), f"Form 945, for the {percent}% you held back", "to the IRS", True, f"{grace} PraxeumBooks does not fill it in. Line 2 is the sum you held back. From {contractors._dollars(facts.of('deposit.945'))[:-3]} in the year on, this tax had to be sent in during the year.",
            facts.link("i945", "Form 945 at the IRS"), mine=who["contractors"] == "me")  # fmt: skip
    return sorted(out, key=lambda d: (not d["mine"], d["date"]))


# -- what is missing -----------------------------------------------------------


def _s(n: int, one: str, many: str) -> str:
    return one if n == 1 else many.format(n=n)


def checklist(case: Case, admin: bool) -> list[dict]:
    """What an accountant would ask back for, each with the place to do it:
    an address of the app, or "employee:ID" for the window of that person."""
    db, given, rows, out = case.db, case.given, case.rows, []

    def add(key, n, text, go, more="", link=None):
        if n:
            out.append({"key": key, "text": text, "go": go, "n": n, "more": more, "link": link})

    s = get_all_settings(db)
    gaps = [w for w, k in (("street", "address1"), ("city", "city"), ("state", "state"), ("ZIP code", "zip"), ("telephone number", "phone")) if not (s.get(f"company_{k}") or "").strip()]
    needs = [p for p in rows if p["needed"] or p["asks_sort"]]
    if needs or case.payroll:
        add("ein", contractors.own_ein(s.get("company_tax_id")) is None, "Your own EIN is missing, or it is not one: it has nine digits and does not start with 00.", "#/settings")
        add("company", len(gaps), f"Your company has no {', no '.join(gaps)} in Settings.", "#/settings")

    asks = [p for p in rows if p["asks_sort"] and not said(given, f"vendor:{p['vendor_id']}", "sort_1099")]
    add("sort", len(asks), _s(len(asks), f"Decide whether {asks[0]['name']} gets a 1099, and which one." if asks else "", "Decide whether {n} vendors get a 1099, and which one."), "#/tax-season/contractors")
    loose = contractors.unnamed(db, case.year, given)
    if loose["new"] and (needs or loose["total"] >= facts.limit("nec:1a")):  # who does not know leaves it to the accountant
        new = [row for _, _, row, word in loose["topic"].parts if word is None]
        add("unnamed", loose["new"], f"{contractors.nobodys(new)}. A 1099 may be missing or wrong.", "question:unnamed_1099")
    twins = {p["one"]: [p["name"], *p["same"]] for p in rows if p["needed"] and p["same"]}
    add("same_tin", len(twins), "; ".join(f"{' and '.join(names)} have the same tax number" for names in twins.values()) + ". One person gets one form of a kind with all of the money, or a number is wrong.", "#/tax-season/contractors")
    people = list({p["vendor_id"]: p for p in rows if p["needed"] and p["marked"]}.values())  # one with two forms is asked once
    for key, one, many, wanted in (
        ("w9", "Ask {name} for a Form W-9.", "Ask {n} contractors for a Form W-9.", lambda p: not p["w9"]),
        ("tin", "The tax number of {name} is missing or wrong.", "The tax numbers of {n} contractors are missing or wrong.", lambda p: not p["tin"] and p["w9"]),
        ("address", "The address of {name} is not complete.", "The addresses of {n} contractors are not complete.", lambda p: not p["address_ok"] and p["w9"]),
    ):
        found = [p for p in people if wanted(p)]
        if found:
            more, link = (W9, w9_link()) if key == "w9" else ("", None)
            add(key, len(found), one.format(name=found[0]["name"]) if len(found) == 1 else many.format(n=len(found)), f"#/vendors/{found[0]['vendor_id']}" if len(found) == 1 else "#/tax-season/contractors", more, link)
    if admin and case.payroll:
        lacking = [p for p in case.staff if p["missing"]]
        # not the page of all employees: it is closed while payroll is switched off
        add("employees", len(lacking), f"{lacking[0]['name']}: {' '.join(lacking[0]['missing'])}" if len(lacking) == 1 else f"{len(lacking)} employees have something missing for their W-2.",
            f"employee:{lacking[0]['employee_id']}" if len(lacking) == 1 else "#/tax-season/w2")  # fmt: skip
        holes = _payroll().holes(case.books)
        lacks, others = [x for x in holes if x[0]], [text for i, text in holes if not i]
        who = {i for i, _text in lacks}
        add("others", len(others), "".join(others), "#/employees")
        add("opening", len(lacks), lacks[0][1] if len(lacks) == 1 else f"What was paid outside PraxeumBooks is not complete for {len(who)} employee{'s' if len(who) > 1 else ''}.",
            f"employee:{lacks[0][0]}" if len(who) == 1 else "#/tax-season/w2", (" ".join(text for _i, text in lacks) if len(lacks) > 1 else "") + " The old payroll's last report has it.") if lacks else None  # fmt: skip
        if "missing" in (said(given, "company", "tip_items") or ()):
            add("tips", 1, "Enter the tips on a pay run. Without them the payroll figures are too low.", *_payroll_page(s))
    _books(case, add, admin, s)
    return out


W9 = (
    "A Form W-9 is one page. On it, whoever you pay writes down name, address and tax number for you. Send them the form from the IRS. "
    "When it is back, open the vendor, press Edit, type the number under Tax ID and set W-9 on file to Yes."
)


def w9_link() -> dict:
    return facts.link("fw9", "Form W-9 at the IRS (PDF)")


def _payroll_page(settings: dict) -> tuple[str, str]:
    """(where pay runs are, what to say first)"""
    if str(settings.get("feature_payroll", "true")).lower() == "false":
        return "#/settings", "Payroll & HR is turned off for this company. Turn it on under Settings first."
    return "#/payroll", ""


def _books(case: Case, add, admin: bool, settings: dict) -> None:
    """What is not in the books yet, or not looked at: the figures move with it."""
    db, year = case.db, case.year
    end = date(year, 12, 31)
    if admin:
        drafts = db.query(func.count(PayRun.id)).filter(PayRun.status == PayRunStatus.DRAFT, PayRun.pay_date >= date(year, 1, 1), PayRun.pay_date <= end).scalar()
        add("draft", drafts, _s(drafts, f"A pay run of {year} is still a draft. Finish or delete it.", "{n} pay runs of " + str(year) + " are still drafts. Finish or delete them."), *_payroll_page(settings))
    items, papers = proposals.waiting(), documents.counts()
    waiting = items["ready"] + items["needs_you"] + papers["needs_you"]
    add("inbox", waiting, _s(waiting, "One entry waits in your Inbox. It is not in the books yet.", "{n} entries wait in your Inbox. They are not in the books yet."), "#/inbox")
    unposted = db.query(func.count(Invoice.id)).filter(Invoice.status == InvoiceStatus.DRAFT, Invoice.date >= date(year, 1, 1), Invoice.date <= end).scalar()
    add("draft_invoice", unposted, _s(unposted, f"An invoice of {year} is still a draft. It is not in the books. Post it or delete it.", "{n} invoices of " + str(year) + " are still drafts. They are not in the books. Post or delete them."), "#/invoices")
    lines = db.query(func.count(BankTransaction.id)).filter(BankTransaction.match_status == "unmatched", BankTransaction.date <= end).scalar()
    add("bank", lines, _s(lines, "One line on your bank page has no category yet.", "{n} lines on your bank page have no category yet."), "#/banking")

    if not_over(year):  # there is no statement to December 31 yet
        return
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
    out = {
        "year": year, "supported": False, "copy": False, "not_over": False, "who_files": {}, "has": {}, "dates": [], "checklist": [], "questions": [], "for_accountant": [], "asked_on_w2": [], "online_only": False,
        "warnings": [], "below": None, "marks": {}, "checked": facts.CHECKED,
    }  # fmt: skip
    if year != facts.YEAR:
        return out
    case, kept = Case(db, year), marks(year)
    out |= {"supported": True, "not_over": not_over(year), "who_files": case.who, "has": {**case.has, "contractors": any(p["needed"] or p["asks_sort"] or p["answer"] for p in case.rows) or contractors.asks_anyway(db, year, case.given, case.rows)}}
    if accountants_copy.mode():  # the answers and the marks stay with the client
        return {**out, "copy": True}
    pack = pack_mark(case, kept, admin)
    visible = {item: shown_mark(case, item, m, admin) for item, m in kept.items() if item in ITEMS and item != "pack"} | ({"pack": pack} if pack else {})
    asked = questions(case, admin)
    mine = [q for q in asked if _for_owner(q, case.who)]
    return {
        **out, "online_only": case.online_only, "dates": _dates(case, kept | ({"pack": pack} if pack else {})), "checklist": checklist(case, admin), "questions": [q.plain() for q in mine],
        "for_accountant": [q.text for q in asked if _goes_along(q, case.who)] + [text for _, text in contractors.points(case.rows) if case.who["contractors"] == "accountant"], "asked_on_w2": _asked_on_w2(case, mine), "warnings": _warnings(case, visible, admin), "below": _below(case), "marks": visible,
    }  # fmt: skip


def _asked_on_w2(case: Case, asked: list[Question]) -> list[dict]:
    """Whoever files the W-2s himself is asked about one person on that
    person's form: whose have an open question, and how many."""
    if case.who["payroll"] != "me":
        return []
    open_ = [q.about for q in asked if q.value in (None, "")]
    return [{"employee_id": p["employee_id"], "name": p["name"], "n": n} for p in (case.staff if any(a.startswith("employee:") for a in open_) else ()) if (n := open_.count(f"employee:{p['employee_id']}"))]


def _below(case: Case) -> str | None:
    """That somebody who is marked for a 1099 needs none this year, for a page
    that would otherwise say to mark him."""
    rows = [p for p in case.rows if p["marked"] and p["sure"] and not p["needed"] and not p["asks_sort"] and not p["answer"]]
    if not rows:
        return None
    limits, few = {p["limit"] for p in rows}, {p["vendor_id"] for p in rows}
    under = f"less than {contractors._dollars(limits.pop()).removesuffix('.00')}" if len(limits) == 1 and None not in limits else "too little for a 1099"
    return f"{_s(len(few), '1 contractor was', '{n} contractors were')} paid {under}, so no 1099 is needed{' so far' if not_over(case.year) else ''}."


def _side(q: Question) -> set:
    forms = set(q.needed_for)
    return {p for p, its in (("contractors", {"nec", "misc", "1096", "945"}), ("payroll", {"941", "940", "w2", "w3", "944"})) if forms & its}


def _for_owner(q: Question, who: dict) -> bool:
    """Whoever files the forms themselves is asked everything. For an accountant or a
    payroll company, only what they cannot find out alone; the rest goes into
    the pack. A payroll company has its own payroll records."""
    for part in _side(q):
        if who[part] == "me" or q.owner and (who[part] == "accountant" or who[part] and part == "contractors" and not q.accountant):
            return True
    return False


def _goes_along(q: Question, who: dict) -> bool:
    """Whether the accountant gets this question with the pack: it is open,
    and nobody asks the owner any more."""
    if q.value not in (None, "", UNKNOWN) or q.key == "others_1099" or not any(who[p] == "accountant" for p in _side(q)):
        return False
    return q.value == UNKNOWN or not _for_owner(q, who)


def _warnings(case: Case, visible: dict, admin: bool) -> list[str]:
    out, who = [], case.who
    new = f"Make a new one{f' after December 31, {case.year}' if not_over(case.year) else ''}"
    if (visible.get("pack") or {}).get("early") and not visible["pack"]["changed"]:
        out.append(f"The tax pack that your accountant has was made before the year was over. {new}.")
    for item, m in visible.items():
        if m["changed"]:
            what = f"you made the tax pack that your accountant has. {new}" if item == "pack" else f"you {_SENT.get(item) or f'filed {_NAMES.get(item, item)}'}. It may need a correction: ask your accountant"
            few = "; ".join(f"{_place(c['line'])}: {_told(c['before'])} then, {_told(c['now'])} now" for c in m["changed"][:3])
            out.append(f"The figures changed after {what}. {few[0].upper()}{few[1:]}{'; and more' if len(m['changed']) > 3 else ''}.")
    mine = [p for p, has in (("contractors", bool(case.rows)), ("payroll", case.payroll)) if has and who[p] == "me"]
    if not mine:
        return out
    most = facts.of("efile.count")
    if case.online_only:
        out.append(f"You have {most} or more 1099 and W-2 forms together. They must all be sent online; paper is not allowed.")
    if "payroll" in mine and admin:
        out += [n for n in case.payroll_notes if " is still a draft" not in n]  # a draft is on the list of what is missing
    if "contractors" in mine:
        out.append("Your state may want its own copies, and from smaller amounts. Ask your state's tax office.")
    return out


# -- reminders -----------------------------------------------------------------


_kept: dict = {}  # {company: (what it was worked out from, the reminders)}


def reminders(db, admin: bool = True, year: int = facts.YEAR) -> list[dict]:
    """What is due within two weeks or late, for the Inbox: a name and a day,
    never an amount. The menu asks for it every minute, so it is worked out
    again only when something was saved since."""
    now = today()
    if now > facts.SEASON_ENDS or now < min(facts.of("deposit.semiweekly").values()) - SOON:
        return []
    given, kept = answers(year), marks(year)
    last = db.query(AuditLog.id, AuditLog.save_id, AuditLog.timestamp).order_by(AuditLog.id.desc()).first()
    of = (now, tuple(last or ()), repr(sorted(given.items())), repr([(i, m["state"], m["until"], m["at"]) for i, m in kept.items()]))
    company = (database.served_company(), admin)
    if _kept.get(company, (None,))[0] != of:
        _kept[company] = of, _due(Case(db, year, given), kept, now, admin)
    return _kept[company][1]


def _due(case: Case, kept: dict, now: date, admin: bool = True) -> list[dict]:
    who, has = case.who, case.has
    pack = pack_mark(case, kept, admin)
    due = [d for d in _dates(case, kept | ({"pack": pack} if pack else {})) if d["mine"]]
    if pack and (pack["early"] or pack["changed"] and not not_over(case.year)):  # while the year runs it changes with every payment
        # he works with it until the forms are filed. Asked to wait a week, it waits.
        day, own = facts.of("due.nec"), kept.get("pack") or {}
        due = [d for d in due if d["item"] != "pack"]
        due.insert(0, {"item": "pack", "date": day, "title": "Your accountant has an old tax pack. Make a new one", "late": now > day, "state": own.get("state"), "until": own.get("until"), "now": True})
    if not admin and pack and "contractors" in pack["parts"]:
        due = [d for d in due if d["item"] != "pack" or d.get("now")]  # the other half is an administrator's to give
    if any(has[p] and not who[p] for p in PARTS):
        start = kept.get("start")
        due.insert(0, {"item": "start", "date": facts.ADVICE["pack"], "title": "Say who files your tax forms", "late": now > facts.of("due.nec"), "state": start and start["state"], "until": start and start["until"]})
    out = []
    for d in due:
        if d["state"] in DONE or d["date"] - SOON > now and not d.get("now") or d["state"] == "later" and (d["until"] or "") > now.isoformat():
            continue
        out.append({"item": d["item"], "title": d["title"], "date": d["date"], "late": d["late"]})
    return out


# -- a calendar file -----------------------------------------------------------


def calendar(db, year: int) -> str:
    """The dates that are still open, for any calendar program."""
    case, kept = Case(db, year), marks(year)
    pack = pack_mark(case, kept, admin=False)
    due = [d for d in _dates(case, kept | ({"pack": pack} if pack else {})) if d["mine"] and d["state"] not in DONE]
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
