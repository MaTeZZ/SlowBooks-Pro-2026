"""A bank or card statement on its way into the books.

One item of the Inbox for each account and statement. On the yes its lines go
to the bank page through the app's own CSV import, and each line that has a
category is then added there, one by one, as a person would press Add. What is
already on the bank page or in the books is left out or matched, whichever
came first: a bank feed, a CSV, a hand entry, or this statement before.

What will become of each line is worked out beforehand with the app's own
functions, on rows that are never saved (foresee). Between the look and the
yes the books can change, so each line is asked about once more just before it
is added (at_last).
"""

import csv
import hashlib
import io
import json
import logging
import re
import unicodedata
import uuid
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

import sqlalchemy as sa
from sqlalchemy import inspect

from app import database
from app.edition import policy, proposals, replay, store
from app.edition.cards import day, money_text
from app.edition.reading import statement as paper
from app.models.accounts import Account
from app.models.bank_rules import BankRule
from app.models.banking import BankAccount, BankTransaction
from app.models.bills import Bill, BillStatus
from app.models.contacts import Customer, Vendor
from app.models.invoices import INVOICE_OPEN, Invoice
from app.models.transactions import Transaction, TransactionLine
from app.services import bank_csv_import, bank_dedupe, bank_matching, bank_rules_engine
from app.services.voids import voided_transaction_ids

log = logging.getLogger("praxeumbooks.edition")

# The proposal holds what will be sent; here is what it is made from. `data`:
# the reading, a person's word on its lines, and what was foreseen, JSON.
table = sa.Table(
    "edition_statements",
    store.MD,
    sa.Column("ref", sa.String(12), primary_key=True),  # the proposal's
    sa.Column("document", sa.String(12), index=True),
    sa.Column("mark", sa.String(64), nullable=False),  # of the reading: the same one makes no second item
    sa.Column("bank_account_id", sa.Integer, index=True),
    sa.Column("start", sa.String(10)),
    sa.Column("end", sa.String(10)),
    sa.Column("proved", sa.Integer),  # 1: its sums agree, so it holds every line of its days
    sa.Column("data", sa.Text, nullable=False),
    # the ids of the lines it brings to the bank page, JSON, and the bank lines
    # its undo set aside: not a person's choice, so the next try may have them
    sa.Column("import_ids", sa.Text),
    sa.Column("set_aside", sa.Text),
)

MAPPING = {"date": 0, "description": 1, "payee": 2, "amount": 3, "check_number": 4, "date_format": "YYYY-MM-DD", "has_header": True}
SOURCE = "csv_generic"  # what the app calls lines of such a file
NEAR = 5  # days: a feed says the day of the purchase, a statement the day it was booked
UNCLEARED = 30  # days a check or a payment entered by hand may take to reach the bank
ZERO = Decimal(0)
IMPORT, RESTORE, MATCH, UNMATCH, ADD = (t for _, t in policy.OF_A_STATEMENT)
WHAT_STAYS = "Part of this statement is in your books or on your bank page already and stays there, unless you undo it."
SET_ASIDE = "Its lines are set aside on your bank page, under \"Show excluded\". \"Restore\" there brings one back."
NO_CATEGORY = "No rule and no earlier entry of yours says what this is."
DECISIONS = ("same", "other", "list")


def _refuse(text: str, status: int = 422):
    return proposals.Refused(text, status)


# -- the lines as the app's import takes them ----------------------------------


def _plain(text: str | None, most: int) -> str:
    """One line of printable text. The app splits a file at every kind of line
    end, also inside quotes, and loses such a line without a word."""
    text = "".join(" " if unicodedata.category(ch)[0] in "CZ" else ch for ch in text or "")
    return " ".join(text.split())[:most].strip()


def _csv(lines) -> str:
    out = io.StringIO()
    rows = csv.writer(out)
    rows.writerow(["Date", "Description", "Payee", "Amount", "Check"])
    for ln in lines:
        rows.writerow([ln.date.isoformat(), _plain(ln.words, 500), _plain(ln.payee, 200), f"{ln.amount:.2f}", _plain(ln.check_no, 50)])
    return out.getvalue()


def _as_the_app_reads(lines) -> list[dict]:
    """The rows the app's import will make of these lines, each with its id."""
    got = bank_csv_import.parse_csv(_csv(lines), MAPPING)
    bank_csv_import.assign_import_ids(got["format"], got["transactions"])
    return got["transactions"]


# -- who a line is about -------------------------------------------------------

_BANK_WORDS = re.compile(r"\b(debit|credit|card|checkcard|checkcrd|debitcard|purchases|pur|dbt|crd|authorized|authorised|purchase|pos|ach|visa|mastercard|recurring|autopay|online|pmt|payment|web|ppd|ccd|tel|ref|auth|trans|id|inv|on|value|foreign|the)\b")
# words that say little by themselves: "NEW YORK LIFE" is not "NEW YORK TIMES", nor one "CITY OF" another
_VAGUE = {"new", "of", "united", "american", "first", "national", "bank", "north", "south", "san", "los", "las", "saint", "st", "and"}
_STATES = set("al ak az ar ca co ct de fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy dc".split())
_NO_NAME = re.compile(r"\b(check|cheque|transfer|xfer|zelle|venmo|cash ?app|paypal|withdrawal|deposit|atm|wire|refund|return|reversal|adjustment|payment thank you)\b", re.I)


def _key(text: str | None) -> str:
    """The words that stay the same from month to month: none of the bank's
    own, none with a digit, no state at the end. "" when nothing is left."""
    text = re.sub(r"\b(sq|tst|sp|pp|paypal) ?\*", " ", (text or "").lower())  # the card reader, not the shop
    words = [w for w in _BANK_WORDS.sub(" ", re.sub(r"[^\w' ]+", " ", text)).split() if not re.search(r"\d", w)]
    if len(words) > 2 and words[-1] in _STATES:
        words.pop()
    return " ".join(words[: 3 if _VAGUE & set(words[:2]) else 2])  # a third is often the town


# "CHASE CREDIT CRD AUTOPAY", "DISCOVER E-PAYMENT 7001", "CARDMEMBER SERV WEB PYMT", and not "DISCOVER BIKES PAYMENT"
_CARD_BILL = re.compile(
    r"\b(?:chase|citi(?:bank|cards?)?|capital one|amex|american express|discover|barclays?|barclaycard|synchrony|comenity|wells fargo|wf|bank of america|u\.?s\.? bank|usaa|elan|credit (?:card|crd)|card ?member)\b"
    r"(?:\W+(?:bank|cards?|crd|credit|financial|online|mobile|web|ach|e|serv(?:ices?)?|bill))*\W+(?:auto ?pay\w*|e?pay(?:ment|mt)?s?|pmt|pymt)\b", re.I,
)
PAYS_A_CARD = "It seems to pay the bill of a credit card. If that card is in your books, choose its account and no category: what you bought with it is entered from the card's own statement and receipts."


def pays_a_card(text: str) -> bool:
    """What was bought with the card is in the books, or will be. With a
    category on its bill too, every purchase would count twice."""
    return bool(_CARD_BILL.search(text))


# how it was paid is no name: "ZELLE TO MARIA LOPEZ" is not "ZELLE TO JUAN ORTIZ"
_WAYS = re.compile(r"\b(check|cheque|zelle|venmo|cash ?app|transfer|xfer|mobile|deposit|withdrawal|wire|to|from)\b")


def _alike(a: str | None, b: str | None) -> bool:
    x, y = (set(_key(_WAYS.sub(" ", (text or "").lower())).split()) for text in (a, b))
    if not x or not y:
        x, y = set(_key(a).split()), set(_key(b).split())
    return bool(x & y - _VAGUE - {"to", "from"})


def _names(text: str | None) -> set[str]:
    """Every word of it that can be part of somebody's name."""
    text = _BANK_WORDS.sub(" ", _WAYS.sub(" ", (text or "").lower()))
    return {w for w in re.findall(r"[^\W\d_]{3,}", text)} - _VAGUE - {"inc", "llc", "ltd", "corp", "company", "expense"}


def _history(db, line, most: int = 400):
    """(account, vendor or None, how many) when the last entries for this name,
    money going the same way, all went to one account. Read from what was
    posted, not from what a line was marked with."""
    key = _key(line.payee)
    if len(key) < 4 or _NO_NAME.search(line.payee):  # "CHECK 1060" would find every other check
        return None
    way = BankTransaction.amount < 0 if line.amount < 0 else BankTransaction.amount > 0
    rows = db.query(BankTransaction).filter(BankTransaction.transaction_id.isnot(None), way, sa.func.lower(BankTransaction.payee).contains(max(key.split(), key=len), autoescape=True))
    used, vendor = [], None
    for bt in rows.order_by(BankTransaction.date.desc(), BankTransaction.id.desc()).limit(most):
        entry = db.get(Transaction, bt.transaction_id) if _key(bt.payee) == key else None
        if entry is None or entry.source_type not in ("bank_entry", "expense"):
            continue
        vendor = vendor or entry.vendor_id or (entry.source_id if entry.source_type == "expense" else None)
        used.append({ln.account_id for ln in entry.lines if ln.id != bt.transaction_line_id})
        if len(used) == 3:
            break
    if not used or len(used[0]) != 1 or any(u != used[0] for u in used):
        return None
    return next(iter(used[0])), vendor, len(used)


# -- the lines that are there already ------------------------------------------


def _ours(db, bank_account_id: int) -> dict[int, tuple]:
    """{bank line: (its statement's first day, its last, whether that proved
    whole)} of what statements brought to this account's bank page."""
    t = table.c
    rows = db.execute(sa.select(t.ref, t.start, t.end, t.proved, t.import_ids).where(t.bank_account_id == bank_account_id, t.import_ids.isnot(None)).order_by(t.ref)).all()
    whose = {i: (r.start and date.fromisoformat(r.start), r.end and date.fromisoformat(r.end), r.proved) for r in rows for i in json.loads(r.import_ids)}
    ids, out = list(whose), {}
    for n in range(0, len(ids), 500):
        q = db.query(BankTransaction.id, BankTransaction.import_id).filter(BankTransaction.bank_account_id == bank_account_id, BankTransaction.import_id.in_(ids[n : n + 500]))
        out |= {i: whose[import_id] for i, import_id in q}
    return out


def _set_aside_by_undo(db, bank_account_id: int) -> set[int]:
    q = sa.select(table.c.set_aside).where(table.c.bank_account_id == bank_account_id, table.c.set_aside.isnot(None))
    return {i for (ids,) in db.execute(q) for i in json.loads(ids)}


def _pairs(lines, others, ok) -> list[tuple]:
    """Each line with one of the others of the same amount, at most NEAR days
    apart, and each of those once: in order of days, which finds the most."""
    free = defaultdict(list)
    for o in sorted(others, key=lambda o: (o.date, o.id)):
        free[o.amount].append(o)
    out = []
    for ln in sorted(lines, key=lambda ln: ln.date):
        for o in free[ln.amount]:
            if abs((o.date - ln.date).days) <= NEAR and ok(ln, o):
                free[ln.amount].remove(o)
                out.append((ln, o))
                break
    return out


def _on_the_bank_page(db, bank, lines, rows, fates, word, whole) -> None:
    """Fates of the lines the bank page has: the very same line, by the app's
    own check, then the feed's copy, which can differ in its day and its words."""
    if not lines:
        return
    fresh, _ = bank_dedupe.drop_already_imported(db, bank.id, rows, SOURCE)
    kept = {id(t) for t in fresh}
    first, last = min(ln.date for ln in lines) - timedelta(days=NEAR), max(ln.date for ln in lines) + timedelta(days=NEAR)
    page = db.query(BankTransaction).filter(BankTransaction.bank_account_id == bank.id, BankTransaction.date.between(first, last)).order_by(BankTransaction.id).all()
    by_id, used = {bt.import_id: bt for bt in reversed(page)}, set()
    by_undo, ours = _set_aside_by_undo(db, bank.id), _ours(db, bank.id)
    at, back = {ln.n: t for ln, t in zip(lines, rows)}, {}
    alike = lambda ln, bt: _alike(ln.payee, bt.payee) or _alike(ln.words, bt.description)  # noqa: E731

    def found(ln, bt, how):
        used.add(bt.id)
        fate = fates[ln.n]
        if how == "on_page" and bt.match_status == "excluded" and bt.id in by_undo and not word(ln, "other"):
            back[ln.n] = bt.id  # unless the feed's copy of it waits there, below
            return
        if bt.match_status == "excluded" and (bt.id in by_undo or word(ln, "other")):
            fate["line_id"] = bt.id  # brought back, then as any new line
            return
        if how == "near" and bt.match_status == bank_dedupe.IN_BOOKS and not whole.inside(bt.date):
            fate["line_id"] = bt.id  # a person says it is this one: then it was no copy of an earlier statement's
            return
        fate.update(fate="there", how=how, line_id=bt.id)
        if bt.match_status == "excluded":
            fate.update(how="set_aside", why="You set this line aside on your bank page. It stays there.")
        elif bt.match_status == "unmatched":
            fate["why"] = "It is on your bank page already and waits there for a category."
        else:
            fate["why"] = "It is on your bank page already, and in your books."

    for ln in lines:
        t = at[ln.n]
        if id(t) in kept:
            continue
        bt = by_id.get(t["import_id"])
        if bt is None or bt.id in used:  # the same day, amount and words from another source
            same = [b for b in page if b.id not in used and b.date == t["date"] and b.amount == t["amount"]]
            bt = max(same, key=lambda b: _alike(ln.words, f"{b.payee} {b.description}"), default=None)
        if bt is None:
            fates[ln.n].update(fate="there", how="on_page", why="It is on your bank page already.")
            continue
        found(ln, bt, "on_page")
        s = ours.get(bt.id)
        if s and whole.start and s[1] and s[1] < whole.start:
            fates[ln.n]["earlier"] = True

    def could_be(ln, bt):
        """Not when the bank itself says that these are two."""
        s, t = ours.get(bt.id), at[ln.n]
        if s and whole.start and whole.end and s[0] and s[1] and not all(max(s[0], whole.start) <= on <= min(s[1], whole.end) for on in (ln.date, bt.date)):
            return False  # a line stands on two statements only when both cover its day
        return not bank_dedupe.cannot_be_the_same_line(SOURCE, t["import_id"], t.get("check_number"), bt.import_source, bt.import_id, bt.check_number)

    left = [ln for ln in lines if fates[ln.n]["fate"] is None and "line_id" not in fates[ln.n] and not word(ln, "other")]
    free = [bt for bt in page if bt.id not in used]
    # the same bank says the same day of a payment each time, a feed need not
    known = []
    for ok in (lambda ln, bt: bt.id in ours and ln.date == bt.date, lambda ln, bt: True):
        for ln, bt in _pairs(left, free, lambda ln, bt: ok(ln, bt) and could_be(ln, bt) and alike(ln, bt)):  # noqa: B023
            known.append((ln, bt))
            left.remove(ln)
            free.remove(bt)
    # A line of the bank page within the days of a statement whose sums agree
    # has to stand on it. When only one line can be it, that is the one,
    # whatever its words. One a feed says a few days outside may be it too, by
    # the day of the purchase, and is asked about.
    free = [bt for bt in free if whole.inside(bt.date) or bt.id not in ours]
    close = lambda a, b: a.amount == b.amount and abs((a.date - b.date).days) <= NEAR  # noqa: E731
    for ln, bt in [*known, *_pairs(left, free, could_be)]:
        if bt.id in ours and (ln.date != bt.date or (ln, bt) not in known):
            sure = False  # the bank itself said another day, or another name
        elif (ln, bt) in known:
            sure = whole.inside(bt.date)
        else:
            sure = whole.proved and whole.inside(bt.date) and sum(close(x, bt) for x in left) == 1 and sum(close(x, ln) for x in free) == 1
        when = f"{day(bt.date)}, \"{bt.payee or bt.description or 'no words'}\""
        if sure or word(ln, "same"):
            found(ln, bt, "near")
            if fates[ln.n]["fate"]:
                fates[ln.n]["why"] = f"Your bank page has it already: {when}."
        else:
            fates[ln.n].update(fate="ask", how="near", why=f"Your bank page has the same amount on {when}. Is it this payment?")
    for n, i in back.items():
        if fates[n]["fate"] is None:
            fates[n]["line_id"] = i  # brought back, then as any new line


# -- the entries that are there already ----------------------------------------


def _opens(account) -> Decimal | None:
    return None if account.opening is None else -account.opening if account.card else account.opening


def _by_amount(papers) -> dict:
    out = defaultdict(list)
    for one in papers:
        out[one.balance_due].append(one)
    return out


class _Booked:
    """What the books hold that a line could be a second entry of."""

    def __init__(self, db, bank, account):
        from app.services.bank_register import payees_for
        from app.services.closing_date import get_closing_date
        from app.services.undeposited_funds import waiting_items

        self.db, self.bank, self.closed = db, bank, get_closing_date(db)
        self.begins = self._begins(account)
        if self.begins and any(ln.date and ln.date <= self.begins for ln in account.lines):
            self.begins = self._begun_by(account, self.begins)
        # looked up once: most lines have no entry of their amount, and the
        # app's own search for one costs a query for each
        ledger = db.query(TransactionLine.debit, TransactionLine.credit).filter(TransactionLine.account_id == bank.account_id).distinct()
        self.amounts = {debit - credit for debit, credit in ledger}
        self.accounts = db.query(BankAccount).filter(BankAccount.id != bank.id, BankAccount.account_id.isnot(None), BankAccount.is_active.isnot(False)).order_by(BankAccount.id).all()
        elsewhere = db.query(BankTransaction.bank_account_id, BankTransaction.amount, BankTransaction.date).filter(BankTransaction.bank_account_id != bank.id, BankTransaction.match_status == "unmatched")
        self.elsewhere = [tuple(r) for r in elsewhere]
        self.names: dict = {}  # what _history found, by name and way
        self.bills = _by_amount(db.query(Bill).filter(Bill.status.in_((BillStatus.UNPAID, BillStatus.PARTIAL)), Bill.balance_due > 0).order_by(Bill.id))
        self.invoices = _by_amount(db.query(Invoice).filter(Invoice.status.in_(INVOICE_OPEN), Invoice.balance_due > 0).order_by(Invoice.id))
        waiting = waiting_items(db)  # in Undeposited Funds
        payers = payees_for(db, [t for _, t in waiting])
        self.waiting = [(ln.id, t.date, ln.debit, payers.get(t.id) or "") for ln, t in waiting]
        self.inbox = defaultdict(list)
        P, D = store.proposals.c, store.documents.c
        # one that still lacks its category has no amount of its own yet, but its paper has
        q = sa.select(P.kind, P.amount, P.card, D.cents, D.dated).join_from(store.proposals, store.documents, D.ref == P.document, isouter=True)
        for kind, amount, card, cents, dated in db.execute(q.where(P.state.in_(store.OPEN), P.kind.in_(("expense", "bill", "bill_payment", "payment", "money_back")))):
            if amount is None and cents is None:
                continue
            card = json.loads(card or "{}")
            self.inbox[kind in ("payment", "money_back"), Decimal(amount) if amount is not None else Decimal(cents) / 100].append({**card, "date": card.get("date") or dated})

    def _begins(self, account) -> date | None:
        """The day of the balance this account's books start with: what comes
        before it is counted in it. Not when it is the balance this very
        statement opens with, whatever day it was entered for."""
        q = self.db.query(Transaction, TransactionLine).join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
        rows = q.filter(TransactionLine.account_id == self.bank.account_id, Transaction.source_type == "opening_balance").order_by(Transaction.date.desc()).all()
        void = voided_transaction_ids(self.db, [t.id for t, _ in rows])
        rows = [(t, ln.debit - ln.credit) for t, ln in rows if t.id not in void]
        self.begun_with = sum(v for _, v in rows)
        return None if not rows or self.begun_with == _opens(account) else rows[0][0].date

    def _begun_by(self, account, begins: date) -> date:
        """An earlier statement may open with that balance: then it counts
        what came before that one, whatever day it was entered for. Also one
        that still waits: who drops three together looks at the last first."""
        t, P = table.c, store.proposals.c
        q = sa.select(t.data).join(store.proposals, P.ref == t.ref).where(t.bank_account_id == self.bank.id, P.state.in_((*store.OPEN, "applied")))
        for (data,) in self.db.execute(q.order_by(t.end)):
            other = _account(json.loads(data), account.card)
            first = other.start or min((ln.date for ln in other.lines if ln.date), default=None)
            if first and _opens(other) == self.begun_with:
                return min(begins, first - timedelta(days=1))
        return begins

    def twice(self, line, consumed) -> str | None:
        """The question a person is asked before this line is entered as new.
        It names everything of this amount that was not denied yet, what has
        the line's own name first. A "yes" is to the entry in line.entry, or
        to the bill or invoice in line.pays, and to none when it could mean
        another: line.several."""
        amount, coming, line.asked, line.several = abs(line.amount), line.amount > 0, [], False
        line.entry = line.named = line.pays = None
        number = bank_matching._check_key(line.check_no)
        found = bank_matching.candidate_lines(self.db, self.bank.account_id, line.amount, line.date, None if number else UNCLEARED, consumed) if line.amount in self.amounts else []
        its_own = lambda c: bool(number) and bank_matching._check_key(c["reference"]) == number  # noqa: E731
        mine, may = _names(f"{line.payee} {line.words}"), []

        def add(key, what, one, who="", own=False, entry=None, paper=None):
            if key not in line.denied:
                line.asked.append(key)
                may.append((not own, -len(mine & _names(who)), what, one, entry, who, paper))

        for c in found:  # a check is its number's, however old
            if c["days_off"] <= UNCLEARED or its_own(c):
                on, who = day(date.fromisoformat(c["date"])), c["payee"] or c["description"] or ""
                add(f"e{c['line_id']}", f"an entry of {on}" + (f" ({who})" if who else ""), f"Your books have an entry of {on} for this amount{': ' + who if who else ''}. Is it this payment?", who, its_own(c), c["line_id"])
        for i, on, v, who in self.waiting if coming else ():
            if v == amount:
                whose = f"a customer payment of {day(on)}" + (f" from {who}" if who else "")
                add(f"w{i}", f"{whose} in Undeposited Funds", f"{whose[0].upper()}{whose[1:]} for this amount waits in Undeposited Funds. Is this its deposit?", who)
        for bill in () if coming else self.bills.get(amount, ()):
            who = self.db.get(Vendor, bill.vendor_id).name
            add(f"b{bill.id}", f"an open bill from {who}", f"You have an open bill from {who} for this amount. Is this its payment?", who, paper=f"bill {bill.bill_number or f'of {day(bill.date)}'} of {who}")
        for invoice in self.invoices.get(amount, ()) if coming else ():
            who = self.db.get(Customer, invoice.customer_id).name
            add(f"i{invoice.id}", f"the open invoice {invoice.invoice_number} to {who}", f"Invoice {invoice.invoice_number} to {who} is open for this amount. Is this its payment?", who, paper=f"invoice {invoice.invoice_number} to {who}")
        if coming and any(m[1] < 0 and m[6] for m in may):
            # the bank's words name the customer of an open invoice: another customer's payment is none of it
            may = [m for m in may if m[1] < 0 or m[4] is None or not self.a_customer(m[5])]
        if may:
            may.sort(key=lambda m: m[:2])
            (*fits, what, one, entry, who, paper), most = may[0], 5
            line.several = any(m[4] is None or m[5] != who for m in may[1:] if [*m[:2]] == fits)
            if not line.several:
                line.entry, line.named, line.pays = entry, what, paper
            more = f"; and {len(may) - most} more" if len(may) > most else ""
            return one if len(may) == 1 else f"Your books have {len(may)} for this amount: {'; '.join(m[2] for m in may[:most])}{more}. Is it one of these?"
        said_no = {self.db.get(Invoice, int(key[1:])).customer_id for key in line.denied if re.fullmatch(r"i\d+", key) and self.db.get(Invoice, int(key[1:]))}
        for i, who, owed in self.owing(line) if coming else ():
            if f"c{i}" not in line.denied and i not in said_no:
                line.asked, line.pays = [f"c{i}"], f"a part of what {who} owes"
                return f"{who} owes you {money_text(owed)}. Is this {'a part of it' if amount < owed else 'their payment'}?"
        if not coming and (found := self.owed_to(line)) and f"v{found[0]}" not in line.denied and not any(f"b{b.id}" in line.denied for b in self._owed.bills[found[0]]):
            i, who, owed, _bill = found
            line.asked, line.pays = [f"v{i}"], f"a part of what you owe {who}"
            return f"You owe {who} {money_text(owed)}. Is this a payment for some of it?"
        # paid in together, perhaps less the card company's fee
        near = [v for _, on, v, _ in self.waiting if -UNCLEARED <= (on - line.date).days <= NEAR] if coming else []
        if len(near) > 1 and min(near) < amount <= sum(near) and "sum" not in line.denied:
            line.asked = ["sum"]
            return f"{len(near)} customer payments, together {money_text(sum(near))}, wait in Undeposited Funds. Is this a deposit of some of them?"
        for card in self.inbox[coming, amount] if "inbox" not in line.denied else ():
            if not card.get("date") or abs((date.fromisoformat(card["date"]) - line.date).days) <= UNCLEARED:  # without a day it may be of any
                line.asked = ["inbox"]
                return f"Another item in the Inbox has this amount: {card.get('title')}. Is it this payment? If it is, decide that one first: this line then finds it by itself."
        return None

    def a_customer(self, called: str) -> bool:
        return bool(called) and self.db.query(Customer.id).filter(Customer.name == called).first() is not None

    def owing(self, line) -> list:
        """[(customer id, name, what they owe)] of those the line's words name."""
        from app.edition import bank_money

        if self._owing is None:
            waiting = bank_money.Waiting(self.db)
            self._owing = waiting.people, {i: sum(b.balance for b in bills if b.home) for i, bills in waiting.of.items()}
        people, owed = self._owing
        found = people.named(bank_money.Line(None, line.date, line.amount, bank_money._text(line.payee, line.words)))
        return sorted((i, people.name(i), owed[i]) for i in found if owed.get(i))[:1]

    _owing = _owed = None

    def owed_to(self, line) -> tuple | None:
        """Whom of the vendors the line's words name, with open bills this
        may pay some of."""
        from app.edition import bank_money

        if self._owed is None:
            self._owed = bank_money.Owed(self.db)
        return self._owed.of(bank_money._text(line.payee, line.words), abs(line.amount))

    def doubted(self, bt, held: set, others) -> bool:
        """Whether the app's match of this bank line may be wrong. It goes by
        amount and day alone: without a name in common the entry can be the
        one of `others` instead, or this line another entry's or paper's.
        With one, only a name that fits better can be meant.
        `held`: the entries whose lines have their name."""
        found = {c["line_id"]: c for c in bank_matching.candidate_lines(self.db, self.bank.account_id, bt.amount, bt.date, UNCLEARED)}
        its, amount = found.pop(bt.transaction_line_id), abs(bt.amount)
        name = lambda c: c["payee"] or c["description"] or ""  # noqa: E731
        mine, number = _names(f"{bt.payee} {bt.description}"), bank_matching._check_key(bt.check_number)
        if number and bank_matching._check_key(its["reference"]) == number:
            return False
        fits = len(mine & _names(name(its)))
        if others is None:
            return not fits
        meant = [name(c) for i, c in found.items() if i not in held]
        if bt.amount > 0:
            meant += [self.db.get(Customer, x.customer_id).name for x in self.invoices.get(amount, ())] + [who for _, _, v, who in self.waiting if v == amount]
        else:
            meant += [self.db.get(Vendor, x.vendor_id).name for x in self.bills.get(amount, ())]
        beside = [x for x in others if x is not bt and x.amount == bt.amount and abs((x.date - bt.date).days) <= UNCLEARED and x.transaction_line_id not in held]
        if fits:
            return any(len(mine & _names(who)) > fits for who in meant) or any(len(_names(f"{x.payee} {x.description}") & _names(name(its))) > fits for x in beside)
        return any(not _alike(who, name(its)) for who in meant) or any(not _alike(x.payee, bt.payee) for x in beside)

    def other_account(self, line):
        """Another bank or card account of the person's that this may be a
        payment to or from, by its last digits or the same amount there."""
        numbers = set(re.findall(r"\d{4}(?!\d)", line.words))
        there = {i for i, amount, on in self.elsewhere if amount == -line.amount and abs((on - line.date).days) <= NEAR}
        return next((ba for ba in self.accounts if ba.last_four in numbers), None) or next((ba for ba in self.accounts if ba.id in there), None)

    def history(self, line):
        key = _key(line.payee), line.amount < 0, bool(_NO_NAME.search(line.payee))
        if key not in self.names:
            self.names[key] = _history(self.db, line)
        return self.names[key]


def _matched_by_the_app(db, books, new, rows, fates) -> set[int]:
    """What the app's own matching will do with the new lines, on rows that are
    never saved. Returns the entries it takes. A match that may be wrong is
    taken back, and a person is asked."""
    bank = books.bank
    waiting = db.query(BankTransaction).filter(BankTransaction.bank_account_id == bank.id, BankTransaction.match_status == "unmatched")
    keep = ("bank_account_id", "date", "amount", "payee", "description", "check_number", "import_id", "import_source")
    # an import matches every line that waits, so an older one can take the entry first
    older = [BankTransaction(id=b.id, match_status="unmatched", **{k: getattr(b, k) for k in keep}) for b in waiting]
    mine = {}
    for ln, t in zip(new, rows):
        texts = {k: t.get(k) for k in ("payee", "description", "check_number", "import_id")}
        mine[ln.n] = BankTransaction(id=fates[ln.n].get("line_id") or 10**9 + ln.n, bank_account_id=bank.id, date=t["date"], amount=t["amount"], import_source=SOURCE, match_status="unmatched", **texts)
    bank_matching.auto_match(db, bank, [bt for bt in (*older, *mine.values()) if bt.amount in books.amounts])
    B = BankTransaction
    there = {tuple(r) for r in db.query(B.date, B.amount).filter(B.bank_account_id == bank.id, B.transaction_line_id.isnot(None))}
    _apps_own(db, bank, [bt for bt in mine.values() if (bt.date, bt.amount) in there])
    matched = {(bt.date, bt.amount) for bt in [*older, *mine.values()] if bt.match_status == "auto"}
    # of an older line nothing is said on this statement: without its name it goes on waiting
    back = [bt for bt in older if bt.match_status == "auto" and books.doubted(bt, set(), None)]
    if back:
        fates[new[0].n]["older"] = [bt.id for bt in back]
    free = {bt.transaction_line_id for bt in back}
    autos = [bt for bt in mine.values() if bt.match_status == "auto"]
    held = {bt.transaction_line_id for bt in autos if not books.doubted(bt, set(), None)}
    for ln in new:
        n, bt = ln.n, mine[ln.n]
        if bt.match_status == bank_dedupe.IN_BOOKS or bt.match_status == "unmatched" and (bt.date, bt.amount) in matched:
            # The import sets it aside, as in the books through another line of
            # that day and amount. The look at the bank page found that it is
            # not that line, or a person said so.
            fates[n]["first"] = RESTORE
        elif bt.match_status == "auto" and (f"e{bt.transaction_line_id}" in ln.denied or books.doubted(bt, held, list(mine.values()))):
            fates[n]["first"] = UNMATCH
            free.add(bt.transaction_line_id)  # another line's now, perhaps
        elif bt.match_status == "auto":
            entry, line = db.get(Transaction, bt.transaction_id), db.get(TransactionLine, bt.transaction_line_id)
            ticked = inspect(line).attrs.cleared.history.deleted
            what = f"{day(entry.date)}{': ' + entry.description if entry.description else ''}"
            fates[n].update(fate="there", how="match", entry_id=entry.id, entry_line=line.id, ticked=not (ticked and not ticked[0]), why=f"It is in your books already: the entry of {what}.")
    return {bt.transaction_line_id for bt in [*older, *mine.values()] if bt.transaction_line_id} - free


# -- what will become of each line ---------------------------------------------


class _Whole:
    def __init__(self, account, found):
        days = [ln.date for ln in account.lines if ln.date and not ln.pending]
        self.start, self.end = account.start or min(days, default=None), account.end or max(days, default=None)
        self.stopped = any(level == "stop" for level, *_ in found)
        self.balances = not any(code == "no_balances" for _, code, _ in found)
        self.proved = self.balances and not self.stopped

    def inside(self, on: date) -> bool:
        return bool(self.start and self.end) and self.start <= on <= self.end


def _left_out(ln) -> dict | None:
    if ln.pending:
        return {"fate": "there", "how": "left_out", "why": "Your bank has not booked it yet, so it waits for the next statement."}
    if ln.amount == 0:
        return {"fate": "there", "how": "left_out", "why": "It moves no money, so it is left out."}
    return None


def foresee(db, bank, account, words: dict, found: list) -> tuple[dict, str]:
    """({line number: its fate}, the CSV to send). fate: post | ask | there |
    list. `words`: what a person said of a line."""
    whole = _Whole(account, found)
    fates = {ln.n: {"fate": None} for ln in account.lines}
    word = lambda ln, said: words.get(ln.n, {}).get("decision") == said or said == "other" and bool(ln.denied)  # noqa: E731
    lines = []
    for ln in account.lines:
        if out := _left_out(ln):
            fates[ln.n].update(out)
        elif ln.date is None:
            fates[ln.n].update(fate="ask", how="no_day", why="Its day could not be read. Type it in.")
        else:
            # "DEBIT CARD PURCHASE" on its first line, the shop on its second
            lines.append(SimpleNamespace(n=ln.n, date=ln.date, amount=ln.amount, payee=ln.payee if _key(ln.payee) else ln.words, words=ln.words, check_no=ln.check_no, doubt=ln.doubt, entry=None, asked=[], several=False, denied=set(words.get(ln.n, {}).get("not", ()))))
    rows = _as_the_app_reads(lines)
    if len(rows) != len(lines):  # never without a word: the step is stopped
        return {n: f if f["fate"] else {**f, "fate": "ask", "how": "unreadable", "why": "The app's own import cannot take this line."} for n, f in fates.items()}, ""
    with db.no_autoflush:
        _on_the_bank_page(db, bank, lines, rows, fates, word, whole)
        new = [(ln, t) for ln, t in zip(lines, rows) if fates[ln.n]["fate"] is None]
        books = _Booked(db, bank, account)
        for ln, _ in new:
            if books.begins and ln.date <= books.begins and not word(ln, "other"):
                fates[ln.n].update(fate="there", how="opening", why=f"Your books start with this account's balance of {day(books.begins)}, which counts it already.")
        new = [(ln, t) for ln, t in new if fates[ln.n]["fate"] is None]
        consumed = _matched_by_the_app(db, books, *map(list, zip(*new)), fates) if new else set()
        for ln, _ in new:
            if (fate := fates[ln.n])["fate"] is None:
                _decide(db, ln, books, whole, consumed, words.get(ln.n, {}), fate)
                rule = bank_rules_engine.rule_for(db, ln.payee, ln.amount, ln.words) if fate["fate"] in ("ask", "list") else None
                if rule is not None and rule.account_id:  # the import itself gives it that category
                    fate["ruled"] = True
                    if fate["fate"] == "list":
                        fate["why"] += f" There it gets the category of your rule \"{rule.name}\", and is not entered."
    sent = [ln for ln in lines if fates[ln.n].get("how") == "on_page" or _is_new(fates[ln.n]) and not fates[ln.n].get("line_id")]
    text = _csv(sent)
    rows = _as_the_app_reads(sent)
    fresh, _ = bank_dedupe.drop_already_imported(db, bank.id, rows, SOURCE)
    fresh = {id(t) for t in fresh}
    for ln, t in zip(sent, rows):
        if _is_new(fates[ln.n]) and id(t) in fresh:
            fates[ln.n]["import_id"] = t["import_id"]
        elif _is_new(fates[ln.n]) and word(ln, "same"):
            fates[ln.n].update(fate="there", how="on_page", why="You said that your bank page has it already.")
        elif _is_new(fates[ln.n]):
            fates[ln.n].update(fate="ask", how="mixed_up", why="Your bank page has a line that reads exactly like this one, so this one cannot go there. If it is another payment, enter it by hand. Then say here that it is the same.")
    db.rollback()  # what the matching touched was only looked at
    return fates, text if any(f.get("import_id") for f in fates.values()) else ""


NOT_SENT = ("near", "mixed_up", "no_day", "unreadable")  # a person says something first


def _is_new(fate: dict) -> bool:
    """Whether the yes puts the line on the bank page, new or once more."""
    if fate["fate"] == "ask":
        return fate["how"] not in NOT_SENT
    return fate["fate"] in ("post", "list") or fate["how"] == "match"


_THEN = (", and then \"Pay bills\"", ", and then \"Receive payment\"")  # as its panel there says, for money out and in


def _to_pay(fates) -> str:
    """What a person said is paid, and is not yet."""
    said = [f["pays"] for f in fates if f.get("pays") and _is_new(f)]
    if not said:
        return ""
    them = said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}" if len(said) < 5 else f"{', '.join(said[:4])} and {len(said) - 4} more"
    return f"To pay {them}, press Match on {'its line' if len(said) == 1 else 'their lines'} there."


def _decide(db, ln, books, whole, consumed, said, fate) -> None:
    if books.closed and ln.date <= books.closed:
        fate.update(fate="list", how="closed", why=f"The books are closed through {day(books.closed)}, so it only goes to your bank page.")
        return
    question = None if said.get("decision") == "list" else books.twice(ln, consumed)
    if said.get("decision") == "same" and question and ln.entry:
        consumed.add(ln.entry)  # one entry is one line's
        fate.update(fate="there", how="match", entry_line=ln.entry, by_hand=True, why=f"You said it is {ln.named.replace('an entry', 'the entry', 1)}.")
        return
    if said.get("decision") == "same" and question:
        # a payment is entered by itself, never with a statement: nobody must take the bill for paid
        if ln.pays:
            what = f"You said that this pays {ln.pays}. It stays open"
        else:
            what = f"{'Your books have more than one it could be' if ln.several else 'You said that your books have this already'}. Nothing is matched to it"
        fate.update(fate="list", how="chosen", pays=ln.pays, why=f"{what} until you press Match on this line on your bank page{_THEN[ln.amount > 0] if ln.pays else ''}.", by_you=True)
        return
    if said.get("decision") in ("same", "list"):
        fate.update(fate="list", how="chosen", why="It only goes to your bank page, as you chose.")
        return
    if question:
        fate.update(fate="ask", how="double", why=question, asked=ln.asked)
        return
    account_id, vendor_id, how, why = said.get("account_id"), said.get("vendor_id"), "person", "You chose this category."
    if not account_id:
        rule = bank_rules_engine.rule_for(db, ln.payee, ln.amount, ln.words)
        if rule is not None and rule.account_id:
            account_id, vendor_id, how, why = rule.account_id, None, "rule", f"Your rule \"{rule.name}\"."
        elif before := books.history(ln):
            account_id, vendor_id, how = *before[:2], "history"
            why = f"As in your last {before[2]} entries for this name." if before[2] > 1 else "As in your last entry for this name."
    account = db.get(Account, account_id) if account_id else None
    if how == "person" and account is not None and account.is_active is False:
        fate.update(fate="ask", how="not_in_use", why=f"You chose {_name(db, account.id)}, which is not in use any more. Choose another category.")
        return
    if account is None or account.is_active is False or account.id == books.bank.account_id:
        fate.update(fate="ask", how="doubt" if ln.doubt else "no_category", why=ln.doubt or NO_CATEGORY)
        if ln.amount < 0 and not ln.doubt and pays_a_card(ln.words):
            fate["why"] = PAYS_A_CARD
        if other := books.other_account(ln):
            fate.update(idea=other.account_id, why=f"{ln.doubt} It may be a payment between your own accounts: {other.name}.".lstrip())
        return
    vendor = db.get(Vendor, vendor_id) if vendor_id else None
    fate.update(fate="post", how=how, why=why, account_id=account.id, vendor_id=vendor.id if vendor is not None and vendor.is_active is not False else None)
    if not whole.balances:
        fate.update(fate="list", how="unproved", why="Nothing proves that this statement was read right, so the line only goes to your bank page.")
    elif ln.doubt and how != "person":
        fate.update(fate="ask", how="doubt", why=ln.doubt)


# -- the item ------------------------------------------------------------------


def _step(template: str, which, body=None) -> dict:
    return {"method": "POST", "template": template, "path": template.replace("{}", str(which)), "query": [], "body": body}


def _steps(bank_id: int, fates: dict, text: str) -> list[dict]:
    """The lines that come back, the import, then each line by itself. A line's
    bank line is not known before the import: "line-12" stands for it."""
    back = [_step(RESTORE, f["line_id"]) for f in fates.values() if f.get("line_id") and _is_new(f)]
    out = [*back, _step(IMPORT, bank_id, {"_file": {"name": "statement.csv", "text": text}, "mapping": MAPPING})] if text else back
    # first what frees an entry: it may be another line's
    out += [_step(UNMATCH, i) for f in fates.values() for i in f.get("older", ())] if text else []
    out += [_step(f["first"], f"line-{n}") for n, f in fates.items() if f.get("first")]
    for n, f in fates.items():
        if f["fate"] == "post":
            body = {"category_account_id": f["account_id"]}
            out.append(_step(ADD, f"line-{n}", body | ({"vendor_id": f["vendor_id"]} if f.get("vendor_id") else {})))
        elif f.get("how") == "match" and (f.get("line_id") or f.get("by_hand")):  # the import itself matches the others
            out.append(_step(MATCH, f"line-{n}", {"line_id": f["entry_line"]}))
    return out


def _account(data: dict, card: bool):
    """The reading with a person's corrections in it. Lines they took out are
    not there: the sums have to agree without them."""
    raw, words = paper.Account.of(data["account"]), data["words"]
    for side in ("opening", "closing"):
        if data.get(side) is not None:
            setattr(raw, side, Decimal(data[side]))
            raw.marks.pop(side, None)
    a = paper.settle(raw, card)
    lines = []
    for ln in a.lines:
        said = words.get(str(ln.n), {})
        if said.get("removed"):
            continue
        new = {"date": date.fromisoformat(said["date"])} if said.get("date") else {}
        new |= {"payee": said["payee"]} if said.get("payee") else {}
        new |= {"amount": Decimal(said["amount"])} if said.get("amount") else {}
        lines.append(replace(ln, **new, **({"doubt": ""} if new else {})))
    a = replace(a, lines=lines)
    for one in data["added"]:
        ln = paper.Line(one["n"], one["page"], one["y"], date.fromisoformat(one["date"]), one["payee"], one["payee"], Decimal(one["amount"]), None)
        after = paper.missing_before(a, ln.amount)  # where the printed balances miss it, else by its day
        at = next((i for i, x in enumerate(a.lines) if x.n == after or after is None and x.date and x.date > ln.date), len(a.lines))
        a.lines.insert(at, ln)
    return a


def _look(db, ref: str, data: dict, bank_id: int | None) -> dict:
    """What the item is now: its steps, its checks and its card."""
    bank = db.get(BankAccount, bank_id) if bank_id else None
    linked = bank is not None and bank.account is not None and bool(bank.account.bank_kind)
    printed = data["account"]["card"]
    card = bank.account.bank_kind == "credit_card" if linked else bool(printed)
    account = _account(data, card)
    found = paper.prove(account, bank.last_four if bank else account.last4, card)
    steps, fates = [], {ln.n: _left_out(ln) or {"fate": "ask", "how": "no_account", "why": "Choose the account first."} for ln in account.lines}
    if bank is None:
        found.insert(0, _which_account(db, account.last4))
    elif bank.is_active is False:
        found.insert(0, ("stop", "inactive", f"{bank.name} is not in use any more on your Banking page. Choose the account this statement is for.", BANKING))
    elif not linked:
        found.insert(0, ("stop", "not_linked", f"{bank.name} is not linked to an account of your books yet. Link it on the Banking page first."))
    else:
        if printed not in (None, card):
            found.append(paper.wrong_kind(printed))
        fates, text = foresee(db, bank, account, {int(n): w for n, w in data["words"].items()}, found)
        _with_ideas(db, account, data.get("ideas") or {}, fates)
        steps = _steps(bank_id, fates, text)
        found += _beside_others(db, ref, account, bank, fates)
        if papers := sum(f.get("asked") == ["inbox"] for f in fates.values()):
            its = "1 line has a receipt or another item" if papers == 1 else f"{papers} lines have a receipt or another item"
            found.append(("look", "papers_first", f"{its} waiting in the Inbox. Decide {'that one' if papers == 1 else 'those'} first. This statement then finds what is in your books by itself."))
        if waiting := sum(f["fate"] == "ask" and f["how"] in NOT_SENT for f in fates.values()):
            found.append(("stop", "say_first", f"{_lines(waiting)} need{'s' if waiting == 1 else ''} your answer before you say yes."))
        elif not steps:
            found.append(("stop", "nothing", "Everything on this statement is in PraxeumBooks already. Press \"Not this\" to put it away."))
    checks = [{"level": level, "code": code, "text": text, **({"links": links} if links else {})} for level, code, text, *links in found]
    return {"account": account, "bank": bank, "fates": fates, "steps": steps, "checks": checks, "card": _card(db, account, bank, fates)}


BANKING = {"text": "Open Banking", "hash": "#/banking"}


def _which_account(db, last4: str | None) -> tuple:
    """Without an account on the Banking page there is none to choose, and the
    person's first statement would end here."""
    banks = db.query(BankAccount.last_four).filter(BankAccount.is_active.isnot(False)).all()
    if not banks and not last4:
        return "stop", "which_account", "You have no bank account on your Banking page yet. Add the one this statement is for, then come back.", BANKING
    if not banks:
        return "stop", "which_account", f"The account ending in {last4} is not on your Banking page yet. Add it there with these last four digits, then come back to this statement.", BANKING
    if last4 and last4 not in {four for (four,) in banks}:
        return "stop", "which_account", f"No account on your Banking page ends in {last4}. Choose the one this statement is for, or add it there with these last four digits and come back.", BANKING
    return "stop", "which_account", "Choose the account this statement is for."


def _beside_others(db, ref, account, bank, fates) -> list:
    """This statement next to the others of the same account."""
    t, P = table.c, store.proposals.c
    q = sa.select(t.ref, t.start, t.end).join(store.proposals, P.ref == t.ref)
    others = [r for r in db.execute(q.where(t.bank_account_id == bank.id, t.ref != ref, P.state.in_((*store.OPEN, "applied")))) if r.start and r.end]
    out = []
    if account.start and account.end:
        first, last = account.start.isoformat(), account.end.isoformat()
        if same := [r for r in others if r.start <= last and r.end >= first]:
            out.append(("look", "same_days", f"There is another statement of this account for these days: {day(same[0].start)} to {day(same[0].end)}."))
        before = max((r for r in others if r.end < first), key=lambda r: r.end, default=None)
        if before is not None and account.opening is not None:
            closing = db.execute(sa.select(t.data).where(t.ref == before.ref)).scalar()
            closing = _account(json.loads(closing), account.card).closing
            if closing is not None and closing != account.opening:
                out.append(("look", "gap", f"The statement before it ended on {day(before.end)} with {money_text(closing)}, and this one begins with {money_text(account.opening)}. A statement in between may be missing."))
    if k := sum(bool(f.get("earlier")) for f in fates.values()):
        out.append(("look", "earlier", f"{_lines(k)} read{'s' if k == 1 else ''} exactly like one of an earlier statement and {'is' if k == 1 else 'are'} left out. If it is another payment, enter it by hand."))
    return out


def _lines(n: int) -> str:
    return "1 line" if n == 1 else f"{n} lines"


def _name(db, account_id) -> str | None:
    from app.services.account_names import account_path

    account = db.get(Account, account_id) if account_id else None
    return account_path(account).replace(":", ": ") if account is not None else None


def _card(db, account, bank, fates) -> dict:
    last4 = account.last4 or (bank.last_four if bank else None)
    who = bank.name if bank else "Credit card" if account.card else "Bank account"
    who += f" {last4}" if last4 and last4 not in who else ""
    when = f", {account.end:%B} {account.end.year}" if account.end else ""
    n = Counter(f["fate"] for f in fates.values())
    sums, moved = defaultdict(lambda: [0, ZERO]), ZERO
    for ln in account.lines:
        f = fates[ln.n]
        if f["fate"] == "post":
            sums[f["account_id"]][0] += 1
            sums[f["account_id"]][1] += ln.amount
            moved += abs(ln.amount)
    lines = [
        f"{_name(db, i)}: {_lines(k)}, {money_text(abs(v))} {'in' if v > 0 else 'out'}"
        for i, (k, v) in sorted(sums.items(), key=lambda x: -abs(x[1][1]))
    ]  # fmt: skip
    waiting = sum(_is_new(f) and f["fate"] in ("ask", "list") for f in fates.values())
    if waiting:
        lines.append(f"{_lines(waiting)} only go{'es' if waiting == 1 else ''} to your bank page.")
    if ruled := sum(_is_new(f) and bool(f.get("ruled")) for f in fates.values()):
        lines.append(f"{ruled} of these get{'s' if ruled == 1 else ''} the category of a rule there, and {'is' if ruled == 1 else 'are'} not entered.")
    if to_pay := _to_pay(fates.values()):
        lines.append(to_pay)
    if n["there"]:
        lines.append(f"{_lines(n['there'])} {'is' if n['there'] == 1 else 'are'} there already, or left out.")
    return {
        "title": f"{who}{when}: {_lines(len(account.lines))}, {n['post']} to enter" + (f", {n['ask']} need{'s' if n['ask'] == 1 else ''} you" if n["ask"] else ""),
        "party": who, "date": account.end.isoformat() if account.end else None, "amount": f"{moved:.2f}" if moved else None,
        "lines": lines, "rows": [], "fields": [], "notes": [],
    }  # fmt: skip


def _reason(seen: dict) -> str:
    """Why it waits, in one sentence: a statement is always looked at."""
    asks = sum(f["fate"] == "ask" for f in seen["fates"].values())
    for level in ("stop", "look"):
        if said := next((c["text"] for c in seen["checks"] if c["level"] == level), None):
            return said
    if asks:
        return f"{_lines(asks)} need{'s' if asks == 1 else ''} a category or an answer. Without one a line only goes to your bank page."
    return "Look through the lines, then say yes."


# -- made, looked at, changed --------------------------------------------------


def of_document(document_ref: str) -> list[str]:
    """The items made from a paper, in the order they were made."""
    with store.read() as c:
        if c is None:
            return []
        P = store.proposals.c
        return list(c.execute(sa.select(table.c.ref).join(store.proposals, P.ref == table.c.ref).where(table.c.document == document_ref).order_by(P.id)).scalars())


def from_pages(document_ref: str, pages, actor: str) -> list[str]:
    """An item for each account the paper holds. None: no statement was read."""
    try:
        accounts = paper.read(pages)
    except paper.NotRead as exc:
        raise _refuse(exc.sentence) from None
    return [propose(document_ref, account, None, actor) for account in accounts]


def from_ai(document_ref: str, pages, actor: str) -> list[str]:
    """The same from what an AI copied off the pages (page_ai.StatementPage)."""
    return [propose(document_ref, account, None, actor) for account in paper.from_ai(pages)]


IDEAS = 60  # shops of one statement an AI is asked about, in one request


def think(ref: str, suggest) -> None:
    """Ideas for the lines that no rule and no earlier line says a category
    for: what the person's own entries for that vendor say, else their AI's.
    `suggest(db, names)` gives {name: account}. The person uses one or not: a
    line with an idea waits for an answer like any other."""
    from app.edition import paper as papers

    row = _row(ref)
    data = json.loads(row.data)
    fates, lines, names = data.get("fates") or {}, {ln["n"]: ln for ln in data["account"]["lines"]}, {}
    for n, fate in fates.items():
        ln = lines.get(int(n))
        if ln and fate["fate"] == "ask" and fate["how"] == "no_category" and not fate.get("idea"):
            text = ln["payee"] if _key(ln["payee"]) else ln["words"]
            if len(_key(text)) >= 4 and not pays_a_card(ln["words"]) and not _NO_NAME.search(_BACK.sub(" ", text)):  # who was paid by check or by Zelle is no shop, and is nobody's to know
                names.setdefault(_key(text), _shop(text))
    ideas, db = {}, database.SessionLocal()
    try:
        for key, name in names.items():
            vendor = papers.who(db, name)[0]
            if vendor is not None and (account := papers.category(db, vendor, None, None)):
                its_own = _key(vendor.name) == key
                why = f"Your entries for {vendor.name} say so." if its_own else f"Your entries for {vendor.name} say so, if this is that vendor."
                ideas[key] = account, why, True  # money that comes back from them too
        left = {name: key for key, name in names.items() if key not in ideas}
        for name, account in (suggest(db, list(left)[:IDEAS]) if left else {}).items():
            ideas[left[name]] = account, "The AI has an idea.", False
    finally:
        db.close()
    row = _row(ref)  # it took a while, and a person may have been at it
    item = proposals.get(ref)
    if ideas and item["state"] in proposals.WAITING and not _begun(item):
        _look_with(item, {**json.loads(row.data), "ideas": ideas}, row.bank_account_id, row)


_BACK = re.compile(r"\b(refund(ed)?|returns?|credit|reversal)\b", re.I)


def _shop(text: str) -> str:
    """The name for somebody who has to say what it is: without the bank's own
    words, and without a number of any kind."""
    text = re.sub(r"\b(sq|tst|sp|pp|paypal) ?\*", " ", _BACK.sub(" ", text).lower())
    return " ".join(w for w in _BANK_WORDS.sub(" ", re.sub(r"[^\w'& ]+", " ", text)).split() if not re.search(r"\d", w))[:80]


def _with_ideas(db, account, ideas: dict, fates: dict) -> None:
    for ln in account.lines if ideas else ():
        fate = fates[ln.n]
        if fate["fate"] == "ask" and fate["how"] == "no_category" and not fate.get("idea"):
            which, why, both_ways = ideas.get(_key(ln.payee if _key(ln.payee) else ln.words)) or (0, "", False)
            one = db.get(Account, which) if ln.amount < 0 or both_ways else None
            if one is not None and one.is_active is not False:
                fate.update(idea=one.id, why=f"No rule says what this is. {why}")


def propose(document_ref: str, account, bank_account_id: int | None, actor: str) -> str:
    """The item's ref. The same reading makes no second item while the first
    waits, whether the app was closed in between or the file came twice."""
    plain = account.plain() if isinstance(account, paper.Account) else account
    read = [[ln["date"], ln["printed"], ln["words"]] for ln in plain["lines"]]
    mark = hashlib.sha256(json.dumps([plain["last4"], plain["opening"], plain["closing"], plain["end"], read]).encode()).hexdigest()
    P = store.proposals.c
    with store.write() as c:  # the look below reads the edition's tables, so they have to be there
        same = sa.select(table.c.ref).join(store.proposals, P.ref == table.c.ref).where(table.c.mark == mark, sa.or_(P.state.in_(store.OPEN), sa.and_(P.state == "applied", table.c.document == document_ref)))
        if there := c.execute(same.order_by(P.id.desc())).scalar():
            return there
    data = {"account": plain, "words": {}, "added": [], "opening": None, "closing": None}
    ref = store.new_ref()
    db = database.SessionLocal()
    try:
        if bank_account_id is None:
            bank_account_id = _by_last4(db, plain["last4"])
        seen = _look(db, ref, data, bank_account_id)
    finally:
        db.close()
    with store.write() as c:
        c.execute(
            sa.insert(store.proposals).values(
                ref=ref, origin="document", proposer=actor, kind="statement", tier="single", state="needs_you", document=document_ref,
                open_hash=mark, made_at=store.now(), **_values(seen, bank_account_id, plain),
            )
        )  # fmt: skip
        c.execute(sa.insert(table).values(ref=ref, document=document_ref, mark=mark, **_kept(seen, data, bank_account_id)))
        _put(c, ref, seen["steps"])
        store.note(c, "proposed", ref, actor, origin="document", kind="statement", content=proposals.hash_of(seen["steps"]))
    _look_at_later_ones(ref, bank_account_id)
    return ref


def _look_at_later_ones(ref: str, bank_account_id: int | None) -> None:
    """The list shows an item as it was last looked at. One that said "press
    Not this" may have waited for this very statement (_begun_by)."""
    t, P = table.c, store.proposals.c
    with store.read() as c:
        q = sa.select(t.ref).join(store.proposals, P.ref == t.ref).where(t.bank_account_id == bank_account_id, t.ref != ref, P.state.in_(proposals.WAITING), P.checks.contains('"nothing"'))
        others = list(c.execute(q).scalars())
    for other in others:
        try:
            proposals.look_again(other)
        except proposals.Refused:
            pass  # somebody has it open and changed it: then it was looked at


def _by_last4(db, last4: str | None) -> int | None:
    rows = db.query(BankAccount.id).filter(BankAccount.last_four == last4, BankAccount.is_active.isnot(False)).all() if last4 else []
    return rows[0][0] if len(rows) == 1 else None


def _values(seen: dict, bank_id, plain: dict) -> dict:
    card = seen["card"]
    return {
        "card": json.dumps(card), "checks": json.dumps(seen["checks"]), "reason": _reason(seen), "amount": card["amount"],
        "content_hash": proposals.hash_of(seen["steps"]), "subject": f"statement:{bank_id or 0}:{plain['end']}:{plain['closing']}"[:80],
    }  # fmt: skip


def _kept(seen: dict, data: dict, bank_id) -> dict:
    a = seen["account"]
    return {
        "bank_account_id": bank_id, "start": a.start and a.start.isoformat(), "end": a.end and a.end.isoformat(),
        "proved": int(not any(c["level"] == "stop" or c["code"] == "no_balances" for c in seen["checks"])),
        "data": json.dumps({**data, "fates": seen["fates"]}),
        "import_ids": json.dumps([f["import_id"] for f in seen["fates"].values() if f.get("import_id")]),
    }  # fmt: skip


def _put(c, ref: str, steps: list) -> None:
    T, P = store.steps, store.proposals
    pid = c.execute(sa.select(P.c.id).where(P.c.ref == ref)).scalar()
    c.execute(sa.delete(T).where(T.c.proposal_id == pid))
    proposals._put_steps(c, pid, steps)


def _row(ref: str):
    with store.read() as c:
        row = c and c.execute(sa.select(table).where(table.c.ref == ref)).first()
    if not row:
        raise _refuse("There is no such statement in this company's Inbox.", 404)
    return row


def _begun(item: dict) -> bool:
    return any(s["state"] in ("applied", "undone") for s in item["steps"])


def look_again(item: dict) -> dict:
    """The lines as the bank page and the books have them now. Once part of it
    is in, the rest stays as it was approved."""
    if _begun(item):
        return item
    row = _row(item["ref"])
    data, bank_id = json.loads(row.data), row.bank_account_id
    if bank_id is None:  # added on the Banking page since
        db = database.SessionLocal()
        try:
            bank_id = _by_last4(db, data["account"]["last4"])
        finally:
            db.close()
    return _look_with(item, data, bank_id, row)


def _look_with(item: dict, data: dict, bank_id, row, actor: str | None = None) -> dict:
    data.pop("fates", None)
    db = database.SessionLocal()
    try:
        seen = _look(db, item["ref"], data, bank_id)
    finally:
        db.close()
    values, kept = _values(seen, bank_id, data["account"]), _kept(seen, data, bank_id)
    if actor is None and (item["state"] == "failed" or item["reason"] == store.RESTORED):
        values["reason"] = item["reason"]  # it keeps saying so until it is tried, or touched
    same_steps = values["content_hash"] == item["content_hash"]
    if same_steps and all(values[k] == item[k] for k in ("reason", "amount", "subject")) and seen["card"] == item["card"] and seen["checks"] == item["checks"] and kept["data"] == row.data:
        return item
    P = store.proposals
    with store.write() as c:
        done = c.execute(
            sa.update(P).where(P.c.ref == item["ref"], P.c.content_hash == item["content_hash"], P.c.state == item["state"])
            .values(state=item["state"] if actor is None else "needs_you", **values)
        )  # fmt: skip
        if done.rowcount != 1:
            raise _refuse("This item changed in the meantime. Look at it again.", 409)
        c.execute(sa.update(table).where(table.c.ref == item["ref"]).values(**kept))
        if not same_steps:
            _put(c, item["ref"], seen["steps"])
        if actor is not None:
            store.note(c, "changed", item["ref"], actor, before=item["content_hash"], after=values["content_hash"])
    return proposals.get(item["ref"])


def _open_item(ref: str) -> tuple[dict, dict, object]:
    row, item = _row(ref), proposals.get(ref)
    if item["state"] not in proposals.WAITING:
        raise _refuse("This item has been decided already.", 409)
    if _begun(item):
        raise _refuse("Part of this statement is in your books already, so its lines stay as they are.", 409)
    return item, json.loads(row.data), row


def choose_account(ref: str, bank_account_id: int, actor: str) -> dict:
    item, data, row = _open_item(ref)
    db = database.SessionLocal()
    try:
        bank = db.get(BankAccount, bank_account_id)
        if bank is None or bank.is_active is False:
            raise _refuse("That bank account is not in your books. Choose another.")
    finally:
        db.close()
    if bank_account_id != row.bank_account_id:
        for said in data["words"].values():  # answers about the other account's page
            said.pop("decision", None)
            said.pop("not", None)
    return _look_with(item, data, bank_account_id, row, actor)


def change_lines(ref: str, content_hash: str, actor: str, *, changes=(), add=(), remove=(), opening=None, closing=None) -> dict:
    """A person's word on the lines: a category, "the same" or "another
    payment", a corrected day, name or amount, a line read by mistake or not
    read, a balance."""
    item, data, row = _open_item(ref)
    if proposals.seen_hash(item) != content_hash:
        raise _refuse("This item changed after it was shown to you. Look at it again.", 409)
    lines = {ln["n"]: ln for ln in [*data["account"]["lines"], *data["added"]]}
    fates = data["fates"]
    db = database.SessionLocal()
    try:
        for one in changes:
            n = one["n"]
            if n not in lines:
                raise _refuse(f"There is no line {n} on this statement.")
            said = data["words"].setdefault(str(n), {})
            for key, value in one.items():
                if key != "n":
                    _word(db, said, key, value, row.bank_account_id, fates.get(str(n), {}))
            if n in {a["n"] for a in data["added"]}:  # the person's own line: there is no first reading to keep
                lines[n].update({k: said.pop(k) for k in ("date", "payee", "amount") if said.get(k)})
    finally:
        db.close()
    for n in remove:
        if n not in lines:
            raise _refuse(f"There is no line {n} on this statement.")
        if any(a["n"] == n for a in data["added"]):
            data["added"] = [a for a in data["added"] if a["n"] != n]
            data["words"].pop(str(n), None)
        else:
            data["words"].setdefault(str(n), {})["removed"] = True
    for one in add:
        if len(lines) >= paper.MOST_LINES:
            raise _refuse(paper.TOO_LONG)
        n = max(lines, default=0) + 1
        lines[n] = {"n": n, "page": one.get("page") or 1, "y": one.get("y") or 0, **{k: _value(k, one.get(k)) for k in ("date", "payee", "amount")}}
        data["added"].append(lines[n])
    for side, value in (("opening", opening), ("closing", closing)):
        if value is not None:
            data[side] = _value("balance", value)
    return _look_with(item, data, row.bank_account_id, row, actor)


def _word(db, said: dict, key: str, value, bank_id, fate: dict) -> None:
    if value is None or value is False or value == "":
        said.pop(key, None)
        if key == "decision":
            said.pop("not", None)
        return
    if key == "account_id":
        account, bank = db.get(Account, value), db.get(BankAccount, bank_id) if bank_id else None
        if account is None or account.is_active is False:
            raise _refuse("That category is not in use in your books. Choose another.")
        if bank is not None and account.id == bank.account_id:
            raise _refuse("The category is the statement's own account. Choose another.")
    elif key == "vendor_id":
        vendor = db.get(Vendor, value)
        if vendor is None or vendor.is_active is False:
            raise _refuse("That vendor is not in use in your books. Choose another.")
    elif key == "decision":
        if value not in DECISIONS:
            raise _refuse("Say same, other or list.")
        if value == "other" and fate.get("how") == "on_page":
            raise _refuse("Your bank page has this very line, so it cannot go there a second time. If it is another payment, enter it by hand.")
        if value == "other":  # a "no" is to what was shown: there may be more to ask about
            shown = fate.get("asked") or [f"e{fate['entry_line']}" if fate.get("how") == "match" else fate.get("how") or ""]
            said["not"] = sorted({*said.get("not", ()), *shown})
    else:
        value = _value(key, value)
    said[key] = value


def _value(key: str, value) -> str:
    if key == "date":
        try:
            return date.fromisoformat(str(value)).isoformat()
        except ValueError:
            raise _refuse("Write the day as YYYY-MM-DD.") from None
    if key == "payee":
        if not (text := _plain(str(value or ""), 200)):
            raise _refuse("Say who the line is about.")
        return text
    try:
        number = Decimal(str(value).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        number = Decimal("NaN")
    if not number.is_finite() or abs(number) >= 10**10 or number != number.quantize(Decimal("0.01")) or key == "amount" and not number:
        raise _refuse("That is not an amount of dollars and cents.")
    return f"{number:.2f}"


# -- on the yes ----------------------------------------------------------------


def nothing_came(step: dict, answer) -> str | None:
    """The app answers 200 to a file it could not take, and says so inside."""
    said = answer.json if step["template"] == IMPORT and isinstance(answer.json, dict) else {}
    return str(said["errors"][0]) if said.get("errors") else None


def _bank_line(db, row, fate: dict) -> BankTransaction | None:
    if fate.get("line_id"):
        return db.get(BankTransaction, fate["line_id"])
    q = db.query(BankTransaction).filter(BankTransaction.bank_account_id == row.bank_account_id, BankTransaction.import_id == fate.get("import_id"))
    return q.first() if fate.get("import_id") else None


def _of_line(step: dict) -> str | None:
    m = re.search(r"/line-(\d+)/", step["path"])
    return m[1] if m else None


def at_last(ref: str, step: dict) -> tuple[dict | None, str | None]:
    """(the step for the line as it is on the bank page now, None), or (None,
    why it is not sent). The feed, a rule or a person may have been faster,
    and a stop in the middle can have come before the app's own matching."""
    n = _of_line(step)
    if n is None and step["template"] != UNMATCH:
        return step, None
    if n is None:  # an older line that the import was to match
        db = database.SessionLocal()
        try:
            bt = db.get(BankTransaction, int(step["path"].split("/")[-2]))
            return (step if bt is not None and bt.match_status == "auto" else None), None
        finally:
            db.close()
    row = _row(ref)
    data = json.loads(row.data)
    fate, said = data["fates"][n], data["words"].get(n, {})
    db = database.SessionLocal()
    try:
        bt = _bank_line(db, row, fate)
        if bt is None:
            return None, "This line did not arrive on your bank page."
        if step["template"] == ADD and bt.match_status == bank_dedupe.IN_BOOKS:
            return None, f"Your bank page set {money_text(abs(bt.amount))} of {day(bt.date)} aside, as in your books already. If it is another payment, press \"Restore\" there, under \"Show excluded\"."
        if (bt.match_status == "unmatched") == (step["template"] in (UNMATCH, RESTORE)):
            return None, None  # it is where this step would bring it, or a person was faster
        if step["template"] == ADD:
            bank = db.get(BankAccount, row.bank_account_id)
            if any(f"e{c['line_id']}" not in said.get("not", ()) for c in bank_matching.candidate_lines(db, bank.account_id, bt.amount, bt.date, NEAR)):
                return None, f"Your books have an entry for {money_text(abs(bt.amount))} near {day(bt.date)}. Match it on your bank page."
        return {**step, "path": step["path"].replace(f"line-{n}", str(bt.id))}, None
    finally:
        db.close()


def waiting(document_ref: str) -> tuple[int, int]:
    """(lines of this paper that are in the books, lines that wait on the bank
    page), as it is now, of the statements a person said yes to."""
    B, P = BankTransaction.__table__.c, store.proposals.c
    states: list = []
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(table.c.bank_account_id, table.c.data).join(store.proposals, P.ref == table.c.ref).where(table.c.document == document_ref, P.state == "applied")).all()
        for row in rows:
            fates = json.loads(row.data)["fates"].values()
            q = sa.select(B.match_status).where(B.bank_account_id == row.bank_account_id)
            for key, column in (("line_id", B.id), ("import_id", B.import_id)):
                ids = [f[key] for f in fates if f.get(key)]
                for n in range(0, len(ids), 500):
                    states += c.execute(q.where(column.in_(ids[n : n + 500]))).scalars()
    return sum(s not in ("unmatched", "excluded") for s in states), states.count("unmatched")


WAIT_THERE = " on your bank page."


def how_it_ended(c, proposal) -> str | None:
    """What still waits, for an item that is done. Read through the open
    connection: this is asked while the answer is being written down."""
    row = c.execute(sa.select(table).where(table.c.ref == proposal.ref)).first()
    B = BankTransaction.__table__.c
    fates = json.loads(row.data)["fates"].values() if row else ()
    ids, waiting = [f["import_id"] for f in fates if f.get("import_id")], 0
    for n in range(0, len(ids), 500):
        waiting += c.execute(sa.select(sa.func.count()).where(B.bank_account_id == row.bank_account_id, B.import_id.in_(ids[n : n + 500]), B.match_status == "unmatched")).scalar()
    if back := [f["line_id"] for f in fates if f.get("line_id") and _is_new(f)]:
        waiting += c.execute(sa.select(sa.func.count()).where(B.id.in_(back), B.match_status == "unmatched")).scalar()
    S = store.steps.c
    refused = c.execute(sa.select(S.error).where(S.proposal_id == proposal.id, S.state == "refused", S.error.isnot(None)).order_by(S.position)).scalars().all()
    said = f"{_lines(waiting)} wait{'s' if waiting == 1 else ''}{WAIT_THERE}" if waiting else ""
    if refused:
        said += f" {_lines(len(refused))} could not be entered: {refused[0]}"
    if waiting:
        said += f" {_to_pay([f for f in fates if _still_waits(c, row, f)])}"
    return said.strip() or None


def _still_waits(c, row, fate: dict) -> bool:
    B = BankTransaction.__table__.c
    if fate.get("import_id"):
        where = sa.and_(B.bank_account_id == row.bank_account_id, B.import_id == fate["import_id"])
    elif fate.get("line_id"):
        where = B.id == fate["line_id"]
    else:
        return False
    return c.execute(sa.select(B.match_status).where(where)).scalar() == "unmatched"


# -- taken back ----------------------------------------------------------------


def _to_take_back(item: dict) -> dict:
    """What undo has to do, read from the bank page and not from what was
    planned: {"send": [(line, path, body)], "aside": [bank lines], "stays": [why],
    "copies": [(line, the feed's copy of it)]}."""
    row = _row(item["ref"])
    data = json.loads(row.data)
    out = {"bank": row.bank_account_id, "send": [], "aside": [], "stays": [], "copies": []}
    added = {_of_line(s): {i for t, i in s["records"] if t == "transactions"} for s in item["steps"] if s["template"] == ADD}
    gone, before = [], set(json.loads(row.set_aside or "[]"))
    db = database.SessionLocal()
    try:
        for n, fate in data["fates"].items():
            bt = _bank_line(db, row, fate) if _is_new(fate) else None
            if bt is None or bt.match_status in bank_dedupe.EXCLUDED:
                gone += [bt] if bt is not None and bt.id in before else []  # an undo that was stopped
                continue
            entry = db.get(Transaction, bt.transaction_id) if bt.transaction_id else None
            if bt.match_status == "added" and entry is not None and entry.id in added.get(n, ()):
                page = "/api/transfers" if entry.source_type == "transfer" else "/api/banking/entries"
                out["send"].append((bt.id, f"{page}/{entry.id}/void", None))
            elif bt.match_status == "auto" or bt.match_status == "manual" and fate.get("how") == "match" and bt.transaction_line_id == fate.get("entry_line"):
                out["send"].append((bt.id, f"/api/banking/transactions/{bt.id}/unmatch", None))
                if fate.get("ticked"):  # it was marked as cleared before this statement came
                    line = db.get(TransactionLine, bt.transaction_line_id)
                    out["send"].append((None, f"/api/banking/registers/{line.account_id}/lines/{line.id}/cleared", {"cleared": True}))
            elif bt.match_status != "unmatched":
                out["stays"].append("It was entered or changed on the bank page since.")
                continue
            out["aside"].append(bt.id)
            gone.append(bt)
        out["copies"] = [(line.id, bt.id) for line, bt in _copies_of(db, row.bank_account_id, gone)]
    finally:
        db.close()
    return out


def _copies_of(db, bank_account_id: int, lines: list) -> list[tuple]:
    """The feed's own copies of these lines, set aside because the books had
    them. Without these lines nothing else would show that the payment is open."""
    if not lines:
        return []
    B, ours = BankTransaction, _ours(db, bank_account_id)
    first, last = min(bt.date for bt in lines) - timedelta(days=NEAR), max(bt.date for bt in lines) + timedelta(days=NEAR)
    aside = db.query(B).filter(B.bank_account_id == bank_account_id, B.match_status == bank_dedupe.IN_BOOKS, B.date.between(first, last)).all()
    aside = [bt for bt in aside if bt.id not in ours]
    out = _pairs(lines, aside, lambda line, bt: line.date == bt.date or _alike(line.payee, bt.payee))
    lines, aside = ([x for x in every if x not in {pair[k] for pair in out}] for k, every in enumerate((lines, aside)))
    return out + _pairs(lines, aside, lambda line, bt: line.id in ours and _is_copy(line, bt, ours[line.id]))


def can_take_back(item: dict) -> bool:
    if not any(s["state"] == "applied" for s in item["steps"]):
        return False
    plan = _to_take_back(item)
    return bool(plan["send"] or plan["aside"] or plan["copies"])


async def take_back(request, item: dict, actor: str, jar) -> dict:
    """The entries voided, the matches undone, then the lines set aside on the
    bank page: the app has no way to take a line off it. Each line by itself;
    one the app refuses (reconciled, closed) stays as it is."""
    from starlette.concurrency import run_in_threadpool

    from app.services import served_companies

    plan = await run_in_threadpool(_to_take_back, item)
    company, stays, kept = served_companies.current_file() or "", list(plan["stays"]), set()

    async def ask(path, body) -> replay.Answer | None:
        async def heard(_answer):
            pass

        step = {"method": "POST", "path": path, "query": [], "body": body}
        return await replay.send(request, step, {"ref": item["ref"], "save_id": uuid.uuid4().hex, "company": company}, jar, heard)

    for line, path, body in plan["send"]:
        answer = await ask(path, body)
        if line is not None and (answer is None or not answer.ok):
            kept.add(line)
            stays.append(answer.sentence() if answer else "PraxeumBooks does not know yet whether this was undone.")
    aside, copies = [i for i in plan["aside"] if i not in kept], [bt for line, bt in plan["copies"] if line not in kept]
    if aside:
        # written down first: set aside by this, not by a person, whatever happens next
        await run_in_threadpool(_note_set_aside, item["ref"], aside)
        answer = await ask(f"/api/banking/accounts/{plan['bank']}/feed/exclude-all", {"line_ids": aside})
        if answer is None or not answer.ok:
            stays.append(answer.sentence() if answer else "PraxeumBooks does not know yet whether this was undone.")
            copies = []
    for bt in copies:
        answer = await ask(f"/api/banking/transactions/{bt}/restore", None)
        if answer is None or not answer.ok:
            stays.append(answer.sentence() if answer else "PraxeumBooks does not know yet whether this was undone.")
    await run_in_threadpool(_after_taking_back, item, actor, stays)
    return await run_in_threadpool(proposals.get, item["ref"])


def _note_set_aside(ref: str, lines: list[int]) -> None:
    with store.write() as c:
        before = c.execute(sa.select(table.c.set_aside).where(table.c.ref == ref)).scalar()
        c.execute(sa.update(table).where(table.c.ref == ref).values(set_aside=json.dumps(sorted({*json.loads(before or "[]"), *lines}))))


def _after_taking_back(item: dict, actor: str, stays: list[str]) -> None:
    P, T = store.proposals, store.steps
    if stays:
        values = {"reason": f"Not all of it could be undone: {_lines(len(stays))} stay{'s' if len(stays) == 1 else ''}. {stays[0]}"}
    else:
        values = {"state": "undone", "reason": SET_ASIDE, "open_hash": None}
    with store.write() as c:
        if not stays:
            c.execute(sa.update(T).where(T.c.proposal_id == item["id"], T.c.state == "applied").values(state="undone"))
        c.execute(sa.update(P).where(P.c.id == item["id"]).values(**values))
        store.note(c, "undo_stopped" if stays else "undone", item["ref"], actor, problem=stays[0] if stays else None)


# -- "Always do this?" ---------------------------------------------------------


def always(ref: str, n: int, actor: str) -> dict:
    """An ordinary bank rule for lines like this one: {rule, sentence}, or
    {no, sentence} when it could catch what it should not."""
    from app.routes.bank_rules import create_rule
    from app.schemas.bank_rules import BankRuleCreate

    item, data, _ = _open_item(ref)
    fate = data["fates"].get(str(n), {})
    line = next((ln for ln in _account(data, bool(_card_of(ref, data))).lines if ln.n == n), None)
    if line is None:
        raise _refuse(f"There is no line {n} on this statement.")
    if not fate.get("account_id") or fate.get("how") != "person":
        raise _refuse("Choose a category for this line first.")
    db = database.SessionLocal()
    try:
        body, said = _rule(db, line.payee if _key(line.payee) else line.words, line, fate)
        if body is None:
            return {"no": True, "sentence": said}
        rule = create_rule(BankRuleCreate(**body), db)
    finally:
        db.close()
    with store.write() as c:
        store.note(c, "rule", ref, actor, rule=rule.id, line=n)
    proposals.look_again(item["ref"])
    return {"rule": {"id": rule.id, "name": rule.name, "pattern": rule.pattern, "account": rule.account_name}, "sentence": said}


def _card_of(ref: str, data: dict) -> bool:
    db = database.SessionLocal()
    try:
        bank = db.get(BankAccount, _row(ref).bank_account_id)
        return bank.account.bank_kind == "credit_card" if bank is not None and bank.account is not None else data["account"]["card"]
    finally:
        db.close()


def _rule(db, payee: str, line, fate: dict) -> tuple[dict | None, str]:
    """(the rule, what it will do) or (None, why there is none)."""
    key = _key(payee)
    if _NO_NAME.search(payee) or len(key.replace(" ", "")) < 5 or not set(key.split()) - _VAGUE:
        return None, "The bank's words for this line do not say who it was, so PraxeumBooks asks each time."
    # those words as the bank writes them, with what stands between them
    m = re.search(r"\W+".join(map(re.escape, key.split())), payee, re.I)
    if m is None:
        return None, "The bank's words for this line change too much for a rule."
    old = bank_rules_engine.rule_for(db, payee, line.amount, line.words)
    if old is not None:
        return None, f"Your rule \"{old.name}\" decides lines like this one. Change that rule on the Bank Rules page."
    way = "out" if line.amount < 0 else "in"
    body = {
        "name": key.title(), "pattern": bank_rules_engine.escape_pattern(m[0].lower()), "rule_type": "contains",
        "account_id": fate["account_id"], "vendor_id": fate.get("vendor_id"), "amount_direction": way,
    }  # fmt: skip
    trial, fits = BankRule(is_active=True, priority=0, description_join="none", **body), 0
    for bt in db.query(BankTransaction).filter(BankTransaction.transaction_id.isnot(None)).order_by(BankTransaction.id.desc()).limit(5000):
        if bank_rules_engine._hit(trial, (bt.payee or "").lower(), None, bt.amount):
            entry, fits = db.get(Transaction, bt.transaction_id), fits + 1
            if entry is not None and fate["account_id"] not in {ln.account_id for ln in entry.lines}:
                return None, "An earlier line like this went to another category, so PraxeumBooks asks each time."
    earlier = f" It fits {_lines(fits)} you entered before." if fits else ""
    return body, f"From now on, money {way} with \"{m[0]}\" goes to {_name(db, fate['account_id'])}.{earlier}"


# -- for the page --------------------------------------------------------------


def get(ref: str) -> dict:
    return shown(proposals.look_again(ref))


def shown(item: dict) -> dict:
    """The statement as its page shows it."""
    ref = item["ref"]
    row = _row(ref)
    data = json.loads(row.data)
    db = database.SessionLocal()
    try:
        bank = db.get(BankAccount, row.bank_account_id) if row.bank_account_id else None
        card = bank.account.bank_kind == "credit_card" if bank is not None and bank.account is not None else bool(data["account"]["card"])
        account = _account(data, card)
        steps = {_of_line(s): s for s in item["steps"] if _of_line(s)}
        read = {ln.n: ln for ln in paper.settle(paper.Account.of(data["account"]), card).lines}
        lines = [_shown(db, ln, data, read.get(ln.n), steps.get(str(ln.n))) for ln in account.lines]
        removed = [ln for ln in read.values() if data["words"].get(str(ln.n), {}).get("removed")]
        banks = db.query(BankAccount).filter(BankAccount.is_active.isnot(False)).order_by(BankAccount.name, BankAccount.id)
        out = {
            "ref": ref, "document": row.document, "state": item["state"], "reason": item["reason"], "content_hash": proposals.seen_hash(item),
            "title": item["card"]["title"], "does": item["card"]["lines"], "checks": item["checks"], "can_undo": proposals.can_undo(item),
            "account": {
                "last4": account.last4, "card": card, "start": row.start, "end": row.end,
                "opening": _text(account.opening), "closing": _text(account.closing),
                "bank_account_id": row.bank_account_id, "name": bank.name if bank else None,
            },
            "banks": [{"id": b.id, "name": b.name, "last4": b.last_four, "card": bool(b.account and b.account.bank_kind == "credit_card")} for b in banks],
            "counts": dict(Counter(ln["fate"] for ln in lines)),
            "lines": lines,
            "removed": [{"n": ln.n, "page": ln.page, "y": ln.y, "payee": ln.payee, **_day_and_amount(ln)} for ln in removed],
        }  # fmt: skip
        if item["state"] == "applied" and bank is not None and row.end and account.closing is not None:
            # what the reconcile page asks for; a card's balance is what is owed
            out["reconcile"] = {"account_id": bank.account_id, "statement_date": row.end, "statement_balance": _text(account.closing)}
        return out
    finally:
        db.close()


def _text(value) -> str | None:
    return None if value is None else f"{value:.2f}"


def _day_and_amount(ln) -> dict:
    return {"date": ln.date and ln.date.isoformat(), "amount": _text(ln.amount)}


def _shown(db, ln, data: dict, first, step: dict | None) -> dict:
    """`first`: the line as it was read, None for one a person added."""
    fate, said = data["fates"].get(str(ln.n), {}), data["words"].get(str(ln.n), {})
    vendor = db.get(Vendor, fate["vendor_id"]) if fate.get("vendor_id") else None
    out = {
        "n": ln.n, "page": ln.page, "y": ln.y, "payee": ln.payee, "words": ln.words, **_day_and_amount(ln),
        "balance": _text(ln.balance), "check_no": ln.check_no,
        **{k: fate.get(k) for k in ("fate", "how", "why", "account_id", "vendor_id")},
        "account": _name(db, fate.get("account_id")), "vendor": vendor.name if vendor else None, "decision": said.get("decision"),
        # near: "same" leaves it out. double: "same" is for the entry, bill or invoice named
        "question": fate.get("fate") == "ask" and fate.get("how") in ("near", "double", "mixed_up"),
        "added": first is None, "to_do": bool(fate.get("by_you")),  # by the person, on the bank page
        "was": {k: v for k, v in {"payee": first.payee, **_day_and_amount(first)}.items() if said.get(k)} if first else {},
    }  # fmt: skip
    if fate.get("idea"):
        out["idea"] = {"account_id": fate["idea"], "account": _name(db, fate["idea"])}
    if step is not None and step["state"] != "waiting":
        out["done"], out["error"] = step["state"], step["error"]
    return out


# -- a feed that comes after the statement -------------------------------------


def _is_copy(line, bt, days: tuple) -> bool:
    """Whether the feed's line can be this one of a statement of those days."""
    start, end, proved = days
    if bank_dedupe.cannot_be_the_same_line(bt.import_source, bt.import_id, bt.check_number, line.import_source, line.import_id, line.check_number):
        return False
    if proved and start and end and start <= bt.date <= end - timedelta(days=NEAR):
        return True  # the statement holds every line of its days, but what was bought in the last ones may stand on the next
    return _alike(line.payee, bt.payee) and (end is None or bt.date <= end + timedelta(days=1))


def _copies_set_aside(db, bank_account, rows) -> int:
    """The app set aside the lines its books have already; then those a
    statement brought, which the app does not know when the feed says another
    day or other words. They can be restored like any the app set aside."""
    from app.edition.layer import REPLAY

    rows = list(rows)
    count = _apps_own(db, bank_account, rows)
    if REPLAY.get() is not None or not inspect(db.connection()).has_table(table.name):
        return count  # an approved step brings what was looked at before
    ours = _ours(db, bank_account.id)
    waiting = [bt for bt in rows if bt.match_status == "unmatched" and bt.id not in ours]
    if not ours or not waiting:
        return count
    first, last = min(bt.date for bt in waiting) - timedelta(days=2 * NEAR), max(bt.date for bt in waiting) + timedelta(days=2 * NEAR)
    page = db.query(BankTransaction).filter(BankTransaction.bank_account_id == bank_account.id, BankTransaction.date.between(first, last)).all()
    lines = [bt for bt in page if bt.id in ours and bt.match_status != "excluded"]
    copy = lambda line, bt: _is_copy(line, bt, ours[line.id])  # noqa: E731
    # a copy set aside before answers for its line, or a second real payment would be taken for it
    known = [bt for bt in page if bt.id not in ours and bt.match_status == bank_dedupe.IN_BOOKS and bt not in rows]
    answered = {line.id for line, _ in _pairs(lines, known, copy)}
    for _, bt in _pairs([ln for ln in lines if ln.id not in answered], waiting, copy):
        if not bank_matching.candidate_lines(db, bank_account.account_id, bt.amount, bt.date, NEAR):
            bt.match_status = bank_dedupe.IN_BOOKS
            count += 1
    return count


_apps_own = bank_dedupe.set_aside_already_in_books
_apps_add_all = bank_matching.add_all
LEFT_OPEN = "It may be in your books already, or it was left open on its statement. Match it, or add it by itself"


def _add_all(db, bank_account, picks=None, only=None):
    """"Add all" leaves out what a person was asked about, or kept off the
    books, on a statement, and what the books, a bill or an invoice may have
    the other side of (bank_money.not_unasked): the import gave it the
    category of a rule all the same. One they gave a category themselves goes
    in, and so does the one that is ticked and added by itself."""
    if only is not None and len(set(only)) < 2:
        return _apps_add_all(db, bank_account, picks, only)
    from app.edition import bank_money

    ids = set()
    if inspect(db.connection()).has_table(table.name):
        for (data,) in db.execute(sa.select(table.c.data).where(table.c.bank_account_id == bank_account.id)):
            for f in json.loads(data).get("fates", {}).values():
                if f.get("how") in ("double", "chosen", "doubt") and _is_new(f):
                    ids |= {f.get("line_id"), f.get("import_id")} - {None}
    B = BankTransaction
    lines = db.query(B).filter(B.bank_account_id == bank_account.id, B.match_status == "unmatched", B.category_account_id.isnot(None)).order_by(B.date, B.id).all()
    if only is not None:  # several ticked at once: nobody looked at each
        lines = [bt for bt in lines if bt.id in set(only)]
    by_rule = [bt for bt in lines if bt.category_rule_id is not None]
    why = {bt.id: LEFT_OPEN for bt in by_rule if ids & {bt.id, bt.import_id}}
    why = bank_money.not_unasked(db, [bt for bt in by_rule if bt.id not in why]) | why
    kept = [bt for bt in lines if bt.id in why]
    if not kept:
        return _apps_add_all(db, bank_account, picks, only)
    left = {bt.id for bt in kept}
    out = _apps_add_all(db, bank_account, picks, [i for i in only if i not in left] if only is not None else [bt.id for bt in lines if bt.id not in left])
    out["skipped"] += [{"id": bt.id, "reason": why[bt.id], "date": bt.date.isoformat(), "payee": bt.payee or bt.description or None, "amount": str(bt.amount)} for bt in kept]
    return out


def install() -> None:
    bank_dedupe.set_aside_already_in_books = _copies_set_aside
    bank_matching.add_all = _add_all
