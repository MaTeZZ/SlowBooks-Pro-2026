"""The tax pack: one zip for the accountant, with the year's figures, the
payments behind them and what is still open. Nothing has to be finished
before it is made: what nobody has answered goes along as a question.

Social Security numbers of employees are never in it, only the last four
digits. The tax numbers of contractors are, when an administrator says so.
"""

import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal

from app import __version__
from app.edition.tax import contractors, facts, season
from app.edition.tax.contractors import UNKNOWN
from app.edition.tax.shapes import Form, Question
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
KINDS = {"ein": "EIN", "ssn": "SSN or ITIN"}


def build(db, year: int, options: dict, actor: str, admin: bool = True) -> tuple[str, bytes]:
    """(file name, the zip). `options`: full_tins and books, both yes or no.
    For anybody but an administrator it holds no payroll."""
    full_tins = bool(options.get("full_tins")) and admin
    given = season.answers(year)
    rows = contractors.people(db, year, given)
    payroll = _payroll_forms(db, year, given) if admin and season.has_payroll(db, year) else None
    asked = [q for q in season.questions(db, year, given, admin, rows) if q.key != "others_1099"]  # each vendor is asked about by himself too
    who = season.who_files(given)
    tins = _tax_numbers(db, rows, full_tins, actor)

    files = [("contractors.csv", _contractors_csv(rows, tins), "Every contractor: the sum, the form and box, address, tax number, what is missing")]
    files.append(("contractor-payments.csv", _payments_csv(rows), "Every payment behind those sums, and the card payments that were left out"))
    if payroll:
        files.append(("w2.csv", _w2_csv(payroll["w2"]), "The W-2 boxes, one row for each person"))
        files.append(("941.csv", _forms_csv(payroll["941"]), "Form 941 for each quarter, line by line, with the tax of each payday"))
        files.append(("940.csv", _forms_csv([payroll["940"], payroll["w3"]]), "Form 940 with Schedule A, and Form W-3"))
    files.append(("questions.csv", _questions_csv(db, asked, rows), "Every question, with the answer or without one"))
    inside = [("Start here.pdf", "This paper"), *((name, about) for name, _, about in files)]
    if options.get("books"):
        inside.append((f"Books {year}/", "Profit & Loss, Balance Sheet, General Ledger, reconciliations and more, with a README of its own"))
    pdf = _pdf(db, year, given, rows, payroll, asked, who, tins, full_tins, inside, actor, admin)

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


def _payroll_forms(db, year: int, given: dict) -> dict:
    p = season._payroll()
    return {
        "w2": season.w2s(db, year, given),
        "w3": p.w3(db, year, given), "941": [p.form_941(db, year, q, given) for q in (1, 2, 3, 4)], "940": p.form_940(db, year, given),
        "notes": p.notes(db, year),
    }  # fmt: skip


def _tax_numbers(db, rows: list, full: bool, actor: str) -> dict:
    """{vendor: his tax number as the pack shows it}. A whole one is noted in
    the audit log, as every file is that takes such numbers out of the app."""
    out = {}
    for p in rows:
        v = db.get(Vendor, p["vendor_id"]) if full and p["tin"] and p["needed"] else None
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


def _standing(p: dict) -> str:
    """Where a contractor's form stands, in a word or two."""
    if (p["answer"] or "").startswith("none"):
        return "no form"
    if p["asks_sort"]:
        return "to decide"
    if not p["needed"]:
        return "below the limit"
    return "ready" if p["sure"] and not p["missing"] else "not complete"


def _contractors_csv(rows: list, tins: dict) -> str:
    head = ["Name", "Company", "Form", "Box", "Amount", "State", "Tax number", "Kind", "W-9 on file", "Address", "24% held back", "Left out", "What is missing"]
    return _csv([head, *([
        p["name"], p["company"], *_box_name(p), p["total"], _standing(p), tins[p["vendor_id"]], KINDS.get(p["tin_kind"], ""), "yes" if p["w9"] else "no", p["address"],
        p["withheld"] or None, sum((r["amount"] for r in p["left_out"]), Decimal(0)) or None, " ".join(p["missing"]),
    ] for p in rows)])  # fmt: skip


def _payments_csv(rows: list) -> str:
    out = [["Name", "Date", "What", "Number", "Amount", "Counted"]]
    for p in rows:
        paid = [(r, "yes") for r in p["payments"]] + [(r, "no, the card or payment company reports it") for r in p["left_out"]]
        out += [[p["name"], r["date"].isoformat(), r["what"], _cell(r["number"]), r["amount"], counted] for r, counted in sorted(paid, key=lambda x: x[0]["date"])]
    return _csv(out)


def _cell(value):
    """An amount stays a number; a box, a code or a check number is text. One
    of digits alone would lose its first zeros in a spreadsheet, or its end."""
    if isinstance(value, Decimal) or value is None:
        return value
    text = str(value)
    return _Identifier(f"no. {text}" if text.isdigit() and len(text) > 1 and (text[0] == "0" or len(text) > 11) else text)


def _forms_csv(forms: list[Form]) -> str:
    out = [["Form", "Quarter", "Part", "Line", "What the form says", "Value", "State", "Note"]]
    for f in forms:
        for ln in f.lines:
            if ln.state != "blank":
                out.append([_Identifier(f.form), f.period, ln.part, _Identifier(ln.line), ln.label, _cell(ln.value), STATES[ln.state], ln.note])
        out += [[_Identifier(f.form), f.period, "Tax by payday", day.isoformat(), "", amount, "", ""] for day, amount in f.days]
    return _csv(out)


def _w2_csv(people: list) -> str:
    """One row for each person and a column for each box that anybody has. A
    second state or a fifth code has columns of its own."""
    columns, rows, order = {}, [], {}
    for ln in (ln for _, form in people for ln in form.lines):
        order.setdefault(ln.line, len(order))
    for person, form in people:
        row, unsettled = {}, []
        home = [ln for ln in form.lines if ln.line.split(".")[0] == "f"]
        for ln in form.lines:
            if ln.state == "blank" or ln in home or ln.line.split(".")[0] in ("a", "b", "c"):  # the employer, and the number that is not in here
                continue
            key, n = ln.line, 2
            while key in row:
                key, n = f"{ln.line} ({n})", n + 1
            row[key] = ln.value
            if ln.state != "exact":
                unsettled.append(f"{key}: {STATES[ln.state]}")
            columns.setdefault(key, (order[ln.line], n, f"{key}: {_short(ln.label)}"))
        if any(ln.state == "ask" for ln in home):
            unsettled.insert(0, f"address: {STATES['ask']}")
        rows.append((person, ", ".join(str(ln.value) for ln in home if ln.value), row, unsettled))
    shown = sorted(columns, key=lambda c: columns[c][:2])
    head = ["Name", "SSN", "Address", *(columns[c][2] for c in shown), "Not settled", "What is missing"]
    return _csv([head, *([p["name"], f"ends in {p['last4']}" if p["last4"] else "", home, *(_cell(row.get(c)) for c in shown), "; ".join(open_), " ".join(p["missing"])] for p, home, row, open_ in rows)])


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
    words = {"none": "None"} | dict(q.choices) | ({"yes": "Yes", "no": "No"} if q.kind == "yesno" else {})
    if q.value in (None, ""):
        return ""
    if q.value == UNKNOWN:
        return "I don't know"
    if isinstance(q.value, list):
        return ", ".join(words.get(v, v) for v in q.value)
    return words.get(q.value, str(q.value))


def _asked(q: Question) -> str:
    """The question; for "which of these", with what is meant."""
    return f"{q.text} ({', '.join(name for _, name in q.choices)})" if q.key == "pay_app_account" else q.text


def _is_open(q: Question) -> bool:
    return q.value in (None, "", UNKNOWN)


def _questions_csv(db, asked: list, rows: list) -> str:
    out = [["About", "Question", "Answer", "State", "Who can say", "For", "Our proposal"]]
    for q in sorted(asked, key=lambda q: (not _is_open(q), not q.owner)):
        out.append([_about(db, q, rows), _asked(q), _Identifier(_said(q)), "open" if _is_open(q) else "answered", "the client" if q.owner else "the client or the accountant", ", ".join(_form_name(f) for f in q.needed_for), _Identifier(_said(Question(q.key, q.about, "", "", q.kind, q.choices, value=q.suggested))) if _is_open(q) else ""])
    return _csv(out)


def _form_name(form: str) -> str:
    return {"nec": "1099-NEC", "misc": "1099-MISC", "w2": "W-2", "w3": "W-3"}.get(form, form)


# -- the paper on top ----------------------------------------------------------


_SENTENCE = re.compile(r"(?<=[.?!]) +(?=[A-Z])")


def _short(label: str) -> str:
    """The form's words without the arithmetic that comes after them, and
    without what is only one quarter's or one person's."""
    label = re.sub(r" including: .* 12 \(Quarter \d\)$", " with the 12th of the quarter's last month", label)
    return re.split(r"\. |, including overpayment| for code ", label)[0]


def _sheet(title: str, columns: list[tuple[tuple[str, str], Form]], words=()) -> dict:
    """Forms of one kind beside each other: a row for each line that anybody
    has, and under them what the marked figures are waiting for."""
    rows, why, checks = {}, {}, []
    for at, (name, form) in enumerate(columns):
        seen = {}
        for ln in form.lines:
            if ln.state == "blank" or ln.line.split(".")[0] in WHO_LINES.get(form.form, ()) or ln.part.startswith("Schedule B"):
                continue
            n = seen[ln.part, ln.line] = seen.get((ln.part, ln.line), 0) + 1
            row = rows.setdefault((ln.part, ln.line, n), {"part": ln.part, "line": ln.line, "label": _short(ln.label), "cells": [None] * len(columns)})
            row["cells"][at] = {"value": _shown(ln.value), "state": ln.state}
            for sentence in _SENTENCE.split(ln.note or "") if ln.state != "exact" else ():
                lines = why.setdefault(sentence, [])
                if ln.line not in lines and len(sentence.split()) > 2:  # "January." says nothing here
                    lines.append(ln.line)
        for level, text in form.checks:
            text = f"{name[0]}: {text}" if len(columns) > 1 else text
            if level != "ok" and text not in (*words, *(t for _, t in checks)):
                checks.append((level, text))
    reasons: dict = {}  # what stands for the same lines stands together
    for note, lines in why.items():
        if lines:
            reasons.setdefault(", ".join(lines), []).append(note)
    order: dict = {}
    for _, form in columns:  # the form's own order, whoever has the line
        for ln in form.lines:
            order.setdefault((ln.part, ln.line), len(order))
    done = sorted(rows.values(), key=lambda r: order[r["part"], r["line"]])
    return {"title": title, "names": [name for name, _ in columns], "rows": done, "why": [(lines, " ".join(notes)) for lines, notes in reasons.items()], "checks": checks, "words": list(words)}


def _sheets(payroll: dict) -> list[dict]:
    people = payroll["w2"]
    out = []
    for i in range(0, len(people), ACROSS):
        some = people[i:i + ACROSS]
        lacking = [f"{p['name']}: {text}" for p, _ in some for text in p["missing"]]
        out.append(_sheet("W-2 figures" if i == 0 else "W-2 figures, continued", [((p["name"], f"SSN ends in {p['last4']}" if p["last4"] else "no SSN"), form) for p, form in some], lacking))
    out.append(_sheet("Form W-3: all W-2s together", [(("Total", ""), payroll["w3"])]))
    out.append(_sheet("Form 941", [((f"Q{n}", ""), form) for n, form in enumerate(payroll["941"], 1)], ["The tax of each payday, for Schedule B, is in 941.csv."]))
    out.append(_sheet("Form 940", [(("The year", ""), payroll["940"])]))
    return out


def _pdf(db, year, given, rows, payroll, asked, who, tins, full_tins, inside, actor, admin) -> bytes:
    s = get_all_settings(db)
    ein = contractors.digits(s.get("company_tax_id"))
    open_ = [{"about": _about(db, q, rows), "text": _asked(q), "unknown": q.value == UNKNOWN, "owner": q.owner} for q in asked if _is_open(q)]
    gets = [p for p in rows if p["needed"] or p["asks_sort"]]
    street = [s.get("company_address1"), s.get("company_address2"), city_line(s.get("company_city"), s.get("company_state"), s.get("company_zip"))]
    page = _jinja_env.get_template("tax_pack.html").render(
        year=year, company=(s.get("company_name") or "").strip() or "The company", ein=f"{ein[:2]}-{ein[2:]}" if ein else None,
        address=", ".join(t.strip() for t in street if (t or "").strip()), entity=entity_info(s).get("label"), made=datetime.now().astimezone(), actor=actor, version=__version__,
        checked=facts.long_date(facts.CHECKED),
        who={p: {"accountant": "the accountant", "payroll_company": "a payroll company", "me": "the business itself"}.get(who[p], "somebody not decided yet") for p in who},
        inside=inside, client=[q for q in open_ if q["owner"]], accountant=[q for q in open_ if not q["owner"]], todo=season.checklist(db, year, given, rows, admin),
        contractors=gets, below=[p for p in rows if p not in gets], box_name=_box_name, standing=_standing, tins=tins, full_tins=full_tins, kinds=KINDS,
        sheets=_sheets(payroll) if payroll else [], notes=payroll["notes"] if payroll else [], payroll=bool(payroll),
        hidden_payroll=not admin and season.has_payroll(db, year), shown=_shown, limit=facts.limit("nec:1a"),
    )  # fmt: skip
    return render_pdf(page)


def _shown(value) -> str:
    return f"{value:,.2f}" if isinstance(value, Decimal) else "" if value is None else str(value)
