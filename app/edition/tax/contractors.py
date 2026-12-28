"""Who gets a 1099 for the year, what is still missing, and the boxes of the
1099-NEC, the 1099-MISC and the paper Form 1096.

What somebody was paid is every payment that names him, whatever account it is
booked to: the IRS asks what was paid, not how it was booked. The app's own
1099 pages (form_1099) count less, and each form says what they leave out. What
the app cannot know (rent or work, goods or a service, a payment that names
nobody) is asked, never guessed.
"""

import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import selectinload

from app.edition.tax import facts
from app.edition.tax.shapes import TICK, Form, Line, Question, money
from app.models.accounts import Account, AccountType, DetailType
from app.models.bills import Bill, BillLine, BillPayment, BillPaymentAllocation
from app.models.contacts import Vendor
from app.models.transactions import Transaction, TransactionLine
from app.services import form_1099
from app.services.addresses import city_line
from app.services.currency import home_currency
from app.services.settings_service import get_all_settings
from app.services.state_tax import list_states
from app.services.voids import voided_transaction_ids

UNKNOWN = "unknown"  # "I don't know": an answer, and still open for the accountant

_RENT = re.compile(r"\b(rents?|rentals?|leas(e|es|ing))\b", re.I)
_ROYALTY = re.compile(r"\broyalt", re.I)
_LEGAL = re.compile(r"\b(legal|law|lawyers?|attorneys?)\b", re.I)
_MEDICAL = re.compile(r"\b(medical|clinic|physicians?|doctors?|dental|dentists?)\b", re.I)
_GOODS = re.compile(r"\b(suppl(y|ies)|materials?|inventory|merchandise|goods|freight|shipping|postage|telephone|internet)\b", re.I)
_CORPORATION = re.compile(r"\b(inc|incorporated|corp|corporation)\.?$", re.I)
_PAY_APP = re.compile(r"\b(paypal|venmo|cash ?app)\b", re.I)
_CARD = re.compile(r"\bcard\b", re.I)
# Paid back against receipts, such money is no pay (Instructions for Form 1099-NEC, box 1a).
_BACK = re.compile(r"\b(reimburs\w*|travel|mileage|per diem|lodging|meals?)\b", re.I)
# Liabilities whose payment is never pay for somebody's work.
_OWED = re.compile(r"\b(loans?|mortgages?|notes? payable|line of credit|payroll|wages|tax(es)?|social security|medicare|futa|suta|unemployment|garnish\w*)\b", re.I)
# Costs that go to nobody who gets a 1099. A payment without a vendor is not asked about there.
_ELSEWHERE = re.compile(
    r"\b(bank|merchant|processing|interest|tax(es)?|licen[cs]es?|permits?|insurance|utilit\w*|electric\w*|water|telephone|phones?|internet|postage|shipping|freight|fuel|gas|gasoline|"
    r"depreciation|amortization|wages|salar\w*|payroll|bad debts?|meals?|travel|dues|subscriptions?|software|suppl(y|ies)|materials?|inventory|donations?|charit\w*)\b", re.I,
)  # fmt: skip
# Papers of the app that are counted by themselves, or that pay nobody for work.
_OTHER_PAPERS = frozenset(("bill_payment", "payroll", "payment", "deposit", "transfer", "sales_tax_payment", "opening_balance", "pto", "cc_charge", "invoice", "credit_memo", "bill", "vendor_credit", "job_deposit"))
_EIN, _SSN = re.compile(r"\d{2}-\d{7}"), re.compile(r"\d{3}-\d{2}-\d{4}")

# What a vendor can be sorted as: the choices of the question, in plain words.
SORTS = {
    "nec": "Work for the business: 1099-NEC",
    "both": "Rent and also work: a 1099-MISC for the rent, a 1099-NEC for the work",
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


def _nature(account) -> str:
    """What the account of a payment says about it. "pay": it counts. "bill":
    a bill is paid with it, so it counts. "never": a loan, a tax, the owner's
    own money. "ask": only the person knows, such as a payment in advance or
    something built that is booked as equipment."""
    kind, detail = AccountType(account.account_type), account.detail_type
    if detail == DetailType.ACCOUNTS_PAYABLE or account.account_number == "2000" and kind == AccountType.LIABILITY:
        return "bill"
    if kind in (AccountType.EXPENSE, AccountType.COGS):
        return "ask" if _BACK.search(account.name) else "pay"
    if kind == AccountType.EQUITY or kind == AccountType.LIABILITY and (detail == DetailType.LONG_TERM_LIABILITY or _OWED.search(account.name)):
        return "never"
    return "ask"


def _bill_lines(payment: BillPayment, rate: Decimal) -> list:
    """[(account, its part of the payment)], by the lines of its bills."""
    out = defaultdict(Decimal)
    accounts = {}
    for a in payment.allocations:
        lines = [(ln.account, Decimal(ln.amount or 0)) for ln in a.bill.lines if ln.account]
        whole = sum((amount for _, amount in lines), Decimal(0))
        for account, amount in lines:
            if whole:
                accounts[account.id] = account
                out[account.id] += Decimal(a.amount) * rate * amount / whole
    return [(accounts[i], money(amount)) for i, amount in out.items()]


def _entry_lines(lines, source) -> list:
    """[(account, amount)] of what an entry was for. A credit on a liability is
    money held back or still owed: it makes nobody's pay smaller."""
    out = defaultdict(Decimal)
    accounts = {}
    for ln in lines:
        if ln.account is None or ln.account.bank_kind or source is not None and ln.account.id == source.id:
            continue
        amount = Decimal(ln.debit or 0) - Decimal(ln.credit or 0)
        if amount < 0 and AccountType(ln.account.account_type) == AccountType.LIABILITY:
            continue
        accounts[ln.account.id] = ln.account
        out[ln.account.id] += amount
    return [(accounts[i], amount) for i, amount in out.items() if amount]


def _paid_from(lines):
    """The account an entry was paid from: a bank or a card, or else whatever
    the money came out of, such as petty cash."""
    bank = next((ln.account for ln in lines if ln.account and ln.account.bank_kind), None)
    out = max((ln for ln in lines if ln.account and Decimal(ln.credit or 0) > 0), key=lambda ln: Decimal(ln.credit or 0), default=None)
    return bank or (out.account if out else None)


def payments(db, year: int) -> dict[int, list[dict]]:
    """{vendor: his payments of the year, oldest first}, each with what it was
    booked to. `summary` is what the app's own 1099 pages count of it. A payment
    `by_text` has the vendor's name in its text alone."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    accounts = {a.id: a for a in db.query(Account)}
    says = {i: _nature(a) for i, a in accounts.items()}
    home = home_currency(db)
    out = defaultdict(list)

    def add(vendor_id, day, what, number, booked, source, amount=None, summary=None, **more):
        counts = [(a, m) for a, m in booked if says[a.id] != "never"]
        card = source is not None and source.bank_kind == "credit_card"
        service = source.id if source is not None and not card and _PAY_APP.search(source.name) else None
        amount = money(sum((m for _, m in counts), Decimal(0)) if amount is None else amount)
        out[vendor_id].append({
            "date": day, "what": what, "number": number or "", "amount": amount, "account": ", ".join(dict.fromkeys(a.name for a, _ in booked)),
            "names": _named_sums(counts), "never": [(a.name, m) for a, m in booked if says[a.id] == "never" and m > 0], "ask": [(a.id, a.name, m) for a, m in counts if says[a.id] == "ask" and m], "from": source.name if source is not None else "", "card": card, "service": service,
            "summary": Decimal(0) if card else amount if summary is None else money(summary), "maybe_card": False, "by_text": False, "foreign": home != "USD",
        } | more)  # fmt: skip

    paid = form_1099.paid_bill_payments(db, start, end).options(
        selectinload(BillPayment.allocations).joinedload(BillPaymentAllocation.bill).selectinload(Bill.lines).joinedload(BillLine.account)
    )
    carried = set()  # brought in as a paper alone: its entry in the ledger is the same money
    for p in paid:
        other = (p.currency or home).upper() != home
        rate = Decimal(p.exchange_rate or 0) if other else Decimal(1)
        known = rate > 0 and (not other or rate != 1)
        source = accounts.get(p.pay_from_account_id)
        dollars = Decimal(p.amount) * rate if known else Decimal(p.amount)
        what = f"Bill payment, {Decimal(p.amount):,.2f} {p.currency.upper()} at {rate.normalize():f}" if other and known else "Bill payment"
        card = bool(_CARD.search((p.method or "").replace("_", " ")))
        add(p.vendor_id, p.date, what, p.check_number, _bill_lines(p, rate if known else Decimal(1)), source, dollars, p.amount, maybe_card=card, foreign=home != "USD" or not known)
        if p.transaction_id is None:
            carried.add((p.vendor_id, p.date, money(p.amount)))
    entries = [(t.vendor_id, t, "Bank entry", voided) for t, _, voided in form_1099.register_entries(db, start, end)]
    entries += [(t.source_id, t, "Expense", voided) for t, voided in form_1099.direct_expenses(db, start, end)]
    for vendor_id, t, what, voided in entries:
        if not voided:
            source = _paid_from(t.lines)
            add(vendor_id, t.date, what, t.reference, _entry_lines(t.lines, source), source, summary=form_1099._purchases(t))
    for t in _others(db, year):
        if t["who"] and (t["who"], t["date"], t["amount"]) not in carried:
            add(t["who"], t["date"], t["what"], t["number"], t["booked"], t["source"], t["amount"], 0, by_text=t["by_text"])
    for rows in out.values():
        rows.sort(key=lambda r: r["date"])
    return out


def _others(db, year: int) -> list[dict]:
    """The money that left a bank account in the year without one of the papers
    that name a vendor: imports, journal entries, and bank entries and expenses
    where nobody chose a vendor. Only what went onto costs and bills. `who` is
    the vendor all the same, when the import kept him or the text names him."""
    left = (
        db.query(TransactionLine.transaction_id).join(Account, Account.id == TransactionLine.account_id).join(Transaction, Transaction.id == TransactionLine.transaction_id)
        .filter(Account.bank_kind == "bank", TransactionLine.credit > 0, Transaction.date >= date(year, 1, 1), Transaction.date <= date(year, 12, 31))
    )  # fmt: skip
    kind = func.coalesce(Transaction.source_type, "")
    counted = or_(and_(kind == "bank_entry", Transaction.vendor_id.isnot(None)), and_(kind == "expense", Transaction.source_id.isnot(None)))
    entries = (
        db.query(Transaction).filter(Transaction.id.in_(left), kind.notin_(_OTHER_PAPERS), ~kind.endswith("_void"), ~counted)
        .options(selectinload(Transaction.lines).joinedload(TransactionLine.account)).order_by(Transaction.date, Transaction.id).all()
    )  # fmt: skip
    named = _by_name(db) if entries else None
    voided = voided_transaction_ids(db, [t.id for t in entries])
    out = []
    for t in entries:
        gone = sum((Decimal(ln.credit or 0) - Decimal(ln.debit or 0) for ln in t.lines if ln.account and ln.account.bank_kind == "bank"), Decimal(0))
        source = _paid_from([ln for ln in t.lines if Decimal(ln.credit or 0) > 0])
        booked = [(a, m) for a, m in _entry_lines(t.lines, source) if _nature(a) in ("pay", "bill") or _nature(a) == "ask" and (t.vendor_id or _BACK.search(a.name))]
        amount = min(gone, sum((m for _, m in booked), Decimal(0)))
        if t.id in voided or amount <= 0:
            continue
        what = {"manual": "Journal entry", "bank_entry": "Bank entry", "expense": "Expense"}.get(t.source_type, "Brought in from another program")
        text = " \n ".join(dict.fromkeys(w for w in (t.description, t.memo, *(ln.description for ln in t.lines)) if w))
        out.append({"id": t.id, "date": t.date, "what": what, "number": t.reference or "", "amount": money(amount), "booked": booked, "source": source, "text": text, "who": t.vendor_id or named(text), "by_text": t.vendor_id is None})
    return out


def _words(text: str | None) -> tuple:
    return tuple(re.findall(r"[^\W_]+", (text or "").lower()))


def _by_name(db):
    """text -> the one vendor whose name is in it, or None."""
    names = defaultdict(set)
    for i, *called in db.query(Vendor.id, Vendor.name, Vendor.company):
        for words in map(_words, called):
            if len("".join(words)) > 3:
                names[words].add(i)
    longest = max(map(len, names), default=0)

    def find(text):
        here = _words(text)
        for n in range(longest, 0, -1):  # "Oak Framing Supply" is not "Oak Framing"
            ids = set().union(*(names.get(here[i : i + n], ()) for i in range(len(here) - n + 1)))
            if ids:
                return ids.pop() if len(ids) == 1 else None
        return None

    return find


def _keyed(key: str, amount) -> str:
    """A question about a sum: another sum is another question, so that a
    payment that comes later is not answered by an old "no"."""
    return f"{key}:{int(money(amount) * 100)}"


def books_from(db, year: int) -> date | None:
    """The last day of the year that is not in the books, when they start
    after January: on the day of the opening balances, or with the first money
    that moves. None when they hold the whole year."""
    opening = Transaction.source_type == "opening_balance"
    moved = db.query(func.min(Transaction.date)).join(TransactionLine, TransactionLine.transaction_id == Transaction.id).join(Account, Account.id == TransactionLine.account_id)
    first = moved.filter(Account.bank_kind.isnot(None), or_(Transaction.source_type.is_(None), ~opening)).scalar()
    opened = db.query(func.min(Transaction.date)).filter(opening).scalar()
    if first is None or first.year != year or opened and opened <= date(year, 1, 1):
        return None
    if opened and opened <= first:
        return opened
    return first - timedelta(days=1) if first > date(year, 1, 31) else None


def unnamed(db, year: int, answers: dict) -> dict:
    """The payments of the year that name nobody, on accounts where work or
    rent may be booked: {payments, total, accounts {name: sum}, key, open}.
    `open` until somebody says that nobody who gets a 1099 is among them."""
    found, rows = _others(db, year), []
    his = defaultdict(Decimal)
    for t in found:
        if t["by_text"]:
            his[t["who"]] += t["amount"]
    for t in found:
        if t["who"] and not (t["by_text"] and said(answers, f"vendor:{t['who']}", _keyed("also_paid", his[t["who"]])) == "no"):
            continue
        accounts = [a.name for a, _ in t["booked"] if not _ELSEWHERE.search(a.name)]
        if accounts:
            rows.append({"date": t["date"], "what": t["what"], "number": t["number"], "amount": t["amount"], "account": ", ".join(accounts), "text": t["text"].split(" \n ")[0]})
    total = sum((r["amount"] for r in rows), Decimal(0))
    by = defaultdict(Decimal)
    for r in rows:
        by[r["account"]] += r["amount"]
    key = _keyed("unnamed_1099", total)
    return {"payments": rows, "total": total, "accounts": dict(sorted(by.items(), key=lambda x: -x[1])), "key": key, "open": bool(rows) and said(answers, "company", key) != "no"}


def _named_sums(booked) -> dict:
    out = defaultdict(Decimal)
    for account, amount in booked:
        out[account.name] += amount
    return out


def _part(rows: list, words) -> Decimal:
    """How much of these payments is booked to accounts with such a name."""
    return money(sum((amount for r in rows for name, amount in r["names"].items() if words.search(name)), Decimal(0)))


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
    return (vendor.country or "US").strip().upper().replace(".", "") not in ("US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA")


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
    the box or the sum is still open. `boxes`: {box: sum}. Somebody who got
    rent and pay for work is here twice once that is said, with a form each."""
    everything = payments(db, year)
    before, loose = books_from(db, year), unnamed(db, year, answers)
    earlier = said(answers, "company", "earlier_1099") if before else "no"
    paid = Vendor.id.in_(everything)
    vendors = db.query(Vendor).filter(or_(paid, form_1099.is_1099_vendor()) if earlier == "yes" else paid).order_by(Vendor.name, Vendor.id).all()
    found = [_Paid(v, year, everything.get(v.id, []), answers, before if earlier == "yes" else None) for v in vendors]
    # the limit is one person's, whatever the number of his vendor pages
    one = defaultdict(list)
    for x in found:
        x.person = digits(x.vendor.tax_id) if not x.out else None
        one[x.person or x.vendor.id].append(x)
    gaps = [f"The books start after {facts.long_date(before)}. What you paid before is not in this sum: see the questions."] if before and earlier is None else []
    if loose["open"]:
        gaps.append(f"{_dollars(loose['total'])} of payments name nobody. Some of it may be missing here: see the questions.")
    return [row for x in found for row in x.rows(one[x.person or x.vendor.id], gaps)]


class _Paid:
    """What one vendor was paid in the year, and what is still open about it."""

    def __init__(self, vendor, year: int, rows: list, answers: dict, before: date | None):
        self.vendor, self.answers, self.about = vendor, answers, f"vendor:{vendor.id}"
        self.marked = bool(vendor.is_1099_vendor or vendor.is_1099_eligible)
        apps = said(answers, "company", "pay_app_account")  # ["none"] when they are ordinary accounts
        if not self.marked:  # a shop that a bank line names is not asked about for its goods
            rows = [r for r in rows if not (r["by_text"] and all(_ELSEWHERE.search(name) for name in r["names"]))]
        texts = [r for r in rows if r["by_text"]]
        self.text_sum, self.text_n = sum((r["amount"] for r in texts), Decimal(0)), len(texts)
        self.text_key = _keyed("also_paid", self.text_sum)
        self.his = said(answers, self.about, self.text_key) if texts else "yes"
        cards = [r for r in rows if r["maybe_card"] and not r["card"]]
        self.card_sum, self.card_key = sum((r["amount"] for r in cards), Decimal(0)), _keyed("card_paid", sum((r["amount"] for r in cards), Decimal(0)))
        self.carded = said(answers, self.about, self.card_key) if cards else "no"
        self.counted, self.left_out, self.no_pay, self.asked = [], [], [], {}
        for r in rows:
            if r["by_text"] and self.his == "no":
                continue
            if r["card"] or str(r["service"]) in (apps or ()):
                self.left_out.append(r)
            elif r["maybe_card"] and self.carded == "yes":
                self.left_out.append({**r, "from": "Paid by card"})
            else:
                self._take(r)
        self.before = said(answers, self.about, "earlier_1099") if before else None
        sort = said(answers, self.about, "sort_1099") or ""
        self.out = sort.startswith("none:")
        self.settled = bool(sort or self.marked) and not self.out  # said to get one, whichever
        self.before_open = before is not None and self.before is None and self.settled
        self.before_kind = True
        if money(self.before) > 0:
            here, rent = sum((r["amount"] for r in self.counted), Decimal(0)), _part(self.counted, _RENT)
            self.before_kind = rent in (0, here)  # all of one kind here, so before too
            names = {"Rent": money(self.before)} if rent == here > 0 else {}
            self.counted.insert(0, {"date": before, "what": "Before these books start, as you said", "number": "", "amount": money(self.before), "account": "", "names": names, "ask": [], "service": None, "foreign": False, "by_text": False, "summary": Decimal(0)})
        self.paid = money(sum((r["amount"] for r in self.counted), Decimal(0)))
        self.rent = _part(self.counted, _RENT)
        self.by_app = sum((r["amount"] for r in self.counted if r["service"]), Decimal(0)) if apps is None else Decimal(0)
        self.foreign = any(r["foreign"] for r in self.counted)
        # upstream's own sum, to see that nothing went by unseen
        self.summary = money(sum((r["summary"] for r in rows), Decimal(0)))

    def _take(self, r: dict) -> None:
        """Counts a payment, without what was said to be no pay."""
        names, amount = dict(r["names"]), r["amount"]
        self.no_pay += [{**r, "amount": money(part), "account": name} for name, part in r["never"]]
        for account, name, part in r["ask"]:
            word = said(self.answers, self.about, f"was_pay:{account}")
            self.asked.setdefault(account, [name, Decimal(0), word])[1] += part
            if word == "no":
                part = min(part, amount)
                amount, names[name] = amount - part, names[name] - part
                self.no_pay.append({**r, "amount": money(part), "account": name})
        if amount:
            self.counted.append({**r, "amount": money(amount), "names": names})

    @property
    def answered(self) -> bool:
        """A sum of his was talked about: the answer can be changed."""
        return self.his is not None and self.text_n > 0 or self.carded is not None and self.card_sum > 0 or any(word for *_, word in self.asked.values())

    @property
    def held(self) -> Decimal:
        """The tax held back from him, only while that is asked: another
        answer about the company takes it back."""
        small = said(self.answers, "company", "withheld_small") or []
        if said(self.answers, "company", "withheld_24") != "yes" or not (self.reached or str(self.vendor.id) in small):
            return Decimal(0)
        return money(said(self.answers, self.about, "withheld_24"))

    @property
    def basis(self) -> str | None:
        """"net": the payments in the books are what was left after the tax was
        held back, and the form wants the whole price."""
        return said(self.answers, self.about, "withheld_in")

    def rows(self, one: list, gaps: list) -> list[dict]:
        """One row, or none for somebody who is no matter for a 1099; two for
        rent and work. `one`: all vendor pages with his tax number."""
        v, answer = self.vendor, said(self.answers, self.about, "sort_1099")
        marked, total = self.marked, self.paid
        joint, joint_rent = (sum((getattr(x, k) for x in one), Decimal(0)) for k in ("paid", "rent"))
        kind = (v.vendor_1099_type or "NEC").strip().upper()
        suggested = _suggested(v, self.counted, total, marked) if total > 0 else None
        if marked and kind == "MISC" and suggested == "nec":
            suggested = "misc:10"  # a lawyer, and marked for the other form
        legal = suggested == "nec"  # a lawyer: work for you, or a settlement

        guess = suggested if (suggested or "").startswith("misc") else None
        doubt = None  # paid this much or more, the person is asked what it was for
        two = total > self.rent > 0
        # "rent" or "work" may be an answer from before the other came along
        self.rest = (total - self.rent if answer == "misc:1" else self.rent) if two and answer in ("nec", "misc:1") and joint >= facts.limit("nec:1a") else Decimal(0)
        all_one = said(self.answers, self.about, _keyed("all_one", self.rest)) if self.rest else "yes"
        split = two and (answer == "both" or all_one != "yes")
        if answer:
            box = None if self.out or split else ("misc:1" if self.rent > 0 else "nec:1a") if answer == "both" else "nec:1a" if answer == "nec" else answer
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
        rent_limit, work_limit = facts.limit("misc:1"), facts.limit("nec:1a")
        parts = {"misc:1": self.rent, "nec:1a": total - self.rent}
        reached = {"misc:1": joint_rent >= rent_limit, "nec:1a": joint - joint_rent >= work_limit}
        # rent and work, each against its own limit
        mixed = two and not answer and box in ("nec:1a", "misc:1")
        if mixed:
            asks = any(reached.values())
            suggested = "both" if asks else suggested
        else:
            asks = doubt is not None and joint >= doubt and total > 0
        none = self.out
        elsewhere = marked and not answer and kind not in ("NEC", "MISC")
        limit = facts.limit(box) if box else None if marked or none or answer else work_limit
        if mixed or split:
            self.reached = any(reached.values())
        else:
            self.reached = not none and total > 0 and (joint >= limit if limit else asks or elsewhere)
        held = Decimal(0) if none else self.held
        needed = self.reached or held > 0
        self.shown = marked or bool(answer) or needed or asks or bool(self.before_open)
        if not self.shown:
            return []

        same = [x.vendor.name for x in one if x is not self and (x.paid > 0 or x.marked)]
        open_ = [] if none else self._open(needed, held, joint, same) + (gaps if self.settled else [])
        if all_one is None:
            open_.insert(0, f"{_dollars(self.rest)} of it is {'not booked as rent' if answer == 'misc:1' else 'booked as rent'}. Say what that was: see the questions.")
        abroad = needed and _abroad(v)
        missing = _missing(v) if needed and (marked or answer) else []
        if needed and elsewhere:
            missing.insert(0, f"Marked 1099-{kind}. PraxeumBooks does not fill in that form: ask your accountant.")
        if mixed:
            missing.append(_two_forms(parts, reached))
        elif asks and marked:
            missing.insert(0, "Say what the money was for: it decides which form it is.")
        if abroad:
            missing.append("The address is outside the United States. Somebody who is no U.S. taxpayer gets another form: ask your accountant.")
        missing += open_

        base = {
            "vendor_id": v.id, "name": v.name, "company": v.company, "limit": limit, "marked": marked or bool(answer),
            "sure": not (asks or abroad or open_), "suggested": suggested, "answer": answer, "asks_sort": asks, "kind": kind,
            "withheld": held, "tin": (digits(v.tax_id) or "")[-4:] or None, "tin_kind": said(self.answers, self.about, "tin_kind") or _kind_hint(v.tax_id),
            "address": ", ".join(t.strip() for t in (v.address1, v.address2, city_line(v.city, v.state, v.zip)) if (t or "").strip()),
            "w9": bool(v.w9_on_file), "address_ok": not any("address" in m.lower() for m in _missing(v)), "missing": missing,
            "why_not": _why_not(suggested, self._booked()) if asks and not marked else None,
            "same": same, "one": min(x.vendor.id for x in one), "both": two or answer == "both", "mixed": bool(mixed and asks), "split": split,
            "payments": [{k: r[k] for k in ("date", "what", "number", "amount", "account")} for r in self.counted],
            "left_out": [{"date": r["date"], "what": r["from"], "number": r["number"], "amount": r["amount"], "account": r["account"]} for r in self.left_out],
            "no_pay": [{k: r[k] for k in ("date", "what", "number", "amount", "account")} for r in self.no_pay],
            "apps": sorted({r["service"] for r in self.counted if r["service"]}), "paid": total, "summary": self.summary, "of": self,
        }  # fmt: skip
        whole = held if self.basis != "gross" else Decimal(0)  # what he earned and did not get
        if split:
            out = []
            for at, part in parts.items():
                more = whole if at == "nec:1a" else Decimal(0)
                due = reached[at] or at == "nec:1a" and held > 0
                out.append(base | {"box": at, "total": part + more, "limit": facts.limit(at), "needed": due, "boxes": {at: part + more}, "added": more, "withheld": held if at == "nec:1a" else Decimal(0), "missing": missing if due else open_})
            return out
        boxes = {"misc:1": parts["misc:1"], "nec:1a": parts["nec:1a"] + whole} if mixed else {box: total + whole} if box else {}
        return [base | {"box": None if mixed and asks else box, "total": total + whole, "needed": bool(needed), "boxes": boxes, "added": whole}]

    def _open(self, needed: bool, held: Decimal, joint: Decimal, same: list) -> list[str]:
        """What may still change the sum, each in a sentence."""
        out = []
        if self.before_open:
            out.append("Say what you paid before these books start: see the questions.")
        if not self.before_kind:
            out.append(f"The {_dollars(money(self.before))} from before these books start is counted as pay for work. Some of it may be rent: ask your accountant.")
        if same and (needed or self.marked):
            names = " and ".join(t for t in (", ".join(same[:-1]), same[-1]) if t)
            out.append(f"{names} {'has' if len(same) == 1 else 'have'} the same tax number. If that is right it is one person, and one form with all of the money: {_dollars(joint)}.")
        if not needed:
            return out
        if self.foreign:
            out.append("Some of it was paid in another currency. The sum has to be in U.S. dollars: work it out by hand.")
        if self.by_app:
            out.append(f"{_dollars(self.by_app)} was paid from a payment app. That may not belong on a 1099: see the questions.")
        if not self.settled:  # the rest is asked once he gets one
            return out
        if self.his is None:
            out.append(f"{_dollars(self.text_sum)} of it names {self.vendor.name} in its text alone. Say whether that is right: see the questions.")
        for name, amount, word in self.asked.values():
            if word is None and amount:
                out.append(f"{_dollars(amount)} of it is booked as {name}. Say whether that was pay: see the questions.")
        if self.carded is None:
            out.append(f"{_dollars(self.card_sum)} of it says that it was paid by card. A card payment does not belong on a 1099: see the questions.")
        if held and self.basis is None:
            out.append(f"The form wants what {self.vendor.name} earned before the {facts.of('withheld.percent')}% was held back: {_dollars(self.paid)} paid plus {_dollars(held)} held back, if the books have what was paid out. See the questions.")
        elif not held and said(self.answers, "company", "withheld_24") == "yes" and said(self.answers, self.about, "withheld_24") is None:
            out.append("Say how much tax you held back: see the questions.")
        return out

    def _booked(self) -> str:
        """The account that most of it is booked to."""
        sums = defaultdict(Decimal)
        for r in self.counted:
            for name, amount in r["names"].items():
                sums[name] += amount
        return max(sums, key=sums.get, default="")


def _two_forms(parts: dict, reached: dict) -> str:
    rent, work = parts["misc:1"], parts["nec:1a"]
    if all(reached.values()):
        return f"{_dollars(rent)} of it is booked as rent and {_dollars(work)} is not. That is two forms: the rent goes on a 1099-MISC, the work on a 1099-NEC."
    if not any(reached.values()):
        return f"{_dollars(rent)} of it is booked as rent and {_dollars(work)} is not. Each has a limit of its own, and each is too little for a form."
    due, small, form = (rent, work, "1099-MISC") if reached["misc:1"] else (work, rent, "1099-NEC")
    kinds = ("the rent", "for the rest") if reached["misc:1"] else ("the work", "for the rent")
    return f"{_dollars(rent)} of it is booked as rent and {_dollars(work)} is not. {kinds[0].capitalize()} goes on a {form}, {_dollars(due)}. {_dollars(small)} {kinds[1]} is too little for a form."


def _why_not(suggested: str | None, booked: str) -> str:
    where = f"Booked as {booked}. " if booked else ""
    if suggested == "none:corporation":
        return f"{where}The name says it is a corporation. A corporation mostly gets no 1099. Lawyers and medical care are the exceptions."
    if suggested == "none:goods":
        return f"{where}It looks like goods, not work. Goods alone need no 1099."
    if suggested == "nec":
        return f"{where}It looks like a lawyer. A lawyer gets one even when the firm is a corporation."
    if suggested in ("misc:1", "both"):
        return f"{where}{NO_RENT_FORM}"
    return f"{where}A person or a partnership that worked for you gets one. A corporation mostly does not, and goods alone do not."


NO_RENT_FORM = "Rent gets one, but not when you paid it to a corporation, or to a real estate agent or property manager."


def _kind_hint(tax_id: str | None) -> str | None:
    text = (tax_id or "").strip()
    return "ein" if _EIN.fullmatch(text) else "ssn" if _SSN.fullmatch(text) else None


def _dollars(amount) -> str:
    return f"${amount:,.2f}"


def forms_of(rows: list[dict], form: str) -> list[dict]:
    """The people who get a form of this kind ("nec" or "misc")."""
    return [p for p in rows if p["needed"] and p["marked"] and (p["box"] or "").startswith(form + ":")]


def count(rows: list[dict]) -> int:
    """How many 1099 forms, of every kind, for the rule about filing online.
    Two vendor pages of one person make one form, rent and work make two."""
    return len(_forms(p for p in rows if p["needed"] and p["marked"]))


def _forms(rows) -> set:
    out = set()
    for p in rows:
        due = [box for box in p["boxes"] if box == p["box"] or p["boxes"][box] >= facts.limit(box)]
        out |= {(p["one"], box.split(":")[0]) for box in due} or {(p["one"], "")}
    return out


def all_forms(db, year: int, answers: dict, rows: list[dict]) -> int:
    """The 1099s, the W-2s and what is made elsewhere: the rule about filing
    online counts them together, whoever sends them."""
    from app.edition.tax import payroll, season  # season is made of this module

    n = count(rows) + int(said(answers, "company", "other_forms") or 0)
    if season.has_payroll(db, year):
        n += int(Decimal(str(payroll.w3(db, year, answers).value("c") or 0)))
    return n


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
    seen = set()
    for p in rows:
        if p["vendor_id"] in seen:  # rent and work: one question for both rows
            continue
        seen.add(p["vendor_id"])
        if not (p["asks_sort"] or p["answer"] or (f"vendor:{p['vendor_id']}", "sort_1099") in answers):
            continue
        help_ = p["why_not"] or "What the money was for decides which form it is."
        if not p["why_not"] and (p["suggested"] in ("misc:1", "both") or p["kind"] == "MISC"):
            help_ += f" {NO_RENT_FORM}"
        if p["suggested"] in ("nec", "misc:10"):
            help_ = (
                f"For work the lawyer did for you: 1099-NEC, from {_dollars(facts.limit('nec:1a'))[:-3]} a year. For a settlement that went to or through the lawyer: "
                f"1099-MISC, from {_dollars(facts.limit('misc:10'))[:-3]}. Both also when the law firm is a corporation. "
                "After a settlement the person it was for may need a 1099-MISC too: ask your accountant."
            )
        text = f"What did you pay {p['name']} for?" if p["marked"] else f"Should {p['name']} get a 1099? You paid {_dollars(p['total'])}."
        ask("sort_1099", f"vendor:{p['vendor_id']}", text, help_, "choice", choices=[c for c in SORTS.items() if (c[0] not in _RARE or p["kind"] == "MISC") and (c[0] != "both" or p["both"])], suggested=p["suggested"], needed_for=["nec", "misc"], owner=True)
    out += _about_sums(db, year, answers, rows)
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
    could = [p for p in rows if p["marked"] and p["paid"] > 0 and not (p["answer"] or "").startswith("none:")]
    if could:  # the form is due from the first dollar held back
        percent = facts.of("withheld.percent")
        ask(
            "withheld_24", "company", f"Did you hold back {percent}% tax from what you paid a contractor in {year}?",
            "Only when somebody gave you no tax number, or the IRS told you to. If you paid everybody in full, the answer is no.",
            "yesno", suggested="no", needed_for=["nec", "misc", "945"], owner=True,
        )  # fmt: skip
    if answers.get(("company", "withheld_24")) == "yes":
        small = {p["vendor_id"]: p for p in could if not p["of"].reached}
        if small:
            ask(
                "withheld_small", "company", "Did you hold back tax from one of these, who got too little for a form otherwise?",
                "Tick them. With tax held back a 1099 is due for any amount. Is somebody missing? Mark that vendor as a 1099 vendor first.", "many",
                choices=[(str(i), f"{p['name']}, {_dollars(p['paid'])}") for i, p in small.items()], needed_for=["nec", "misc", "945"], owner=True,
            )  # fmt: skip
        picked = said(answers, "company", "withheld_small") or []
        for i, p in {p["vendor_id"]: p for p in could if p["of"].reached or str(p["vendor_id"]) in picked}.items():
            ask("withheld_24", f"vendor:{i}", f"How much tax did you hold back from {p['name']}?", "0 if none.", "money", needed_for=["nec", "misc", "945"], owner=True)
            held = p["of"].held
            if held:
                share = held * 100 / Decimal(percent)  # 24% of the whole price
                ask(
                    "withheld_in", f"vendor:{i}", f"Your books say that {p['name']} was paid {_dollars(p['paid'])}. Is that before or after you held back {_dollars(held)}?",
                    "The form wants the whole price, before the tax was held back.", "choice",
                    choices=[("net", f"After: {p['name']} got {_dollars(p['paid'])}, and the price was {_dollars(p['paid'] + held)}"), ("gross", f"Before: the price was {_dollars(p['paid'])}, and {p['name']} got less")],
                    suggested="gross" if abs(share - p["paid"]) < abs(share - p["paid"] - held) else "net", needed_for=["nec", "misc"], owner=True,
                )  # fmt: skip
    decided = list({p["vendor_id"]: p for p in decided}.values())
    for p in decided:
        # written with its dashes, a number says itself which kind it is
        if p["tin"] and (p["tin_kind"] is None or (f"vendor:{p['vendor_id']}", "tin_kind") in answers):
            ask(
                "tin_kind", f"vendor:{p['vendor_id']}", f"Is the tax number of {p['name']} an EIN or a Social Security number?",
                "Form W-9 says so, in Part I. An EIN is written 12-3456789, a Social Security number 123-45-6789.",
                "choice", choices=[("ein", "EIN, of a business"), ("ssn", "Social Security number or ITIN, of a person")], suggested=p["tin_kind"], needed_for=["nec", "misc"],
            )  # fmt: skip
    return out


def asks_anyway(db, year: int, answers: dict, rows: list[dict]) -> bool:
    """Whether a 1099 may be due though the page has nobody for one: payments
    that name nobody, months before the books, or tax held back."""
    if said(answers, "company", "withheld_24") == "yes":
        return True
    return any(q.value in (None, "", UNKNOWN, "yes") for q in _about_sums(db, year, answers, rows) if q.about == "company")


def _about_sums(db, year: int, answers: dict, rows: list[dict]) -> list[Question]:
    """What may be missing in the sums, or too much in them."""
    out, forms = [], ["nec", "misc", "1096"]

    def ask(key, about, text, help_, kind="yesno", **more):
        out.append(Question(key, about, text, help_, kind, [("yes", "Yes"), ("no", "No")] if kind == "yesno" else [], value=answers.get((about, key)), needed_for=forms, owner=True, **more))

    loose = unnamed(db, year, answers)
    if loose["payments"] and (rows or loose["total"] >= facts.limit("nec:1a")):
        n, most = len(loose["payments"]), list(loose["accounts"].items())
        where = "; ".join(f"{name} {_dollars(amount)}" for name, amount in most[:4]) + ("; and others" if len(most) > 4 else "")
        ask(
            loose["key"], "company", f"{n} payment{' names' if n == 1 else 's name'} no vendor, {_dollars(loose['total'])} in all. Did any of it go to somebody who worked for you, or to a landlord?",
            f"They are booked as: {where}. Money for goods, and what you paid by card, does not matter here. If yes, open those payments and choose the vendor, or write the vendor's name into the text. Until then a 1099 may be missing or too low.",
        )  # fmt: skip
    before = books_from(db, year)
    if before and (rows or db.query(Vendor.id).filter(form_1099.is_1099_vendor()).first()):
        until = facts.long_date(before)
        ask(
            "earlier_1099", "company", f"Did you pay contractors or a landlord from January 1 to {until}?",
            "Your books here start after that. A 1099 is for the whole year, so that money counts too. If you had no business before, the answer is no.",
        )  # fmt: skip
        if said(answers, "company", "earlier_1099") == "yes":
            for x in {p["vendor_id"]: p["of"] for p in rows}.values():
                if x.settled:
                    ask("earlier_1099", x.about, f"What did you pay {x.vendor.name} from January 1 to {until}?", "0 if nothing. Leave out what you paid by card. Is somebody missing in this list? Enter them as a 1099 vendor first.", "money")
    for x in {p["vendor_id"]: p["of"] for p in rows}.values():
        name = x.vendor.name
        if x.rest:
            rent = answers[x.about, "sort_1099"] == "misc:1"
            ask(
                _keyed("all_one", x.rest), x.about, f"{_dollars(x.rest)} that you paid {name} is {'not booked as rent. Was it rent' if rent else 'booked as rent. Was it pay for work'} all the same?",
                f"You said that {name} got {'rent' if rent else 'pay for work'}. If this was something else, the answer is no: rent and work go on two forms.",
            )  # fmt: skip
        if not x.settled or not (x.answered or any(p["needed"] for p in rows if p["of"] is x)):
            continue
        if x.text_n:
            ask(
                x.text_key, x.about, f"{x.text_n} payment{' has' if x.text_n == 1 else 's have'} the name {name} in the text, {_dollars(x.text_sum)} in all. Did {name} get that money?",
                "These came in by an import, a journal entry or the bank, and no vendor is chosen on them. The app's own 1099 pages do not count them.",
            )  # fmt: skip
        if x.card_sum:
            ask(x.card_key, x.about, f"{_dollars(x.card_sum)} that you paid {name} is entered as paid by card. Was it?", "Credit cards and debit cards alike: the card company reports such a payment, and it stays off the 1099. No if it was a check, cash or a bank transfer.")
        for account, (booked, amount, _) in x.asked.items():
            back = _BACK.search(booked)
            ask(
                f"was_pay:{account}", x.about, f"{_dollars(amount)} that you paid {name} is booked as {booked}. Was that pay, for work or for rent?",
                f"No if you only paid back costs that {name} showed you receipts for. Without receipts it counts as pay." if back
                else "Yes also for materials that came with the work, and for pay in advance. No if you only bought goods, lent money, or gave a deposit that you get back.",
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


def _one(db, year, vendor_id, answers, form, full_tin, rows):
    rows = [p for p in (people(db, year, answers) if rows is None else rows) if p["vendor_id"] == vendor_id]
    p = next((p for p in rows if (p["box"] or "").startswith(f"{form}:")), rows[0] if rows else None)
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


def _sum_line(p, box, words, amount) -> Line:
    notes = []
    if p["added"] and not (box == "1" and "nec:1a" in p["boxes"]):  # rent beside work: the tax is on the other form
        notes.append(f"{_dollars(amount - p['added'])} paid out and {_dollars(p['added'])} held back.")
    if p["left_out"]:
        notes.append(f"{_dollars(sum(r['amount'] for r in p['left_out']))} paid by card or payment app is not in it. That company reports it.")
    if p["no_pay"]:
        notes.append(f"{_dollars(sum(r['amount'] for r in p['no_pay']))} booked as {', '.join(dict.fromkeys(r['account'] for r in p['no_pay']))} is not in it.")
    if not p["sure"]:
        notes.append("Not settled yet: see what is missing for this vendor.")
    asks = p["asks_sort"]
    return _row(box, words, amount, "Amounts", " ".join(notes) or None, "exact" if p["sure"] else "proposal", "sort_1099" if asks else None, f"vendor:{p['vendor_id']}" if asks else None)


def _checks(db, year, p, made: Form) -> None:
    added, n = sum((r["amount"] for r in p["payments"]), Decimal(0)), len(p["payments"])
    made.checks.append(("ok" if added == p["paid"] else "stop", f"{n} payment{' adds' if n == 1 else 's add'} up to {_dollars(p['paid'])}."))
    if p["answer"] and p["box"] is None:
        made.checks.append(("stop", "You said that this vendor gets no 1099."))
    elif not p["needed"] and p["limit"]:
        made.checks.append(("warn", f"Below {_dollars(p['limit'])}: no form has to be sent. Your state may still want one."))
    elif not p["marked"]:
        made.checks.append(("warn", "Nobody has said yet that this vendor gets a 1099."))
    if p["box"] == "misc:10":
        made.checks.append(("warn", "The person the settlement was for may need a 1099-MISC too. Ask your accountant."))
    made.checks += [("warn", text) for text in p["missing"]]
    shown = form_1099.vendor_payment_totals(db, year).get(p["vendor_id"], Decimal(0))
    if shown != p["summary"]:
        made.checks.append(("stop", f"The 1099 Summary counts {_dollars(shown)} for this vendor, and these payments make {_dollars(p['summary'])} of it. The two should be the same: do not use this figure."))
    elif shown != p["total"]:
        made.differs.append(((p["box"] or ":1a").split(":")[1], money(shown), _why_other(p)))


def _why_other(p: dict) -> str:
    """Why the app's own 1099 pages have another sum for this vendor."""
    x, why = p["of"], []
    if any(r["service"] for r in x.left_out):
        why.append("also counts what you paid through a payment app")
    if any(r["maybe_card"] for r in x.left_out if not r["card"]):
        why.append("also counts what you paid by card from a bank account")
    if any(r["what"].startswith("Bill payment") or _BACK.search(r["account"]) for r in x.no_pay):
        why.append("also counts what you said was no pay")
    less = [f"what is booked as {name}" for name in dict.fromkeys(name for r in x.counted if r["summary"] != r["amount"] and not r["by_text"] for _, name, _ in r["ask"])]
    if any(r["account"] and not r["ask"] and not r["summary"] and not r["by_text"] for r in x.counted):
        less.append("bills paid straight from the bank or brought in from another program")
    if any(r["by_text"] for r in x.counted):
        less.append("payments that name this vendor in their text alone")
    if x.before:
        less.append("what you paid before the books start")
    if p["added"]:
        less.append("the tax you held back")
    if less:
        why.append(f"leaves out {', '.join(less)}")
    if any(r["amount"] != r["summary"] and "Bill payment, " in r["what"] for r in x.counted):
        why.append("adds up other currencies as if they were dollars")
    if p["split"]:
        why.append("has rent and work in one sum")
    return f"The Tax Forms page {'; it '.join(why) or 'counts other payments'}."


def form_nec(db, year: int, vendor_id: int, answers: dict, full_tin: bool = False, rows: list | None = None) -> Form | None:
    """The boxes of one 1099-NEC, or None for a vendor without payments. `rows`:
    people(), when they were read already."""
    found = _one(db, year, vendor_id, answers, "nec", full_tin, rows)
    if found is None:
        return None
    p, made = found
    part = "Amounts"
    none = (p["answer"] or "").startswith("none")
    if not none and ("nec:1a" in p["boxes"] or not p["boxes"]):
        made.lines.append(_sum_line(p, "1a", "Nonemployee compensation", p["boxes"].get("nec:1a", p["total"])))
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


def form_misc(db, year: int, vendor_id: int, answers: dict, full_tin: bool = False, rows: list | None = None) -> Form | None:
    found = _one(db, year, vendor_id, answers, "misc", full_tin, rows)
    if found is None:
        return None
    p, made = found
    at = next((box for box in p["boxes"] if box.startswith("misc:")), None)
    box = at.split(":")[1] if at else None
    for n, words in MISC_WORDS.items():
        if n == box:
            made.lines.append(_sum_line(p, n, words, p["boxes"][at]))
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


def form_1096(db, year: int, answers: dict, kind: str = "nec", online_only: bool | None = None) -> Form:
    """The cover sheet of paper forms, one for each kind of form. `online_only`:
    all forms together are too many for paper (None: counted here)."""
    rows = people(db, year, answers)
    mine = forms_of(rows, kind)
    # Form 1096 box 5 adds up these boxes only. Ours fill none but them.
    summed = facts.of(f"1096.{kind}")
    total = sum((p["total"] for p in mine if p["box"].split(":")[1] in summed), Decimal(0))
    if online_only is None:
        online_only = all_forms(db, year, answers, rows) >= facts.of("efile.count")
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
        _row("3", "Total number of forms", str(len({p["one"] for p in mine})), "Boxes", note, state),
        _row("4", "Federal income tax withheld", withheld or None, "Boxes", "Only if you held back tax." if not withheld else None, "ask" if unsaid else None, "withheld_24" if unsaid else None, "company" if unsaid else None),
        _row("5", "Total amount reported with this Form 1096", money(total), "Boxes", note, state),
        _row("6", f"{words}, {number}", TICK, "Boxes", "An X in this one box and in no other."),
    ]
    if online_only:
        made.checks.append(("stop", f"You have {facts.of('efile.count')} forms or more together, W-2s and forms made elsewhere counted. They must be sent online, without a Form 1096."))
        return made
    where = where_to_mail(_company(db)["state"])
    if where:
        made.checks.append(("ok", f"Mail it with the red forms, flat and not folded, to: {where}"))
    made.checks.append(("warn", "Only the official red paper form counts. A print of it from a computer is refused, and so is ours."))
    return made


def where_to_mail(state: str) -> str | None:
    return next((address for address, states in facts.of("1096.where").items() if state in states.split()), None)
