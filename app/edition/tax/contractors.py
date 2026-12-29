"""Who gets a 1099 for the year, what is still missing, and the boxes of the
1099-NEC, the 1099-MISC and the paper Form 1096.

What somebody was paid is every payment that names him, whatever account it is
booked to: the IRS asks what was paid, not how it was booked. The app's own
1099 pages (form_1099) count less, and each form says what they leave out. What
the app cannot know (rent or work, goods or a service, a payment that names
nobody) is asked, never guessed.
"""

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import selectinload

from app.edition.tax import facts
from app.edition.tax.shapes import PAYMENTS, TICK, Form, Line, Question, money
from app.models.accounts import Account, AccountType, DetailType
from app.models.bills import Bill, BillLine, BillPayment, BillPaymentAllocation, BillPaymentLedgerApplication
from app.models.brokerage import BrokerageDeal
from app.models.contacts import Vendor
from app.models.deposit_lines import DepositOtherLine
from app.models.transactions import Transaction, TransactionLine
from app.models.vendor_credits import VendorCredit, VendorCreditLine, VendorCreditStatus
from app.services import brokerage_closing, customer_refunds, form_1099, returned_checks, system_accounts, trust
from app.services.addresses import city_line
from app.services.currency import home_currency
from app.services.settings_service import get_all_settings
from app.services.state_tax import list_states
from app.services.voids import voided_transaction_ids

UNKNOWN = "unknown"  # "I don't know": an answer, and still open for the accountant

_RENT = re.compile(r"\b(rents?|rentals?|leas(e|es|ing))\b", re.I)
_ROYALTY = re.compile(r"\broyalt", re.I)
_LEGAL = re.compile(r"\b(legal|law|lawyers?|attorneys?)\b", re.I)
# "Legal & Professional Fees" also holds the accountant and the web designer.
_MIXED = re.compile(r"\b(account\w*|professional|consult\w*|bookkeep\w*|tax|audit\w*|admin\w*|other|office|licen[cs]\w*|permits?)\b", re.I)
_MEDICAL = re.compile(r"\b(medical|clinic|physicians?|doctors?|dental|dentists?)\b", re.I)
_GOODS = re.compile(r"\b(suppl(y|ies)|materials?|inventory|merchandise|goods|freight|shipping|postage|telephone|internet)\b", re.I)
_CORPORATION = re.compile(r"\b(inc|incorporated|corp|corporation)\.?$", re.I)
_PAY_APP = re.compile(r"\b(paypal|venmo|cash ?app)\b", re.I)
_CARD = re.compile(r"\bcard\b", re.I)
# Words for how money was sent. A vendor who is called only that is nobody: "Zelle" in a bank's text says nothing about who got it.
_WAYS = frozenset("paypal venmo zelle cash app apple google pay payment check cheque ach eft wire transfer online bank bill debit credit card atm withdrawal deposit".split())
# What a bank writes on its line for a payment by card.
_CARD_LINE = re.compile(r"\b(debit|check|credit|visa|atm|dbt)[ -]?(card|crd)\b|\bcard purchase\b|\bpurchase card\b|\bpos\b|\bvisa (debit|purchase|dda)\b|\bdebit purchase\b", re.I)
# Money that is no bank account, and that somebody can be paid from.
_POCKET = re.compile(r"\b(cash|petty|drawer|till|undeposited)\b", re.I)
# Accounts where the pay for somebody's work is most often booked.
_LIKELY = re.compile(r"contract|labou?r|\brent|lease|professional|legal|account|consult|design|repair|clean|janitor|landscap|outside|servic", re.I)
# Paid back against receipts, such money is no pay (Instructions for Form 1099-NEC, box 1a).
_BACK = re.compile(r"\b(reimburs\w*|travel|mileage|per diem|lodging|meals?)\b", re.I)
# Liabilities whose payment is never pay for somebody's work.
_OWED = re.compile(r"\b(loans?|mortgages?|notes? payable|line of credit|payroll|wages|tax(es)?|social security|medicare|futa|suta|unemployment|garnish\w*|disability|paid (family |medical )*leave|workers.? comp\w*)\b", re.I)
_OPENED = re.compile(r"\bopening balance", re.I)
# Costs that go to nobody who gets a 1099. A payment without a vendor is not asked about there.
_ELSEWHERE = re.compile(
    r"\b(bank|merchant|processing|interest|tax(es)?|licen[cs]es?|permits?|insurance|utilit\w*|electric\w*|water|telephone|phones?|internet|postage|shipping|freight|fuel|gas|gasoline|"
    r"depreciation|amortization|wages|salar\w*|payroll|bad debts?|meals?|travel|dues|subscriptions?|software|suppl(y|ies)|materials?|inventory|donations?|charit\w*)\b", re.I,
)  # fmt: skip
# Papers of the app that are counted by themselves, or that pay nobody for work.
# What goes to a customer or comes back from one, and what is held for others, is no pay whoever is named on it.
_OTHER_PAPERS = frozenset((
    "bill_payment", "payroll", "payment", "deposit", "transfer", "sales_tax_payment", "opening_balance", "pto", "cc_charge", "invoice", "credit_memo", "bill", "vendor_credit", "job_deposit",
    *customer_refunds.REFUND_SOURCES, returned_checks.PAYMENT_RETURN, brokerage_closing.SOURCE, *trust.SOURCES,
))  # fmt: skip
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


def own_ein(text: str | None) -> str | None:
    """The EIN of the business. There is none that starts with 00."""
    found = digits(text)
    return found if found and not found.startswith("00") else None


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
    """[(account, its part of the payment)], by the lines of its bills and of
    the journal entries it was applied to. The parts add up to what was paid
    on each, to the cent."""
    out = defaultdict(Decimal)
    accounts = {}
    owed = [([(ln.account, Decimal(ln.amount or 0)) for ln in a.bill.lines if ln.account], money(Decimal(a.amount) * rate)) for a in payment.allocations]
    owed += [(_entry_behind(a.line), money(a.amount)) for a in payment.ledger_applications]
    for lines, paid in owed:
        whole = sum((amount for _, amount in lines), Decimal(0))
        if not whole:
            continue
        parts = [money(paid * amount / whole) for _, amount in lines]
        parts[max(range(len(parts)), key=lambda i: parts[i])] += paid - sum(parts, Decimal(0))
        for (account, _), part in zip(lines, parts, strict=True):
            accounts[account.id] = account
            out[account.id] += part
    return [(accounts[i], amount) for i, amount in out.items() if amount]


def _entry_behind(owed) -> list:
    """What a journal entry that says "we owe him this" was for. One against
    the owner's equity is a balance brought in from another program: it says
    nothing about that."""
    its = [(ln.account, Decimal(ln.debit or 0) - Decimal(ln.credit or 0)) for ln in owed.transaction.lines if ln.account and ln.account_id != owed.account_id]
    its = [(a, amount) for a, amount in its if amount > 0]
    return [] if any(AccountType(a.account_type) == AccountType.EQUITY for a, _ in its) else its


def _entry_lines(lines, source, came_in: bool = False) -> list:
    """[(account, amount)] of what an entry was for. A credit on a liability is
    money held back or still owed: it makes nobody's pay smaller. Only money
    that came in on the bills themselves was paid back."""
    out = defaultdict(Decimal)
    accounts = {}
    for ln in lines:
        if ln.account is None or ln.account.bank_kind or source is not None and ln.account.id == source.id:
            continue
        amount = Decimal(ln.debit or 0) - Decimal(ln.credit or 0)
        if amount < 0 and AccountType(ln.account.account_type) == AccountType.LIABILITY and not (came_in and _nature(ln.account) == "bill"):
            continue
        accounts[ln.account.id] = ln.account
        out[ln.account.id] += amount
    return [(accounts[i], amount) for i, amount in out.items() if amount]


def _went_out(lines, kind: str = "bank") -> Decimal:
    """What left the bank accounts with an entry; below zero, what came in."""
    return sum((Decimal(ln.credit or 0) - Decimal(ln.debit or 0) for ln in lines if ln.account and ln.account.bank_kind == kind), Decimal(0))


def _text_of(t) -> str:
    return " \n ".join(dict.fromkeys(w for w in (t.description, t.memo, *(ln.description for ln in t.lines)) if w))


def _paid_from(lines):
    """The account an entry was paid from: a bank or a card, or else whatever
    the money came out of, such as petty cash."""
    bank = next((ln.account for ln in lines if ln.account and ln.account.bank_kind), None)
    out = max((ln for ln in lines if ln.account and Decimal(ln.credit or 0) > 0), key=lambda ln: Decimal(ln.credit or 0), default=None)
    return bank or (out.account if out else None)


def payments(db, year: int, answers: dict) -> dict[int, list[dict]]:
    """{vendor: his payments of the year, oldest first}, each with what it was
    booked to; money that came in from him is below zero. `summary` is what the
    app's own 1099 pages count of it. A payment `by_text` has the vendor's name
    in its text alone, and one that is `told` the person gave a vendor on the
    page. `bank`: it went through an ordinary bank account. `bills`: money that
    came in on the bills, with the `credits` of that vendor. `closing`: a
    commission that never went through a bank account of the business."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    accounts = {a.id: a for a in db.query(Account)}
    says = {i: _nature(a) for i, a in accounts.items()}
    home = home_currency(db)
    out, credits = defaultdict(list), _credits(db, start, end, says)

    def add(vendor_id, id_, day, what, number, booked, source, amount=None, summary=None, text="", **more):
        counts = [(a, m) for a, m in booked if says[a.id] != "never"]
        card = source is not None and source.bank_kind == "credit_card"
        # from no bank, no cash and not from the owner: a card that nobody marked as one, or a loan
        other = source is not None and not source.bank_kind and AccountType(source.account_type) != AccountType.EQUITY and not _POCKET.search(source.name)
        service = source.id if source is not None and not card and _PAY_APP.search(source.name) else None
        # a bill for the owner's own house is no pay of the business, as an expense for it is none
        personal = sum((m for a, m in booked if says[a.id] == "never" and m > 0), Decimal(0))
        amount = money(sum((m for _, m in counts), Decimal(0)) if amount is None else amount - personal)
        out[vendor_id].append({
            "id": id_, "date": day, "what": what, "number": number or "", "amount": amount, "account": ", ".join(dict.fromkeys(a.name for a, _ in (counts or booked))), "text": text.split(" \n ")[0],
            "names": _named_sums(counts), "never": [(a.name, m) for a, m in booked if says[a.id] == "never" and m > 0], "ask": [(a.id, a.name, m) for a, m in counts if says[a.id] == "ask" and m], "from": source.name if source is not None else "", "card": card, "service": service,
            "summary": Decimal(0) if card else amount if summary is None else money(summary), "maybe_card": not card and not service and amount > 0 and (other or bool(_CARD_LINE.search(text) or _PAY_APP.search(text))), "by_text": False, "told": False, "closing": False, "foreign": home != "USD",
            "bank": source is None and amount >= 0 or source is not None and source.bank_kind == "bank", "bills": any(says[a.id] == "bill" for a, _ in counts), "credits": credits[vendor_id] if amount < 0 else [],
        } | more)  # fmt: skip

    paid = form_1099.paid_bill_payments(db, start, end).options(
        selectinload(BillPayment.allocations).joinedload(BillPaymentAllocation.bill).selectinload(Bill.lines).joinedload(BillLine.account),
        selectinload(BillPayment.ledger_applications).joinedload(BillPaymentLedgerApplication.line).joinedload(TransactionLine.transaction).selectinload(Transaction.lines).joinedload(TransactionLine.account),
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
        add(p.vendor_id, f"p{p.id}", p.date, what, p.check_number, _bill_lines(p, rate if known else Decimal(1)), source, dollars, p.amount, maybe_card=card, foreign=home != "USD" or not known)
        if p.transaction_id is None:
            carried.add((p.vendor_id, p.date, money(p.amount)))
    entries = [(t.vendor_id, t, "Bank entry", voided) for t, _, voided in form_1099.register_entries(db, start, end)]
    entries += [(t.source_id, t, "Expense", voided) for t, voided in form_1099.direct_expenses(db, start, end)]
    for vendor_id, t, what, voided in entries:
        if not voided:
            source = _paid_from(t.lines)
            add(vendor_id, f"t{t.id}", t.date, what, t.reference, _entry_lines(t.lines, source, _went_out(t.lines) < 0), source, summary=form_1099._purchases(t), text=_text_of(t))
    for ln, t in _deposited(db, start, end):
        if ln.vendor_id:
            add(ln.vendor_id, f"d{ln.id}", t.date, "Money back", ln.check_number, [(accounts[ln.account_id], -Decimal(ln.amount))], _paid_from(t.lines), summary=0, text=ln.memo or "")
    for vendor_id, id_, day, what, account, amount in _at_closings(db, start, end):
        add(vendor_id, id_, day, what, "", [(account, amount)], None, summary=0, bank=False, closing=True)
    for t in _others(db, year, answers):
        its = t["id"], t["date"], t["what"], t["number"], t["booked"], t["source"], t["amount"], 0, t["text"]
        if t["who"] and (t["who"], t["date"], t["amount"]) not in carried:
            add(t["who"], *its, by_text=t["by_text"], told=t["told"], named=t["named"])
        if t["denied"]:  # he did not get it: that can be changed on his page
            add(t["denied"], *its, by_text=True, named=t["name_of"] == t["denied"])
    for rows in out.values():
        rows.sort(key=lambda r: r["date"])
    return out


def _at_closings(db, start: date, end: date) -> list[tuple]:
    """What a real estate brokerage paid agents and other brokerages without
    its own bank: [(vendor, id, day, what, account, amount)]. The closing
    company paid it at the brokerage's word, or it was kept for what the agent
    owes. The one who only writes the check is not who reports it, and what is
    kept back is income all the same (26 CFR 1.6041-1(e) and (f)). What the
    brokerage pays afterwards is on a bill, and counted there."""
    out = []
    deals = db.query(BrokerageDeal).filter(BrokerageDeal.status == "closed", BrokerageDeal.closed_date >= start, BrokerageDeal.closed_date <= end).all()
    accounts = {word: system_accounts.find(db, system_accounts.brokerage(number)) for word, number in brokerage_closing.EXPENSE_NUMBER.items()} if deals else {}
    for deal in deals:
        said_ = json.loads(deal.statement or "{}")
        rows = [(p["vendor_id"], f"c{deal.id}:{n}", "Commission, paid at the closing", accounts.get(p["account"]), p["amount"]) for n, p in enumerate(said_.get("payables", [])) if p["paid_at_closing"]]
        rows += [(a["vendor_id"], f"k{deal.id}:{a['deal_agent_id']}", "Commission, kept for what was owed", accounts.get("agent"), a["charges_total"]) for a in said_.get("agents", [])]
        out += [(vendor, id_, deal.closed_date, what, account, Decimal(amount)) for vendor, id_, what, account, amount in rows if account and Decimal(amount) > 0]
    return out


def _credits(db, start: date, end: date, says: dict) -> dict[int, list[tuple]]:
    """{vendor: [(day, what is left of it, {names of its accounts})]} of the
    credits he gave in the year, where they are for costs alone: they show what
    money was for that comes in on the bills."""
    out = defaultdict(list)
    kept = db.query(VendorCredit).filter(VendorCredit.date >= start, VendorCredit.date <= end, VendorCredit.status.notin_((VendorCreditStatus.DRAFT, VendorCreditStatus.VOID)))
    for c in kept.options(selectinload(VendorCredit.lines).joinedload(VendorCreditLine.account)):
        left = Decimal(c.total or 0) - Decimal(c.amount_applied or 0)
        if left > 0 and c.lines and all(ln.account is not None and says[ln.account_id] == "pay" for ln in c.lines):
            out[c.vendor_id].append((c.date, left, {ln.account.name for ln in c.lines}))
    return out


def _deposited(db, start: date, end: date) -> list[tuple]:
    """The lines of Make Deposits that are no customer's payment, with their
    deposits: a vendor's refund comes in there."""
    found = (
        db.query(DepositOtherLine, Transaction).join(Transaction, Transaction.id == DepositOtherLine.deposit_transaction_id)
        .filter(Transaction.date >= start, Transaction.date <= end, DepositOtherLine.amount > 0, DepositOtherLine.customer_id.is_(None)).all()
    )  # fmt: skip
    voided = voided_transaction_ids(db, [t.id for _, t in found])
    return [(ln, t) for ln, t in found if t.id not in voided]


def _others(db, year: int, answers: dict) -> list[dict]:
    """The money that moved in the year without one of the papers that name a
    vendor: imports, journal entries, and bank entries and expenses where
    nobody chose a vendor. Only what went onto costs and bills, or what a text
    that names a vendor says was bought.

    `who` is the vendor: the one the import kept, or whom a person said
    (`told`: beside a payment that named nobody), and only then one whose name
    is in the text. `by_text`: nobody but the text or an answer about it names
    him; `named`: the text still does. `denied` is the vendor whom the text
    names, or named, and who did not get it. A payment that an answer was
    about is `lost` when that no longer holds: he is no vendor now, or the sum
    is another one. Money that left no bank account, such as petty cash or the
    owner's own, is here only with one of these. Money that came in is below zero.
    `mark` is how an answer knows the payment."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    pockets = {a.id for a in db.query(Account) if a.bank_kind == "bank" or not a.bank_kind and (AccountType(a.account_type) == AccountType.EQUITY or AccountType(a.account_type) == AccountType.ASSET and _POCKET.search(a.name))}
    moved = db.query(TransactionLine.transaction_id).join(Transaction, Transaction.id == TransactionLine.transaction_id).filter(TransactionLine.account_id.in_(pockets), Transaction.date >= start, Transaction.date <= end)
    kind = func.coalesce(Transaction.source_type, "")
    counted = or_(and_(kind == "bank_entry", Transaction.vendor_id.isnot(None)), and_(kind == "expense", Transaction.source_id.isnot(None)))
    entries = (
        db.query(Transaction).filter(Transaction.id.in_(moved), kind.notin_(_OTHER_PAPERS), ~kind.endswith("_void"), ~counted)
        .options(selectinload(Transaction.lines).joinedload(TransactionLine.account)).order_by(Transaction.date, Transaction.id).all()
    )  # fmt: skip
    slips = [(ln, t) for ln, t in _deposited(db, start, end) if not ln.vendor_id]
    if not entries and not slips:
        return []
    named, (given, refused) = _by_name(db), _given(answers, {i for (i,) in db.query(Vendor.id)})
    voided = voided_transaction_ids(db, [t.id for t in entries])
    owed = {i for (i,) in db.query(BillPaymentLedgerApplication.transaction_line_id)}
    out = []

    def add(id_, vendor_id, text, his, anybodys, **more):
        """`his`: (accounts, sum) when it is somebody's; `anybodys`: when it
        names nobody."""
        found, words = (None, {}) if vendor_id else (named(text), given.get(id_, {}))
        mark = next((m for m in (_mark(id_, amount) for _, amount in (his, anybodys)) if words.get(m)), None)
        nots = () if vendor_id else refused.get(_mark(id_, his[1]), ())
        denied = found if found in nots else nots[0] if nots and not found else None
        who, told = words[mark] if mark else (vendor_id or (None if denied else found), False)
        lost = not who and not denied and bool(words)
        booked, amount = his if who or denied or lost or his[1] < 0 else anybodys
        if amount:
            out.append({"id": id_, "number": "", "booked": booked, "amount": money(amount), "text": text, "who": who, "by_text": not vendor_id and not told, "told": told, "named": found == who, "name_of": found, "denied": denied, "lost": lost, "mark": mark if told else _mark(id_, amount)} | more)

    for t in entries:
        if t.id in voided:
            continue
        went, inside = _went_out(t.lines), any(ln.account and ln.account.bank_kind for ln in t.lines)
        # not from a bank: what the pocket gave
        gave = went or (Decimal(0) if inside else sum((Decimal(ln.credit or 0) - Decimal(ln.debit or 0) for ln in t.lines if ln.account_id in pockets), Decimal(0)))
        source = _paid_from([ln for ln in t.lines if Decimal((ln.credit if gave >= 0 else ln.debit) or 0) > 0])
        lines = [(a, m) for a, m in _entry_lines(t.lines, source, gave < 0) if inside or a.id not in pockets]
        if gave < 0 and not inside and (any(ln.id in owed for ln in t.lines) or any(ln.account and _OPENED.search(ln.account.name) for ln in t.lines)):
            continue  # what was still owed when the books began, or was paid here since: it is no money

        def part(gone, his, lines=lines):
            booked = [(a, m) for a, m in lines if _nature(a) in ("pay", "bill") or _nature(a) == "ask" and (_BACK.search(a.name) or his and (gone > 0 or AccountType(a.account_type) != AccountType.INCOME))]
            amount = sum((m for _, m in booked), Decimal(0))
            amount = min(gone, amount) if gone > 0 else max(gone, amount) if gone < 0 and his else Decimal(0)
            return booked, amount if (amount > 0) == (gone > 0) else Decimal(0)

        what = {"manual": "Journal entry", "bank_entry": "Bank entry", "expense": "Expense"}.get(t.source_type, "Brought in from another program")
        add(f"t{t.id}", t.vendor_id, _text_of(t), part(gave, True), part(went, False), date=t.date, what=what, number=t.reference or "", source=source)
    accounts = {a.id: a for a in db.query(Account).filter(Account.id.in_([ln.account_id for ln, _ in slips]))} if slips else {}
    for ln, t in slips:
        account = accounts[ln.account_id]
        if _nature(account) == "pay" or _nature(account) == "ask" and AccountType(account.account_type) != AccountType.INCOME:
            add(f"d{ln.id}", None, " \n ".join(w for w in (ln.received_from, ln.memo) if w), ([(account, -Decimal(ln.amount))], -money(ln.amount)), ([], Decimal(0)), date=t.date, what="Money back", number=ln.check_number or "", source=_paid_from(t.lines))
    return out


# -- what was said, payment by payment ---------------------------------------
#
# An answer about payments is kept for each of them, under the key of the
# question with "@" behind it: {payment: word, "at": the day of the answer}. So
# whatever comes later is asked about by itself, and what was settled stays so.


def _mark(id_: str, amount) -> str:
    """A payment as an answer knows it. With another sum it is another one."""
    return f"{id_}:{int(money(amount) * 100)}"


def words_of(answers: dict, about: str, key: str) -> dict:
    kept = answers.get((about, f"{key}@"))
    return kept if isinstance(kept, dict) else {}


def _given(answers: dict, vendors: set) -> tuple[dict, dict]:
    """Whose each payment is by what a person said: {payment: {mark: (its
    vendor, whether that was said beside a payment that named nobody)}}, with
    None in the place of somebody who is no vendor any more; and {mark: [those
    who did not get it]}."""
    listed = words_of(answers, "company", "unnamed_1099")
    told = {mark: (int(word.split(":")[1]), True) for mark, word in listed.items() if word.startswith("vendor:")}
    refused, out = defaultdict(list), defaultdict(dict)
    for about, key in answers:
        if key in ("also_paid@", "came_back@") and about.startswith("vendor:"):
            who = int(about.split(":")[1])
            for mark, word in words_of(answers, about, key[:-1]).items():
                if word == "yes":
                    if key == "also_paid@" or mark not in listed:  # who paid it back is said in the list, if it is there
                        told[mark] = who, False
                elif word == "no" and who in vendors:
                    refused[mark].append(who)
    for mark, (who, beside) in told.items():
        out[mark.rpartition(":")[0]][mark] = (who, beside) if who in vendors else None
    return out, refused


class _Topic:
    """The payments that one question is about, by what was said of each."""

    def __init__(self, answers: dict, about: str, key: str, parts: list):
        """`parts`: [(payment, amount, its row)]"""
        self.about, self.key, self.kept = about, key, words_of(answers, about, key)
        self.parts = [(i, amount, row, self.kept.get(i)) for i, amount, row in parts]

    def sum(self, *words) -> Decimal:
        return sum((amount for _, amount, _, word in self.parts if word in words), Decimal(0))

    @property
    def open(self) -> Decimal:
        """What nobody knows yet, or can say."""
        return self.sum(None, UNKNOWN)

    def groups(self) -> list[tuple]:
        """[(the question's key, what was said, its payments, since when they
        are new)]: what was said the same of is one question to change, and what
        is new another. A new payment changes its key, so that nobody answers
        for a payment that was not on his page."""
        out = {}
        for part in self.parts:
            out.setdefault(None if part[3] is None else "named" if part[3].startswith("vendor:") else part[3], []).append(part)
        new = {word: self.kept.get("at") if word is None and len(out) > 1 else None for word in out}
        fresh = [amount for _, amount, _, word in self.parts if word is None]
        whole = sum(fresh, Decimal(0)) if all(m < 0 for m in fresh) else sum(map(abs, fresh), Decimal(0))  # what came in never hides what was paid
        return [(_keyed(self.key, whole) if word is None else f"{self.key}={word}", word, its, new[word]) for word, its in out.items()]


def _words(text: str | None) -> tuple:
    return tuple(re.findall(r"[^\W_]+", (text or "").lower()))


def _by_name(db):
    """text -> the one vendor whose name is in it, or None."""
    names = defaultdict(set)
    for i, *called in db.query(Vendor.id, Vendor.name, Vendor.company):
        for words in map(_words, called):
            if len("".join(words)) > 3 and not _WAYS.issuperset(words):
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
    """A question about a sum: another sum is another question."""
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
    rent may be booked, the likeliest first, and what came in there and names
    nobody (below zero): {payments, total (without what came in), accounts
    {name: sum}} of those that nobody has settled, `topic` with all of them,
    `cards` those that were paid by card going by their text, and `open` until
    somebody says that nobody who gets a 1099 is among them."""
    rows, cards, gone = [], [], set()
    for t in _others(db, year, answers):
        if t["who"] and not t["told"] or t["denied"] and t["amount"] < 0:  # it was a sale, or a deposit
            continue
        # whatever was somebody's by an answer is in the list, wherever it was paid from
        if not t["told"] and not t["lost"] and not t["denied"] and (t["source"] is None or t["source"].bank_kind != "bank"):
            continue
        accounts = [a.name for a, _ in t["booked"] if t["told"] or t["lost"] or not _ELSEWHERE.search(a.name) and (_nature(a) != "ask" or _BACK.search(a.name))]
        if accounts:
            gone |= {t["mark"]} if t["lost"] else set()  # who got it may be no vendor any more
            row = {"id": t["mark"], "date": t["date"], "what": t["what"], "number": t["number"], "amount": money(Decimal(t["mark"].split(":")[1]) / 100), "account": ", ".join(accounts), "text": t["text"].split(" \n ")[0], "bills": any(_nature(a) == "bill" for a, _ in t["booked"])}
            (cards if _CARD_LINE.search(t["text"]) and not t["told"] and not t["lost"] else rows).append(row)
    rows.sort(key=lambda r: (not _LIKELY.search(r["account"]), -r["amount"], r["date"]))
    topic = _Topic(answers, "company", "unnamed_1099", [(r["id"], r["amount"], r) for r in rows])
    topic.parts = [(i, amount, r, None if i in gone and (word or "").startswith("vendor:") else word) for i, amount, r, word in topic.parts]
    left = [r for _, _, r, word in topic.parts if word in (None, UNKNOWN)]
    by = defaultdict(Decimal)
    for r in left:
        by[r["account"]] += r["amount"]
    return {"payments": left, "new": sum(1 for *_, word in topic.parts if word is None), "total": sum((r["amount"] for r in left if r["amount"] > 0), Decimal(0)), "accounts": dict(sorted(by.items(), key=lambda x: -x[1])), "topic": topic, "cards": cards, "open": bool(left), "words": nobodys(left)}


def nobodys(rows: list, since: str = "") -> str:
    """ "2 payments name no vendor, $900.00 in all, and $50.00 came in that names nobody" """
    paid, back = [r["amount"] for r in rows if r["amount"] > 0], [-r["amount"] for r in rows if r["amount"] < 0]
    new = "new " if since else ""
    out = [f"{len(paid)} {new}payment{' names' if len(paid) == 1 else 's name'} no vendor{since}, {_dollars(sum(paid))} in all"] if paid else []
    out += [f"{_dollars(sum(back))} came in{since if not paid else ''} that names nobody"] if back else []
    return ", and ".join(out)


def _named_sums(booked) -> dict:
    out = defaultdict(Decimal)
    for account, amount in booked:
        out[account.name] += amount
    return out


def _rent_in(row: dict, all_rent: bool = False) -> Decimal:
    """How much of a payment is rent by its booking. What is on no bill yet
    goes with the rest of it, or with all the others."""
    named = sum(row["names"].values(), Decimal(0))
    rent = sum((amount for name, amount in row["names"].items() if _RENT.search(name)), Decimal(0))
    return row["amount"] if rent == named and (rent or all_rent) else money(rent)


def _part(rows: list, words) -> Decimal:
    """How much of these payments is booked to accounts with such a name."""
    return money(sum((amount for r in rows for name, amount in r["names"].items() if words.search(name)), Decimal(0)))


def _suggested(vendor, rows, total, marked) -> str | None:
    names = f"{vendor.name} {vendor.company or ''}"
    # by the name, or by an account that is about nothing else
    only_law = sum((amount for r in rows for name, amount in r["names"].items() if _LEGAL.search(name) and not _MIXED.search(name)), Decimal(0))
    legal = _LEGAL.search(names) or only_law * 2 > total
    medical = _MEDICAL.search(names) or _part(rows, _MEDICAL) * 2 > total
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
    everything = payments(db, year, answers)
    before, loose = books_from(db, year), unnamed(db, year, answers)
    earlier = _earlier(answers, before)
    paid = Vendor.id.in_(everything)
    vendors = db.query(Vendor).filter(or_(paid, form_1099.is_1099_vendor()) if earlier == "yes" else paid).order_by(Vendor.name, Vendor.id).all()
    found = [_Paid(v, year, everything.get(v.id, []), answers, before if earlier == "yes" else None) for v in vendors]
    # the limit is one person's, whatever the number of his vendor pages
    one = defaultdict(list)
    for x in found:
        x.person = digits(x.vendor.tax_id) if not x.out else None
        one[x.person or x.vendor.id].append(x)
    gaps = [f"The books start after {facts.long_date(before)}. What you paid before is not in this sum: see the questions."] if before and earlier is None else []
    if loose["total"]:
        gaps.append(f"{_dollars(loose['total'])} of payments name nobody. Some of it may be missing here: see the questions.")
    for x in found:
        x.nameless = x.may_be_his([r for r in loose["payments"] if r["amount"] < 0])
    return [row for x in found for row in x.rows(one[x.person or x.vendor.id], gaps)]


def _earlier(answers: dict, before: date | None) -> str | None:
    """Whether contractors were paid before the books start. An answer about
    a shorter time than it is now does not hold."""
    if not before:
        return "no"
    until = words_of(answers, "company", "earlier_1099").get("until")
    return said(answers, "company", "earlier_1099") if until and until >= before.isoformat() else None


# Rent beside work, or work beside rent, is not worth a question while it is
# this little: a tenth of the sum at the most, and a quarter of its own limit.
_FEW = Decimal(10), Decimal(4)


class _Paid:
    """What one vendor was paid in the year, and what is still open about it."""

    def __init__(self, vendor, year: int, rows: list, answers: dict, before: date | None):
        self.vendor, self.answers, self.about = vendor, answers, f"vendor:{vendor.id}"
        self.marked = bool(vendor.is_1099_vendor or vendor.is_1099_eligible)
        self.kind = (vendor.vendor_1099_type or "NEC").strip().upper()
        apps = words_of(answers, "company", "pay_app_account")
        if not self.marked:
            # a shop that a bank line names is not asked about for its goods, or for a machine
            chosen = any(not r["by_text"] for r in rows)
            rows = [r for r in rows if not (r["by_text"] and all(_ELSEWHERE.search(name) or not chosen and name in {n for _, n, _ in r["ask"]} for name in r["names"]))]
        rows, came_in = [r for r in rows if r["amount"] >= 0], sorted((r for r in rows if r["amount"] < 0), key=lambda r: r["date"])
        topic = lambda key, its: _Topic(answers, self.about, key, [(_mark(r["id"], r["amount"]), r["amount"], r) for r in its])  # noqa: E731
        self.texts = topic("also_paid", [r for r in rows if r["by_text"]])
        his = {id(r): word for *_, r, word in self.texts.parts}
        # whether it was by card is asked of what is his
        self.cards = topic("card_paid", [r for r in rows if r["maybe_card"] and not r["card"] and his.get(id(r), "yes") == "yes"])
        carded = {id(r): word for *_, r, word in self.cards.parts}
        self.counted, self.left_out, self.no_pay, self.asked = [], [], [], {}
        for r in rows:
            if his.get(id(r)) == "no":
                continue
            if r["card"] or apps.get(str(r["service"])) == "yes":
                self.left_out.append(r)
            elif carded.get(id(r)) == "yes":
                self.left_out.append({**r, "from": "Paid by card or payment app"})
            else:
                self._take(r, his.get(id(r), "yes") == "yes")
        self.asked = {account: (name, _Topic(answers, self.about, f"was_pay:{account}", parts)) for account, (name, parts) in self.asked.items()}
        self.before = self._before(before)
        sort = said(answers, self.about, "sort_1099") or ""
        self.out = sort.startswith("none:")
        self.settled = bool(sort or self.marked) and not self.out  # said to get one, whichever
        self.before_open = before is not None and self.before is None and self.settled
        self.before_kind = True
        if money(self.before) > 0:
            here, rent = sum((r["amount"] for r in self.counted), Decimal(0)), _part(self.counted, _RENT)
            self.before_kind = rent in (0, here)  # all of one kind here, so before too
            names = {"Rent": money(self.before)} if rent == here > 0 else {"Work": money(self.before)}
            self.counted.insert(0, {"id": "before", "date": before, "what": "Before these books start, as you said", "number": "", "amount": money(self.before), "account": "", "names": names, "ask": [], "service": None, "foreign": False, "by_text": False, "told": False, "closing": False, "bank": True, "summary": Decimal(0)})
        self.paid = money(sum((r["amount"] for r in self.counted), Decimal(0)))
        self._share(sort)
        self.by_app = sum((r["amount"] for r in self.counted if r["service"] and apps.get(str(r["service"])) != "no"), Decimal(0))
        self.foreign = any(r["foreign"] for r in self.counted)
        self.at_closings = sum((r["amount"] for r in self.counted if r["closing"]), Decimal(0))
        self._money_back(came_in, apps, topic)
        # upstream's own sum, to see that nothing went by unseen
        self.summary = money(sum((r["summary"] for r in (*rows, *came_in)), Decimal(0)))

    def _money_back(self, came_in: list, apps: dict, topic) -> None:
        """What came in from him. It lowers the sum only where the books show
        the ordinary case and the owner has said that it is money back of this
        year's: he got one kind of money, all of it from ordinary bank
        accounts, and it came back on the account it was paid on (or on the
        bills, with a credit of his that shows it), not more than was paid
        before. With what is left out anyway it is left out too. All the rest
        is in `doubt`: it is not taken off, and the accountant looks at it."""
        self.doubt, self.apart = [], []
        kept, asks, used = words_of(self.answers, self.about, "came_back"), [], defaultdict(Decimal)
        paid = [r for r in self.counted if r["id"] != "before"]
        ordinary = self.one_kind and not (self.left_out or self.no_pay or self.asked or self.by_app or self.foreign or self.texts.open or self.cards.open) and all(r["bank"] for r in paid)

        def fits(key, day, amount, its) -> bool:
            """Whether so much was paid there by that day and did not come back yet."""
            if sum((part for on, part in its if on <= day), Decimal(0)) - used[key] < amount:
                return False
            used[key] += amount
            return True

        def of_none(r) -> bool:
            """Whether it belongs to what is no pay, or is not counted here."""
            if r["card"] or apps.get(str(r["service"])) == "yes":
                return fits(r["service"] or "card", r["date"], -r["amount"], [(x["date"], x["amount"]) for x in self.left_out if (x["card"] if r["card"] else x["service"] == r["service"])])
            if not r["ask"] or sum((part for *_, part in r["ask"]), Decimal(0)) != r["amount"]:
                return False
            topics = [(account, -part, self.asked[account][1].parts) for account, _, part in r["ask"] if account in self.asked]
            return len(topics) == len(r["ask"]) and all(all(word == "no" for *_, word in parts) and fits(account, r["date"], part, [(x["date"], m) for _, m, x, _ in parts]) for account, part, parts in topics)

        def shown(r) -> bool:
            if not ordinary or not r["bank"] or r["foreign"] or r["ask"] or r["service"] and apps.get(str(r["service"])) != "no":
                return False
            names = {name for x in paid if x["date"] <= r["date"] for name in x["names"]}
            if r["bills"]:
                its = [(day, left) for day, left, booked in r["credits"] if booked <= names]
                if len(r["names"]) > 1 or not fits("bills", r["date"], -r["amount"], its):
                    return False
            elif not all(fits(("on", name), r["date"], -part, [(x["date"], x["names"].get(name, 0)) for x in paid]) for name, part in r["names"].items()):
                return False
            return fits("all", r["date"], -r["amount"], [(x["date"], x["amount"]) for x in paid])

        for r in came_in:
            word = kept.get(_mark(r["id"], r["amount"]))
            if word is None and r["by_text"] and r["ask"] and not any(a in self.asked or _BACK.search(name) for a, name, _ in r["ask"]):
                continue  # his name in the text alone, on an account he was never paid on
            if word == "no":
                self.apart.append((r, "no, the client says that it was something else"))
            elif of_none(r):
                self.apart.append((r, "no, it belongs to what is left out"))
                continue
            elif word == "yes" and shown(r):
                self.counted.append(r)
            else:
                self.doubt.append(r)
                # first whether what was paid there was pay, or by a payment app
                if word is None and (any(self.asked[a][1].open for a, *_ in r["ask"] if a in self.asked) or r["service"] and str(r["service"]) not in apps and any(x["service"] == r["service"] for x in self.counted)):
                    continue
            asks.append(r)
        self.backs = topic("came_back", asks)
        self.counted.sort(key=lambda r: r["date"])
        self.paid = money(sum((r["amount"] for r in self.counted), Decimal(0)))
        self.rent = self.paid if self.one_kind and self.rent else self.rent

    def _take(self, r: dict, his: bool) -> None:
        """Counts a payment, without what was said to be no pay. `his`: whether
        it is his is settled; what it was for is asked after that."""
        names, amount = dict(r["names"]), r["amount"]
        self.no_pay += [{**r, "amount": money(part), "account": name} for name, part in r["never"]]
        for account, name, part in r["ask"]:
            word = words_of(self.answers, self.about, f"was_pay:{account}").get(_mark(r["id"], part))
            if his:
                self.asked.setdefault(account, (name, []))[1].append((_mark(r["id"], part), part, r))
            if word == "no":
                part = min(part, amount)
                amount, names[name] = amount - part, names[name] - part
                self.no_pay.append({**r, "amount": money(part), "account": name})
        if amount:
            self.counted.append({**r, "amount": money(amount), "names": names})

    def _before(self, before: date | None):
        """What was paid before the books start, when that was said of the
        same days: once more of the year is in the books, it is asked again."""
        amount = said(self.answers, self.about, "earlier_1099") if before else None
        until = words_of(self.answers, self.about, "earlier_1099").get("until")
        same = until and (until == before.isoformat() or not money(amount) and until > before.isoformat()) if before else False
        return amount if same else None

    def _share(self, sort: str) -> None:
        """The rent and the rest. What is little goes with the larger part,
        and what the person said goes where it was said to belong."""
        named = sum((a for r in self.counted for a in r["names"].values()), Decimal(0))
        all_rent = named > 0 and named == sum((a for r in self.counted for name, a in r["names"].items() if _RENT.search(name)), Decimal(0))
        rents = [(r, _rent_in(r, all_rent)) for r in self.counted]
        rent = money(sum((rent for _, rent in rents), Decimal(0)))
        self.rent = min(max(rent, Decimal(0)), self.paid)
        self.odd = rent != self.rent  # something was taken off another account
        self.one_kind = rent in (0, self.paid) and sort != "both" and self.before_kind
        work, self.with_it, self.rest = self.paid - self.rent, Decimal(0), None
        if not self.paid > self.rent > 0:
            return
        mostly_rent = sort == "misc:1" or sort != "nec" and self.rent > work
        few, limit = (work, facts.limit("nec:1a")) if mostly_rent else (self.rent, facts.limit("misc:1"))
        if sort != "both" and few * _FEW[0] <= self.paid and few * _FEW[1] <= limit:
            self.with_it, self.rent = few, self.paid if mostly_rent else Decimal(0)
        elif sort in ("nec", "misc:1"):  # it may be an answer from before the other came along
            parts = [(_mark(r["id"], part), part, r) for r, rent in rents if (part := r["amount"] - rent if mostly_rent else rent)]
            self.rest = _Topic(self.answers, self.about, "all_one", parts)
            self.rent += self.rest.sum("yes") * (1 if mostly_rent else -1)

    @property
    def page_box(self) -> str | None:
        """The 1099-MISC box on the vendor's page, where the books agree with
        it. Box 1 stands there also when nobody chose it: it holds only for
        what is booked as rent."""
        box = f"misc:{(self.vendor.vendor_1099_misc_box or '').strip()}"
        if not self.marked or self.kind != "MISC" or box not in SORTS or said(self.answers, self.about, "sort_1099"):
            return None
        booked = _suggested(self.vendor, self.counted, self.paid, True)
        booked = "misc:10" if booked == "nec" else booked  # a lawyer, on this form
        return box if booked == box or box != "misc:1" and booked is None and not self.rent else None

    @property
    def by_box(self) -> dict:
        """{box: sum} as far as it is known, for the limit of one person."""
        answer = said(self.answers, self.about, "sort_1099") or self.page_box
        if self.out:
            return {}
        if answer and (answer not in ("both", "nec", "misc:1") or answer != "both" and self.rent in (0, self.paid)):
            return {"nec:1a" if answer == "nec" else answer: self.paid}
        return {box: amount for box, amount in (("misc:1", self.rent), ("nec:1a", self.paid - self.rent)) if amount}

    @property
    def in_doubt(self) -> Decimal:
        """What came in from him and may lower the sum."""
        return -sum((r["amount"] for r in self.doubt), Decimal(0))

    def may_be_his(self, backs: list) -> Decimal:
        """How much came in that names nobody, on the bills or an account
        where he had been paid by then."""
        mine = [(r["date"], name) for r in self.counted if r["amount"] > 0 and r["id"] != "before" for name in r["names"]]
        return -sum((b["amount"] for b in backs if any(day <= b["date"] and (b["bills"] or name in b["account"].split(", ")) for day, name in mine)), Decimal(0))

    @property
    def app_box(self) -> str | None:
        """The form and box that the app's own Tax Forms page has him on."""
        if not self.marked or self.kind not in ("NEC", "MISC"):
            return None
        return "nec:1a" if self.kind == "NEC" else f"misc:{form_1099.misc_box(self.vendor)}"

    @property
    def answered(self) -> bool:
        """A sum of his was talked about: the answer can be changed."""
        return any(word for t in (self.texts, self.cards, self.backs, *(t for _, t in self.asked.values())) for *_, word in t.parts)

    @property
    def held(self) -> Decimal:
        """The tax held back from him, only while that is asked: another
        answer about the company takes it back."""
        small = said(self.answers, "company", "withheld_small") or []
        if said(self.answers, "company", "withheld_24") != "yes" or not (self.reached or str(self.vendor.id) in small):
            return Decimal(0)
        return money(said(self.answers, self.about, "withheld_24"))

    @property
    def held_for(self) -> dict:
        """The payments that an answer about tax held back is about."""
        return {_mark(r["id"], r["amount"]): "yes" for r in self.counted}

    @property
    def held_said(self) -> bool:
        """Whether the sum held back was said of all of them: of a payment that
        came later, tax may have been held back too."""
        kept = words_of(self.answers, self.about, "withheld_24")
        return said(self.answers, self.about, "withheld_24") is not None and all(i in kept for i in self.held_for)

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
        joint, by = sum((x.paid for x in one), Decimal(0)), defaultdict(Decimal)
        for x in one:
            for at, amount in x.by_box.items():
                by[at] += amount
        kind = self.kind
        suggested = _suggested(v, self.counted, total, marked) if total > 0 else None
        if marked and kind == "MISC" and suggested == "nec":
            suggested = "misc:10"  # a lawyer, and marked for the other form
        legal = suggested == "nec"  # a lawyer: work for you, or a settlement

        guess = suggested if (suggested or "").startswith("misc") else None
        doubt = None  # paid this much or more, the person is asked what it was for
        two = total > self.rent > 0
        rest = self.rest.open if self.rest and joint >= facts.limit("nec:1a") else Decimal(0)
        split = two and answer in ("both", "nec", "misc:1")
        if answer:
            box = None if self.out or split else ("misc:1" if self.rent > 0 else "nec:1a") if answer == "both" else "nec:1a" if answer == "nec" else answer
        elif not marked:
            box = "nec:1a" if legal else guess
            doubt = facts.limit(box or "nec:1a")
        elif kind == "NEC":
            box = guess or "nec:1a"
            doubt = facts.limit(guess) if guess else None
        elif kind == "MISC":
            box = self.page_box or guess
            doubt = None if self.page_box else facts.limit(guess or "misc:2")
        else:  # INT, DIV: no form this page fills in
            box = None
        if legal and not answer:
            doubt = facts.limit("misc:10")
        rent_limit, work_limit = facts.limit("misc:1"), facts.limit("nec:1a")
        parts = {"misc:1": self.rent, "nec:1a": total - self.rent}
        reached = {"misc:1": by["misc:1"] >= rent_limit, "nec:1a": by["nec:1a"] >= work_limit}
        # rent and work, each against its own limit
        mixed = two and not answer and box in ("nec:1a", "misc:1")
        if mixed:
            # the account alone says what was rent: together it may be one form
            asks = any(reached.values()) or total >= work_limit
            suggested = "both" if asks else suggested
            split = not asks  # nothing to decide: each has a row with its own sum
        else:
            asks = doubt is not None and total > 0 and (by[box] if box in ("nec:1a", "misc:1") and doubt == facts.limit(box) else joint) >= doubt
        none = self.out
        elsewhere = marked and not answer and kind not in ("NEC", "MISC")
        limit = facts.limit(box) if box else None if marked or none or answer else work_limit
        if mixed or split:
            self.reached = any(reached.values())
        else:
            self.reached = not none and total > 0 and ((by[box] or joint if box not in ("nec:1a", "misc:1") else by[box]) >= limit if limit else asks or elsewhere)
        held = Decimal(0) if none else self.held
        needed = self.reached or held > 0
        self.shown = marked or bool(answer) or needed or asks or bool(self.before_open)
        if not self.shown:
            return []

        same = [x.vendor.name for x in one if x is not self and (x.paid > 0 or x.marked)]
        open_ = [] if none else self._open(needed, held, joint, same, by) + (gaps if self.settled else [])
        if rest:
            open_.insert(0, f"{_dollars(rest)} of it is {'not booked as rent' if answer == 'misc:1' else 'booked as rent'}. Say what that was: see the questions.")
        abroad = needed and _abroad(v)
        missing = _missing(v) if needed and (marked or answer) else []
        if needed and elsewhere:
            missing.insert(0, f"Marked 1099-{kind}. PraxeumBooks does not fill in that form: ask your accountant.")
        if mixed:
            missing.append(_two_forms(parts, reached) + (" Together it is enough for one: say what the money was for." if asks and not any(reached.values()) else ""))
        elif asks and marked:
            missing.insert(0, "Say what the money was for: it decides which form it is.")
        if abroad:
            missing.append("The address is outside the United States. Somebody who is no U.S. taxpayer gets another form: ask your accountant.")
        missing += open_
        # what is asked only of somebody who gets a form
        less = not needed and not none and bool(self.doubt or self.nameless or self.texts.open or self.cards.open or self.by_app or any(t.open for _, t in self.asked.values()))
        if less:
            missing.append("Not all of this sum is looked into. It can only get smaller, and it is too little for a form as it is.")

        little = needed and self.with_it > 0 and not answer  # nobody has said what it was for
        if little:
            missing.append(self.little)

        base = {
            "vendor_id": v.id, "name": v.name, "company": v.company, "limit": limit, "marked": marked or bool(answer),
            "sure": not (asks or abroad or open_), "exact": not (asks or abroad or open_ or less or little), "suggested": suggested, "answer": answer, "asks_sort": asks, "kind": kind,
            "withheld": held, "tin": (digits(v.tax_id) or "")[-4:] or None, "tin_kind": said(self.answers, self.about, "tin_kind") or _kind_hint(v.tax_id),
            "address": ", ".join(t.strip() for t in (v.address1, v.address2, city_line(v.city, v.state, v.zip)) if (t or "").strip()),
            "w9": bool(v.w9_on_file), "address_ok": not any("address" in m.lower() for m in _missing(v)), "missing": missing,
            "why_not": _why_not(suggested, self._booked()) if asks and not marked else None,
            "same": same, "one": min(x.vendor.id for x in one), "both": two or answer == "both", "page_says": self._page_says(asks and not mixed), "mixed": bool(mixed and asks), "split": split,
            "payments": [{k: r[k] for k in ("date", "what", "number", "amount", "account")} for r in self.counted],
            "left_out": [{"date": r["date"], "what": r["from"], "number": r["number"], "amount": r["amount"], "account": r["account"]} for r in self.left_out],
            "no_pay": [{k: r[k] for k in ("date", "what", "number", "amount", "account")} for r in self.no_pay],
            "came_in": [{k: r[k] for k in ("date", "what", "number", "amount", "account")} | {"why": why} for r, why in (*((r, "not taken off: please check") for r in self.doubt), *self.apart)],
            "apps": sorted({r["service"] for r in self.counted if r["service"]}), "paid": total, "summary": self.summary, "of": self,
        }  # fmt: skip
        whole = held if self.basis != "gross" else Decimal(0)  # what he earned and did not get
        if split:
            out = []
            for at, part in parts.items():
                more = whole if at == "nec:1a" else Decimal(0)
                due = reached[at] or at == "nec:1a" and held > 0
                out.append(base | {"box": at, "total": part + more, "limit": facts.limit(at), "needed": due, "boxes": {at: part + more}, "added": more, "withheld": held if at == "nec:1a" else Decimal(0), "missing": missing if due or not needed else open_})
            return out
        boxes = {"misc:1": parts["misc:1"], "nec:1a": parts["nec:1a"] + whole} if mixed else {box: total + whole} if box else {}
        return [base | {"box": None if mixed and asks else box, "total": total + whole, "needed": bool(needed), "boxes": boxes, "added": whole}]

    def _page_says(self, asks: bool) -> str | None:
        """What the vendor's page says and the books do not show."""
        box = (self.vendor.vendor_1099_misc_box or "").strip()
        if not asks or not self.marked or self.kind != "MISC" or box not in MISC_WORDS:
            return None
        return f"The vendor's page says 1099-MISC, box {box}: {MISC_WORDS[box]}. The accounts you booked it to do not show that."

    def _open(self, needed: bool, held: Decimal, joint: Decimal, same: list, by: dict) -> list[str]:
        """What may still change the sum, each in a sentence."""
        out = []
        if self.odd:
            out.append("Something was taken off on another account than the rest is booked to. The rent and the work cannot be told apart for certain: please check.")
        if self.before_open:
            out.append("Say what you paid before these books start: see the questions.")
        if not self.before_kind:
            out.append(f"The {_dollars(money(self.before))} from before these books start is counted as pay for work. Some of it may be rent: ask your accountant.")
        if same and needed:
            names = " and ".join(t for t in (", ".join(same[:-1]), same[-1]) if t)
            two = by["misc:1"] and by["nec:1a"]
            sums = _two_forms(by, {"misc:1": by["misc:1"] >= facts.limit("misc:1"), "nec:1a": by["nec:1a"] >= facts.limit("nec:1a")}) if two else ""
            out.append(f"{names} {'has' if len(same) == 1 else 'have'} the same tax number. If that is right it is one person{f', who got {_dollars(joint)}. {sums}' if two else f', and one form with all of the money, {_dollars(joint)}, not one for each vendor.'}")
        if self.foreign:
            out.append("Some of it was paid in another currency. The sum has to be in U.S. dollars: work it out by hand.")
        if not needed:
            return out
        if self.by_app:
            out.append(f"{_dollars(self.by_app)} was paid from a payment app. That may not belong on a 1099: see the questions.")
        if self.at_closings:
            out.append(f"{self._closings} Please check with your accountant.")
        if not self.settled:  # the rest is asked once he gets one
            return out
        name = self.vendor.name
        if self.doubt:
            more = " See the questions." if self.backs.open else ""
            out.append(f"{_dollars(self.in_doubt)} came back from {name} and is not taken off this sum. It may belong to the rent, the work, a deposit, a card payment or last year: please check.{more}")
        if self.nameless:
            out.append(f"{_dollars(self.nameless)} came in that names nobody. If {name} paid it back, this sum is too high: see the questions.")
        if amount := self.texts.open:
            out.append(f"{_dollars(amount)} of it names {name} in its text alone. Say whether that is right: see the questions.")
        for booked, topic in self.asked.values():
            if amount := topic.open:
                out.append(f"{_dollars(amount)} of it is booked as {booked}. Say whether that was pay: see the questions.")
        if amount := self.cards.open:
            out.append(f"{_dollars(amount)} of it looks as if it was paid by card or through a payment app. Such a payment does not belong on a 1099: see the questions.")
        holds = said(self.answers, "company", "withheld_24") == "yes"
        if held and self.basis is None:
            out.append(f"The form wants what {name} earned before the {facts.of('withheld.percent')}% was held back: {_dollars(self.paid)} paid plus {_dollars(held)} held back, if the books have what was paid out. See the questions.")
        elif holds and said(self.answers, self.about, "withheld_24") is None:
            out.append("Say how much tax you held back: see the questions.")
        if held and not self.held_said:
            out.append(f"There are payments since you said that {_dollars(held)} was held back. Say how much it is now: see the questions.")
        return out

    @property
    def _closings(self) -> str:
        return f"{_dollars(self.at_closings)} of it did not go through your bank: a closing company paid it to {self.vendor.name} for you, or you kept it for what was owed to you. It is counted, because it is income of {self.vendor.name}."

    @property
    def little(self) -> str:
        """What goes with the larger part without a question."""
        kind, other = ("rent", "not booked as rent") if self.rent else ("work", "booked as rent")
        return f"{_dollars(self.with_it)} of it is {other} and counted as {kind}, because it is little. Please check."

    def _booked(self) -> str:
        """The account that most of it is booked to."""
        sums = defaultdict(Decimal)
        for r in self.counted:
            for name, amount in r["names"].items():
                sums[name] += amount
        return max(sums, key=sums.get, default="")


def points(rows: list[dict]) -> list[tuple[str, str]]:
    """[(name, what the accountant has to look at)]: money that came back
    where the owner has said what he can, or is not asked."""
    out = []
    seen = set()
    for p in rows:
        x = p["of"]
        if p["vendor_id"] in seen:  # rent and work: two rows, the same money
            continue
        seen.add(p["vendor_id"])
        open_ = {mark for mark, *_, word in x.backs.parts if word in (None, UNKNOWN)}
        amount = -sum((r["amount"] for r in x.doubt if _mark(r["id"], r["amount"]) not in open_), Decimal(0))
        needed = any(o["needed"] for o in rows if o["of"] is x)
        if amount and needed and x.settled:
            out.append((p["name"], f"{_dollars(amount)} came back from {p['name']} and is not taken off the 1099. Does it belong to the rent, the work, a deposit, a card payment or last year?"))
        if needed and x.settled and x.with_it and not p["answer"]:
            out.append((p["name"], f"{p['name']} gets a 1099. {x.little}"))
        if needed and x.at_closings:
            out.append((p["name"], f"{p['name']} gets a 1099. {x._closings} Is that right?"))
    return out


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
        if p["page_says"]:
            help_ = f"{p['page_says']} {help_}"
        text = f"What did you pay {p['name']} for?" if p["marked"] else f"Should {p['name']} get a 1099? You paid {_dollars(p['total'])}."
        ask("sort_1099", f"vendor:{p['vendor_id']}", text, help_, "choice", choices=[c for c in SORTS.items() if (c[0] not in _RARE or p["kind"] == "MISC") and (c[0] != "both" or p["both"])], suggested=p["suggested"], needed_for=["nec", "misc"], owner=True)
    out += _about_sums(db, year, answers, rows)
    said_apps = words_of(answers, "company", "pay_app_account")
    used = {str(a) for p in rows if p["needed"] for a in p["apps"]} | {a for a, word in said_apps.items() if word == "yes"}
    names = db.query(Account.id, Account.name).filter(Account.id.in_([int(a) for a in used])).order_by(Account.name).all() if used else []
    old, new = ([(str(i), name) for i, name in names if (str(i) in said_apps) is known] for known in (True, False))
    for choices, known in ((new, False), (old, True)):
        if not choices:
            continue
        words = [said_apps.get(i) for i, _ in choices]
        value = None if not known else UNKNOWN if UNKNOWN in words else [i for i, _ in choices if said_apps[i] == "yes"] or ["none"]
        # another account than was asked about is a question of its own
        out.append(Question(
            "pay_app_account:new" if old and not known else "pay_app_account", "company", "Which of these are payment apps, such as PayPal, Venmo or Cash App?" if len(choices) > 1 or known else f"Is {choices[0][1]} a payment app, such as PayPal, Venmo or Cash App?",
            "What you pay through such a service as a business is reported by the service, not by you. Tick none if they are ordinary bank accounts.",
            "many", choices=choices, suggested=[i for i, _ in choices], value=value, needed_for=["nec", "misc"], owner=True, covers=("pay_app_account", [i for i, _ in choices]),
        ))  # fmt: skip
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
            x, about = p["of"], f"vendor:{i}"
            ask("withheld_24", about, f"How much tax did you hold back from {p['name']}{' in the whole year' if (about, 'withheld_24') in answers else ''}?", "0 if none.", "money", needed_for=["nec", "misc", "945"], owner=True, beside=x.held_for)
            if said(answers, about, "withheld_24") and not x.held_said:  # there are newer payments
                out[-1].suggested, out[-1].value = answers[about, "withheld_24"], None
            held = x.held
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
    return any(q.value in (None, "", UNKNOWN, "yes") or q.kind == PAYMENTS and q.value != "no" for q in _about_sums(db, year, answers, rows) if q.about == "company")


def _about_sums(db, year: int, answers: dict, rows: list[dict]) -> list[Question]:
    """What may be missing in the sums, or too much in them."""
    out, forms = [], ["nec", "misc", "1096"]

    def ask(key, about, text, help_, kind="yesno", **more):
        choices = [("yes", "Yes"), ("no", "No")] if kind == "yesno" else more.pop("choices", [])
        out.append(Question(key, about, text, help_, kind, choices, needed_for=forms, owner=True, **{"value": answers.get((about, key))} | more))

    def ask_each(topic: _Topic, text, help_) -> None:
        """One question for what is new, and one for each answer that was
        given. `text`: of (its payments, the sum, what makes them new)."""
        for key, word, its, since in topic.groups():
            total, new = sum((amount for _, amount, *_ in its), Decimal(0)), f" since {facts.long_date(date.fromisoformat(since))}" if since else ""
            each = {}  # of several, one may be another thing than the next: Yes or No beside each
            if len(its) > 1:
                items = [{"id": i, "amount": abs(amount), "who": said_ if said_ in ("yes", "no") else None} | {k: row.get(k) or "" for k in ("date", "text", "account")} for i, amount, row, said_ in its]
                each = {"kind": PAYMENTS, "choices": [("yes", "Yes"), ("no", "No")], "items": items}
            ask(key, topic.about, text(its, total, new), help_(its), value=word, covers=(topic.key, [i for i, *_ in its]), **each)

    def texts(its) -> str:
        """What the bank wrote, to tell it by. A list has it beside each."""
        found = its[0][2].get("text") if len(its) == 1 else None
        return f" On it: {found}." if found else ""

    loose = unnamed(db, year, answers)
    if loose["topic"].parts and (rows or sum(amount for _, amount, *_ in loose["topic"].parts if amount > 0) >= facts.limit("nec:1a")):
        out += _who_got_it(db, loose["topic"], forms)
    before = books_from(db, year)
    if before and (rows or db.query(Vendor.id).filter(form_1099.is_1099_vendor()).first()):
        until, beside = facts.long_date(before), {"until": before.isoformat()}
        earlier = _earlier(answers, before)
        again = {} if earlier or answers.get(("company", "earlier_1099")) == UNKNOWN else {"value": None}
        ask(
            "earlier_1099", "company", f"Did you pay contractors or a landlord from January 1 to {until}?",
            "Your books here start after that. A 1099 is for the whole year, so that money counts too. If you had no business before, the answer is no.", beside=beside, **again,
        )  # fmt: skip
        if earlier == "yes":
            for x in {p["vendor_id"]: p["of"] for p in rows}.values():
                if x.settled:
                    was = said(answers, x.about, "earlier_1099")
                    again = {"value": None, "suggested": was} if was is not None and x.before is None else {}
                    more = "You gave this amount when your books started on another day. Take off what is in the books now. " if again else ""
                    ask("earlier_1099", x.about, f"What did you pay {x.vendor.name} from January 1 to {until}?", f"{more}0 if nothing. Leave out what you paid by card. Is somebody missing in this list? Enter them as a 1099 vendor first.", "money", beside=beside, **again)
    for x in {p["vendor_id"]: p["of"] for p in rows}.values():
        name = x.vendor.name
        if x.rest:
            rent = answers.get((x.about, "sort_1099")) == "misc:1"
            ask_each(
                x.rest, lambda its, total, new, name=name, rent=rent: f"{_dollars(total)} that you paid {name}{new} is {'not booked as rent. Was it rent' if rent else 'booked as rent. Was it pay for work'} all the same?",
                lambda its, name=name, rent=rent: f"You said that {name} got {'rent' if rent else 'pay for work'}. If this was something else, the answer is no: rent and work go on two forms.",
            )  # fmt: skip
        if not x.settled or not (x.answered or any(p["needed"] for p in rows if p["of"] is x)):
            continue
        ask_each(
            x.texts, lambda its, total, new, name=name: f"{_with_his_name(its, name)}{new}, {_dollars(total)} in all. Did {name} get that money?",
            lambda its: f"No vendor is chosen on {'it' if len(its) == 1 else 'them'}, and the app's own 1099 pages do not count {'it' if len(its) == 1 else 'them'}.{texts(its)}",
        )  # fmt: skip
        ask_each(
            x.backs, lambda its, total, new, name=name: f"{_dollars(-total)} came in from {name}{new}. Was that money back of what you paid {name} in {year} for work or rent?",
            lambda its: f"No if it was something else, such as a deposit or a loan that came back, a sale, or money back of last year. If yes, and your books do not show what it belongs to, your accountant looks at it.{texts(its)}",
        )  # fmt: skip
        ask_each(
            x.cards, lambda its, total, new, name=name: f"{_dollars(total)} that you paid {name}{new} looks as if it was paid by card, or through PayPal, Venmo or Cash App. Was it?",
            lambda its: f"Credit cards and debit cards alike: the card company or the payment service reports such a payment, and it stays off the 1099. No if it was a check, cash, a bank transfer or Zelle.{texts(its)}",
        )  # fmt: skip
        for booked, topic in x.asked.values():
            back = _BACK.search(booked)
            ask_each(
                topic, lambda its, total, new, name=name, booked=booked: f"{_dollars(total)} that you paid {name}{new} is booked as {booked}. Was that pay, for work or for rent?",
                lambda its, name=name, back=back: f"No if you only paid back costs that {name} showed you receipts for. Without receipts it counts as pay." if back
                else "Yes also for materials that came with the work, and for pay in advance. No if you only bought goods, lent money, or gave a deposit that you get back.",
            )  # fmt: skip
    return out


def _with_his_name(its: list, name: str) -> str:
    n = len(its)
    if all(row.get("named") for _, _, row, _ in its):
        return f"{n} payment{' has' if n == 1 else 's have'} the name {name} in the text"
    return f"{n} payment{' that names' if n == 1 else 's that name'} no vendor"


def _who_got_it(db, topic: _Topic, forms: list) -> list[Question]:
    """The payments that name nobody, each with a place to say who got it."""
    out = []
    marked = func.coalesce(Vendor.is_1099_vendor, False)
    vendors = [(str(i), name) for i, name in db.query(Vendor.id, Vendor.name).filter(or_(Vendor.is_active.is_(None), Vendor.is_active.is_(True))).order_by(marked.desc(), Vendor.name, Vendor.id)]
    names = dict(vendors)
    for key, word, its, since in topic.groups():
        n, total = len(its), sum((abs(amount) for _, amount, *_ in its), Decimal(0))
        back = any(amount < 0 for _, amount, *_ in its)
        when = f" since {facts.long_date(date.fromisoformat(since))}" if since else ""
        who = {i: said_.split(":")[1] for i, _, _, said_ in its if (said_ or "").startswith("vendor:")}
        text = f"{nobodys([row for _, _, row, _ in its], when)}. Did any of it go to somebody who worked for you, or to a landlord{', or come back from one' if back else ''}?"
        if word == "named":
            text = f"You said who got{' or paid back' if back else ''} {'this payment' if n == 1 else f'these {n} payments'}, {_dollars(total)} in all."
        out.append(Question(
            key, topic.about, text, f"Choose who got it beside each such payment{', and who paid it back beside what came in' if back else ''}. Is somebody not in the list? Enter them under Vendors first. Money for goods does not matter here.", PAYMENTS,
            choices=vendors + [(str(i), name) for i, name in db.query(Vendor.id, Vendor.name).filter(Vendor.id.in_([int(i) for i in {*who.values()} - {*names}]))], value=list(dict.fromkeys(who.values())) if word == "named" else word, needed_for=forms, owner=True,
            covers=(topic.key, [i for i, *_ in its]), items=[{**{k: row[k] for k in ("id", "date", "text", "account", "amount")}, "who": who.get(i)} for i, _, row, _ in its],
        ))  # fmt: skip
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
    ein = own_ein(c["tax_id"])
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
             None if ein else f"Your EIN has nine digits and does not start with 00. {where}", None if ein else "ask"),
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
    if p["sure"] and not p["exact"]:
        notes.append(p["missing"][-1])
    if not p["sure"]:
        notes.append("Not settled yet: see what is missing for this vendor.")
    asks = p["asks_sort"]
    return _row(box, words, amount, "Amounts", " ".join(notes) or None, "exact" if p["exact"] else "proposal", "sort_1099" if asks else None, f"vendor:{p['vendor_id']}" if asks else None)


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
    if p["box"] and p["needed"]:
        theirs = p["of"].app_box
        if theirs is None:
            made.differs.append(("Form", None, f"The Tax Forms page makes none for this vendor: the vendor's page {f'says 1099-{p["kind"]}' if p["of"].marked else 'has no 1099 mark'}. Set 1099 Vendor to Yes there, and the 1099 Type to {p['box'].split(':')[0].upper()}."))
        elif not p["split"] and theirs != p["box"]:
            made.differs.append(("Form", _form_words(theirs), f"The vendor's page says so. This page has it as {_form_words(p['box'])}. Change the 1099 Type or the box there, and the two agree."))
        if p["same"]:
            made.differs.append(("Form", None, "The Tax Forms page makes a form for each vendor with this tax number. The IRS wants one for each person."))


def _form_words(box: str) -> str:
    form, n = box.split(":")
    return f"1099-{form.upper()}, box {n}"


def _differs_1096(db, year: int, kind: str, made: Form) -> None:
    """Why the app's own Form 1096 has another count or sum."""
    app = form_1099.compute_1096(db, year) if kind == "nec" else form_1099.compute_1096_misc(db, year)
    why = "The Tax Forms page counts a form for each vendor, also when two are one person, and goes by the 1099 type and the box on the vendor's page. Each contractor's form here says what else is different."
    for line, theirs in (("3", str(app["form_count"])), ("5", money(app["total_amount"]))):
        if theirs != made.value(line):
            made.differs.append((line, theirs, why))


def _why_other(p: dict) -> str:
    """Why the app's own 1099 pages have another sum for this vendor."""
    x, why = p["of"], []
    if any(r["service"] for r in x.left_out):
        why.append("also counts what you paid through a payment app")
    if any(r["maybe_card"] for r in x.left_out if not r["card"]):
        why.append("also counts what you paid by card or payment app from a bank account")
    never = {name for r in x.no_pay for name, _ in r["never"]}
    if any(r["account"] not in never and (r["what"].startswith("Bill payment") or _BACK.search(r["account"])) for r in x.no_pay):
        why.append("also counts what you said was no pay")
    if bills := list(dict.fromkeys(r["account"] for r in x.no_pay if r["account"] in never and r["what"].startswith("Bill payment"))):
        why.append(f"also counts bills booked as {', '.join(bills)}")
    if any(r["amount"] < 0 and not r["summary"] for r in x.counted):
        why.append("does not take off the money that came back")
    if any(r["summary"] for r in (*x.doubt, *(r for r, _ in x.apart))):
        why.append("takes off money that came in and is not taken off here")
    plain = [r for r in x.counted if not r["by_text"] and not r["told"] and r["amount"] > 0]
    less = [f"what is booked as {name}" for name in dict.fromkeys(name for r in plain if r["summary"] != r["amount"] for _, name, _ in r["ask"])]
    if any(r["account"] and not r["ask"] and not r["summary"] and not r["closing"] for r in plain):
        less.append("bills paid straight from the bank or brought in from another program")
    if any(r["by_text"] and r["amount"] > 0 for r in x.counted):
        less.append("payments that name this vendor in their text alone")
    if any(r["told"] for r in x.counted):
        less.append("payments that you said went to this vendor")
    if x.at_closings:
        less.append("commissions that did not go through your bank")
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
    open_ = [p["name"] for p in rows if p["needed"] and (not p["exact"] or not p["marked"])]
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
    _differs_1096(db, year, kind, made)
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
