"""Who gets a 1099 for the year, what is still missing, and the boxes of the
1099-NEC, the 1099-MISC and the paper Form 1096.

What somebody was paid is counted as the app's own 1099 pages count it
(form_1099), payment by payment, so that both always show the same money. What
the app cannot know (rent or work, goods or a service) is asked, never guessed.
"""

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import selectinload

from app.edition.tax import facts
from app.edition.tax.shapes import TICK, Form, Line, Question, money
from app.models.accounts import Account
from app.models.bills import Bill, BillLine, BillPayment, BillPaymentAllocation
from app.models.contacts import Vendor
from app.services import form_1099
from app.services.addresses import city_line
from app.services.currency import home_currency
from app.services.settings_service import get_all_settings
from app.services.state_tax import list_states

UNKNOWN = "unknown"  # "I don't know": an answer, and still open for the accountant

_RENT = re.compile(r"\b(rents?|rentals?|leas(e|es|ing))\b", re.I)
_ROYALTY = re.compile(r"\broyalt", re.I)
_LEGAL = re.compile(r"\b(legal|law|lawyers?|attorneys?)\b", re.I)
_MEDICAL = re.compile(r"\b(medical|clinic|physicians?|doctors?|dental|dentists?)\b", re.I)
_GOODS = re.compile(r"\b(suppl(y|ies)|materials?|inventory|merchandise|goods|freight|shipping|postage|telephone|internet)\b", re.I)
_CORPORATION = re.compile(r"\b(inc|incorporated|corp|corporation)\.?$", re.I)
_PAY_APP = re.compile(r"\b(paypal|venmo|cash ?app)\b", re.I)
_EIN, _SSN = re.compile(r"\d{2}-\d{7}"), re.compile(r"\d{3}-\d{2}-\d{4}")

# What a vendor can be sorted as: the choices of the question, in plain words.
SORTS = {
    "nec": "Work for the business: 1099-NEC",
    "misc:1": "Rent: 1099-MISC, box 1",
    "misc:2": "Royalties: 1099-MISC, box 2",
    "misc:6": "A doctor or clinic: 1099-MISC, box 6",
    "misc:10": "A settlement paid to a lawyer: 1099-MISC, box 10",
    "misc:3": "A prize or other income: 1099-MISC, box 3",
    "misc:5": "A share of a fishing boat's catch: 1099-MISC, box 5",
    "misc:8": "Money in place of dividends or interest: 1099-MISC, box 8",
    "misc:9": "Crop insurance: 1099-MISC, box 9",
    "misc:11": "Fish bought for cash to sell again: 1099-MISC, box 11",
    "none:corporation": "No form: it is a corporation",
    "none:goods": "No form: we bought goods, not work",
    "none:other": "No form, for another reason",
}
_RARE = {"misc:5", "misc:8", "misc:9", "misc:11"}  # offered only for a vendor marked 1099-MISC
MISC_WORDS = {
    "1": "Rents", "2": "Royalties", "3": "Other income", "4": "Federal income tax withheld", "5": "Fishing boat proceeds", "6": "Medical and health care payments",
    "7": "Payer made direct sales totaling $5,000 or more of consumer products to recipient for resale", "8": "Substitute payments in lieu of dividends or interest",
    "9": "Crop insurance proceeds", "10": "Gross proceeds paid to an attorney", "11": "Fish purchased for resale", "12": "Section 409A deferrals", "13a": "Cash tips",
    "13b": "TTOC", "14": "Overtime compensation", "15": "Nonqualified deferred compensation", "16": "State tax withheld", "17": "State/Payer’s state no.", "18": "State income",
}  # fmt: skip
STATE_BOXES = "Only if your state asks for it. Your state's tax office can tell."


def state_code(text: str | None) -> str:
    """ "CA" for "California" and "ca": Settings and the vendor's page take any
    text. What is no state of the U.S. stays as it was typed."""
    text = (text or "").strip()
    codes = {s["name"].upper(): s["code"] for s in list_states()}
    return codes.get(text.upper(), text.upper() if len(text) == 2 else text)


def said(answers: dict, about: str, key: str):
    """What the person answered, without "I don't know"."""
    value = answers.get((about, key))
    return None if value in (None, "", UNKNOWN) else value


def digits(tax_id: str | None) -> str | None:
    """The nine digits of a tax number, or None for anything that is none."""
    text = (tax_id or "").strip()
    found = re.sub(r"[\s-]", "", text)
    return found if re.fullmatch(r"\d{9}", found) and len(set(found)) > 1 else None


# -- the money -----------------------------------------------------------------


def _bill_accounts(payment: BillPayment) -> dict:
    """{account name: its part of the payment}, by the lines of its bills."""
    out = defaultdict(Decimal)
    for a in payment.allocations:
        lines = [(ln.account.name if ln.account else "", Decimal(ln.amount or 0)) for ln in a.bill.lines]
        whole = sum((amount for _, amount in lines), Decimal(0))
        for name, amount in lines:
            if whole:
                out[name] += Decimal(a.amount) * amount / whole
    return out


def _entry_accounts(t) -> dict:
    out = defaultdict(Decimal)
    for ln in t.lines:
        if ln.account and not ln.account.bank_kind:
            out[ln.account.name] += Decimal(ln.debit or 0) - Decimal(ln.credit or 0)
    return out


def payments(db, year: int) -> dict[int, list[dict]]:
    """{vendor: his payments of the year, oldest first}. What a card paid is
    not counted: the card company reports it."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    accounts = {a.id: a for a in db.query(Account).filter(Account.bank_kind.isnot(None))}
    home = home_currency(db)
    out = defaultdict(list)

    def add(vendor_id, day, what, number, amount, source, by_account, foreign=False):
        card = source is not None and source.bank_kind == "credit_card"
        app = source.id if source is not None and not card and _PAY_APP.search(source.name) else None
        out[vendor_id].append({
            "date": day, "what": what, "number": number or "", "amount": money(amount), "by_account": by_account,
            "from": source.name if source is not None else "", "card": card, "app": app, "foreign": foreign,
        })  # fmt: skip

    paid = form_1099.paid_bill_payments(db, start, end).options(
        selectinload(BillPayment.allocations).joinedload(BillPaymentAllocation.bill).selectinload(Bill.lines).joinedload(BillLine.account)
    )
    for p in paid:
        add(p.vendor_id, p.date, "Bill payment", p.check_number, p.amount, accounts.get(p.pay_from_account_id), _bill_accounts(p), (p.currency or home).upper() != home)
    entries = [(t.vendor_id, t, "Bank entry", voided) for t, _, voided in form_1099.register_entries(db, start, end)]
    entries += [(t.source_id, t, "Expense", voided) for t, voided in form_1099.direct_expenses(db, start, end)]
    for vendor_id, t, what, voided in entries:
        source = next((ln.account for ln in t.lines if ln.account and ln.account.bank_kind), None)
        if not voided:
            add(vendor_id, t.date, what, t.reference, form_1099._purchases(t), source, _entry_accounts(t))
    for rows in out.values():
        rows.sort(key=lambda r: r["date"])
    return out


def _part(rows: list, words) -> Decimal:
    """How much of these payments is booked to accounts with such a name."""
    return money(sum((amount for r in rows for name, amount in r["by_account"].items() if words.search(name)), Decimal(0)))


# -- the people ----------------------------------------------------------------


def _suggested(vendor, rows, total, marked) -> str | None:
    names = f"{vendor.name} {vendor.company or ''}"
    legal, medical = (words.search(names) or _part(rows, words) * 2 > total for words in (_LEGAL, _MEDICAL))
    if not marked and not legal and not medical and any(_CORPORATION.search((n or "").strip()) for n in (vendor.name, vendor.company)):
        return "none:corporation"
    if _part(rows, _RENT) * 2 > total:
        return "misc:1"
    if _part(rows, _ROYALTY) * 2 > total:
        return "misc:2"
    if legal:
        return "nec"
    if medical:
        return "misc:6"
    return "none:goods" if not marked and _part(rows, _GOODS) * 2 > total else None


def _abroad(vendor) -> bool:
    return (vendor.country or "US").strip().upper() not in ("US", "USA", "U.S.", "UNITED STATES")


def _missing(vendor) -> list[str]:
    out = []
    if not vendor.w9_on_file:
        out.append("No Form W-9 on file.")
    if not (vendor.tax_id or "").strip():
        out.append("No tax number.")
    elif digits(vendor.tax_id) is None:
        out.append("The tax number is not one: it needs nine digits.")
    gaps = [word for word, value in (("street", vendor.address1), ("city", vendor.city), ("state", vendor.state), ("ZIP code", vendor.zip)) if not (value or "").strip()]
    if len(gaps) == 4:
        out.append("No address.")
    elif gaps:
        out.append(f"The address has no {' and no '.join(gaps)}.")
    return out


def people(db, year: int, answers: dict) -> list[dict]:
    """Every vendor a 1099 is, or may be, due for. `needed`: enough was paid
    and nothing says that there is no form. `marked`: the person has said that
    it gets one, on the vendor's page or by an answer. `sure`: nothing about
    the box or the sum is still open."""
    apps = said(answers, "company", "pay_app_account")  # ["none"] when they are ordinary accounts
    out = []
    everything = payments(db, year)
    vendors = db.query(Vendor).filter(Vendor.id.in_(everything)).order_by(Vendor.name, Vendor.id).all() if everything else []
    for v in vendors:
        about = f"vendor:{v.id}"
        counted, left_out = [], []
        for r in everything[v.id]:
            if r["card"] or str(r["app"]) in (apps or ()):
                left_out.append(r)
            else:
                counted.append(r)
        total = money(sum((r["amount"] for r in counted), Decimal(0)))
        marked = bool(v.is_1099_vendor or v.is_1099_eligible)
        kind = (v.vendor_1099_type or "NEC").strip().upper()
        suggested = _suggested(v, counted, total, marked) if total > 0 else None
        if marked and kind == "MISC" and suggested == "nec":
            suggested = "misc:10"  # a lawyer, and marked for the other form
        answer = said(answers, about, "sort_1099")
        withheld = money(said(answers, about, "withheld_24"))
        legal = suggested == "nec"  # a lawyer: work for you, or a settlement
        by_app = sum((r["amount"] for r in counted if r["app"]), Decimal(0)) if apps is None else Decimal(0)

        guess = suggested if (suggested or "").startswith("misc") else None
        doubt = None  # paid this much or more, the person is asked what it was for
        if answer:
            box = None if answer.startswith("none:") else "nec:1a" if answer == "nec" else answer
        elif not marked:
            box = "nec:1a" if legal else guess
            doubt = facts.limit(box or "nec:1a")
        elif kind == "NEC":
            box = guess or "nec:1a"
            doubt = facts.limit(guess) if guess else None
        elif kind == "MISC":
            box = guess
            doubt = facts.limit(guess or "misc:2")
        else:  # INT, DIV: no form this page fills in
            box = None
        if legal and not answer:
            doubt = facts.limit("misc:10")
        asks = doubt is not None and total >= doubt
        none = bool(answer) and box is None
        elsewhere = marked and not answer and kind not in ("NEC", "MISC")
        limit = facts.limit(box) if box else None if marked or none else facts.limit("nec:1a")
        needed = not none and (withheld > 0 or (total >= limit if limit else asks or elsewhere and total > 0))
        if not (marked or answer or needed or asks):
            continue
        rent = _part(counted, _RENT)
        mixed = needed and total > rent > 0 and box in ("nec:1a", "misc:1")
        abroad = needed and _abroad(v)
        foreign = needed and any(r["foreign"] for r in counted)
        missing = _missing(v) if needed and (marked or answer) else []
        if needed and elsewhere:
            missing.insert(0, f"Marked 1099-{kind}. PraxeumBooks does not fill in that form: ask your accountant.")
        if asks and marked:
            missing.insert(0, "Say what the money was for: it decides which form it is.")
        if mixed:
            missing.append(f"{_dollars(rent)} of it is booked as rent and {_dollars(total - rent)} is not. Rent goes on a 1099-MISC, work on a 1099-NEC: two forms.")
        if abroad:
            missing.append("The address is outside the United States. Somebody who is no U.S. taxpayer gets another form: ask your accountant.")
        if foreign:
            missing.append("Some of it was paid in another currency. The sum has to be in U.S. dollars: work it out by hand.")
        if needed and by_app:
            missing.append(f"{_dollars(by_app)} was paid from a payment app. That may not belong on a 1099: see the questions.")
        out.append({
            "vendor_id": v.id, "name": v.name, "company": v.company, "box": box, "total": total, "limit": limit, "needed": bool(needed), "marked": marked or bool(answer),
            "sure": not (asks or mixed or by_app or abroad or foreign), "mixed": bool(mixed), "suggested": suggested, "answer": answer, "asks_sort": asks, "kind": kind,
            "withheld": withheld, "tin": (digits(v.tax_id) or "")[-4:] or None, "tin_kind": said(answers, about, "tin_kind") or _kind_hint(v.tax_id),
            "address": ", ".join(t.strip() for t in (v.address1, v.address2, city_line(v.city, v.state, v.zip)) if (t or "").strip()),
            "w9": bool(v.w9_on_file), "address_ok": not any("address" in m.lower() for m in _missing(v)), "missing": missing,
            "why_not": _why_not(suggested) if asks and not marked else None,
            "payments": [{k: r[k] for k in ("date", "what", "number", "amount")} for r in counted],
            "left_out": [{"date": r["date"], "what": r["from"], "number": r["number"], "amount": r["amount"]} for r in left_out],
            "apps": sorted({r["app"] for r in counted if r["app"]}), "by_app_out": sum((r["amount"] for r in left_out if r["app"]), Decimal(0)),
        })  # fmt: skip
    return out


def _why_not(suggested: str | None) -> str:
    if suggested == "none:corporation":
        return "The name says it is a corporation. A corporation mostly gets no 1099. Lawyers and medical care are the exceptions."
    if suggested == "none:goods":
        return "It looks like goods, not work. Goods alone need no 1099."
    if suggested == "nec":
        return "It looks like a lawyer. A lawyer gets one even when the firm is a corporation."
    if suggested == "misc:1":
        return "It is booked as rent. Rent gets one, but not when you paid it to a corporation or to a real estate agent."
    return "No 1099 is needed for a corporation, or when you bought goods and no work."


def _kind_hint(tax_id: str | None) -> str | None:
    text = (tax_id or "").strip()
    return "ein" if _EIN.fullmatch(text) else "ssn" if _SSN.fullmatch(text) else None


def _dollars(amount) -> str:
    return f"${amount:,.2f}"


def forms_of(rows: list[dict], form: str) -> list[dict]:
    """The people who get a form of this kind ("nec" or "misc")."""
    return [p for p in rows if p["needed"] and p["marked"] and (p["box"] or "").startswith(form + ":")]


def count(rows: list[dict]) -> int:
    """How many 1099 forms, of every kind, for the rule about filing online."""
    return sum(1 for p in rows if p["needed"] and p["marked"])


# -- the questions -------------------------------------------------------------


def shops(rows: list[dict], answers: dict) -> list[dict]:
    """The unmarked vendors who look like shops or corporations and nobody has
    said a word about: they can also be answered all at once (season.answer)."""
    found = [p for p in rows if p["asks_sort"] and (p["suggested"] or "").startswith("none") and (f"vendor:{p['vendor_id']}", "sort_1099") not in answers]
    return found if len(found) > 1 else []


def questions(db, year: int, answers: dict, rows: list[dict]) -> list[Question]:
    out = []
    decided = [p for p in rows if p["needed"] and p["marked"]]

    def ask(key, about, text, help_, kind, **more):
        if kind == "yesno":
            more["choices"] = [("yes", "Yes"), ("no", "No")]
        out.append(Question(key, about, text, help_, kind, value=answers.get((about, key)), **more))

    together = shops(rows, answers)
    if together:
        ask(
            "others_1099", "company", "These look like shops or corporations. Did any of them do work for you, or rent something to you?",
            "Tick only those. For the others no 1099 is made.", "many", choices=[(str(p["vendor_id"]), f"{p['name']}, {_dollars(p['total'])}") for p in together],
            needed_for=["nec", "misc"], owner=True,
        )  # fmt: skip
    for p in rows:
        if not (p["asks_sort"] or p["answer"] or (f"vendor:{p['vendor_id']}", "sort_1099") in answers):
            continue
        help_ = p["why_not"] or "What the money was for decides which form it is."
        if p["suggested"] == "nec":
            help_ = (
                f"For work the lawyer did for you: 1099-NEC, from {_dollars(facts.limit('nec:1a'))[:-3]} a year. For a settlement that went to or through the lawyer: "
                f"1099-MISC, from {_dollars(facts.limit('misc:10'))[:-3]}. Both also when the law firm is a corporation."
            )
        text = f"What did you pay {p['name']} for?" if p["marked"] else f"Should {p['name']} get a 1099? You paid {_dollars(p['total'])}."
        ask("sort_1099", f"vendor:{p['vendor_id']}", text, help_, "choice", choices=[c for c in SORTS.items() if c[0] not in _RARE or p["kind"] == "MISC"], suggested=p["suggested"], needed_for=["nec", "misc"], owner=True)
    used = {a for p in rows if p["needed"] for a in p["apps"]} | {int(a) for a in said(answers, "company", "pay_app_account") or [] if a.isdigit()}
    if used:
        names = db.query(Account.id, Account.name).filter(Account.id.in_(used)).order_by(Account.name).all()
        ask(
            "pay_app_account", "company", "Which of these are payment apps, such as PayPal, Venmo or Cash App?",
            "What you pay through such a service as a business is reported by the service, not by you. Tick none if they are ordinary bank accounts.",
            "many", choices=[(str(i), name) for i, name in names], suggested=[str(i) for i, _ in names], needed_for=["nec", "misc"], owner=True,
        )  # fmt: skip
    if decided:
        ask(
            "legal_name_ok", "company", "What is the legal name of the business?", "The name on the IRS letter that gave you your EIN. If you run the business alone, it is your own name.",
            "text", suggested=_company(db)["name"] or None, needed_for=["nec", "misc", "1096"],
        )  # fmt: skip
        percent = facts.of("withheld.percent")
        ask(
            "withheld_24", "company", f"Did you hold back {percent}% tax from what you paid a contractor in {year}?",
            "Only when somebody gave you no tax number, or the IRS told you to. If you paid everybody in full, the answer is no.",
            "yesno", suggested="no", needed_for=["nec", "misc", "945"], owner=True,
        )  # fmt: skip
    if answers.get(("company", "withheld_24")) == "yes":
        for p in decided:
            ask("withheld_24", f"vendor:{p['vendor_id']}", f"How much tax did you hold back from {p['name']}?", "0 if none.", "money", needed_for=["nec", "misc", "945"], owner=True)
    for p in decided:
        # written with its dashes, a number says itself which kind it is
        if p["tin"] and (p["tin_kind"] is None or (f"vendor:{p['vendor_id']}", "tin_kind") in answers):
            ask(
                "tin_kind", f"vendor:{p['vendor_id']}", f"Is the tax number of {p['name']} an EIN or a Social Security number?",
                "Form W-9 says so, in Part I. An EIN is written 12-3456789, a Social Security number 123-45-6789.",
                "choice", choices=[("ein", "EIN, of a business"), ("ssn", "Social Security number or ITIN, of a person")], suggested=p["tin_kind"], needed_for=["nec", "misc"],
            )  # fmt: skip
    return out


# -- the forms -----------------------------------------------------------------


def _row(line, label, value, part="", note=None, state=None, key=None, about=None) -> Line:
    if state is None:
        state = "blank" if value in (None, "") else "exact"
    return Line(line, label, None if state in ("ask", "blank") else value, state, note, key, about, part)


def _company(db) -> dict:
    s = get_all_settings(db)
    out = {k: (s.get(f"company_{k}") or "").strip() for k in ("name", "address1", "address2", "city", "state", "zip", "phone", "email", "tax_id")}
    out["state"] = state_code(out["state"])
    return out


def _sender(db, answers: dict, part: str, who: str) -> list[Line]:
    """The business itself, as the 1099 and the 1096 have it."""
    c = _company(db)
    ein = digits(c["tax_id"])
    where = "Enter it in Settings, Company."

    def field(line, label, value, needed=True):
        note = None if value else where if needed else "Leave it empty if you have none."
        return _row(line, label, value, part, note, "ask" if needed and not value else None)

    # "yes", or the legal name itself when it is another one
    legal = said(answers, "company", "legal_name_ok")
    name = c["name"] if legal in (None, "yes") else "" if legal == "no" else legal
    help_ = "Use the legal name, as on the IRS letter that gave you the EIN."
    state = "ask" if not name else "exact" if legal else "proposal"
    return [
        _row("Name", f"{who}’S name", name, part, None if state == "exact" else help_, state, None if state == "exact" else "legal_name_ok", None if state == "exact" else "company"),
        field("Street", "Street address", c["address1"]),
        field("Room", "Room or suite no.", c["address2"], False),
        field("City", "City or town", c["city"]),
        field("Phone", "Telephone number", c["phone"]),
        field("State", "State or province", c["state"]),
        _row("Country", "Country", None, part, "Leave it empty for the United States."),
        field("ZIP", "ZIP or foreign postal code", c["zip"]),
        _row("1" if who == "FILER" else "TIN", "Employer identification number" if who == "FILER" else f"{who}’S TIN", f"{ein[:2]}-{ein[2:]}" if ein else None, part,
             None if ein else f"Your EIN has nine digits. {where}", None if ein else "ask"),
    ]  # fmt: skip


def _one(db, year, vendor_id, answers, form, full_tin):
    rows = people(db, year, answers)
    p = next((p for p in rows if p["vendor_id"] == vendor_id), None)
    v = db.get(Vendor, vendor_id)
    if p is None or v is None:
        return None
    title, source = ("Form 1099-NEC", "f1099nec") if form == "nec" else ("Form 1099-MISC", "f1099misc")
    made = Form(form, year, None, f"{title}: {v.name}", facts.SOURCES[source].edition)
    who, about = "Recipient", f"vendor:{vendor_id}"
    nine = digits(v.tax_id)
    kind = said(answers, about, "tin_kind")
    if nine:
        shape = p["tin_kind"]
        whole = nine if not shape else f"{nine[:2]}-{nine[2:]}" if shape == "ein" else f"{nine[:3]}-{nine[3:5]}-{nine[5:]}"
        tin = _row("TIN", "RECIPIENT’S TIN", whole if full_tin else f"ends in {p['tin']}", who, None if full_tin else "An administrator sees the whole number here.")
        is_a = _row("Kind", "Kind of number", {"ein": "EIN", "ssn": "SSN"}.get(shape), who, None if kind else "Form W-9 says so, in Part I.",
                    "exact" if kind else "proposal" if shape else "ask", None if shape and not kind else "tin_kind", None if shape and not kind else about)  # fmt: skip
    else:
        tin = _row("TIN", "RECIPIENT’S TIN", None, who, "There is none in your books. Ask for a Form W-9. Without a number you still send the form, with this box empty.", "ask")
        is_a = None
    name_note = "Line 1 of the Form W-9. For a person who works under a business name, the person's own name comes first."
    made.lines += _sender(db, answers, "Payer", "PAYER")
    made.lines += [tin, *([is_a] if is_a else [])]
    made.lines.append(_row("Name", "RECIPIENT’S name", v.name, who, name_note, "exact" if v.w9_on_file and not v.company else "proposal"))
    if v.company:
        made.lines.append(_row("Name 2", "RECIPIENT’S name, second line", v.company, who, "Only if the W-9 has a business name on its line 2.", "proposal"))
    gone = "It is not on the vendor's page yet."
    for line, label, value, needed in (
        ("Street", "Street address", v.address1, True), ("Apt.", "Apt. no.", v.address2, False), ("City", "City or town", v.city, True),
        ("State", "State or province", state_code(v.state), True), ("ZIP", "ZIP or foreign postal code", v.zip, True),
    ):  # fmt: skip
        value = (value or "").strip()
        made.lines.append(_row(line, label, value, who, None if value else gone if needed else "Leave it empty if there is none.", "ask" if needed and not value else None))
    abroad = _abroad(v)
    made.lines.append(_row("Country", "Country", v.country if abroad else None, who, None if abroad else "Leave it empty for the United States."))
    made.lines += [
        _row("Account", "Account number", None, who, "Only if you send this person more than one form of this kind."),
        _row("2nd TIN", "2nd TIN not.", None, who, "Only after two letters from the IRS that this tax number is wrong."),
        _row("Year", "For calendar year", str(year), "Amounts"),
    ]
    return p, made


def _withheld_line(p, answers, box="4") -> Line:
    about = f"vendor:{p['vendor_id']}"
    words, percent = "Federal income tax withheld", facts.of("withheld.percent")
    if p["withheld"] > 0:
        return _row(box, words, p["withheld"], "Amounts")
    company = said(answers, "company", "withheld_24")
    if company == "no" or (about, "withheld_24") in answers and answers[about, "withheld_24"] != UNKNOWN:
        return _row(box, words, None, "Amounts", "You held nothing back.")
    about = about if company == "yes" else "company"
    return _row(box, words, None, "Amounts", f"Only if you held back {percent}% tax.", "ask", "withheld_24", about)


def _sum_line(p, box, words) -> Line:
    notes = []
    if p["left_out"]:
        notes.append(f"{_dollars(sum(r['amount'] for r in p['left_out']))} paid by card or payment app is not in it. That company reports it.")
    if not p["sure"]:
        notes.append("Not settled yet: see what is missing for this vendor.")
    asks = p["asks_sort"]
    return _row(box, words, p["total"], "Amounts", " ".join(notes) or None, "exact" if p["sure"] else "proposal", "sort_1099" if asks else None, f"vendor:{p['vendor_id']}" if asks else None)


def _checks(db, year, p, made: Form) -> None:
    added = sum((r["amount"] for r in p["payments"]), Decimal(0))
    made.checks.append(("ok" if added == p["total"] else "stop", f"{len(p['payments'])} payment{'' if len(p['payments']) == 1 else 's'} add up to {_dollars(p['total'])}."))
    if p["answer"] and p["box"] is None:
        made.checks.append(("stop", "You said that this vendor gets no 1099."))
    elif not p["needed"] and p["limit"]:
        made.checks.append(("warn", f"Below {_dollars(p['limit'])}: no form has to be sent. Your state may still want one."))
    elif not p["marked"]:
        made.checks.append(("warn", "Nobody has said yet that this vendor gets a 1099."))
    made.checks += [("warn", text) for text in p["missing"]]
    shown = form_1099.vendor_payment_totals(db, year).get(p["vendor_id"], Decimal(0))
    if shown != p["total"] + p["by_app_out"]:
        made.checks.append(("stop", f"The 1099 Summary counts {_dollars(shown)} for this vendor. The two should be the same: do not use this figure."))
    if p["by_app_out"]:
        made.differs.append(((p["box"] or ":1a").split(":")[1], money(shown), "The Tax Forms page also counts what you paid through a payment app."))


def form_nec(db, year: int, vendor_id: int, answers: dict, full_tin: bool = False) -> Form | None:
    """The boxes of one 1099-NEC, or None for a vendor without payments."""
    found = _one(db, year, vendor_id, answers, "nec", full_tin)
    if found is None:
        return None
    p, made = found
    part = "Amounts"
    if p["box"] in ("nec:1a", None) and not (p["answer"] or "").startswith("none"):
        made.lines.append(_sum_line(p, "1a", "Nonemployee compensation"))
    else:
        made.lines.append(_row("1a", "Nonemployee compensation", None, part, f"This vendor is sorted as: {SORTS.get(p['answer'] or p['box'], p['box'])}."))
    made.lines += [
        _row("1b", "Cash tips", None, part, "Only tips that customers gave and you passed on. They are a part of box 1a."),
        _row("1c", "TTOC", None, part, "Only with tips in box 1b: the code of the occupation."),
        _row("1d", "Overtime compensation", None, part, "Overtime is for employees. It stays empty for nearly every contractor."),
        _row("2", "Payer made direct sales totaling $5,000 or more of consumer products to recipient for resale", None, part, "An X only if you sold this person goods to sell again."),
        _row("3", "Excess golden parachute payments", None, part, "Only for large payments to somebody who left when a company was sold."),
        _withheld_line(p, answers),
        *(_row(n, words, None, part, STATE_BOXES) for n, words in (("5", "State tax withheld"), ("6", "State/Payer’s state no."), ("7", "State income"))),
    ]
    _checks(db, year, p, made)
    return made


def form_misc(db, year: int, vendor_id: int, answers: dict, full_tin: bool = False) -> Form | None:
    found = _one(db, year, vendor_id, answers, "misc", full_tin)
    if found is None:
        return None
    p, made = found
    box = p["box"].split(":")[1] if (p["box"] or "").startswith("misc:") else None
    for n, words in MISC_WORDS.items():
        if n == box:
            made.lines.append(_sum_line(p, n, words))
        elif n == "4":
            made.lines.append(_withheld_line(p, answers))
        elif n in ("16", "17", "18"):
            made.lines.append(_row(n, words, None, "Amounts", STATE_BOXES))
        else:
            made.lines.append(_row(n, words, None, "Amounts", "Not what this vendor was paid for." if n not in ("7", "12", "13a", "13b", "14", "15") else "It stays empty for nearly everybody."))
    if box is None:
        why = "First say what the money was for." if p["asks_sort"] else f"This vendor is sorted as: {SORTS.get(p['answer'] or 'nec')}."
        made.checks.append(("stop", why))
    _checks(db, year, p, made)
    return made


def form_1096(db, year: int, answers: dict, kind: str = "nec", online_only: bool = False) -> Form:
    """The cover sheet of paper forms, one for each kind of form. `online_only`:
    with the forms made elsewhere there are too many for paper."""
    rows = people(db, year, answers)
    mine = forms_of(rows, kind)
    # Form 1096 box 5 adds up these boxes only. Ours fill none but them.
    summed = facts.of(f"1096.{kind}")
    total = sum((p["total"] for p in mine if p["box"].split(":")[1] in summed), Decimal(0))
    open_ = [p["name"] for p in rows if p["needed"] and (not p["sure"] or not p["marked"])]
    number, words = ("71", "1099-NEC") if kind == "nec" else ("95", "1099-MISC")
    made = Form("1096", year, None, f"Form 1096 for your {words} forms", facts.SOURCES["f1096"].edition)
    state = "proposal" if open_ else "exact"
    note = f"Still open: {', '.join(open_[:5])}{' and others' if len(open_) > 5 else ''}." if open_ else None
    email = _company(db)["email"]
    sender = _sender(db, answers, "Filer", "FILER")
    withheld = sum((p["withheld"] for p in mine), Decimal(0))
    unsaid = said(answers, "company", "withheld_24") is None and not withheld and mine
    made.lines = [
        *(ln for ln in sender if ln.line != "Phone" and ln.line != "1"),
        _row("Contact", "Name of person to contact", None, "Filer", "Whoever can answer questions about these forms."),
        *(ln for ln in sender if ln.line == "Phone"),
        _row("Email", "Email address", email, "Filer", None if email else "Leave it empty if you have none."),
        _row("Fax", "Fax number", None, "Filer", "Leave it empty if you have none."),
        *(ln for ln in sender if ln.line == "1"),
        _row("2", "Social security number", None, "Boxes", "Only for a business that has no EIN."),
        _row("3", "Total number of forms", str(len(mine)), "Boxes", note, state),
        _row("4", "Federal income tax withheld", withheld or None, "Boxes", "Only if you held back tax." if not withheld else None, "ask" if unsaid else None, "withheld_24" if unsaid else None, "company" if unsaid else None),
        _row("5", "Total amount reported with this Form 1096", money(total), "Boxes", note, state),
        _row("6", f"{words}, {number}", TICK, "Boxes", "An X in this one box and in no other."),
    ]
    where = where_to_mail(_company(db)["state"])
    if online_only:
        made.checks.append(("stop", f"You have {facts.of('efile.count')} forms or more together, W-2s and forms made elsewhere counted. They must be sent online, without a Form 1096."))
        return made
    if where:
        made.checks.append(("ok", f"Mail it with the red forms, flat and not folded, to: {where}"))
    made.checks.append(("warn", "Only the official red paper form counts. A print of it from a computer is refused, and so is ours."))
    return made


def where_to_mail(state: str) -> str | None:
    return next((address for address, states in facts.of("1096.where").items() if state in states.split()), None)
