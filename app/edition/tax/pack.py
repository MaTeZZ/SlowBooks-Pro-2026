"""The tax pack: one zip for the accountant, with the year's figures, the
payments behind them and what is still open. Nothing has to be finished
before it is made: what nobody has answered goes along as a question.

Social Security numbers of employees are never in it, only the last four
digits. The tax numbers of contractors are, when an administrator says so.
"""

import io
import re
import zipfile
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from app import __version__
from app.edition.tax import contractors, facts, season
from app.edition.tax.contractors import UNKNOWN
from app.edition.tax.shapes import PAYMENTS, Form, Question
from app.models.contacts import Vendor
from app.services.addresses import city_line
from app.services.audit import log_event
from app.services.csv_export import _Identifier, _SafeWriter
from app.services.pdf_service import _jinja_env, render_pdf
from app.services.settings_service import entity_info, get_all_settings

# Lines that only say who the employer or the person is: once on the first
# page is enough.
WHO_LINES = {"941": ("EIN", "Name", "Trade name", "Address"), "940": ("EIN", "Name", "Trade name", "Address"), "W-2": ("a", "b", "c", "e", "f"), "W-3": ("e", "f", "g", "contact", "phone", "email")}
ACROSS = 4  # people, or quarters, beside each other on a page
# What a figure's state is called for somebody who reads the pack alone.
STATES = {"exact": "", "proposal": "please check", "ask": "open"}
LEVELS = {"warn": "note", "stop": "wrong or not complete"}
KINDS = {"ein": "EIN", "ssn": "SSN or ITIN"}
# Said in every table with sums of the year, while the year still runs.
EARLY = "The year was not over when this was made."


def build(case: season.Case, options: dict, actor: str, admin: bool = True) -> tuple[str, bytes]:
    """(file name, the zip). `options`: full_tins and books, both yes or no.
    For anybody but an administrator it holds no payroll."""
    db, year, rows = case.db, case.year, case.rows
    full_tins = bool(options.get("full_tins")) and admin
    early = season.not_over(year)
    payroll = _payroll_forms(case, early) if admin and case.payroll else None
    asked = [q for q in season.questions(case, admin) if q.key != "others_1099"]  # each vendor is asked about by himself too
    tins = _tax_numbers(db, rows, full_tins, actor)

    files = [("contractors.csv", _contractors_csv(rows, tins, early), "Every contractor: the sum, the form and box, address, tax number, what is missing")]
    files.append(("contractor-payments.csv", _payments_csv(rows), "Every payment behind those sums, and the card payments that were left out"))
    loose = contractors.unnamed(db, year, case.given)
    if loose["topic"].parts or loose["cards"]:
        files.append(("payments-without-a-vendor.csv", _loose_csv(db, loose), "Payments that name nobody, and what the client says of each"))
    if payroll:
        files.append(("w2.csv", _w2_csv(payroll["w2"], early), "The W-2 boxes, one row for each person"))
        files.append(("941.csv", _forms_csv(payroll["941"]), "Form 941 for each quarter, line by line, with the tax of each payday"))
        files.append(("940.csv", _forms_csv([payroll["940"], payroll["w3"]]), "Form 940 with Schedule A, and Form W-3"))
    files.append(("questions.csv", _questions_csv(db, asked, rows), "Every question, with the answer or without one"))
    inside = [("Start here.pdf", "This paper"), *((name, about) for name, _, about in files)]
    if options.get("books"):
        inside.append((f"Books {year}/", "Profit & Loss, Balance Sheet, General Ledger, reconciliations and more, with a README of its own"))
    pdf = _pdf(case, payroll, asked, tins, full_tins, inside, actor, admin, early)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Start here.pdf", pdf)
        for name, text, _ in files:
            z.writestr(name, text.encode("utf-8-sig"))  # Excel takes it for another alphabet without the mark
        if options.get("books"):
            _add_books(db, year, z, admin)
    return f"Tax pack {year} {_file_name(get_all_settings(db).get('company_name'))}.zip", out.getvalue()


def _file_name(company: str | None) -> str:
    """The company's name without what Windows allows in no file name."""
    return " ".join(re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", company or "").split()).strip(".")[:80] or "company"


def _add_books(db, year: int, z: zipfile.ZipFile, admin: bool) -> None:
    """The app's own Accountant's Package for the year, file by file as it is."""
    from app.routes.reports.package import build_package

    made, _ = build_package(db, date(year, 1, 1), date(year, 12, 31), hr_rows=admin)
    with zipfile.ZipFile(io.BytesIO(made)) as books:
        for name in books.namelist():
            z.writestr(f"Books {year}/{name}", books.read(name))


def _payroll_forms(case: season.Case, early: bool) -> dict:
    now_ = season.today()

    def shown(form: Form, over: bool = False) -> Form:
        return _still_moving(form) if early and not over else form

    return {
        "w2": [(person, shown(form)) for person, form in case.w2s], "w3": shown(case.w3), "940": shown(case.form_940), "notes": case.payroll_notes,
        "941": [shown(case.form_941(q), over=(now_.year, now_.month) > (case.year, 3 * q)) for q in (1, 2, 3, 4)],
    }  # fmt: skip


def _still_moving(form: Form) -> Form:
    """The form while its time runs: no sum on it, and no count of people or
    forms, is one to rely on. What was certain but for that has it as the end
    of its note."""
    counts = {("941", "1"), ("W-3", "c")}

    def line(ln):
        if ln.value is None or not (isinstance(ln.value, Decimal) or (form.form, ln.line) in counts):
            return ln
        words = (ln.note, EARLY) if ln.state == "exact" else (EARLY, ln.note)
        return replace(ln, state="proposal", note=" ".join(t for t in words if t))

    return replace(form, lines=[line(ln) for ln in form.lines])


def _tax_numbers(db, rows: list, full: bool, actor: str) -> dict:
    """{vendor: his tax number as the pack shows it}. A whole one is noted in
    the audit log, as every file is that takes such numbers out of the app."""
    out = {}
    due = {p["vendor_id"] for p in rows if p["needed"]}
    for p in {p["vendor_id"]: p for p in rows}.values():
        v = db.get(Vendor, p["vendor_id"]) if full and p["tin"] and p["vendor_id"] in due else None
        nine = contractors.digits(v.tax_id) if v else None
        if nine is None:
            out[p["vendor_id"]] = f"ends in {p['tin']}" if p["tin"] else ""
            continue
        # a number without its dashes loses its first zero in a spreadsheet
        out[p["vendor_id"]] = f"{nine[:3]}-{nine[3:5]}-{nine[5:]}" if p["tin_kind"] == "ssn" else f"{nine[:2]}-{nine[2:]}" if p["tin_kind"] == "ein" else f"{nine[:3]} {nine[3:6]} {nine[6:]}"
        log_event(db, table_name="vendors", record_id=v.id, action="EXPORT", new_values={"field": "Tax number", "purpose": "tax pack", "vendor": v.name}, username=actor)
    db.commit()
    return out


# -- the tables ----------------------------------------------------------------


def _csv(rows) -> str:
    out = io.StringIO()
    w = _SafeWriter(out)
    for row in rows:
        w.writerow(["" if cell is None else cell for cell in row])
    return out.getvalue()


def _box_name(p: dict) -> tuple[str, str]:
    form, _, box = (p["box"] or "").partition(":")
    return (f"1099-{form.upper()}", box) if box else ("", "")


def _standing(p: dict, early: bool = False) -> str:
    """Where a contractor's form stands, in a word or two."""
    if (p["answer"] or "").startswith("none"):
        return "no form"
    if p["asks_sort"]:
        return "to decide"
    if not p["needed"]:
        return "below the limit so far" if early or not p["sure"] else "below the limit"
    if p["missing"] or not p["sure"]:
        return "not complete"
    return "not final yet" if early else "ready"


def _contractors_csv(rows: list, tins: dict, early: bool) -> str:
    head = ["Name", "Company", "Form", "Box", "Amount", "State", "Tax number", "Kind", "W-9 on file", "Address", "24% held back", "Left out", "What is missing"]
    return _csv([head, *([
        p["name"], p["company"], *_box_name(p), p["total"], _standing(p, early), tins[p["vendor_id"]], KINDS.get(p["tin_kind"], ""), "yes" if p["w9"] else "no", p["address"],
        p["withheld"] or None, sum((r["amount"] for r in p["left_out"]), Decimal(0)) or None, " ".join([*([EARLY] if early else []), *p["missing"]]),
    ] for p in rows)])  # fmt: skip


def _payments_csv(rows: list) -> str:
    out = [["Name", "Date", "What", "Number", "Booked as", "Amount", "Counted"]]
    seen = set()
    for p in rows:
        if p["vendor_id"] in seen:  # rent and work: two rows, the same payments
            continue
        seen.add(p["vendor_id"])
        paid = [(r, "yes") for r in p["payments"]] + [(r, "no, the card or payment company reports it") for r in p["left_out"]] + [(r, "no, it is no pay for work") for r in p["no_pay"]] + [(r, r["why"]) for r in p["came_in"]]
        out += [[p["name"], r["date"].isoformat(), r["what"], _cell(r["number"]), r["account"], r["amount"], counted] for r, counted in sorted(paid, key=lambda x: x[0]["date"])]
    return _csv(out)


def _loose_csv(db, loose: dict) -> str:
    """Every payment that names nobody, also those that somebody has settled:
    the client's word is what the accountant may want to look at."""
    said = {None: "not answered", UNKNOWN: "does not know", "no": "to nobody who needs a 1099"}
    names = dict(db.query(Vendor.id, Vendor.name))
    rows = [(r, said.get(word) or f"{'to' if r['amount'] > 0 else 'from'} {names.get(int(word.split(':')[1]), 'a vendor')}") for *_, r, word in loose["topic"].parts]
    rows += [(r, "not asked: by its text it was paid by card") for r in loose["cards"]]
    rows.sort(key=lambda x: (x[0]["date"], x[0]["id"]))
    return _csv([["Date", "What", "Number", "Text", "Booked as", "Amount", "What the client says"], *([r["date"].isoformat(), r["what"], _cell(r["number"]), r["text"], r["account"], r["amount"], words] for r, words in rows)])


def _cell(value):
    """An amount stays a number; a box, a code or a check number is text. One
    of digits alone would lose its first zeros in a spreadsheet, or its end."""
    if isinstance(value, Decimal) or value is None:
        return value
    text = str(value)
    return _Identifier(f"no. {text}" if text.isdigit() and len(text) > 1 and (text[0] == "0" or len(text) > 11) else text)


def _number(line: str) -> str:
    """The number printed on the form, as the screens have it: "5a" of
    "5a.1", none for "Address.city"."""
    found = re.match(r"(\d+[a-z]?|[a-z])(?=\.|$)", line)
    return found[0] if found else ""


def _named(ln) -> str:
    """The words of a line without the number that stands beside them."""
    return _short(ln.label).removeprefix(f"Box {_number(ln.line)}: ")


def _worries(form: Form) -> list[tuple[str, str]]:
    return [(level, text) for level, text in form.checks if level != "ok"]


def _forms_csv(forms: list[Form]) -> str:
    out = [["Form", "Quarter", "Part", "Line or box", "What the form says", "Value", "State", "Note"]]
    for f in forms:
        out += [[_Identifier(f.form), f.period, "Check", "", "", "", LEVELS[level], text] for level, text in _worries(f)]
        for ln in f.lines:
            if ln.state != "blank":
                out.append([_Identifier(f.form), f.period, ln.part, _Identifier(_number(ln.line)), ln.label, _cell(ln.value), STATES[ln.state], ln.note])
        # the tax of the days is line 12 again: no surer than that line
        whole = f.get("12") if f.days else None
        out += [[_Identifier(f.form), f.period, "Tax by payday", day.isoformat(), "", amount, STATES[whole.state], whole.note] for day, amount in f.days]
    return _csv(out)


def _place(line: str) -> tuple:
    """The W-2's own order: boxes a to f, then 1 to 20, and within a box what
    comes first on the form."""
    head, _, tail = line.partition(".")
    found = re.match(r"(\d+)([a-z]?)$", head)
    its = ("code", "state", "first", "address1", "amount", "id", "last", "address2", "suffix", "city", "zip")
    return (1, int(found[1]), found[2]) if found else (0, 0, head), its.index(tail) if tail in its else 0, tail


def _w2_csv(people: list, early: bool = False) -> str:
    """One row for each person and a column for each box that anybody has. A
    second state or a fifth code has columns of its own."""
    columns, rows = {}, []
    for person, form in people:
        row, unsettled = {}, []
        home = [ln for ln in form.lines if ln.line.split(".")[0] == "f"]
        for ln in form.lines:
            if ln.state == "blank" or ln in home or ln.line.split(".")[0] in ("a", "b", "c"):  # the employer, and the number that is not in here
                continue
            n = 1
            while (ln.line, n) in row:
                n += 1
            row[ln.line, n] = ln.value
            name = f"{_number(ln.line)}{f' ({n})' if n > 1 else ''}: {_named(ln)}"
            columns.setdefault((ln.line, n), name)
            if ln.state != "exact" and not (ln.note or "").endswith(EARLY):
                unsettled.append(f"{name}: {STATES[ln.state]}")
        if any(ln.state == "ask" for ln in home):
            unsettled.insert(0, f"address: {STATES['ask']}")
        if early:
            unsettled.insert(0, f"every amount: {EARLY}")
        # what the person lacks is in the last column already
        checks = " ".join(text for _, text in _worries(form) if text not in person["missing"])
        rows.append((person, ", ".join(str(ln.value) for ln in home if ln.value), row, unsettled, checks))
    shown = sorted(columns, key=lambda c: (_place(c[0]), c[1]))
    head = ["Name", "SSN", "Address", *(columns[c] for c in shown), "Not settled", "Checks", "What is missing"]
    return _csv([head, *([p["name"], f"ends in {p['last4']}" if p["last4"] else "", home, *(_cell(row.get(c)) for c in shown), "; ".join(open_), checks, " ".join(p["missing"])] for p, home, row, open_, checks in rows)])


def _about(db, q: Question, rows: list) -> str:
    kind, _, which = q.about.partition(":")
    if kind == "vendor":
        return next((p["name"] for p in rows if str(p["vendor_id"]) == which), "")
    if kind == "employee":
        from app.models.payroll import Employee

        person = db.get(Employee, int(which))
        return person.full_name if person else ""
    return {"quarter": f"Quarter {which}", "state": which, "month": f"Month {which}"}.get(kind, "The company")


def _said(q: Question) -> str:
    """An answer in the words of its choices."""
    words = {"none": "None"} | dict(q.choices) | ({"yes": "Yes", "no": "No"} if q.kind in ("yesno", PAYMENTS) else {})
    if q.value in (None, ""):
        return ""
    if q.value == UNKNOWN:
        return "Left to the accountant" if q.left else "I don't know"
    if isinstance(q.value, list):
        return ", ".join(words.get(v, v) for v in q.value)
    return words.get(q.value, str(q.value))


# The questions and the list of what is missing speak to the owner. In the pack
# somebody else reads them.
_OF_THE_CLIENT = (
    (r"\b(did|must|should|can|will) you\b", r"\1 the client"), (r"\bdo you\b", "does the client"), (r"\bhave you\b", "has the client"), (r"\bare you\b", "is the client"),
    (r"\byou have\b", "the client has"), (r"\byou are\b", "the client is"), (r"\byour\b", "the client's"), (r"\byou\b", "the client"),
)  # fmt: skip


def _to_the_accountant(text: str, names=()) -> str:
    """`text` about the client instead of to him. A name stays as it is, also
    of a vendor called "Thank You Printing"."""
    held = [n for n in names if n and re.search(r"\byour?\b", n, re.I)]
    parts = re.split(f"({'|'.join(re.escape(n) for n in sorted(held, key=len, reverse=True))})", text) if held else [text]
    for i, part in enumerate(parts):
        if part in held:
            continue
        for words, now_ in _OF_THE_CLIENT:
            part = re.sub(words, lambda m: _as_large(m[0], m.expand(now_)), part, flags=re.I)
        parts[i] = part
    return "".join(parts)


def _as_large(was: str, now_: str) -> str:
    return now_[0].upper() + now_[1:] if was[0].isupper() else now_


def _asked(q: Question, name: str) -> str:
    """The question; for "which of these", with what is meant."""
    text = _to_the_accountant(q.text, [name])
    return f"{text} ({', '.join(name for _, name in q.choices)})" if q.key.startswith("pay_app_account") else text


def _is_open(q: Question) -> bool:
    return q.value in (None, "", UNKNOWN)


def _questions_csv(db, asked: list, rows: list) -> str:
    out = [["About", "Question", "Answer", "State", "Who can say", "For", "Our proposal"]]
    for q in sorted(asked, key=lambda q: (not _is_open(q), not q.owner or q.accountant)):
        about = _about(db, q, rows)
        out.append([about, _asked(q, about), _Identifier(_said(q)), "open" if _is_open(q) else "answered", "the client" if q.owner and not q.accountant else "the client or the accountant", ", ".join(_form_name(f) for f in q.needed_for), _Identifier(_said(Question(q.key, q.about, "", "", q.kind, q.choices, value=q.suggested))) if _is_open(q) else ""])
    forms = ", ".join(map(_form_name, ("nec", "misc")))
    return _csv([out[0], *([name, text, "", "open", "the client or the accountant", forms, ""] for name, text in contractors.points(rows)), *out[1:]])


def _form_name(form: str) -> str:
    return {"nec": "1099-NEC", "misc": "1099-MISC", "w2": "W-2", "w3": "W-3"}.get(form, form)


# -- the paper on top ----------------------------------------------------------


_SENTENCE = re.compile(r"(?<=[.?!]) +(?=[A-Z])")


def _short(label: str) -> str:
    """The form's words without the arithmetic that comes after them, and
    without what is only one quarter's or one person's."""
    label = re.sub(r" including: .* 12 \(Quarter \d\)$", " with the 12th of the quarter's last month", label)
    return re.split(r"\. |, including overpayment| for code ", label)[0]


def _sheet(title: str, columns: list[tuple[tuple[str, str], Form]], words=(), early: bool = False) -> dict:
    """Forms of one kind beside each other: a row for each line that anybody
    has, and under them what the marked figures are waiting for."""
    rows, why, checks = {}, {}, []
    for at, (name, form) in enumerate(columns):
        seen = {}
        for ln in form.lines:
            if ln.state == "blank" or ln.line.split(".")[0] in WHO_LINES.get(form.form, ()) or ln.part.startswith("Schedule B"):
                continue
            n = seen[ln.part, ln.line] = seen.get((ln.part, ln.line), 0) + 1
            row = rows.setdefault((ln.part, ln.line, n), {"part": ln.part, "line": ln.line, "number": _number(ln.line), "label": _named(ln), "cells": [None] * len(columns)})
            row["cells"][at] = {"value": _shown(ln.value), "state": ln.state}
            for sentence in _SENTENCE.split(ln.note or "") if ln.state != "exact" and not (ln.note or "").endswith(EARLY) else ():
                lines, at_ = why.setdefault(sentence, []), _number(ln.line) or _named(ln)
                if at_ not in lines and len(sentence.split()) > 2 and sentence != EARLY:  # "January." says nothing here, and that the year runs stands over the table
                    lines.append(at_)
        for level, text in _worries(form):
            text = f"{name[0]}: {text}" if len(columns) > 1 else text
            if text not in (*words, *(t for _, t in checks)):
                checks.append((level, text))
    reasons: dict = {}  # what stands for the same lines stands together
    for note, lines in why.items():
        if lines:
            reasons.setdefault(", ".join(lines), []).append(note)
    order: dict = {}
    for _, form in columns:  # the form's own order, whoever has the line
        for ln in form.lines:
            order.setdefault((ln.part, ln.line), len(order))
    if columns[0][1].form == "W-2":
        parts = list(dict.fromkeys(r["part"] for r in rows.values()))
        done = sorted(rows.values(), key=lambda r: (_part_at(r["part"], parts), _place(r["line"])))
    else:
        done = sorted(rows.values(), key=lambda r: order[r["part"], r["line"]])
    return {"title": title, "what": "Line" if columns[0][1].form.startswith("94") else "Box", "early": early, "names": [name for name, _ in columns], "rows": done, "why": [(lines, " ".join(notes)) for lines, notes in reasons.items()], "checks": checks, "words": list(words)}


def _part_at(part: str, parts: list) -> int:
    """What stands under no heading comes first, as on the form."""
    return parts.index(part) + 1 if part else 0


def _sheets(payroll: dict, early: bool = False) -> list[dict]:
    people = payroll["w2"]
    out = []
    for i in range(0, len(people), ACROSS):
        some = people[i:i + ACROSS]
        lacking = [f"{p['name']}: {text}" for p, _ in some for text in p["missing"]]
        out.append(_sheet("W-2 figures" if i == 0 else "W-2 figures, continued", [((p["name"], f"SSN ends in {p['last4']}" if p["last4"] else "no SSN"), form) for p, form in some], lacking, early))
    out.append(_sheet("Form W-3: all W-2s together", [(("Total", ""), payroll["w3"])], early=early))
    out.append(_sheet("Form 941", [((f"Q{n}", ""), form) for n, form in enumerate(payroll["941"], 1)], ["The tax of each payday, for Schedule B, is in 941.csv."], early))
    out.append(_sheet("Form 940", [(("The year", ""), payroll["940"])], early=early))
    return out


def _stops(payroll: dict) -> list[str]:
    """What is wrong on a form, for the first page: once, with where it is."""
    found: dict = {}
    forms = [*((f"Form 941 {f.period}", f) for f in payroll["941"]), ("Form 940", payroll["940"]), *((f"W-2 of {p['name']}", f) for p, f in payroll["w2"]), ("W-3", payroll["w3"])]
    for name, form in forms:
        for level, text in form.checks:
            if level == "stop":
                found.setdefault(text, []).append(name)
    return [f"{', '.join(names[:4])}{f' and {len(names) - 4} more' if len(names) > 4 else ''}: {text}" for text, names in found.items()]


def _pdf(case, payroll, asked, tins, full_tins, inside, actor, admin, early) -> bytes:
    db, year, rows, who = case.db, case.year, case.rows, case.who
    s = get_all_settings(db)
    ein = contractors.own_ein(s.get("company_tax_id"))
    open_ = [{"about": (about := _about(db, q, rows)), "text": _asked(q, about), "unknown": q.value == UNKNOWN and not q.left, "left": q.left, "owner": not q.accountant and q.owner} for q in asked if _is_open(q)]
    open_ += [{"about": name, "text": text, "unknown": False, "left": False, "owner": False} for name, text in contractors.points(rows)]
    gets = [p for p in rows if p["needed"] or p["asks_sort"] or not p["sure"]]
    street = [s.get("company_address1"), s.get("company_address2"), city_line(s.get("company_city"), s.get("company_state"), s.get("company_zip"))]
    names = [p["name"] for p in rows] + ([p["name"] for p in case.staff] if payroll else [])
    page = _jinja_env.get_template("tax_pack.html").render(
        year=year, company=(s.get("company_name") or "").strip() or "The company", ein=f"{ein[:2]}-{ein[2:]}" if ein else None,
        address=", ".join(t.strip() for t in street if (t or "").strip()), reach=[t for t in ((s.get(f"company_{k}") or "").strip() for k in ("phone", "email")) if t],
        entity=entity_info(s).get("label"), made=datetime.now().astimezone(), actor=actor, version=__version__, checked=facts.long_date(facts.CHECKED), early=early,
        who={p: {"accountant": "the accountant", "payroll_company": "a payroll company", "me": "the business itself"}.get(who[p], "somebody not decided yet") for p in who},
        inside=inside, client=[q for q in open_ if q["owner"]], accountant=[q for q in open_ if not q["owner"]],
        todo=[_to_the_accountant(t["text"], names) for t in season.checklist(case, admin)], stops=_stops(payroll) if payroll else [],
        contractors=gets, loose=contractors.unnamed(db, year, case.given), below=[p for p in rows if p not in gets], box_name=_box_name, standing=lambda p: _standing(p, early), tins=tins, full_tins=full_tins, kinds=KINDS,
        sheets=_sheets(payroll, early) if payroll else [], notes=payroll["notes"] if payroll else [], payroll=bool(payroll),
        hidden_payroll=not admin and case.payroll, shown=_shown, limit=facts.limit("nec:1a"),
    )  # fmt: skip
    return render_pdf(page)


def _shown(value) -> str:
    return f"{value:,.2f}" if isinstance(value, Decimal) else "" if value is None else str(value)
