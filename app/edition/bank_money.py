"""Money that came in at the bank and is at no invoice yet.

Three parts ask here: the payment reminders (is the money of somebody who is
late on the bank page already?), the Inbox ("Money from customers") and Month
end (a customer's payment that was entered as income). Everything is read
anew from the bank's lines, the statements and payment cards in the Inbox and
the open invoices. Nothing here writes: a payment is made by a card a person
says yes to.

What a bank writes about a payment is somebody else's text. It offers a card
only together with an amount that fits exactly one invoice, or all the open
ones of one customer, to the cent. In doubt it is a question.
"""

import json
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from itertools import combinations

import sqlalchemy as sa

from app import database
from app.edition import names, store
from app.edition.cards import day, money_text
from app.models.accounts import Account
from app.models.banking import BankAccount, BankTransaction
from app.models.contacts import Customer
from app.models.invoices import INVOICE_OPEN, Invoice, InvoiceStatus
from app.models.payments import Payment
from app.models.transactions import Transaction, TransactionLine

log = logging.getLogger("praxeumbooks.edition")

NEAR = 5  # days the app's own matching looks to either side of a line
BACK = 30  # days a payment entered by hand may lie away from its line
EARLY = 45  # days before an invoice's date that its money may have come: the date may be a later one than was agreed
_EARLY = timedelta(days=EARLY)
SHOWN = 5  # questions in one list; the bank page has the others
WORDS = 90  # characters of the bank's own text
ORIGIN = "bank"
GONE = "This line of your bank is not waiting any more, or its invoice is not open. Look at the Inbox again."

B, A, G, _L, _T = BankTransaction, BankAccount, Account, TransactionLine, Transaction

# Words that say what a business does, and so tell Miller Supply from Miller &
# Sons; without those that stand in the bank's text for the payment itself.
_TRADES = names.PLAIN - frozenset(
    "and or of for the a an in on to by from with und y et de la le el inc incorporated corp corporation co company ltd limited llc llp lp pllc plc gmbh ag sa bv pty "
    "bank credit mobile phone internet wireless transfer national american america us usa new first one customer client vendor supplier "
    "bill bills invoice invoices payment payments check cash card expense receipt order orders item items work job project rent tax taxes payroll".split()
)
# Money that comes back is no payment of an invoice.
_BACK = frozenset("refund refunds return returned returns reversal reversed chargeback rebate interest dividend loan payroll".split())
# A number behind one of these is a check's, a card's or the bank's own.
_OTHER_NUMBER = frozenset(
    "check checks chk ck cheque chq card crd visa mastercard mc amex discover acct account auth authorization trace ending id seq sequence store terminal term batch conf confirmation routing aba phone tel zip xxxx".split()
)
_LEADS = frozenset("inv invoice invoices bill no nr num number ref reference for payment pmt".split())
_NUMBERED = re.compile(r"\b(?:inv|invoices?)\b[\W_]*(?:(?:no|nr|num|number)\b[\W_]*)?([a-z]{0,4}[\W_]?\d[\w-]*)")


@dataclass
class Line:
    """One line of the bank, or of a statement that waits in the Inbox."""

    id: int | None
    on: date | None
    amount: Decimal
    text: str  # the bank's own words
    bank: str = ""
    account_id: int | None = None  # the bank's account in the books
    usable: bool = True  # a payment can be entered into that account
    check: str | None = None
    customer_id: int | None = None  # whom a person chose on the bank page
    ref: str | None = None  # the statement
    denied: frozenset = frozenset()  # invoices a person said it does not pay
    entry: int | None = None  # what was made of it
    account: str = ""  # the category of that
    seq: tuple = ()  # its words

    def __post_init__(self):
        self.seq = names.words_of(self.text)


@dataclass
class Bill:
    """An open invoice, as much of it as is asked for here."""

    id: int
    number: str
    customer_id: int
    balance: Decimal
    on: date
    due: date
    home: bool = True


@dataclass
class Option:
    """What one payment can be for: an invoice, or all of one customer's."""

    bills: list
    payers: set = field(default_factory=set)
    stripe: bool = False  # Stripe collects it: it is one more it could be, and no card is made

    @property
    def ids(self) -> frozenset:
        return frozenset(b.id for b in self.bills)


@dataclass
class Asked:
    text: str  # the question, for a person
    short: str  # the same inside a sentence of upstream's
    hash: str  # where to look


def _cents(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _text(*parts) -> str:
    """The bank's words, once each: many banks repeat the name in the text."""
    out = ""
    for part in (" ".join("".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in str(p or "")).split()) for p in parts):
        if part and part.casefold() not in out.casefold():
            out = part if out.casefold() in part.casefold() else f"{out} {part}"
    return out


def _quoted(text: str) -> str:
    return text if len(text) <= WORDS else f"{text[:WORDS].rstrip()}…"


def bank_page(account_id: int | None) -> str:
    return f"#/banking/{account_id}" if account_id else "#/banking"


# -- what the bank brought -----------------------------------------------------


def _lines(db, *where, since: date | None = None) -> list[Line]:
    """Money that came in: not on a card, where it is a payment of its bill or
    something given back."""
    q = (
        sa.select(B.id, B.date, B.amount, B.payee, B.description, B.check_number, B.pick_customer_id, B.transaction_id, A.name, A.account_id, A.is_active, G.bank_kind)
        .join(A, A.id == B.bank_account_id).outerjoin(G, G.id == A.account_id)
        .where(B.amount > 0, sa.func.coalesce(G.bank_kind, "bank") != "credit_card", *where).order_by(B.date, B.id)
    )  # fmt: skip
    if since is not None:
        q = q.where(B.date >= since)
    return [
        Line(r.id, r.date, _cents(r.amount), _text(r.payee, r.description), r.name, r.account_id, bool(r.bank_kind) and r.is_active is not False,
             r.check_number, r.pick_customer_id, entry=r.transaction_id)
        for r in db.execute(q)
    ]  # fmt: skip


def as_income(db, *where) -> list[Line]:
    """Lines a new entry was made from, with a category and no customer's
    account: where a payment ends that a bank rule took for a sale."""
    rows = {ln.entry: ln for ln in _lines(db, B.match_status == "added", B.transaction_id.isnot(None), *where)}
    out = []
    # whom a person chose while they added it is on the entry, and gone from the line
    for start in range(0, len(ids := sorted(rows)), 500):
        q = sa.select(_L.transaction_id, _L.customer_id).where(_L.transaction_id.in_(ids[start : start + 500]), _L.customer_id.isnot(None))
        for entry, customer in db.execute(q):
            rows[entry].customer_id = customer
    for start in range(0, len(ids := sorted(rows)), 500):
        q = (
            sa.select(_L.transaction_id, G.name, G.account_type, G.bank_kind, G.detail_type)
            .join(_T, _T.id == _L.transaction_id).join(G, G.id == _L.account_id)
            .where(_L.transaction_id.in_(ids[start : start + 500]), _T.source_type == "bank_entry", _L.credit > 0, G.bank_kind.is_(None)).order_by(_L.id)
        )  # fmt: skip
        for r in db.execute(q):
            if str(getattr(r.detail_type, "value", r.detail_type) or "") == "accounts_receivable" or rows[r.transaction_id].account:
                continue
            rows[r.transaction_id].account = r.name
            out.append(rows[r.transaction_id])
    return sorted(out, key=lambda ln: (ln.on, ln.id))


def _on_statements(db) -> list[Line]:
    """Money coming in on a statement nobody has said yes to: the lines that
    are not on the bank page or in the books already."""
    from app.edition import statements

    t, P, out = statements.table.c, store.proposals.c, []
    with store.read() as c:
        if c is None:
            return []
        rows = c.execute(sa.select(t.ref, t.data, t.bank_account_id).join(store.proposals, P.ref == t.ref).where(P.state.in_(store.OPEN))).all()
    for row in rows:
        try:
            data = json.loads(row.data)
            bank = db.get(BankAccount, row.bank_account_id) if row.bank_account_id else None
            card = bank.account.bank_kind == "credit_card" if bank is not None and bank.account is not None else bool(data["account"]["card"])
            if card:
                continue
            for ln in statements._account(data, card).lines:
                fate, said = data["fates"].get(str(ln.n), {}), data["words"].get(str(ln.n), {})
                if (ln.amount or 0) > 0 and fate.get("fate") != "there":
                    not_ = frozenset(int(x[1:]) for x in said.get("not", ()) if re.fullmatch(r"i\d+", x))
                    out.append(Line(None, ln.date, _cents(ln.amount), _text(ln.payee, ln.words), ref=row.ref, denied=not_))
        except (KeyError, TypeError, ValueError, AttributeError):
            log.exception("Statement %s could not be looked through for customers' money", row.ref)
    return out


@dataclass
class Card:
    """A payment that waits in the Inbox for a yes."""

    ref: str
    amount: Decimal
    customer_id: int | None
    invoices: set
    subject: str | None


def _payment_cards() -> list[Card]:
    P, S = store.proposals.c, store.steps.c
    with store.read() as c:
        if c is None:
            return []
        q = sa.select(P.ref, P.subject, S.body).join(store.steps, S.proposal_id == P.id)
        rows = c.execute(q.where(P.state.in_(store.OPEN), S.template == "/api/payments", S.state.notin_(("applied", "undone")))).all()
    out = []
    for r in rows:
        body = json.loads(r.body or "null") or {}
        who = str(body.get("customer_id"))
        ids = {int(a["invoice_id"]) for a in body.get("allocations") or () if str(a.get("invoice_id")).isdigit()}
        try:
            out.append(Card(r.ref, _cents(body.get("amount")), int(who) if who.isdigit() else None, ids, r.subject))
        except ArithmeticError:
            continue  # its own check says what is wrong with the amount
    return out


# -- whose it is ---------------------------------------------------------------


def _must(name) -> frozenset:
    """The words of a name that all have to stand in the bank's text. Empty
    for one that says nobody, such as a customer called "Cash"."""
    own = names.telling(name) or names._all_of(name)
    if not own or all(w.isdigit() for w in own) or not names.telling(name) and len(set(own)) < 2:
        return frozenset()
    return frozenset(own)


class People:
    """The customers, and which of them a text of the bank's names."""

    def __init__(self, db):
        C = Customer
        self.all = {r.id: r for r in db.execute(sa.select(C.id, C.name, C.company, C.is_active, C.parent_customer_id, C.bill_with_parent))}
        self._by_word, self._like = defaultdict(list), defaultdict(list)
        self._called = {}
        for r in self.all.values():
            for name in filter(None, (r.name, r.company)):
                every = frozenset(names.words_of(name))
                if must := _must(name):
                    self._by_word[min(must)].append((r.id, must, every))
                for word in must:
                    self._like[word].append((r.id, every))
            self._called[r.id] = frozenset(w for n in (r.name, r.company) for w in names.words_of(n))
        self._own = frozenset()  # our own name, and the bank's, say nothing of who paid
        for r in db.execute(sa.select(A.name, A.bank_name)):
            self._own |= set(names.words_of(r.name)) | set(names.words_of(r.bank_name))
        from app.services.settings_service import get_setting_raw

        self._own |= set(names.words_of(get_setting_raw(db, "company_name")))

    def name(self, i: int) -> str:
        return self.all[i].name if i in self.all else "a customer"

    def somebody_else(self, called: str, these: set) -> bool:
        """Whether this is the very name of another customer than these."""
        same = {i for i, r in self.all.items() if r.name == called}
        return bool(same) and not same & these

    def parent(self, i: int) -> int | None:
        """Who is billed for this one."""
        r = self.all.get(i)
        return r.parent_customer_id if r is not None and r.bill_with_parent and r.parent_customer_id in self.all else None

    def payers(self, i: int) -> set:
        return {i} | ({p} if (p := self.parent(i)) else set())

    def _said(self, line: Line) -> set:
        from app.edition.statements import _BANK_WORDS, _WAYS

        return set(names.words_of(_BANK_WORDS.sub(" ", _WAYS.sub(" ", line.text.lower())))) - self._own

    def named(self, line: Line) -> dict:
        """{customer id: how many words of the name stand there}, of those
        whose name stands there with every word that tells who it is."""
        said, out = self._said(line), {}
        for word in said:
            for i, must, every in self._by_word.get(word, ()):
                if must <= said:
                    out[i] = max(out.get(i, 0), len(every & said))
        return out

    def like(self, line: Line) -> dict:
        """The same of everybody with one such word: "QUARRY" can be Quarry
        Stone as well as Quarry Tools."""
        said, out = self._said(line), {}
        for word in said:
            for i, every in self._like.get(word, ()):
                out[i] = max(out.get(i, 0), len(every & said))
        return out

    def another_trade(self, line: Line, i: int) -> bool:
        """ "MILLER SUPPLY" is not Miller & Sons."""
        called = self._called.get(i, frozenset())
        at = [n for n, w in enumerate(line.seq) if w in called]
        after = line.seq[at[-1] + 1 : at[-1] + 2] if at else ()
        return any(w in _TRADES for w in after)


def _has_number(line: Line, number: str) -> bool:
    """Whether the text says this invoice's number, and not a check's, a
    card's or a trace number that is the same."""
    own = names.words_of(number)
    joined = "".join(own)
    if not joined or not any(ch.isdigit() for ch in joined):
        return False
    bare = joined.isdigit()
    if bare and re.search(rf"[*•#x.]{{2,}}\s*{joined}\b", line.text.lower()):
        return False
    plain = other = False
    for n, word in enumerate(line.seq):
        if bare and re.fullmatch(rf"(?:inv|invoice)0*{joined}", word):
            return True
        if line.seq[n : n + len(own)] != own and word != joined:
            continue
        before = line.seq[n - 1] if n else ""
        if not bare or before in _LEADS:
            return True
        plain |= len(joined) > 4 or len(joined) == 4 and joined[:2] not in ("19", "20")  # that is a year
        other |= before in _OTHER_NUMBER
    return plain and not other


def _other_invoice(line: Line, bills: list) -> bool:
    """The text says an invoice, and it is none of these."""
    said = [re.sub(r"\D", "", m[1]).lstrip("0") for m in _NUMBERED.finditer(line.text.lower())]
    ours = {re.sub(r"\D", "", b.number).lstrip("0") for b in bills}
    return bool(said) and not ours & set(said)


def _sums_of(values) -> set:
    """Everything some of them come to together; of many, all of them only."""
    if len(values) > 12:
        return {sum(values)}
    out = {Decimal(0)}
    for value in values:
        out |= {value + total for total in out}
    return out - {Decimal(0)}


class Owed:
    """What is owed to vendors, and which of it money that went out can be
    for: one bill, some of them together, or a part."""

    def __init__(self, db):
        from app.models.bills import Bill as VendorBill, BillStatus
        from app.models.contacts import Vendor

        self.bills = defaultdict(list)
        q = db.query(VendorBill).filter(VendorBill.status.in_((BillStatus.UNPAID, BillStatus.PARTIAL)), VendorBill.balance_due > 0)
        for bill in q.order_by(VendorBill.due_date, VendorBill.id):
            self.bills[bill.vendor_id].append(bill)
        self.called = {v.id: [n for n in (v.name, v.company) if n] for v in db.query(Vendor.id, Vendor.name, Vendor.company).filter(Vendor.id.in_(self.bills))} if self.bills else {}
        # a shop with an account of ours is also paid at the counter: a smaller amount there is a purchase
        since = date.today() - timedelta(days=365)
        self.counter = {i for (i,) in db.query(_T.vendor_id).filter(_T.source_type == "expense", _T.vendor_id.in_(self.bills), _T.date >= since)} if self.bills else set()

    def of(self, text: str, amount: Decimal, vendor_id: int | None = None) -> tuple | None:
        """(the vendor's id, their name, what is owed, the bill of just this
        amount) where this may pay something of theirs."""
        said = names.said_words(text)
        for i, bills in self.bills.items():
            if i != vendor_id and not any(names.names_it(said, n) for n in self.called.get(i, ())):
                continue
            each = [_cents(b.balance_due) for b in bills]
            if amount in _sums_of(each) or sum(each) / 5 <= amount < sum(each) and i not in self.counter:  # a few dollars are more likely something else
                return i, self.called[i][0], sum(each), next((b for b in bills if _cents(b.balance_due) == amount), None)
        return None


class Waiting:
    """All of it, as it is at this moment."""

    def __init__(self, db, income_from: date | None = None):
        """`income_from`: look through the income from this day on, whether
        anybody owes something or not (Month end)."""
        self.db, self.people, self.income_from = db, People(db), income_from
        from app.services.currency import home_currency

        home = home_currency(db)
        q = sa.select(Invoice.id, Invoice.invoice_number, Invoice.customer_id, Invoice.balance_due, Invoice.date, Invoice.due_date, Invoice.currency)
        q = q.where(Invoice.status.in_(INVOICE_OPEN), Invoice.balance_due > 0, Invoice.is_sales_receipt.is_(False)).order_by(Invoice.due_date, Invoice.id)
        self.bills = {
            r.id: Bill(r.id, str(r.invoice_number or ""), r.customer_id, _cents(r.balance_due), r.date, r.due_date or r.date, (r.currency or home) == home)
            for r in db.execute(q)
        }  # fmt: skip
        self.of: dict = defaultdict(list)  # customer id -> their open ones, and those they are billed for
        for bill in self.bills.values():
            for i in self.people.payers(bill.customer_id):
                self.of[i].append(bill)
        since = min((b.on for b in self.bills.values()), default=date.max) - timedelta(days=EARLY) if self.bills else None
        self.lines = _lines(db, B.match_status == "unmatched", since=since) if self.bills else []
        _of_their_rules(db, self.lines)

    @cached_property
    def statements(self) -> list[Line]:
        return _on_statements(self.db) if self.bills else []

    @cached_property
    def cards(self) -> list[Card]:
        return _payment_cards() if self.bills else []

    @cached_property
    def income(self) -> list[Line]:
        since = [self.income_from] if self.income_from else []
        since += [min(b.on for b in self.bills.values()) - _EARLY] if self.bills else []
        if not since:
            return []
        first = min(since)
        return as_income(self.db, B.date >= first)

    @cached_property
    def _named(self) -> dict:
        return {id(ln): self.people.named(ln) for ln in (*self.lines, *self.statements, *self.income)}

    @cached_property
    def _found_by(self) -> tuple[dict, dict]:
        """The lines by their amount, and by whom they name."""
        amounts, people = defaultdict(list), defaultdict(list)
        for ln in (*self.lines, *self.statements, *self.income):
            amounts[ln.amount].append(ln)
            for i in {*self._named[id(ln)], ln.customer_id} - {None}:
                people[i].append(ln)
        return amounts, people

    @cached_property
    def _entered(self) -> dict:
        """{a line: whose payment it is}: entered by hand, and its line was
        never matched. Each payment is one line's, the nearest one: money that
        came twice was entered once."""
        lines = [ln for ln in self.lines if ln.account_id]
        if not lines:
            return {}
        by_amount, out = defaultdict(list), {}
        for ln in lines:
            by_amount[ln.amount].append(ln)
        linked = set(self.db.scalars(sa.select(B.transaction_id).where(B.transaction_id.isnot(None))))
        deposits = {i: d for i, d in self.db.execute(sa.select(_L.transaction_id, _L.deposit_transaction_id).where(_L.deposit_transaction_id.isnot(None)))}
        q = sa.select(Payment.customer_id, Payment.amount, Payment.date, Payment.transaction_id).where(Payment.is_voided.isnot(True), Payment.date >= min(ln.on for ln in lines) - timedelta(days=BACK))
        for p in self.db.execute(q.order_by(Payment.date, Payment.id)):
            if p.transaction_id in linked or deposits.get(p.transaction_id) in linked:
                continue
            near = [ln for ln in by_amount.get(_cents(p.amount), ()) if id(ln) not in out and abs((ln.on - p.date).days) <= BACK]
            if near:
                out[id(min(near, key=lambda ln: abs((ln.on - p.date).days)))] = p.customer_id
        return out

    def _sums(self, bill: Bill) -> dict:
        """{amount: from which day on} that can hold this invoice: itself, and
        with the ones before and after it, in the order they fall due."""
        out = {bill.balance: bill.on}
        for payer in self.people.payers(bill.customer_id):
            total, latest, there = Decimal(0), date.min, False
            for other in self.of[payer]:
                total, latest, there = total + other.balance, max(latest, other.on), there or other is bill
                if there:
                    out[total] = min(latest, out.get(total, latest))
        return out

    # -- for the reminders

    def asks(self, invoice_id: int) -> list[Asked]:
        """Why the money for this invoice may be here already. For a letter a
        question too many is a look; a reminder to somebody who has paid is a
        customer lost: the amount alone is enough, and so is the name alone."""
        bill = self.bills.get(invoice_id)
        if bill is None:
            return []
        payers, sums, out = self.people.payers(bill.customer_id), self._sums(bill), []
        amounts, people = self._found_by
        lines = {id(ln): ln for found in (*(amounts.get(a, ()) for a in sums), *(people.get(i, ()) for i in payers)) for ln in found}.values()
        lines = sorted(lines, key=lambda ln: (ln.ref is not None, ln.on or date.min, ln.id or 0))
        for ln in lines:
            if ln.denied >= {bill.id} or ln.account or self._entered.get(id(ln)) in payers:
                continue
            fits = ln.amount in sums and (ln.on is None or ln.on >= sums[ln.amount] - _EARLY)
            who = next((i for i in payers if i in self._named[id(ln)] or i == ln.customer_id), None)
            if not fits and who is None:
                continue
            if ln.on is not None and ln.on < bill.on and not self._may_be_early(ln, bill, who, fits):
                continue
            when = f" on {day(ln.on)}" if ln.on else ""
            what = f"{money_text(ln.amount)} came into {ln.bank}{when}" if ln.ref is None else f"A bank statement in your Inbox has {money_text(ln.amount)} coming in{when}"
            named = "" if fits else f", with the name {self.people.name(who)}"
            out.append(Asked(f"{what}{named}. Is this their payment?", what[0].lower() + what[1:] + named, bank_page(ln.account_id) if ln.ref is None else f"#/inbox/{ln.ref}"))
        for card in self.cards:
            if bill.id in card.invoices or card.customer_id in payers:
                what = f"payment of {money_text(card.amount)} from {self.people.name(card.customer_id or bill.customer_id)} waits in your Inbox"
                out.append(Asked(f"A {what}.", f"a {what}", f"#/inbox/{card.ref}"))
        for on, number in self._receipts(bill, payers):
            what = f"a sales receipt of {money_text(bill.balance)} to them on {day(on)}"
            out.append(Asked(f"You entered {what}. Was that the payment of Invoice {bill.number}?", what, f"#/invoices/{number}"))
        for ln in lines:
            if ln.account and self.taken_for_income(ln, bill, part=True):
                what = f"{money_text(ln.amount)} went to {ln.account} on {day(ln.on)}"
                out.append(Asked(f"{what}. Was that the payment of Invoice {bill.number}?", what, bank_page(ln.account_id)))
        return list({x.text: x for x in out}.values())

    def _may_be_early(self, line: Line, bill: Bill, who, fits: bool) -> bool:
        """Money from before the invoice's own date: with their name, or just
        this amount and nobody else's invoice that it can be for."""
        if line.on < bill.on - _EARLY:
            return False
        if who is not None:  # what an older invoice of theirs is waiting for is that one's
            return fits or not any(b.on <= line.on for i in self.people.payers(bill.customer_id) for b in self.of[i])
        return fits and line.amount == bill.balance and sum(line.amount == b.balance for b in self.bills.values()) == 1

    def _receipts(self, bill: Bill, payers: set) -> list[tuple]:
        """Sales receipts typed for just this amount since the invoice."""
        if self._sold is None and self.bills:
            q = sa.select(Invoice.customer_id, Invoice.total, Invoice.date, Invoice.id).where(Invoice.is_sales_receipt.is_(True), Invoice.status != InvoiceStatus.VOID, Invoice.date >= min(b.on for b in self.bills.values()))
            self._sold = defaultdict(list)
            for r in self.db.execute(q.order_by(Invoice.date, Invoice.id)):
                self._sold[r.customer_id, _cents(r.total)].append((r.date, r.id))
        return [x for i in payers for x in self._sold.get((i, bill.balance), ()) if x[0] >= bill.on][:1]

    _sold: dict | None = None

    def taken_for_income(self, line: Line, bill: Bill, part: bool = False) -> bool:
        """The amount to the cent, and the name or the number in the text.
        `part`: with the name, also a smaller one, a part of what they owe."""
        sums, theirs = self._sums(bill), bool(self.people.payers(bill.customer_id) & {*self._named[id(line)], line.customer_id})
        if line.amount in sums and line.on >= sums[line.amount]:
            return theirs or _has_number(line, bill.number)
        if line.amount in sums and line.on >= sums[line.amount] - _EARLY:
            return theirs
        return part and theirs and line.on >= bill.on and line.amount < max(sums)

    def receipts(self) -> list[tuple]:
        """[(day, id, the open invoice)]: a sale typed twice, once as a
        receipt."""
        return [(on, i, bill) for bill in self.bills.values() for on, i in self._receipts(bill, self.people.payers(bill.customer_id))]

    def part_of(self, line: Line) -> Bill | None:
        """The oldest open invoice of the customer whose name an income entry
        has, when it is less than they owe."""
        payers = {*self._named[id(line)], line.customer_id} - {None}
        theirs = sorted((b for i in payers for b in self.of.get(i, ())), key=lambda b: (b.due, b.id))
        return next((b for b in theirs if self.taken_for_income(line, b, part=True)), None)

    def held(self, line: Line) -> str | None:
        """Why money that came in must not go to a category unasked: whose
        it may be, or what the books have for it already."""
        exact = [b for b in self.bills.values() if line.amount == b.balance]
        theirs = {*self.people.named(line), line.customer_id} - {None}
        them = sorted(i for i in theirs if self.of.get(i))
        if them:
            owed = sum((b.balance for b in self.of[them[0]] if b.home), Decimal(0))
            return f"{self.people.name(them[0])} owes you {money_text(owed)}. If this is their payment, press Match on it and then Receive payment"
        if exact:
            return f"Invoice {exact[0].number} to {self.people.name(exact[0].customer_id)} is open for this amount. If this is its payment, press Match on it and then Receive payment"
        there = self._there(line, theirs)
        return there and there.rstrip(".")

    def together(self, line: Line) -> list:
        """Two or three open invoices that come to just this deposit, which
        names nobody: the checks of several customers, paid in at once."""
        open_ = [b for b in self.bills.values() if b.home and b.on <= line.on]
        if self._named[id(line)] or line.customer_id or len(open_) > 12:
            return []
        return next((list(some) for n in (2, 3) for some in combinations(open_, n) if sum(b.balance for b in some) == line.amount), [])

    def bill_of_income(self, line: Line) -> Bill | None:
        """The open invoice this entry was the payment of, the oldest first."""
        if self._bills_by_sum is None:
            self._bills_by_sum = defaultdict(list)
            for bill in self.bills.values():
                for amount in self._sums(bill):
                    self._bills_by_sum[amount].append(bill)
        return next((b for b in self._bills_by_sum.get(line.amount, ()) if self.taken_for_income(line, b)), None)

    _bills_by_sum: dict | None = None

    # -- for the Inbox

    def _options(self) -> dict:
        """{amount: [what a payment of just that much can be for]}"""
        out, seen = defaultdict(list), {}
        with_stripe = _with_stripe(self.db)
        groups = [([b], self.people.payers(b.customer_id)) for b in self.bills.values()]
        groups += [(bills, {i}) for i, bills in self.of.items() if len(bills) > 1]
        for bills, payers in groups:
            option = Option(bills, set(payers), bool({b.id for b in bills} & with_stripe))
            if option.ids in seen:  # a property and its only tenant owe the same
                seen[option.ids].payers |= option.payers
                continue
            seen[option.ids] = option
            if all(b.home for b in bills):
                out[sum(b.balance for b in bills)].append(option)
        return out

    def _whose(self, line: Line, option: Option) -> int | None:
        """The customer this line says paid, when nothing speaks against it."""
        if set(line.seq) & _BACK or _other_invoice(line, option.bills):
            return None
        named = self._named[id(line)]
        if line.customer_id is not None:  # a person said so on the bank page
            return line.customer_id if line.customer_id in option.payers else None
        mine = {i: n for i, n in named.items() if i in option.payers}
        others = [n for i, n in self.people.like(line).items() if i not in option.payers and (self.people.all[i].is_active is not False or i in self.of)]
        if mine:
            best = max(mine, key=lambda i: (mine[i], i in {b.customer_id for b in option.bills}))
            if all(n < mine[best] for n in others) and not self.people.another_trade(line, best):
                return best
            return None
        if not others and any(_has_number(line, b.number) for b in option.bills):
            return self._payer(option)
        return None

    def _payer(self, option: Option) -> int:
        """One customer who may pay all of these."""
        ids = {b.customer_id for b in option.bills}
        return next(iter(ids)) if len(ids) == 1 else next(iter(option.payers))

    def _there(self, line: Line, payers: set) -> str | None:
        """This money may be in the books as something already: said, and no
        card. The app would then match the line to that, or a person does."""
        from app.services import bank_matching
        from app.services.bank_register import payees_for
        from app.services.undeposited_funds import waiting_items

        amount = money_text(line.amount)
        if line.account_id:
            for c in bank_matching.candidate_lines(self.db, line.account_id, line.amount, line.on, BACK):
                who = " ".join(str(c["payee"] or c["description"] or "").split())
                if payers and self.people.somebody_else(who, payers):
                    continue  # the bank names this customer, and that is another one's payment
                return f"Your books have {amount} on {day(c['date'])} already{f' ({_quoted(who)})' if who else ''}. If it is this money, press Match on your bank page."
        if self._undeposited is None:
            rows = waiting_items(self.db)
            who = payees_for(self.db, [t for _, t in rows])
            self._undeposited = [(_cents(ln.debit), t.date, who.get(t.id) or "a customer") for ln, t in rows]
        for value, on, who in self._undeposited:
            if value == line.amount and abs((on - line.on).days) <= BACK:
                return f"You entered a payment of {amount} from {who} on {day(on)}, and it still waits to be deposited. If it is this money, enter the deposit instead."
        near = [value for value, on, _ in self._undeposited if abs((on - line.on).days) <= BACK]
        if len(near) > 1 and line.amount in _sums_of(near):
            return f"{len(near)} payments you entered, together {money_text(sum(near))}, still wait to be deposited. If this is their deposit, enter the deposit instead."
        linked = sa.exists().where(B.transaction_id == Payment.transaction_id)
        q = sa.select(Payment.date, Payment.customer_id).where(
            Payment.customer_id.in_(payers), Payment.amount == line.amount, Payment.is_voided.isnot(True), ~linked,
            Payment.date.between(line.on - timedelta(days=BACK), line.on + timedelta(days=BACK)),
            ~sa.exists().where(_L.transaction_id == Payment.transaction_id, _L.deposit_transaction_id.isnot(None)),
        )  # fmt: skip
        if (same := self.db.execute(q.order_by(Payment.id)).first()) is not None:
            return f"You entered a payment of {amount} from {self.people.name(same.customer_id)} on {day(same.date)} already. If it is this money, it went into another account there."
        return None

    _undeposited: list | None = None

    def found(self) -> tuple[list, list]:
        """(what a card can be made for, what a person has to say)"""
        offers, asks = [], []
        if not self.lines:
            return offers, asks
        options, refused = self._options(), _refused_lines()
        begun = {c.subject for c in self.cards if c.subject}
        for ln in self.lines:
            if _subject(ln.id) in begun:
                continue  # its card waits in the list
            fits = options.get(ln.amount, [])
            if any(all(b.on <= ln.on for b in o.bills) for o in fits):
                self._judge(ln, fits, refused, offers, asks)
            elif len(early := [o for o in fits if self._came_early(ln, o)]) == 1:
                option = early[0]
                asks.append((ln, option.payers, f"{self._called(option)} {_is(option)} open for this amount, and this came in before {'its' if len(option.bills) == 1 else 'their'} date."))
            elif not fits:
                owing = [i for i in {*self._named[id(ln)], ln.customer_id} if any(b.on <= ln.on for b in self.of.get(i, ()))]
                if len(owing) == 1:
                    owed = sum(b.balance for b in self.of[owing[0]] if b.home)
                    asks.append((ln, set(owing), f"{self.people.name(owing[0])} owes you {money_text(owed)}, which is another amount."))
        # Two lines for one invoice, or one of them for more: neither is offered.
        claims = defaultdict(int)
        for _, option, _ in offers:
            for i in option.ids:
                claims[i] += 1
        twice = [o for o in offers if any(claims[i] > 1 for i in o[1].ids)]
        offers = [o for o in offers if o not in twice]
        asks += [(ln, option.payers, f"{self._called(option)} {_is(option)} open for this amount, and more than one line of your bank fits.") for ln, option, _ in twice]
        return offers, asks

    def _came_early(self, ln: Line, option: Option) -> bool:
        who = next((i for i in option.payers if i in self._named[id(ln)] or i == ln.customer_id), None)
        return who is not None and all(ln.on >= b.on - _EARLY for b in option.bills)

    def _judge(self, ln, fits, refused, offers, asks) -> None:
        payers = set().union(*(o.payers for o in fits))
        if len(fits) > 1:
            them = [self._called(o) for o in fits[:3]] + (["others"] if len(fits) > 3 else [])
            one = "" if len({b.customer_id for o in fits for b in o.bills}) > 1 else " Which of them does it pay? Most often it is the oldest."
            asks.append((ln, payers, f"{', '.join(them[:-1])} and {them[-1]} are open for this amount.{one}"))
            return
        option = fits[0]
        said = f"{self._called(option)} {_is(option)} open for this amount"
        if any(c.invoices & option.ids or c.customer_id in payers and c.amount == ln.amount for c in self.cards):
            asks.append((ln, payers, f"{said}, and a payment for {'it' if len(option.bills) == 1 else 'them'} waits in the Inbox already. Decide that one first."))
        elif option.stripe:
            asks.append((ln, payers, f"{said}, and Stripe collects {'it' if len(option.bills) == 1 else 'one of them'}."))
        elif not ln.usable:
            asks.append((ln, payers, f"{said}. {ln.bank} is not in use or not linked to an account of your books, so no payment can be entered into it."))
        elif (who := self._whose(ln, option)) is None or any(b.on > ln.on for b in option.bills):
            asks.append((ln, payers, f"{said}, but the bank's words do not say for sure that it is theirs."))
        elif ln.id in refused:
            asks.append((ln, payers, f"{said}. You said \"Not this\" to a payment for {'it' if len(option.bills) == 1 else 'them'}."))
        elif there := self._there(ln, payers):
            asks.append((ln, payers, there))
        else:
            offers.append((ln, option, who))

    def _called(self, option: Option) -> str:
        """ "Invoice 1001 to Quarry" """
        numbers = [b.number for b in option.bills]
        who = self.people.name(self._payer(option))
        if len(numbers) == 1:
            return f"Invoice {numbers[0]} to {self.people.name(option.bills[0].customer_id)}"
        some = ", ".join(numbers[:4]) + (f" and {len(numbers) - 4} more" if len(numbers) > 4 else "")
        return f"All open invoices of {who} together ({some})"


def _is(option: Option) -> str:
    return "is" if len(option.bills) == 1 else "are"


def _of_their_rules(db, lines: list) -> None:
    """The customer whom a line's bank rule names, where nobody chose one."""
    from app.models.bank_rules import BankRule

    ids = [ln.id for ln in lines if ln.id is not None and ln.customer_id is None]
    for start in range(0, len(ids), 500):
        q = sa.select(B.id, BankRule.customer_id).join(BankRule, BankRule.id == B.category_rule_id).where(B.id.in_(ids[start : start + 500]), BankRule.customer_id.isnot(None))
        found = dict(db.execute(q).all())
        for ln in lines:
            if ln.id in found:
                ln.customer_id = found[ln.id]


def not_unasked(db, rows: list) -> dict:
    """{line id: why} of the lines that "Add all" has to leave: the books, an
    open bill or an open invoice may be the other side of them already. A
    rule gives a category to every line of that name, also to these."""
    from app.edition import memorized
    from app.services import bank_matching

    out, comes, waiting = {}, {}, None
    if any(bt.amount > 0 for bt in rows):
        waiting = Waiting(db)
        comes = {ln.id: ln for ln in _lines(db, B.id.in_([bt.id for bt in rows if bt.amount > 0]))}
        _of_their_rules(db, list(comes.values()))
    owed = Owed(db) if any(bt.amount < 0 for bt in rows) else None
    for bt in rows:
        account = bt.bank_account.account_id if bt.bank_account else None
        if account and (there := bank_matching.candidate_lines(db, account, bt.amount, bt.date, BACK)):
            who = " ".join(str(there[0]["payee"] or there[0]["description"] or "").split())
            on = date.fromisoformat(there[0]["date"])
            out[bt.id] = f"Your books have {money_text(abs(bt.amount))} on {day(on)} already{f' ({_quoted(who)})' if who else ''}. If it is this one, press Match on it"
        elif bt.id in comes:
            if why := waiting.held(comes[bt.id]):
                out[bt.id] = why
        elif bt.amount < 0:
            text = _text(bt.payee, bt.description)
            if found := owed.of(text, _cents(-bt.amount)):
                _, who, all_, bill = found
                what = f"Bill {bill.bill_number or f'of {day(bill.date)}'} of {who} is open for this amount. If this paid it" if bill else f"You owe {who} {money_text(all_)}. If this paid some of it"
                out[bt.id] = f"{what}, press Match on it and then Pay bills"
            elif mem := memorized.coming(db, text, _cents(-bt.amount), bt.date):
                out[bt.id] = f"{mem.name}, a bill for this amount, {'enters itself' if mem.mode == 'auto' else 'is due'} on {day(mem.next_date)}. If this paid it, wait for that bill, then press Match on this and then Pay bills"
    return out


def came_early(db, customer_id: int, amount, since: date, dated: date) -> tuple | None:
    """(the question, where to look): money with this customer's name and
    just this amount that came before the invoice is made, and that no open
    invoice of theirs is waiting for."""
    lines = _lines(db, B.match_status == "unmatched", B.amount == _cents(amount), since=since - timedelta(days=NEAR))
    if not lines:
        return None
    _of_their_rules(db, lines)
    people = People(db)
    payers = people.payers(customer_id)
    open_ = db.query(Invoice.id).filter(Invoice.customer_id.in_(payers), Invoice.status.in_(INVOICE_OPEN), Invoice.balance_due == amount, Invoice.is_sales_receipt.is_(False)).first()
    # a payment that was typed for an older invoice is the other side of its line
    typed = list(db.scalars(sa.select(Payment.date).where(Payment.customer_id.in_(payers), Payment.amount == _cents(amount), Payment.is_voided.isnot(True), Payment.date >= since - timedelta(days=NEAR + BACK))))
    for ln in lines:
        its = [d for d in typed if abs((d - ln.on).days) <= BACK]
        if its and payers & {*people.named(ln), ln.customer_id}:
            typed.remove(min(its, key=lambda d: abs((d - ln.on).days)))
            continue
        if not open_ and ln.on <= max(dated, date.today()) and payers & {*people.named(ln), ln.customer_id}:
            return f"{money_text(ln.amount)} came into {ln.bank} on {day(ln.on)}, with the name {people.name(customer_id)}. Is this their payment for it already?", bank_page(ln.account_id)
    return None


BEHIND, USED = 10, 60  # days: no newer line than this; and an account nobody brings lines to any more


def behind(db, today: date) -> date | None:
    """The day of the newest line of a bank account that got lines regularly
    and has none of the last days: the app was closed, or the feed stopped.
    Who has paid since is not known. An account that only gets statements is
    not meant: it is behind all month. Nor is one where nothing moves for
    weeks, by its own rhythm, or whose feed came in just now."""
    from app.edition import statements
    from app.edition.month import checklist

    fed = checklist._feed_came_in(db)
    if fed is not None and (today - fed).days <= 3:
        return None
    q = sa.select(B.bank_account_id, B.date).join(A, A.id == B.bank_account_id).join(G, G.id == A.account_id).distinct()
    days = defaultdict(list)
    for bank, on in db.execute(q.where(A.is_active.isnot(False), G.bank_kind == "bank", B.import_id.isnot(None), B.date > today - timedelta(days=365), B.date <= today)):
        days[bank].append(on)
    late, gone, fresh = [], [], False
    for bank, on in days.items():
        on.sort()
        if len(on) < 3:
            continue
        newest = on[-1]
        since = [d for d in on if d >= newest - timedelta(days=90)]
        usual = max(((b - a).days for a, b in zip(since, since[1:])), default=0)
        if (today - newest).days <= max(BEHIND, 2 * usual):
            fresh = True
        else:
            (late if (today - newest).days <= USED else gone).append((bank, newest))
    if gone and not late and not fresh and _was_closed(db, today):
        late = gone  # weeks away, and the bank's lines are as old as that
    if not late:
        return None
    has = sa.inspect(db.connection()).has_table(statements.table.name)
    for bank, newest in sorted(late, key=lambda x: x[1]):
        ours = statements._ours(db, bank) if has else {}
        if len(set(db.scalars(sa.select(B.id).where(B.bank_account_id == bank, B.import_id.isnot(None)).order_by(B.date.desc()).limit(200))) - set(ours)) > 2:
            return newest
    return None


def _was_closed(db, today: date) -> bool:
    """Nothing was changed in these books in the month before today. Who works
    in them every day and brings no lines any more does so on purpose."""
    from datetime import datetime, time

    from app.models.audit import AuditLog

    on = [datetime.combine(d, time.min) for d in (today - timedelta(days=30), today - timedelta(days=1))]
    return db.query(AuditLog.id).filter(AuditLog.timestamp >= on[0], AuditLog.timestamp < on[1]).first() is None


def _with_stripe(db) -> set:
    from app.edition import reminders

    return reminders._with_stripe(db)


def _subject(line_id: int) -> str:
    return f"bank_line:{line_id}"


def line_of(subject: str | None) -> int | None:
    """The line a card was made from."""
    found = re.fullmatch(r"bank_line:(\d+)", subject or "")
    return int(found[1]) if found else None


def _refused_lines() -> set:
    """The lines a person said "Not this" to the card of."""
    P = store.proposals.c
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(P.subject).where(P.origin == ORIGIN, P.state == "rejected", P.subject.isnot(None))).all()
    return {line_of(s) for (s,) in rows} - {None}


# -- in the Inbox --------------------------------------------------------------

_last: dict = {}  # company -> (what it was made from, the answer)


def card(request=None) -> dict | None:
    """ "Money from customers" (routes.MORE), kept until something changed."""
    from app.edition import reminders

    company, marks = reminders._company(), reminders._marks()
    if (kept := _last.get(company)) and kept[0] == marks:
        return kept[1]
    db = database.SessionLocal()
    try:
        answer = _shown(Waiting(db))
    finally:
        db.close()
    _last[company] = (marks, answer)
    return answer


def _shown(waiting: Waiting) -> dict | None:
    offers, asks = waiting.found()
    if not offers and not asks:
        return None

    def of(ln: Line) -> dict:
        return {"line": ln.id, "amount": f"{ln.amount:.2f}", "date": ln.on.isoformat(), "bank": ln.bank, "words": _quoted(ln.text), "hash": bank_page(ln.account_id)}

    asks.sort(key=lambda a: (-a[0].amount, a[0].id))
    shown = []
    for ln, payers, why in asks[:SHOWN]:
        shown.append(of(ln) | {"why": waiting._there(ln, payers) or why})
    return {
        "n": len(offers) + bool(asks),
        "offers": [of(ln) | {"customer": waiting.people.name(who), "why": f"{waiting._called(option)} {_is(option)} open for just this amount."} for ln, option, who in offers],
        "asks": shown,
        "more": len(asks) - len(shown),
    }


class Refused(Exception):
    pass


async def prepare(app, line_id: int, actor: str) -> tuple:
    """(what gatekeeper.take says, None), or (None, its refusal). One press
    of a person: the payment is worked out anew and waits as a card. The
    figures are the bank line's and the invoices', never the page's."""
    from starlette.concurrency import run_in_threadpool

    from app.edition import gatekeeper

    def body() -> dict:
        db = database.SessionLocal()
        try:
            offers, _ = (waiting := Waiting(db)).found()
            ln, option, who = next((o for o in offers if o[0].id == line_id), (None, None, None))
            if ln is None:
                open_one = next((c.ref for c in waiting.cards if c.subject == _subject(line_id)), None)
                if open_one:
                    return {"ref": open_one}
                raise Refused(GONE)
            return {
                "steps": [{"path": "/api/payments", "body": {
                    "customer_id": who, "date": ln.on.isoformat(), "amount": f"{ln.amount:.2f}", "deposit_to_account_id": ln.account_id, **({"reference": ln.check} if ln.check else {}),
                    "allocations": [{"invoice_id": b.id, "amount": f"{b.balance:.2f}"} for b in option.bills],
                }}],
                "note": _quoted(ln.text),
            }  # fmt: skip
        finally:
            db.close()

    wanted = await run_in_threadpool(body)
    if "ref" in wanted:
        return {"item": wanted["ref"], "again": True}, None
    return await gatekeeper.take(app, wanted, proposer=actor, origin=ORIGIN, subject=_subject(line_id))


# -- a payment, before its yes -------------------------------------------------


def on_another_day(db, account_id: int, called: list, amount, on: date, since: date | None = None) -> tuple | None:
    """(the question, where to look): the bank's line with this amount and one
    of these names, waiting on a day too far from the entry's for the app to
    find it by itself. After the yes it would wait on, and be added as a
    second payment. Not when one that near is there too. `amount` as the bank
    has it: less than 0 for money that went out."""
    since = since or on - timedelta(days=25)  # the one of a month before is that month's
    q = sa.select(B.date, B.payee, B.description, A.name).join(A, A.id == B.bank_account_id)
    q = q.where(A.account_id == account_id, B.match_status == "unmatched", B.amount == _cents(amount), B.date.between(min(since, on - timedelta(days=NEAR)), on + timedelta(days=25)))
    rows = [(r, names.said_words(_text(r.payee, r.description))) for r in db.execute(q.order_by(B.date.desc(), B.id))]
    theirs = [r for r, said in rows if any(names.names_it(said, n) for n in called if n)]
    if not theirs or any(abs((r.date - on).days) <= NEAR for r in theirs):
        return None
    r = theirs[0]
    text = f"Your bank page has {money_text(abs(amount))} on {day(r.date)}, {_quoted(_text(r.payee, r.description))}. Is this the payment? If it is, press Match on that line after your yes, or give this the date {day(r.date)}."
    return text, bank_page(account_id)


def added_later(db, account_id: int, called: list, amount, on: date):
    """The bank's line for this purchase, entered with a category before its
    slip came: the bank is often a week or two later than the shop."""
    q = sa.select(B.date, B.payee, B.description, B.transaction_id).join(A, A.id == B.bank_account_id).join(_T, _T.id == B.transaction_id)
    q = q.where(A.account_id == account_id, B.match_status == "added", _T.source_type == "bank_entry", B.amount == -_cents(amount), B.date.between(on - timedelta(days=NEAR), on + timedelta(days=25)))
    return next((r for r in db.execute(q.order_by(B.date, B.id)) if any(names.names_it(names.said_words(_text(r.payee, r.description)), n) for n in called if n)), None)


def in_the_books(db, account_id: int, customer_id, amount, on: date) -> str | None:
    """The bank's only line for this payment has an entry already, and it is
    not this customer's payment: a yes would count the money twice."""
    q = (
        sa.select(B.date, B.match_status, B.transaction_id, A.name, _T.source_type, _T.description)
        .join(A, A.id == B.bank_account_id).outerjoin(_T, _T.id == B.transaction_id)
        .where(A.account_id == account_id, B.amount == _cents(amount), B.date.between(on - timedelta(days=NEAR), on + timedelta(days=NEAR))).order_by(B.id)
    )  # fmt: skip
    rows = db.execute(q).all()
    if not rows or any(r.match_status == "unmatched" for r in rows):
        return None
    for r in (r for r in rows if r.transaction_id):
        theirs = db.execute(sa.select(Payment.customer_id).where(Payment.transaction_id == r.transaction_id)).scalar()
        if theirs is not None and theirs == customer_id:
            continue  # the check for the same payment twice says it
        what = " ".join(str(r.description or "").split())
        return f"The {money_text(amount)} that came into {r.name} on {day(r.date)} is in your books already{f': {_quoted(what)}' if what else ''}. Is this the same money?"
    return None
