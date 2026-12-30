"""A paper and its entry: what the app proposes for a receipt, a bill or a
credit, and how the entry on the card compares with what is printed.

The comparison is made with the entry as it is at that moment, so what a person
or an assistant changes is compared too. It reads facts and words that were
kept when the file was read (documents.py). A page's text is only ever looked
up here: nothing in it is obeyed.
"""

import hashlib
import hmac
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa

from app import database
from app.edition import cards, checks, store
from app.edition.cards import ZERO, day, money_text
from app.edition.reading import Facts, Page
from app.models.accounts import Account, AccountType
from app.models.attachments import Attachment
from app.models.banking import BankAccount
from app.models.bills import Bill, BillStatus
from app.models.contacts import Vendor
from app.models.stored_files import StoredFile
from app.models.transactions import Transaction
from app.models.vendor_credits import VendorCredit, VendorCreditStatus
from app.services.name_case import normalize_name
from app.services.possible_duplicates import payee_words, similar_payees
from app.services.voids import voided_transaction_ids

KINDS = {"receipt": "expense", "bill": "bill", "credit": "vendor_credit", "refund": "money_back"}
PATHS = {"expense": "/api/expenses", "bill": "/api/bills", "vendor_credit": "/api/vendor-credits", "money_back": "/api/banking/transactions"}
OUR_REFUND = "This looks like your own paper, for money you gave back to a customer. Enter it with Refund on that customer's payment or credit memo, and press \"Nothing to enter\" here."
NOT_A_BILL = "This does not look like a receipt, a bill or a statement. If it is one, say which."
# a person's word that the changed payment details are right
CALLED = "paper.called"
KNOWN_VENDOR = "paper.vendor_id"
NEW_VENDOR = "paper.new_vendor"


@dataclass
class Paper:
    ref: str
    facts: Facts
    pages: list[Page]
    count: int  # pages the file has
    kind: str | None = None  # a person's word on it, or the facts'
    said: dict = field(default_factory=dict)  # {card field: value} typed by a person
    sha256: str = ""
    stored_file_id: int | None = None
    marks: dict = field(default_factory=dict)  # {how to pay, as printed: its keyed mark}
    known_marks: dict = field(default_factory=dict)  # {vendor id: the marks of its earlier papers}
    looks: list = field(default_factory=list)  # [(code, sentence)]: what the AI that read it had to say

    def value(self, name: str):
        found = getattr(self.facts, name)
        return None if found is None else found.value

    def sure(self, name: str) -> bool:
        return self.facts.sure.get(name, False) is True

    @cached_property
    def lines(self) -> list[str]:
        from app.edition.reading import words

        return [line for page in self.pages for line in words.lines(page)]

    @cached_property
    def amounts(self) -> list[tuple[str, set]]:
        """Each line with the amounts in it, a page's own way of writing them."""
        from app.edition.reading import words

        out = []
        for page in self.pages:
            texts = words.lines(page)
            style = words.Style(texts)
            out += [(t, {abs(v) for _, v in style.money(t)}) for t in texts]
        return out + [(text, set()) for page in self.pages for text in page.across]


# -- what is proposed ----------------------------------------------------------


def _step(path: str, body: dict) -> dict:
    return {"method": "POST", "template": path, "path": path, "query": [], "body": {k: v for k, v in body.items() if v is not None}}


def prepare(paper: Paper, suggest=None) -> tuple[list, str | None]:
    """(the steps, None), or (nothing, why a person has to say more). What is
    not known is left out, and the card asks for it: nothing is guessed but the
    account it was paid from, which the card then says is a guess.

    `suggest(db, vendor, accounts)` asks an AI for a category, when neither
    the person's rules nor their own entries have one."""
    kind = KINDS.get(paper.kind or paper.facts.kind)
    if kind is None:
        return [], NOT_A_BILL
    if came_back(paper):
        kind = "money_back"
    db = database.SessionLocal()
    try:
        if kind == "money_back" and paper.kind is None and _is_ours(db, paper):
            return [], OUR_REFUND
        name, total = paper.value("vendor"), paper.value("total")
        vendor, alike = who(db, name)
        if kind == "bill" and paid_already(paper) and paid_from(db, paper, vendor)[1] in ("card", "before"):
            kind = "expense"
        if vendor is None and not alike and (before := next(entered_for(db, paper), None)):  # a person put it right then, and is asked now
            vendor = db.query(Vendor).filter(Vendor.id == before, Vendor.is_active.is_(True)).first()
        steps, vendor_id, payee = [], vendor.id if vendor else None, None
        if kind == "money_back":  # nobody is made a vendor by giving money back
            return [_step(PATHS[kind], _back(db, paper, vendor))], None
        if vendor is None and name and not alike:
            payee = normalize_name(str(name))[:200]
            steps, vendor_id = [_step("/api/vendors", {"name": payee})], "$1.id"
        account = _category_for(db, paper, vendor, payee)
        if account is None and suggest is not None and name:
            account = _allowed(db, suggest(db, str(name), _spending(db)))
        on = paper.value("date")
        body = {"vendor_id": vendor_id, "date": on and on.isoformat()}
        number = paper.value("number")
        amount = f"{total:.2f}" if total is not None and total > 0 else None
        if kind == "expense":
            body |= {
                "amount": amount,
                "expense_account_id": account,
                "paid_from_account_id": paid_from(db, paper, vendor)[0],
                # not the reference: upstream takes that for a check number
                "memo": f"Receipt {number}" if number else None,
            }
        else:
            tax = paper.value("tax")
            taxed = f", {money_text(tax)} tax included" if tax else ""
            word = "Bill" if kind == "bill" else "Credit"
            line = {"account_id": account, "description": (f"{word} {number}" if number else word) + taxed}
            if kind == "vendor_credit":  # its lines take no amount
                line |= {"quantity": 1, "rate": amount}
                body["ref_number"] = number
            else:
                due = paper.value("due")
                line["amount"] = amount
                body["bill_number"] = number
                body["due_date"] = due.isoformat() if due and on and due >= on else None
                code = _foreign(db, paper) or ""
                body["currency"] = code if re.fullmatch("[A-Z]{3}", code) else None
            body["lines"] = [{k: v for k, v in line.items() if v is not None}]
        return [*steps, _step(PATHS[kind], body)], None
    finally:
        db.close()


def came_back(paper: Paper) -> bool:
    """Money that went back to the person's card or account. A credit memo is
    a promise instead: it waits until it is used on a bill."""
    if paper.kind or paper.facts.kind != "credit":
        return paper.kind == "refund"
    return not re.search(r"(?i)\bcredit\s*(memo|note|invoice)", " ".join(paper.lines))


def _is_ours(db, paper: Paper) -> bool:
    """Whether the company itself wrote it: money given back to a customer."""
    from app.edition.reading import fields
    from app.models.settings import DEFAULT_SETTINGS
    from app.services.settings_service import get_setting_raw

    us, name = str(get_setting_raw(db, "company_name") or "").strip(), paper.value("vendor")
    if us in ("", DEFAULT_SETTINGS["company_name"]):
        return False
    return fields.fits(us, str(name)) if name else any(fields.fits(us, line) for line in paper.lines[:5])


def _back(db, paper: Paper, vendor) -> dict:
    """The body of an entry for money that came back: on the card it was paid
    with, in the category of the purchase. A purchase that is not found leaves
    the category to a person."""
    name, total, on, number = (paper.value(k) for k in ("vendor", "total", "date", "number"))
    amount, before = abs(total) if total else None, bought(db, paper, vendor)
    return {
        "vendor_id": vendor.id if vendor else None, "payee": normalize_name(str(name))[:200] if name and not vendor else None,
        "date": on and on.isoformat(), "amount": f"{amount:.2f}" if amount else None,
        "category_account_id": next(iter(before.accounts)) if before and len(before.accounts) == 1 else None,
        "account_id": back_to(db, paper, vendor, before)[0], "description": f"Refund {number}" if number else None,
    }


def bought(db, paper: Paper, vendor) -> "checks.Purchase | None":
    """The purchase this money came back for, when it is in the books."""
    name, total = paper.value("vendor"), paper.value("total")
    return checks.purchase(db, [vendor.id] if vendor else [], vendor.name if vendor else name, paper.value("date"), abs(total) if total else None)


def back_to(db, paper: Paper, vendor, before) -> tuple[int | None, str | None]:
    """(the account the money came back to, how that is known): as paid_from()
    has it, and "purchase", the account that paid for it."""
    account, how = paid_from(db, paper, vendor)
    if how in (None, "history") and not _card_digits(paper) and before and before.source:
        return before.source, "purchase"
    return account, how


def paid_already(paper: Paper) -> bool:
    """A bill that says it is paid, with nothing left of it."""
    if paper.kind or paper.facts.kind != "bill" or paper.facts.sure.get("paid") is not False:
        return False
    return any(ZERO in found and re.search(r"(?i)\b(balance|amount|total) (is )?due\b", line) for line, found in paper.amounts)


def who(db, name) -> tuple[Vendor | None, list]:
    """(the vendor a printed name means, every vendor it could mean). None
    when there is none, or several and none has just that name."""
    if not name:
        return None, []
    rows = db.query(Vendor).filter(Vendor.is_active.is_(True)).order_by(Vendor.id).all()
    alike = [v for v in rows if similar_payees(str(name), v.name)]
    same = [v for v in alike if payee_words(v.name) == payee_words(str(name))]
    one = alike if len(alike) == 1 else same
    return (one[0] if len(one) == 1 else None), alike


def is_name_of(db, paper: Paper, vendor: Vendor) -> bool:
    """Whether the printed name is this vendor's own, or a person entered a
    paper with that name for them before. "Shell Beach Hotel" only begins
    like Shell."""
    return payee_words(str(paper.value("vendor") or "")) == payee_words(vendor.name) or vendor.id in entered_for(db, paper)


def entered_for(db, paper: Paper):
    """The vendors of the entries that stand and were made from other papers
    with this very name on them, the last one first."""
    printed = str(paper.value("vendor") or "")
    words, D = payee_words(printed), store.documents
    if not words:
        return
    part = max(re.findall(r"\w+", printed.casefold()), key=len)  # what a paper is searched by holds its printed name
    with store.read() as c:
        q = sa.select(D.c.facts, D.c.record_type, D.c.record_id).where(D.c.record_id.isnot(None), D.c.search.contains(part, autoescape=True), D.c.ref != paper.ref)
        rows = [] if c is None else c.execute(q.order_by(D.c.id.desc()).limit(200)).all()
    for row in rows:
        name = (json.loads(row.facts or "{}").get("facts") or {}).get("vendor")
        if name and payee_words(str(name[1])) == words and (vendor_id := _vendor_of(db, row.record_type, row.record_id)):
            yield vendor_id


def _vendor_of(db, kind: str, record_id: int) -> int | None:
    """Whom an entry is for, while it stands."""
    if kind == "expense":
        t = db.get(Transaction, record_id)
        return t.source_id if t is not None and t.id not in voided_transaction_ids(db, [t.id]) else None
    model, void = {"bill": (Bill, BillStatus.VOID), "vendor_credit": (VendorCredit, VendorCreditStatus.VOID)}.get(kind, (None, None))
    record = model and db.get(model, record_id)
    return record.vendor_id if record is not None and record.status != void else None


def named(db, name: str) -> int | None:
    """The one vendor with this very name, spelled as people spell it."""
    words = payee_words(name)
    same = [v.id for v in db.query(Vendor.id, Vendor.name).filter(Vendor.is_active.is_(True)) if words and payee_words(v.name) == words]
    return same[0] if len(same) == 1 else None


def _category_for(db, paper: Paper, vendor, payee) -> int | None:
    if vendor is not None and "vendor_id" not in paper.said and not is_name_of(db, paper, vendor):
        vendor, payee = None, str(paper.value("vendor"))  # whose it is, a person has to say first
    return category(db, vendor, payee, paper.value("total"))


def filled_in(db, steps: list, paper: Paper) -> list | None:
    """The same entry with what was not known when the paper was read: the
    category, and the account it was paid from. Papers of one new shop wait
    together, and the answer to the first counts for the others. What a person
    typed, or left empty, stays. None: nothing to add."""
    at = next((n for n, s in enumerate(steps) if s["template"] in PATHS.values()), None)
    if at is None:
        return None
    body, expense = steps[at]["body"] or {}, steps[at]["template"] == PATHS["expense"]
    if steps[at]["template"] == PATHS["money_back"]:
        vendor = db.get(Vendor, int(v)) if str(v := body.get("vendor_id")).isdigit() else who(db, body.get("payee"))[0]
        now = _back(db, paper, vendor)
        now["vendor_id"] = vendor.id if vendor is not None else None  # added since, with the purchase
        more = {k: now[k] for k in ("vendor_id", "category_account_id", "account_id") if now[k] and not body.get(k) and k not in paper.said}
        body = {k: v for k, v in body.items() if k != "payee" or "vendor_id" not in more}
        return [{**s, "body": body | more} if n == at else s for n, s in enumerate(steps)] if more else None
    new = next((s["body"].get("name") for s in steps if s["template"] == "/api/vendors"), None)
    vendor = db.get(Vendor, int(v)) if str(v := body.get("vendor_id")).isdigit() else None
    lines, more = body.get("lines") or [], {}
    if vendor or new:
        key, holder = ("expense_account_id", body) if expense else ("lines.0.account_id", lines[0] if len(lines) == 1 else None)
        if (expense and not lines or holder and not (holder.get("item_id") or holder.get("cost_code_id"))) and key not in paper.said:
            if not holder.get(key.split(".")[-1]) and (account := _category_for(db, paper, vendor, new)):
                more = {"expense_account_id": account} if expense else {"lines": [{**holder, "account_id": account}]}
    if expense and "paid_from_account_id" not in paper.said:
        source, how = paid_from(db, paper, vendor)
        # a guess of ours gives way to what the paper or the last entries say
        if source and source != body.get("paid_from_account_id") and (how or not body.get("paid_from_account_id")):
            more["paid_from_account_id"] = source
    return [{**s, "body": body | more} if n == at else s for n, s in enumerate(steps)] if more else None


def category(db, vendor, payee, amount) -> int | None:
    """What the person's own settings, rules and earlier entries say."""
    from app.services.bank_rules_engine import rule_for

    if vendor is not None and vendor.default_expense_account_id:
        return vendor.default_expense_account_id
    name = vendor.name if vendor is not None else payee
    if not name:
        return None
    rule = rule_for(db, name, -(amount or 0))
    if rule is not None and rule.account_id:
        return rule.account_id
    before = checks._earlier(db, vendor, name)
    every = set.intersection(*before) if before else set()
    return min(every or before[0]) if before else None


def _spending(db) -> list:
    kinds = (AccountType.EXPENSE, AccountType.COGS)
    return db.query(Account).filter(Account.is_active.is_(True), Account.account_type.in_(kinds)).order_by(Account.account_number, Account.id).all()


def _allowed(db, account_id) -> int | None:
    return account_id if isinstance(account_id, int) and account_id in {a.id for a in _spending(db)} else None


def paid_from(db, paper: Paper, vendor) -> tuple[int | None, str | None]:
    """(the account the money came from, how that is known):

    card      the paper's digits are the ones of this account on the Banking page
    digits    so are they, but the paper does not say that they are a card's
    same      two of the person's accounts end in these digits
    before    a person entered papers with these digits from this account
    history   nothing on the paper says otherwise, and every earlier entry does
    once, named, cash   the paper points to it, and a person still has to look
    None      a guess"""
    of_vendor = _sources(db, vendor.id, 3) if vendor is not None else []
    usual = of_vendor[0] if len(set(of_vendor)) == 1 else None
    if numbers := _card_digits(paper):
        rows = db.query(BankAccount.account_id, BankAccount.last_four).filter(BankAccount.last_four.in_(numbers), BankAccount.is_active.is_(True), BankAccount.account_id.isnot(None)).distinct().all()
        ours = {account for account, _ in rows}
        if len(ours) == 1:
            [account], its = ours, {four for _, four in rows}
            return account, "card" if its & _said_of_a_card(paper) and not _other_brand(db, paper, account) else "digits"
        if not ours and (seen := _paid_before(db, paper, numbers[0])):
            return seen
        if len({four for _, four in rows}) == 1:  # which of them it is, no digits can tell
            last = _paid_before(db, paper, rows[0][1])
            return next(a for a in (usual, last and last[0], min(ours)) if a in ours), "same"
    cash, card = _cash(paper), None if numbers else _card_named(db, paper)
    if card and card != usual:  # what is printed counts for more than a habit
        return card, "named"
    if cash and not numbers and not _brand(paper) and (box := _cash_box(db)):
        return box, "cash"
    if usual:
        return usual, None if numbers or cash else "history"
    usual = Counter(of_vendor or _sources(db, None, 20)).most_common(1)
    return (usual[0][0] if usual else None), None


def card_digits(paper: Paper | None) -> list[str]:
    """The same for a paper that may be gone, or was paid in another way."""
    return _card_digits(paper) if paper is not None and KINDS.get(paper.kind or paper.facts.kind) != "bill" else []


def _card_digits(paper: Paper) -> list[str]:
    """The last digits of the cards and accounts the paper names, the surest first."""
    from app.edition.reading import fields

    read = paper.value("account_last4")
    return list(dict.fromkeys([*([str(read)] if read else []), *(last for *_, last in fields.card_numbers(paper.lines))]))


def _said_of_a_card(paper: Paper) -> set[str]:
    """Those of the digits that the paper's own words call a card's. What an
    AI read and the words do not have is not among them."""
    from app.edition.reading import fields

    return {last for says, *_, last in fields.card_numbers(paper.lines) if says}


def _paid_before(db, paper: Paper, last4: str) -> tuple | None:
    """What people chose for other papers with these digits. A debit card has
    others than its account, and few write them down on the Banking page."""
    D, found = store.documents, []
    with store.read() as c:
        q = sa.select(D.c.facts, D.c.said, D.c.record_id).where(D.c.record_type == "expense", D.c.record_id.isnot(None), D.c.ref != paper.ref, D.c.facts.contains('"account_last4": ["', autoescape=True))
        rows = [] if c is None else c.execute(q.order_by(D.c.id.desc()).limit(300)).all()
    for row in rows:
        value = (json.loads(row.facts).get("facts") or {}).get("account_last4")
        if value and str(value[1]) == last4 and (account := _paid_by(db, row.record_id)):
            found.append((account, "paid_from_account_id" in json.loads(row.said or "{}")))
        if len(found) == 3:
            break
    if not found or len({account for account, _ in found}) > 1:
        return None
    return found[0][0], "before" if len(found) > 1 or found[0][1] else "once"


_BRANDS = {"Visa": r"\bvisa\b", "Mastercard": r"\bmaster ?card\b", "American Express": r"\bamex\b|\bamerican express\b", "Discover": r"\bdiscover\b"}
_ACCEPTS = re.compile(r"(?i)\baccept")  # "We accept Visa and Mastercard"


def _brand(paper: Paper) -> str | None:
    """The one kind of card the paper names, when it is no debit card: that one
    draws on the bank account, whatever name is on it."""
    lines = [line for line in paper.lines if not _ACCEPTS.search(line)]
    found = [name for name, words in _BRANDS.items() if any(re.search(words, line, re.I) for line in lines)]
    return found[0] if len(found) == 1 and not any(re.search(r"(?i)\bdebit\b", line) for line in lines) else None


def _other_brand(db, paper: Paper, account_id: int) -> str | None:
    """The card the paper names, when this account is by its name a card of
    another kind: then the digits are the same by chance."""
    brand, account = _brand(paper), db.get(Account, account_id)
    if brand is None or account is None or account.bank_kind != "credit_card":
        return None
    names = " ".join([account.name, *(name for (name,) in db.query(BankAccount.name).filter(BankAccount.account_id == account_id))])
    its = [one for one, words in _BRANDS.items() if re.search(words, names, re.I)]
    return brand if its and brand not in its else None


def _card_named(db, paper: Paper) -> int | None:
    """The person's one card with that name."""
    if not (brand := _brand(paper)):
        return None
    rows = db.query(BankAccount.name, Account.name, Account.id).join(Account, Account.id == BankAccount.account_id).filter(BankAccount.is_active.is_(True), Account.is_active.is_(True), Account.bank_kind == "credit_card").all()
    ours = {account for bank, name, account in rows if re.search(_BRANDS[brand], f"{bank} {name}", re.I)}
    return ours.pop() if len(ours) == 1 else None


_CASH_BOX = re.compile(r"(?i)\W*(?:petty cash|cash|cash (?:on hand|box|drawer|register)|till)(?: (?:fund|account))?\W*")


def _cash_box(db) -> int | None:
    """The one account that the person's cash is kept in, by its name."""
    rows = db.query(Account.id, Account.name).filter(Account.is_active.is_(True), Account.account_type == AccountType.ASSET).all()
    ours = [i for i, name in rows if _CASH_BOX.fullmatch(name)]
    return ours[0] if len(ours) == 1 else None


def _cash(paper: Paper) -> bool:
    return any(re.search(r"(?i)\bcash\b(?! *back)", line) and re.search(r"\d", line) for line in paper.lines)


def _paid_by(db, record_id: int) -> int | None:
    """The bank or card account an expense was paid from, while it stands."""
    t = db.get(Transaction, record_id)
    if t is None or t.id in voided_transaction_ids(db, [t.id]):
        return None
    return next((ln.account_id for ln in t.lines if ln.credit > 0 and ln.account.bank_kind), None)


def _sources(db, vendor_id: int | None, most: int) -> list[int]:
    """The bank or card account of each of the last expenses."""
    q = db.query(Transaction).filter(Transaction.source_type == "expense")
    if vendor_id is not None:
        q = q.filter(Transaction.source_id == vendor_id)
    rows = q.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(most * 3).all()
    void = voided_transaction_ids(db, [t.id for t in rows])
    paid = [next((ln.account_id for ln in t.lines if ln.credit > 0 and ln.account.bank_kind), None) for t in rows if t.id not in void]
    return [a for a in paid if a is not None][:most]


def _foreign(db, paper: Paper) -> str | None:
    """The currency of the paper when it is not the company's own; "another
    currency" when it names one and nobody could say which counts."""
    from app.services.currency import home_currency

    home, printed = home_currency(db), paper.facts.currency
    if printed == "USD" and home in _DOLLARS and not any(re.search(r"\bUSD\b|\bUS\$", line) for line in paper.lines):
        printed = home  # it was a plain "$"
    if printed and printed != home:
        return printed if re.fullmatch("[A-Z]{3}", printed) else "another currency"
    if printed:  # a reader that took any "$" for the company's own is not believed beside "$1,160.00 MXN"
        said = [_named(line) for line, found in paper.amounts if paper.value("total") in found]
        return "another currency" if any(names - {home} and home not in names for names in said) else None
    others = set().union(*map(_named, paper.lines)) - {home}
    return "another currency" if others or home not in _DOLLARS and any("$" in line for line in paper.lines) else None


def _named(line: str) -> set:
    """The currencies a line names. A plain "$" names none."""
    return {_SIGNS.get(m, m) for m in _CURRENCY.findall(line)}


_DOLLARS = {"USD", "CAD", "AUD", "NZD", "HKD", "SGD", "TWD", "MXN", "CLP", "COP", "ARS"}
_SIGNS = {"€": "EUR", "£": "GBP", "¥": "JPY", "A$": "AUD", "AU$": "AUD", "C$": "CAD", "CA$": "CAD", "NZ$": "NZD", "HK$": "HKD", "S$": "SGD", "MX$": "MXN", "R$": "BRL", "NT$": "TWD"}
_CURRENCY = re.compile(
    r"[€£¥]|(?<![A-Za-z])(?:AU?|CA?|NZ|HK|S|MX|R|NT)\$"
    r"|\b(?:USD|EUR|GBP|JPY|CAD|AUD|CHF|MXN|NZD|HKD|SGD|INR|CNY|SEK|NOK|DKK|PLN|CZK|HUF|BRL|ZAR|KRW|THB|TWD)\b"
)


# -- how it compares -----------------------------------------------------------


def compare(steps: list, paper: Paper | None) -> list:
    """The checks that need the paper, in the shape of checks.run()."""
    db = database.SessionLocal()
    try:
        look = _Compare(db, steps, paper)
        if look.kind in PATHS and paper is None:
            look.say("look", "no_paper", "The paper of this item could not be found, so the entry was not compared with it.")
        elif look.kind in PATHS:
            look.all()
        return look.found
    finally:
        db.close()


COMPLETES = "To complete the item of this paper, send one expense, bill, vendor credit or money back for it, with its new vendor if there is one."


BOUGHT = "The paper looks like something you bought."
# what a paper can have in place of a name: "PO Box 9, Reno NV"
_AN_ADDRESS = re.compile(r"(?i)\bp\.?\s?o\.?\s?box\b|^\s*\d+\s+\S+.*\b(?:st|street|ave|avenue|rd|road|blvd|dr|drive|ln|lane|way|hwy|highway|suite|ste)\b|\b[A-Z]{2}\s+\d{5}\b")


def _is_printed(paper: Paper, value) -> bool:
    """Whether these words stand on the paper, whatever stands between them."""
    from app.edition.names import words_of

    wanted, there = words_of(value), words_of(" ".join(paper.lines))
    return bool(wanted) and any(there[n : n + len(wanted)] == wanted for n in range(len(there) - len(wanted) + 1))


def contradicts(steps: list, paper: Paper) -> str | None:
    """Why these steps are not the entry of this paper, or None. What the app
    is sure to have read on it has to stand: only the rest is to be filled in."""
    kinds = [s["template"] for s in steps]
    if kinds[-1] not in PATHS.values() or kinds[:-1] not in ([], ["/api/vendors"]):
        return COMPLETES
    back = kinds[-1] == PATHS["money_back"]
    if back and not came_back(paper) and (paper.kind or paper.facts.kind) in ("receipt", "bill"):
        return f"{BOUGHT} This entry says the money came back to you."
    if kinds[-1] in (PATHS["expense"], PATHS["bill"]) and came_back(paper):
        return "The paper says that money came back. This entry says that it was spent."
    db = database.SessionLocal()
    try:
        look = _Compare(db, steps, paper)
        party, given = look.books.party(look.step), look.books.dated(look.step)
        name, printed, on, total, number = look.books.party_name(party), *(paper.value(k) for k in ("vendor", "date", "total", "number"))
        misread = _AN_ADDRESS.search(str(printed or "")) and name and _is_printed(paper, name)
        if name and printed and paper.sure("vendor") and not misread and not similar_payees(str(printed), name) and not (isinstance(party, Vendor) and party.id in entered_for(db, paper)):
            return f"The paper says {printed}, and this entry is for {name}."
        if given and on and paper.sure("date") and on != given:
            return f"The paper says {day(on)}. This entry says {day(given)}."
        amount = look.books.priced(look.step).total
        if amount and total is not None and paper.sure("total") and abs(total) != amount and not _foreign(db, paper):
            return f"The paper says {money_text(abs(total))}. This entry comes to {money_text(amount)}."
        own = str(look.body.get({"bill": "bill_number", "vendor_credit": "ref_number"}.get(look.kind, "")) or "").strip()
        if own and number and paper.sure("number") and checks.plain_number(str(number)) != checks.plain_number(own):
            return f"The number on the paper is {number}. This entry says {own}."
        return None
    finally:
        db.close()


class _Compare:
    def __init__(self, db, steps, paper):
        self.db, self.paper, self.found = db, paper, []
        self.books = cards.Books(db, steps)
        self.step = self.books.main
        self.kind = self.books.kind(self.step)
        self.body = self.step["body"] or {}

    def say(self, level, code, text, field=None, links=None):
        out = {"level": level, "code": code, "text": cards.one_stop(text)}
        if field:
            out["field"] = f"{self.step['position']}.{field}" if field.startswith("body.") else field
        if links:
            out["links"] = links
        self.found.append(out)

    def typed(self, key: str) -> bool:
        """Whether a person typed the value that is there now."""
        said = self.paper.said.get(key)
        return said is not None and str(said) == str(self.body.get(key))

    def all(self) -> None:
        self.missing()
        self.which_kind()
        self.vendor()
        self.about_a_new_vendor()
        self.amount()
        self.date()
        if self.kind == "bill":
            self.due()
        self.number()
        if self.kind == "expense":
            self.source()
            self.card_slip()
        elif self.kind == "money_back":
            self.back_where()
        else:
            self.made_out_to()
        if self.kind == "bill":
            self.names_a_bill()
        self.how_to_pay()
        self.pages()
        for code, text in self.paper.looks:
            self.say("look", code, text)
        self.turned()
        self.by_hand()

    def missing(self) -> None:
        """What nobody could read, asked for by its name."""
        alone = self.kind in ("expense", "money_back")  # its amount and category are its own, and not a line's
        line = "" if alone else "lines.0."
        account = {"expense": "expense_account_id", "money_back": "category_account_id"}.get(self.kind, "lines.0.account_id")
        wanted = {"vendor_id": "who it is from", "date": "the date", f"{line}{'rate' if self.kind == 'vendor_credit' else 'amount'}": "the total", account: "a category"}
        if self.kind == "expense":
            wanted["paid_from_account_id"] = "the account it was paid from"
            if isinstance(self.body.get("lines"), list):  # split by a person
                wanted = {k: v for k, v in wanted.items() if k not in ("amount", account)}
        if self.kind == "money_back":
            wanted["account_id"] = "the card or account it came back to"
        vendor = self.books.get(Vendor, self.body.get("vendor_id"))
        for key, words in wanted.items():
            holder = self.body
            for part in key.split(".")[:-1]:
                holder = holder[int(part)] if isinstance(holder, list) and holder else holder.get(part) if isinstance(holder, dict) else None
            value = holder.get(key.split(".")[-1]) if isinstance(holder, dict) else None
            if value not in (None, ""):
                continue
            if key == "vendor_id" and self.body.get("payee") or key.endswith("account_id") and "paid" not in key and self.kind != "money_back" and vendor is not None and vendor.default_expense_account_id:
                continue
            if key == "lines.0.account_id" and isinstance(holder, dict) and (holder.get("item_id") or holder.get("cost_code_id")):
                continue  # the item or the code has an account of its own
            if key.endswith("amount") and self.kind == "bill" and holder and holder.get("rate") not in (None, ""):
                continue
            if key == "vendor_id" and len(alike := who(self.db, self.paper.value("vendor"))[1]) > 1:
                self.say("stop", "needs", f"Several vendors could be meant: {', '.join(v.name for v in alike[:3])}. Choose one.", f"body.{key}")
            elif key == "category_account_id":
                self.say("stop", "needs", "Choose the category that the purchase was in. PraxeumBooks did not find it by itself.", f"body.{key}")
            elif key == "account_id" and (last4 := next(iter(_card_digits(self.paper)), None)):
                self.say("stop", "needs", f"The paper says a card or account ending {last4}. Choose which of your accounts that is.", f"body.{key}")
            elif key == "paid_from_account_id" and (last4 := next(iter(_card_digits(self.paper)), None)):
                self.say("stop", "needs", f"The paper says it was paid with a card or account ending {last4}. Choose which of your accounts that is.", f"body.{key}")
            else:
                self.say("stop", "needs", f"Choose {words}." if "account" in key else f"PraxeumBooks could not read {words}. Look at the paper and fill it in.", f"body.{key}")

    def which_kind(self) -> None:
        kind = "refund" if came_back(self.paper) else self.paper.kind or self.paper.facts.kind
        paid = self.kind == "bill" and self.paper.facts.sure.get("paid") is False
        if self.kind == "expense" and paid_already(self.paper):
            self.say("look", "paid", "This is a bill that says it is paid, so it is entered as paid. If you entered the bill before, press \"Not this\" and pay it on its own page.")
        elif KINDS.get(kind) != self.kind:
            text = f"{BOUGHT} This entry says {'the money came back to you' if self.kind == 'money_back' else 'the vendor owes you this'}." if kind in ("bill", "receipt") and self.kind in ("money_back", "vendor_credit") else {
                "bill": "The paper looks like a bill, which is paid later. This entry says it is paid.",
                "receipt": "The paper looks like a receipt, so it is paid. This entry says you still owe it.",
                "credit": "The paper looks like money that came back, and this entry says you spent it.",
                "refund": "The paper looks like money that came back to your card or account, and this entry says something else.",
            }.get(kind, "The paper does not look like a receipt or a bill.")
            self.say("look", "not_this_kind", text)
        elif not (self.paper.kind or self.paper.sure("kind") or paid or self.kind == "money_back"):  # what follows says why
            self.say("look", "not_this_kind", "PraxeumBooks is not sure whether this is a receipt that is paid, a bill to pay, or something else." + (" If it is paid, press \"Not this\", open the paper under Documents and say that it is a receipt." if self.kind == "bill" else ""))
        if self.kind not in ("vendor_credit", "money_back") and self.paper.kind and self.paper.facts.kind == "credit":
            self.say("look", "not_this_kind", "The paper looks like money that came back. Check that this money was really spent.")
        if paid:
            self.say("look", "paid", "The paper says that it is paid, all of it or a part. Check what you still owe.")
        if self.paper.facts.more_than_one or self.twice():
            button = "Each page is its own paper" if self.paper.count > 1 else "These are two papers"
            self.say("look", "several", f"There seems to be more than one receipt or bill on this paper. This enters one of them. Press \"{button}\" above the paper to get a card for each. A bill and the card slip that belongs to it are one.")

    def turned(self) -> None:
        """The last look at a paper that seems fine: whatever is said of
        refunds, old bills and the like, and is not known to be harmless."""
        from app.edition.reading import turned

        if self.kind not in _TURNED:  # money that came back is asked about anyway
            return
        vendor = self.paper.facts.vendor
        found = turned.asks(self.paper.amounts, self.paper.value("total"), self.kind, vendor.printed if vendor else "", self.paper.value("date"))
        said = " ".join(c["text"] for c in self.found)
        new = [f'"{q}"' for q in map(checks.quote, found) if q[:40] not in said][:3]
        if new:
            self.say("look", "turned", f"The paper says {' and '.join(new)}. {_TURNED[self.kind]}")

    def twice(self) -> bool:
        """Two receipts for the same amount in one photo: nothing but the
        second one's own lines says so."""
        printed, vendor = self.paper.value("total"), self.paper.facts.vendor
        subs = [line for line, found in self.paper.amounts if found and _SUBTOTAL.match(line)]
        # a list of bills by their numbers: they are in the books already, or come by themselves
        listed = [line for line, found in self.paper.amounts if found - {printed} and self.kind == "bill" and _ONLY_A_NUMBER.fullmatch(line)]
        if len(subs) > 1 or len(listed) > 1:
            return True
        if self.kind != "expense" or vendor is None:  # the slip to send back with a bill has both again
            return False
        heads = sum(" ".join(line.split()) == " ".join(vendor.printed.split()) for line in self.paper.lines)
        return heads > 1 and sum(printed in found and bool(re.match(r"(?i)\W*total\b", line)) for line, found in self.paper.amounts) > 1

    def vendor(self) -> None:
        printed = self.paper.value("vendor")
        party = self.books.party(self.step)
        name = self.books.party_name(party)
        if printed is None:
            self.say("look", "which_vendor", "No name could be read on the paper. Check who it is from.", "body.vendor_id")
            return
        if not name:
            return  # asked for already
        _, alike = who(self.db, printed)
        if not similar_payees(str(printed), name):
            before = isinstance(party, Vendor) and party.id in entered_for(self.db, self.paper)
            text = f"The paper says {printed}. You entered such a paper for {name} before. Is that your vendor {name}?" if before else f"The paper says {printed}, and this entry is for {name}."
            self.say("look", "which_vendor", text, "body.vendor_id")
        elif not isinstance(party, Vendor):
            self.say("look", "which_vendor", f"{name} is not one of your vendors.", "body.vendor_id")
        elif len(alike) > 1:
            others = " and ".join(v.name for v in alike[:3])
            self.say("look", "which_vendor", f"More than one vendor could be meant: {others}.", "body.vendor_id")
        elif not self.paper.sure("vendor"):
            self.say("look", "which_vendor", f"The name was hard to read. PraxeumBooks took it for {name}.", "body.vendor_id")
        elif party.id and not is_name_of(self.db, self.paper, party):
            self.say("look", "which_vendor", f"The paper says {printed}. Is that your vendor {name}?", "body.vendor_id")
        elif party.id:
            before = payee_words(str(printed)) != payee_words(name)
            self.say("ok", "which_vendor", f"You entered a paper from {printed} for {name} before." if before else f"{name} is the one vendor of yours that has the name on the paper.")

    def about_a_new_vendor(self) -> None:
        """An address, an email or a note that nobody can find on the paper:
        this is where a check would be mailed, and it can come from another
        paper's text."""
        step = next((s for s in self.books.steps if s["template"] == "/api/vendors" and s.get("state") != "applied"), None)
        if step is None or not self.paper.lines:
            return
        for key, value in (step["body"] or {}).items():
            text = " ".join(str(value or "").split())
            if key in ("name", "terms", "payment_term_id") or isinstance(value, bool) or not text or key.endswith("_id") and str(value).isdigit():
                continue
            if self.typed(key) or _is_printed(self.paper, text):
                continue
            label = (cards._LABELS.get(key) or key.replace("_", " ").capitalize()).replace(", second line", "")
            self.found.append({"level": "look", "code": "not_on_paper", "text": cards.one_stop(f"{label}: \"{checks.quote(text)}\" is not on the paper. Check where it is from."), "field": f"{step['position']}.body.{key}"})

    def amount(self) -> None:
        paper, facts = self.paper, self.paper.facts
        try:
            money = self.books.money(self.step)
        except Exception as exc:
            if cards.trouble(exc) is None:
                raise
            if (foreign := _foreign(self.db, paper)) and self.body.get("currency") != foreign:  # said now, and not only once the category is there
                self.say("look" if self.amount_field().removeprefix("body.") in self.paper.said else "stop", "paper_total", f"The paper is in {foreign}. Enter what it came to in your own currency.", self.amount_field())
            return  # the rest is said by missing(), or by the app's own refusal
        entry, printed = money.total, paper.value("total")
        if printed is not None and self.kind == "money_back":  # printed with a minus as often as without
            printed = abs(printed)
        said = f"${entry:,.2f}"
        foreign = _foreign(self.db, paper)
        if foreign and money.currency != foreign:
            text = f"The paper is in {foreign}. Enter what it came to in your own currency."
            self.say("look" if self.right_as_typed(entry) else "stop", "paper_total", text, self.amount_field())
            return
        if printed is None:
            self.say("look", "paper_total", f"PraxeumBooks could not tell which amount on the paper is the total. Compare {said} with it.", self.amount_field())
        elif printed != entry:
            text = f"The paper says {money_text(printed)}. This entry comes to {money_text(entry)}."
            self.say("look" if self.right_as_typed(entry) else "stop", "paper_total", text, self.amount_field())
        elif facts.sure.get("shown") is False:
            self.say("look", "not_shown", f"The page shows another amount than the file holds. Compare {said} with what you see on the paper.", self.amount_field())
        elif not self.printed(entry):
            self.say("look", "not_printed", f"{said} could not be found on the paper. Compare it yourself.", self.amount_field())
        elif facts.against:
            self.say("look", "not_printed", f"The paper says \"{checks.quote(facts.against)}\" under its total. Check that {said} is what was really paid.", self.amount_field())
        elif not paper.sure("total"):
            self.say("look", "not_printed", f"PraxeumBooks is not sure that {said} is the total. Compare it with the paper.", self.amount_field())
        elif other := self.another_total(entry):
            self.say("look", "paper_total", f"The paper also says \"{other}\". Check which amount is the one to enter.", self.amount_field())
        elif any(_LEFT_OPEN.match(line) for line in paper.lines):
            self.say("look", "paper_total", f"The paper has a place for a tip or a total with nothing that could be read in it. If something is written there by hand, the amount is not {said}.", self.amount_field())
        elif facts.adds is None:
            self.say("look", "paper_adds", f"Nothing on the paper adds up to {said}, so the total has no proof. Compare it yourself.", self.amount_field())
        if facts.adds is False:
            self.say("look", "paper_adds", f"The amounts on the paper do not add up to its total{f' of {money_text(printed)}' if printed is not None else ''}. Look at each of them.", self.amount_field())
        if not any(c["code"] in ("paper_total", "not_shown", "not_printed", "paper_adds") for c in self.found):
            self.say("ok", "paper_adds", f"The amounts on the paper add up to {said}, as in this entry.")

    def amount_field(self) -> str:
        if self.kind == "expense" and not self.body.get("lines") or self.kind == "money_back":
            return "body.amount"
        line = next(iter(self.body.get("lines") or [{}]), {})
        return "body.lines.0.amount" if "amount" in line else "body.lines.0.rate"

    def right_as_typed(self, entry) -> bool:
        """A person typed this very total, with the paper in front of them. The
        amount itself counts too: what the entry came to could not be worked
        out when they typed it before the category was chosen."""
        for typed in (self.paper.said.get("total"), self.paper.said.get(self.amount_field().removeprefix("body."))):
            try:
                if Decimal(str(typed)) == entry:
                    return True
            except InvalidOperation:
                pass
        return False

    def printed(self, amount) -> bool:
        from app.edition.reading import words

        return any(words.on_page(page, amount) for page in self.paper.pages)

    def another_total(self, entry) -> str | None:
        """A line that names a total and has an amount the facts do not know:
        an old balance, a tip written by hand, or a sentence that wants to be
        taken for the total."""
        known = {entry, *(abs(v) for n in ("subtotal", "tax", "tip", "total") if (v := self.paper.value(n)) is not None)}
        for line, found in self.paper.amounts:
            if found - known - {ZERO} and _A_TOTAL.search(line) and not _NO_TOTAL.search(line):
                return " ".join(line.split())[:60]
        return None

    def date(self) -> None:
        printed, given = self.paper.value("date"), self.books.dated(self.step)
        if given is None:
            return
        if printed is None:
            self.say("look", "paper_date", f"No date could be read on the paper. Compare {day(given)} with it.", "body.date")
        elif printed != given:
            self.say("look", "paper_date", f"The paper says {day(printed)}. This entry says {day(given)}.", "body.date")
        elif not self.paper.sure("date"):
            self.say("look", "paper_date", f"The date was hard to read. Compare {day(given)} with the paper.", "body.date")

    def due(self) -> None:
        """A bill without a day gets 30, and is then paid late."""
        printed, given = self.paper.value("due"), self.body.get("due_date")
        if self.paper.facts.more_than_one:
            return  # whose day it is nobody can tell
        entry = f"This entry says {day(given)}." if given else "This entry gives no day."
        if printed is not None and str(given) != printed.isoformat():
            self.say("look", "paper_due", f"The paper says it is due {day(printed)}. {entry}", "body.due_date")
        elif given and self.typed("due_date"):
            return
        elif printed is not None and not self.paper.sure("due"):
            self.say("look", "paper_due", f"The due date was hard to read. Compare {day(printed)} with the paper.", "body.due_date")
        elif printed is None and (line := next((x for x in self.paper.lines if any(_TERMS.match(c) or _DUE.search(c) and not _NOT_DUE.search(c) for c in x.split("   "))), None)):
            self.say("look", "paper_due", f"The paper says \"{checks.quote(line)}\", and PraxeumBooks could not tell the day. Check when it is due.", "body.due_date")

    def number(self) -> None:
        key = {"bill": "bill_number", "vendor_credit": "ref_number"}.get(self.kind)
        if key is None:
            return
        printed, given = self.paper.value("number"), str(self.body.get(key) or "").strip()
        same = checks.plain_number(str(printed or "")) == checks.plain_number(given)
        if self.kind == "vendor_credit" and not given:
            self.say("look", "no_number", "This credit has no number, so PraxeumBooks cannot tell whether it was entered before.", f"body.{key}")
        elif given and printed is not None and not same:
            self.say("look", "paper_number", f"The number on the paper is {printed}. This entry says {given}.", f"body.{key}")
        elif given and (printed is None or not self.paper.sure("number")):
            self.say("look", "paper_number", f"The number was hard to read. Compare {given} with the paper.", f"body.{key}")

    def names_a_bill(self) -> None:
        """A bill of the vendor's that is in the books, named on this one: it was corrected, or is in this one's sum."""
        party = self.books.party(self.step)
        if not isinstance(party, Vendor) or not party.id:
            return
        given = tuple(checks.plain_number(str(self.body.get("bill_number") or "")).split())
        rows = self.db.query(Bill).filter(Bill.vendor_id == party.id, Bill.status != BillStatus.VOID).order_by(Bill.id)
        bills = {parts: b for b in rows if checks.telling(parts := tuple(checks.plain_number(b.bill_number).split())) and parts != given}
        most = max(map(len, bills), default=0)
        for line in self.paper.lines if bills else ():
            parts = [(m, m[0].upper().lstrip("0") or "0") for m in _PARTS.finditer(line)]
            words = tuple(p for _, p in parts)
            own = {n + k for n in range(len(words)) if given and words[n : n + len(given)] == given for k in range(len(given))}
            for n, size in ((n, size) for n in range(len(words)) for size in range(1, min(most, len(words) - n) + 1)):
                bill = bills.get(words[n : n + size])
                if bill is None or own & set(range(n, n + size)) or not _names(line, parts[n][0].start(), parts[n + size - 1][0].end()):
                    continue
                if bill.status == BillStatus.PAID and re.search(r"(?i)\bpayments?\b|\breceived\b|\bthank", line):
                    continue  # "Last payment: HP-20390, thank you"
                text = f"The paper says \"{checks.quote(line).rstrip('.')}\". Bill {bill.bill_number} of {day(bill.date)}, {money_text(bill.total)}, is in your books already. Does this one take its place, or ask for it again?"
                self.say("look", "names_a_bill", text, links=[{"text": f"Bill {bill.bill_number}", "hash": f"#/bills/{bill.id}"}])
                return

    def made_out_to(self) -> None:
        """Mail in the wrong box, or a paper of an owner's other company."""
        from app.edition.reading import fields
        from app.models.settings import DEFAULT_SETTINGS
        from app.services.settings_service import get_setting_raw

        name = self.paper.value("to")
        ours = [str(get_setting_raw(self.db, key) or "").strip() for key in ("company_name", "display_name")]
        if not name or ours[0] in ("", DEFAULT_SETTINGS["company_name"]) or any(o and fields.fits(o, name) for o in ours):
            return
        D, models = store.documents, {"bill": Bill, "vendor_credit": VendorCredit}
        with store.read() as c:
            q = sa.select(D.c.facts, D.c.record_type, D.c.record_id).where(D.c.record_type.in_(models), D.c.ref != self.paper.ref, D.c.facts.contains('"to": [', autoescape=True))
            rows = [] if c is None else c.execute(q.order_by(D.c.id.desc()).limit(300)).all()
        for row in rows:
            to = (json.loads(row.facts).get("facts") or {}).get("to")
            record = to and payee_words(str(to[1])) == payee_words(name) and self.db.get(models[row.record_type], row.record_id)
            if record and record.status.value != "void":
                return  # a person said yes to that name before
        self.say("look", "made_out_to", f"The paper is made out to {checks.quote(name)}. Is it yours?")

    def source(self) -> None:
        chosen = self.books.get(Account, self.body.get("paid_from_account_id"))
        if chosen is None:
            return
        party, name, digits = self.books.party(self.step), self.books.name(chosen), _card_digits(self.paper)
        vendor = party if isinstance(party, Vendor) and party.id else None
        known, how = paid_from(self.db, self.paper, vendor)
        if how in ("card", "digits", "same"):  # of several numbers the one that is theirs
            theirs = {four for (four,) in self.db.query(BankAccount.last_four).filter(BankAccount.account_id == known, BankAccount.last_four.in_(digits))}
            digits.sort(key=lambda four: four not in theirs)
        last4 = digits[0] if digits else None
        two = len(digits) > 1 and how not in ("card", "digits", "same") and self.db.query(BankAccount.id).filter(BankAccount.last_four.in_(digits), BankAccount.is_active.is_(True)).count() > 1
        right, place = known == chosen.id, "body.paid_from_account_id"
        if how in ("card", "before") and right and (part := self.paid_in_part(last4)):
            self.say("look", "paid_from", f"The paper says \"{checks.quote(part)}\", which is not the whole total. Check how much of it was paid from {name}. What was paid in another way is an entry of its own.", place)
        elif how == "card" and right:
            self.say("ok", "paid_from", f"The paper says it was paid with the card or account ending {last4}, which is {name}.")
        elif self.typed("paid_from_account_id") and how != "card":
            self.say("ok", "paid_from", f"You chose {name}." + (f" The paper says a card or account ending {last4}." if last4 else ""))
        elif owed := next((line for line, found in self.paper.amounts if found and _ON_ACCOUNT.search(line)), None):
            self.say("look", "paid_from", f"The paper says \"{checks.quote(owed)}\". Then it is not paid from {name} yet, and the shop will send a bill for it.", place)
        elif how == "card":
            self.say("look", "paid_from", f"The paper says it was paid with the card or account ending {last4}. That is {self.books.name(self.db.get(Account, known))}, not {name}.", place)
        elif how == "digits":
            theirs = self.books.name(self.db.get(Account, known))
            other = _other_brand(self.db, self.paper, known)
            told = f"The paper says {other}, and its digits {last4} are the ones of {theirs}." if other else f"{theirs} ends in {last4}. That number is on the paper, but the paper does not say clearly that it is the card's." if any(last4 in line for line in self.paper.lines) else f"The AI read a card ending {last4}, which is {theirs}. PraxeumBooks could not find that number on the paper."
            self.say("look", "paid_from", f"{told} Check that it was paid from {name}.", place)
        elif how == "same":
            rows = self.db.query(Account).join(BankAccount, BankAccount.account_id == Account.id).filter(BankAccount.last_four == last4, BankAccount.is_active.is_(True)).order_by(Account.id).distinct()
            self.say("look", "paid_from", f"The paper says a card or account ending {last4}, and more than one of yours ends in that: {' and '.join(map(self.books.name, rows.limit(3)))}. Check which one paid.", place)
        elif two:
            self.say("look", "paid_from", f"The paper names more than one of your cards or accounts: ending {' and '.join(digits[:3])}. Check which one paid. {name} is a guess.", place)
        elif how == "before" and right:
            self.say("ok", "paid_from", f"Paid from {name}, as you chose before for the card or account ending {last4}.")
        elif how == "once" and right:
            self.say("look", "paid_from", f"The paper says a card or account ending {last4}. One such paper was entered from {name} before. Is that the one?", place)
        elif last4:
            self.say("look", "paid_from", f"The paper says it was paid with a card or account ending {last4}. PraxeumBooks does not know which of yours that is. {'' if right and how else f'{name} is a guess. '}Choose it, and the next paper with these digits will know.", place)
        elif how == "named":
            brand = _brand(self.paper)
            self.say("look", "paid_from", f"The paper says {brand}, and {name} is your one card with that name. Check that it is the one." if right else f"The paper says {brand}. Was this paid from {name}?", place)
        elif _cash(self.paper):
            self.say("look", "paid_from", f"The paper says cash. Was this paid from {name}?", place)
        elif how == "history" and right:
            self.say("ok", "paid_from", f"Paid from {name}, as in your last entries for {vendor.name}.")
        else:
            self.say("look", "paid_from", f"The paper does not say which account paid. {name} is a guess.", place)

    def back_where(self) -> None:
        """Which card or account the money came back to."""
        chosen = self.books.get(Account, self.body.get("account_id"))
        if chosen is None:
            return
        party, name, digits = self.books.party(self.step), self.books.name(chosen), _card_digits(self.paper)
        vendor = party if isinstance(party, Vendor) and party.id else None
        known, how = back_to(self.db, self.paper, vendor, bought(self.db, self.paper, vendor))
        right, place, last4 = known == chosen.id, "body.account_id", digits[0] if digits else None
        if self.typed("account_id"):
            self.say("ok", "paid_from", f"You chose {name}.")
        elif not digits and (store := next((line for line in self.paper.lines if _STORE_CREDIT.search(line)), None)):
            self.say("look", "paid_from", f"The paper says \"{checks.quote(store)}\". If the shop keeps the money for your next purchase, none came back to {name}: press \"Not this\".", place)
        elif how == "card" and right:
            self.say("ok", "paid_from", f"The paper says the card or account ending {last4}, which is {name}.")
        elif how == "before" and right:
            self.say("ok", "paid_from", f"Back to {name}, as you chose before for the card or account ending {last4}.")
        elif last4:
            that = f" That is {self.books.name(self.db.get(Account, known))}, not {name}." if how == "card" else ""
            self.say("look", "paid_from", f"The paper says a card or account ending {last4}.{that} Check that the money came back to {name}.", place)
        elif how == "purchase" and right:
            self.say("look", "paid_from", f"The paper does not say where the money went. The purchase was paid from {name}. Check that it came back there.", place)
        else:
            self.say("look", "paid_from", f"The paper does not say clearly which card or account the money came back to. Check that it was {name}.", place)

    def card_slip(self) -> None:
        """The bill of a restaurant and the slip of the card with the tip on
        it, each on a photo of its own: one payment, and two totals."""
        printed, total, on = self.paper.value("vendor"), self.paper.value("total"), self.paper.value("date")
        if None in (printed, total, on):
            return
        D, P = store.documents, store.proposals
        with store.read() as c:
            waits = sa.exists().where(P.c.document == D.c.ref, P.c.state.in_(store.OPEN))
            q = sa.select(D.c.ref, D.c.facts, D.c.record_id).where(D.c.dated == on.isoformat(), D.c.ref != self.paper.ref, D.c.state == "read", D.c.kind == "receipt", sa.or_(waits, D.c.record_type == "expense"))
            rows = [] if c is None else c.execute(q.order_by(D.c.id).limit(300)).all()
        for row in rows:
            facts = json.loads(row.facts or "{}").get("facts") or {}
            name, other, sub = (facts[k][1] if facts.get(k) else None for k in ("vendor", "total", "subtotal"))
            if not name or other is None or not similar_payees(str(printed), str(name)):
                continue
            other, mine = Decimal(str(other)), self.paper.value("subtotal")
            if other == total or not (sub is not None and Decimal(str(sub)) == total or mine == other):
                continue
            if row.record_id and _paid_by(self.db, row.record_id) is None:
                continue  # it was undone
            where = "in your books" if row.record_id else "in the Inbox"
            text = f"Another receipt of that day from {printed} is {where}, for {money_text(other)}. One of the two seems to be the bill and the other one its card slip, with the tip on it. Enter only the one with the amount that was paid."
            self.say("look", "card_slip", text, links=[{"text": "Look at the other one", "hash": f"#/documents/{row.ref}"}])
            return

    def paid_in_part(self, last4: str) -> str | None:
        """The line that says what this card paid, when that is not the total:
        the rest was a gift card, cash or another card."""
        from app.edition.reading import fields

        for line, found in self.paper.amounts:
            if found - {ZERO} and self.paper.value("total") not in found and any(says and last == last4 for says, *_, last in fields.card_numbers([line])):
                return line
        return None

    def how_to_pay(self) -> None:
        """The one thing a forged bill has to change is where the money goes."""
        party = self.books.party(self.step)
        if not self.paper.marks or not isinstance(party, Vendor):
            return
        if not party.id:
            return  # a new vendor is looked at anyway
        known = self.paper.known_marks.get(party.id)
        if known is None:
            self.say("look", "pay_details", f"This is the first paper from {party.name} here that says how to pay them. Check that you know these payment details.")
        elif new := [text for text, mark in self.paper.marks.items() if mark not in known]:
            # the whole number is on the paper beside it, and an AI connection reads this sentence
            digits = "" if "@" in new[0] or _PLACE.fullmatch(new[0]) else re.sub(r"\D", "", (_DIGITS.search(new[0]) or [""])[0])
            shown = f"a number ending {digits[-4:]}" if digits else new[0]
            text = f"The payment details differ from the earlier papers of {party.name} ({shown}). Call them on a number you already have, not one from this paper."
            if str(self.paper.said.get(CALLED)).lower() == "true":
                self.say("look", "pay_details", f"The payment details differ from the earlier papers of {party.name}. You said that they are right.", CALLED)
            else:
                self.say("stop", "pay_details", text, CALLED)
        else:
            self.say("ok", "pay_details", f"The payment details are the ones on earlier papers of {party.name}.")

    def pages(self) -> None:
        read = sum(bool(p.words) for p in self.paper.pages)
        if read < self.paper.count:
            what = "The words on this picture could not be read" if self.paper.count == 1 else f"{self.paper.count - read} of {self.paper.count} pages could not be read"
            self.say("look", "pages", f"{what}. Look at the paper.")
        most = max((int(n) for line in self.paper.lines for n in _OF_PAGES.findall(line)), default=0)
        if most > self.paper.count:
            self.say("look", "pages", f"The paper says that it has {most} pages, and this file has {self.paper.count}. Something may be missing.")
        if any(p.unseen for p in self.paper.pages):
            self.say("look", "hidden_text", "This file holds text that cannot be seen on the page. Compare every field with what you see.")

    def by_hand(self) -> None:
        """The very same file, attached to an entry before."""
        if not self.paper.sha256:
            return
        row = (
            self.db.query(Attachment.entity_type, Attachment.entity_id)
            .join(StoredFile, StoredFile.id == Attachment.stored_file_id)
            .filter(StoredFile.sha256 == self.paper.sha256, StoredFile.id != (self.paper.stored_file_id or 0), Attachment.employee_id.is_(None))
            .first()
        )
        if row is not None:
            page = {"bill": "bills", "expense": "expenses", "vendor_credit": "vendor-credits"}.get(row[0])
            links = [{"text": "Open it", "hash": f"#/{page}/{row[1]}"}] if page else None
            self.say("look", "attached", "This very file is attached to an entry in your books already. Is this the same one?", links=links)


_PARTS = re.compile(r"[^\W\d_]+|\d+")  # as checks.plain_number() takes a number apart


def _names(line: str, a: int, b: int) -> bool:
    """Whether what stands there can be a bill's number: not a piece of an amount, a date, a phone or an address."""
    before, here, after = line[:a], line[a:b], line[b:]
    if re.search(r"[$€£] ?$|\d[.,/-]$", before) or re.match(r"[.,/-]\d|%", after) or _NO_BILL_NUMBER.search(before):
        return False
    # a few digits alone are a street's, a quantity's or a part's, unless a word or the vendor's letters say what they are
    return not here.isdigit() or not after[:1].isalnum() and (len(here) > 5 or bool(_A_BILL_NUMBER.search(before)))


_NO_BILL_NUMBER = re.compile(r"(?i)(?:\b(?:account|acct|customer|cust|client|phone|tel|fax|p\.?o|purchase order|order|meter|policy|suite|ste|unit|box|zip|item|part|sku|check|cheque|license|permit|reg|id)\W*(?:no|number|num|nr|id)?|(?-i:, ?[A-Z]{2}))\W*$")
_A_BILL_NUMBER = re.compile(r"(?i)\b(?:invoices?|inv|bills?|replaces?|place of|lieu of|ignore|corrects?|not|number|no|ref|reference)\W*$|(?<![\w-])[A-Z]{1,4}[-/]?$")
_A_TOTAL = re.compile(r"(?i)\btotal|\b(amount|balance|sum) (is )?(due|owed|payable)|\bplease pay\b|\bpay this amount\b|\bbalance\b")
_LEFT_OPEN = re.compile(r"(?i)[\W_]*((?:(?!suggest)\w+ )?tip|gratuity|total|grand total)[\W_]*$")
_SUBTOTAL = re.compile(r"(?i)\W*sub\s*-?\s*total\b")
_ONLY_A_NUMBER = re.compile(r"(?i)\W*((invoice|inv|bill)\b\W*(no\b|number\b)?\W*)?[A-Z]{0,4}-?\d{4,}(,? \d\d?/\d\d?/\d{2,4})?\s+\$?[\d,]+\.\d\d")
_OF_PAGES = re.compile(r"(?i)\bpage \d{1,3} (?:of|/) (\d{1,3})\b")
_STORE_CREDIT = re.compile(r"(?i)\b(?:store|merchandise|shop) credit\b|\bgift ?card\b")
# what a word that turns the money round asks a person
_TURNED = {
    "expense": "Check that this money was really spent.",
    "bill": "Check that you owe this, and that no part of it is in your books already.",
    "vendor_credit": "If the money was paid back to you, or the credit is used already, there is none left to use on a bill.",
}
# on a slip from the counter: it comes with the shop's bill at the end of the month
_ON_ACCOUNT = re.compile(r"(?i)\b((in-?)?house|store|charge|trade|customer) (account|acct)\b|\bhouse charge\b|\bcharged? (on|to) (your |the )?(account|acct)\b(?!.{0,12}\bending)")
# when it is to be paid; a label over an amount says nothing of the day
_DUE = re.compile(
    r"(?i)\bdue\b(?! to\b)|\bpay by\b(?! (an? |your )?(check|cheque|card|ach|wire|mail|phone|bank|cash|credit|debit|zelle|paypal|venmo|online))"
    r"|\bpayable (on|within|upon|in(?! (us|u\.s\.|usd|euros?|eur|full)\b))\b"
)
# "Terms: Net 10 EOM"; what is taken by itself needs no day
_TERMS = re.compile(r"(?i)\W*(payment )?terms\b(?! (of|and|&|apply|on|are|begin)\b)(?!.*\bauto(matic)?\W?(pay|debit))")
_NOT_DUE = re.compile(r"(?i)\b(total|amount|balance|payment|now|sum|tax|charges|change) due\b\W*((usd|eur|gbp|cad|aud)\b\W*)?(\d|$)|\bpast due\b|\bover ?due\b|\blate\b|\bafter\b|\bif\b")
_NO_TOTAL = re.compile(r"(?i)\bsav(ed|ings?)\b|\bpoints?\b|\bitems?\b|\bhours?\b|\btax\b|\brewards?\b|\bdiscounts?\b|\bchange\b")


# -- how to pay, as printed ----------------------------------------------------

_BANK = re.compile(r"(?i)\b(routing|aba|ach|wire|iban|swift|bic|sort code|bank transfer|direct deposit)\b")
_NUMBERED = re.compile(r"(?i)\b(routing|aba|ach|iban|swift|bic|sort code|account|acct)\b")
_LONG = re.compile(r"(?<![\w*])[A-Z]{0,4}\d(?:[ -]?[A-Z0-9]){5,33}(?!\w)")
_DIGITS = re.compile(r"\d(?:[ .()-]*\d){5,}")
_WALLET = re.compile(r"(?i)\b(zelle|paypal|venmo|cash ?app)\b.*?([\w.+-]+@[\w-]+\.[\w.-]+|[@$][\w-]{2,}|paypal\.me/[\w-]+|\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4})")
_TO = re.compile(r"(?i)\b(remit(tance)?( (payment|address))?( to)?|mail (your )?(payment|checks?) to|(checks?|payments?) (is |are )?payable to|pay to)\b")
_PLACE = re.compile(r"(?i)\bp\.? ?o\.? ?box \d+\b|\b[A-Z]{2}\s+\d{5}(-\d{4})?\b")


def payment_details(pages: list[Page]) -> list[str]:
    """Bank numbers, wallets and the address a payment is mailed to. Only
    what stands beside or under a word that says so: an invoice number in the
    next column or the buyer's own address is no payment detail."""
    from app.edition.reading import words

    found = []
    for page in pages:
        rows = words.rows(page)
        # a cell is a line of an address, not a book: some patterns below take the square of its length
        cells = [[(row.text[a : min(b, a + 200)], *row.box(a, b)[::2]) for a, b in row.cells] for row in rows]
        for n, row in enumerate(cells):
            bank = any(_BANK.search(rows[m].text) for m in range(max(0, n - 3), min(len(rows), n + 4)))
            for i, (text, left, right) in enumerate(row):
                if bank and (label := _NUMBERED.search(text)):
                    # beside the label in its own cell, else in the next one
                    for place in (text[label.end(1) :], *(c[0] for c in row[i + 1 : i + 2])):
                        if long := _LONG.findall(place.upper()):
                            found += long
                            break
                if wallet := _WALLET.search(text):
                    found.append(f"{wallet[1]} {wallet[2]}")
                if to := _TO.search(text):
                    under = [c[0] for below in cells[n + 1 : n + 6] for c in below if c[1] < right and c[2] > left]
                    found += [m[0] for one in (text[to.end() :], *(c[0] for c in row[i + 1 : i + 2]), *under) for m in _PLACE.finditer(one)]
    return list(dict.fromkeys(" ".join(f.split()) for f in found))[:20]


def mark(key: str, detail: str) -> str:
    plain = re.sub(r"[^A-Z0-9@$]", "", detail.upper())
    return hmac.new(key.encode(), plain.encode(), hashlib.sha256).hexdigest()[:32]


def total_of(steps: list) -> str:
    """What the entry comes to, in the currency of its document."""
    db = database.SessionLocal()
    try:
        books = cards.Books(db, steps)
        return f"{books.priced(books.main).total:.2f}"
    finally:
        db.close()


# -- what only a person can say about a paper ----------------------------------


def extra_fields(steps: list, found: list) -> list:
    """Fields of the card that are not part of the entry."""
    out = []
    if any(s["template"] == "/api/vendors" and s.get("state") != "applied" for s in steps):
        out.append({"key": KNOWN_VENDOR, "label": checks.HAVE_ALREADY, "type": "vendor", "value": None, "required": False})
    elif all(s.get("state") != "applied" for s in steps) and any(c["code"] in ("needs", "which_vendor") and c["level"] != "ok" and str(c.get("field")).endswith(".body.vendor_id") for c in found):
        out.append({"key": NEW_VENDOR, "label": "Or a new vendor: name", "type": "text", "value": None, "required": False})
    if any(c.get("field") == CALLED for c in found):
        said = not any(c["level"] == "stop" and c.get("field") == CALLED for c in found)
        out.append({"key": CALLED, "label": "I called them, and these payment details are right", "type": "yesno", "value": said, "required": False})
    return out


def with_known_vendor(steps: list, vendor_id: int) -> list:
    """The same entry for a vendor that is there, without the new one."""
    if not str(vendor_id).isdigit():
        raise cards.BadField("Choose the vendor from the list.")
    new = next((n for n, s in enumerate(steps, 1) if s["template"] == "/api/vendors"), 0)
    return _moved([s for s in steps if s["template"] != "/api/vendors"], lambda n: None if n == new else n - (n > new > 0), int(vendor_id))


def with_new_vendor(steps: list, name: str) -> list:
    """The same entry for a vendor who is added first: with_known_vendor the
    other way round."""
    name = " ".join(str(name).split())
    if not name or len(name) > 200:
        raise cards.BadField("Type the new vendor's name, in 200 letters at most.")
    main = next((n for n, s in enumerate(steps) if s["template"] in PATHS.values()), None)
    if main is None or any(s["template"] == "/api/vendors" or s.get("state") == "applied" for s in steps):
        raise cards.BadField("A new vendor cannot be added to this item.")
    later = _moved(steps, lambda n: n + 1)
    later[main]["body"] = {k: v for k, v in later[main]["body"].items() if k != "payee"} | {"vendor_id": "$1.id"}
    return [{**_step("/api/vendors", {"name": name}), "state": "waiting", "position": 1}, *({**s, "position": n} for n, s in enumerate(later, 2))]


def _moved(steps: list, to, vendor_id: int | None = None) -> list:
    """The steps in their new places, and what they name of each other too."""
    from app.edition.proposals import _with_refs

    def look_up(m):
        n = to(int(m[1]))
        return vendor_id if n is None else f"${n}.{m[2]}"

    return [{**_with_refs(s, look_up), "position": n} for n, s in enumerate(steps, 1)]
