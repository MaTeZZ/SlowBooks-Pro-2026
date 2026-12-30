"""The app's own checks of an Inbox item, against the books as they are now.

    stop   it cannot be approved until it is changed
    look   a person approves it by itself, not with others
    ok     passed; said on the card

Upstream refuses a good deal by itself when the entry is posted. What is here
is what it would accept without a word (an account that does not exist, the
same bill under another spelling, a category nobody but the AI chose), and
what it is better to hear before anything is posted.
"""

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import sqlalchemy as sa
from fastapi.exceptions import RequestValidationError

from app import database
from app.edition import bank_money, cards, policy, store
from app.edition.cards import day, money_text, trouble
from app.models.accounts import Account, AccountType
from app.models.bank_rules import BankRule
from app.models.banking import BankTransaction
from app.models.bills import Bill, BillLine, BillPayment, BillPaymentAllocation, BillStatus
from app.models.contacts import Contact, Customer, Vendor
from app.models.credit_memos import CreditMemo, CreditMemoStatus
from app.models.email_log import EmailLog
from app.models.estimates import Estimate
from app.models.invoices import Invoice, InvoiceLine, InvoiceStatus
from app.models.items import Item
from app.models.jobs import Job
from app.models.pay_applications import PayApplication
from app.models.payments import Payment
from app.models.purchase_orders import PurchaseOrder
from app.models.recurring import RecurringInvoice, RecurringInvoiceLine
from app.models.transactions import Transaction, TransactionLine
from app.models.vendor_credits import VendorCredit, VendorCreditStatus
from app.services.draft_invoices import draft_message, is_draft
from app.services.possible_duplicates import payee_words, similar_payees
from app.services.voids import voided_transaction_ids

NEAR = timedelta(days=7)
TWIN = timedelta(days=1)  # two recurring invoices of one customer for the same amount
PAID_LATER = timedelta(days=60)  # how long after its date a bill may have been paid by card or bank
OLD = timedelta(days=365)
LATE_ALREADY = timedelta(days=3)  # a weekend: an invoice due on receipt, looked at on Monday
ZERO = Decimal("0")
OWED_AGAIN = "owed_again"  # passed only because an earlier step voids the old payment
MATCHED = ("auto", "manual", "added", "in_books")
HAVE_ALREADY = "Or a vendor you have already"  # a field of a paper's card (paper.py)


def run(steps, origin, paper=None) -> list:
    """`paper`: the paper.Paper the item was made from, for what a person typed on its card."""
    db = database.SessionLocal()
    try:
        return _Check(db, steps, origin, paper).all()
    finally:
        db.close()


class _Check:
    def __init__(self, db, steps, origin, paper=None):
        self.db, self.origin, self.paper = db, origin, paper
        self.books = cards.Books(db, steps)
        self.found: list = []
        self._earlier: dict = {}

    def say(self, level, code, text, step=None, field=None, links=None):
        out = {"level": level, "code": code, "text": cards.one_stop(text)}
        key = step and field and f"{step['position']}.{field}"
        if key and key in {f["key"] for f in self.books.fields(step)}:
            out["field"] = key
        if links:
            out["links"] = links
        self.found.append(out)

    def all(self) -> list:
        sound = [s for s in self.books.left if self.there(s) and self.priced(s)]
        for s in sound:
            self.when(s)
            if special := getattr(self, "_" + self.books.kind(s), None):
                special(s)
        if self.books.main in sound:
            self.waiting(self.books.main)
        said = [(self.books.kind(s), self.books.party_name(self.books.party(s)), self.books.dated(s), self.books.money(s).amount) for s in sound]
        if twice := next((k for k in said if k[3] and said.count(k) > 1), None):
            self.say("look", "twice", f"Two steps of this item are for the same amount, {money_text(twice[3])}, on the same day.")
        if self.origin in ("ai", "document") and (several := len(self.books.entries)) > 1:
            self.say("look", "several", f"This item holds {several} entries. Look at each of them.")
        # the milder reasons last: the first one found is what the list shows
        for s in sound:
            self.known_party(s)
            self.categories(s)
        return self.found

    # -- every step

    def there(self, step) -> bool:
        """Every record it names exists and is in use."""
        fine = True
        for place, key, value in self.books.ids(step):
            record, what = self.books.get(cards.MODELS[key], value), cards.label(key).lower()
            if record is None:
                fine = False
                self.say("stop", "missing", f"The {what} it names (number {value}) is not in your books. Choose another.", step, f"body.{place}")
            elif isinstance(record, (Account, Vendor, Customer, Item)) and record.is_active is False:
                fine = False
                self.say("stop", "inactive", f"{self.books.name(record)} is not in use any more. Choose another, or make it active again.", step, f"body.{place}")
        kind = self.books.kind(step)
        if kind in ("recurring", "void", "invoice_email", "invoice_mark_sent") and self.books.target(step) is None:
            self.say("stop", "missing", f"{'The schedule' if kind == 'recurring' else 'The entry'} it is about is not in your books.")
            return False
        return fine

    def priced(self, step) -> bool:
        """What the app itself would refuse, in its own words."""
        try:
            money = self.books.money(step)
        except Exception as exc:
            if (why := trouble(exc)) is None:
                raise
            self.say("stop", "refused", why)
            return False
        if self.books.missing:
            self.say("stop", "missing", f"The account {self.books.missing[0]} is missing from your chart of accounts, and this has to post to it.")
            return False
        if money.currency:
            self.say("look", "currency", f"This is in {money.currency}, not in your own currency. Check the rate.")
        if money.amount is not None and (step["body"] or {}).get("lines"):
            self.say("ok", "adds_up", f"The lines add up to {money_text(money.total, money.currency)}.")
        return True

    def when(self, step) -> None:
        from app.services.closing_date import get_closing_date

        on = self.books.dated(step)
        if on is None:
            return
        closed, today = get_closing_date(self.db), date.today()
        field = "body.dated" if self.books.kind(step) == "recurring" else "body.date"
        if closed and on <= closed:
            self.say("stop", "closed", f"{day(on)} is in a closed period: the books are closed through {day(closed)}.", step, field)
        elif self.books.kind(step) == "void" or self.books.kind(step) == "recurring" and on == self.books.occurrence(step):
            pass  # the original's date, or the schedule's own
        elif on > today + timedelta(days=1):  # the person's evening can be the server's tomorrow, or the other way round
            self.say("look", "future", f"The date, {day(on)}, is in the future.", step, field)
        elif on < today - OLD:
            self.say("look", "old", f"The date, {day(on)}, is more than a year ago.", step, field)
        else:
            self.say("ok", "date", f"{day(on)} is in an open period.")

    def refuses(self, code, ask, *args, step=None, field=None):
        """Ask one of upstream's own guards; its refusal is a stop."""
        try:
            return ask(*args)
        except Exception as exc:
            if (why := trouble(exc)) is None:
                raise
            self.say("stop", code, why, step, field)
            return None

    def asked(self, step) -> None:
        """Where the app asks before it goes on: it refuses until a person
        has answered on the card."""
        found = self.books.question(step)
        if found is None:
            return
        key, text, alike = found
        links = [{"text": a["name"], "hash": f"#/{self.books.kind(step)}s/{a['id']}"} for a in alike[:3]]
        code = {"force": "similar_name", "allow_over_credit_limit": "credit_limit"}.get(key.split(".")[1], "check_number")
        if self.books.answered(step, key):
            self.say("look", code, f"{text} You chose to go on anyway.", step, key, links)
        else:
            tick = f"tick \"{cards.label(key.split('.')[1])}\"."
            if code == "similar_name" and self.paper and self.books.kind(step) == "vendor":
                how = f"If it is the same one, change the item and choose it under \"{HAVE_ALREADY}\". If it is another one, {tick}"
            else:
                how = f"To go on anyway, change the item and {tick}"
            self.say("stop", code, f"{text} {how}", step, key, links)

    def vendors(self, step) -> list:
        """The ids of the vendor it is for. One who is not in the books yet may
        be there under a name like it."""
        party = self.books.party(step)
        if isinstance(party, Vendor) and party.id:
            return [party.id]
        name = self.books.party_name(party)
        return [v.id for v in self.db.query(Vendor.id, Vendor.name).order_by(Vendor.id) if name and similar_payees(name, v.name)]

    def bank(self, step, field, account, what) -> None:
        if account is not None and not account.bank_kind:
            self.say("stop", "not_a_bank", f"{self.books.name(account)} is not a bank or card account. {what}", step, field)

    # -- by kind

    def _expense(self, step):
        from app.services.purchase_posting import _line_label, refuse_control_account

        data = self.books.parsed(step)
        self.bank(step, "body.paid_from_account_id", self.books.get(Account, data.paid_from_account_id), "Choose the account the money came from.")
        for n, (place, account_id) in enumerate(self.books.money(step).costs):
            what = _line_label(n + 1, data.lines[n].description) if data.lines else "The expense"
            self.refuses("refused", refuse_control_account, self.books.get(Account, account_id), what, step=step, field=f"body.{place}")
            if account_id == data.paid_from_account_id:
                self.say("stop", "refused", "The category is the account it was paid from. Choose another category.", step, f"body.{place}")
        self.asked(step)
        self.again(step)
        self.enters_itself(step)
        self.waits_at_the_bank(step, self.books.get(Account, data.paid_from_account_id), self.books.party(step), -self.books.money(step).total)

    def _money_back(self, step):
        """Money a shop gave back: the only entry of the bank's register that
        is made here. It lowers what was spent, and always asks."""
        from app.services.purchase_posting import refuse_control_account

        db, books, data, amount = self.db, self.books, self.books.parsed(step), self.books.money(step).total
        into, category = books.get(Account, data.account_id), books.get(Account, data.category_account_id)
        name, place = books.party_name(books.party(step)), "body.category_account_id"
        if amount <= 0:
            self.say("stop", "zero", "Money back is more than $0.00. What you paid is an expense.", step, "body.amount")
        if data.splits or data.customer_id or data.bank_account_id or data.pending_attachments:
            self.say("stop", "refused", "This is for money that a shop gave back to you, in one category. What a customer paid you goes under Receive Payment.")
        self.bank(step, "body.account_id", into, "Choose the card or account the money came back to.")
        if category.bank_kind:
            self.say("stop", "refused", f"{books.name(category)} is a bank or card account. Choose the category of the purchase.", step, place)
        elif AccountType(category.account_type) == AccountType.INCOME:
            self.say("stop", "refused", f"{books.name(category)} is income. Money back lowers what you spent: choose the category of the purchase.", step, place)
        else:
            self.refuses("refused", refuse_control_account, category, "Money back", step=step, field=place)
        self.came_already(step, into, name, amount)
        if not name:
            return
        who = f"{money_text(amount)} came back from {name}."
        found, right = purchase(db, self.vendors(step), name, books.dated(step), amount), False
        if found is None:
            text = f"{who} PraxeumBooks found no purchase from them that it could be for. Check that {books.name(category)} is where you put it. If you gave money back to a customer, or this is something else, press \"Not this\"."
        elif right := category.id in found.accounts:
            text = f"{who} The purchase seems to be {found.text}, so it comes off {books.name(category)} again. Is that right?"
        else:
            text = f"{who} The purchase seems to be {found.text}, which is under {' and '.join(sorted(books.name(db.get(Account, a)) for a in found.accounts))}. Check that {books.name(category)} is right."
        self.say("look", "money_back", text, step, None if right else place, [found.link] if found else None)

    def came_already(self, step, into, name, amount) -> None:
        """The bank's own line may have been entered first, days after the slip."""
        from app.services.bank_register import payees_for

        on, words = self.books.dated(step), payee_words(name)
        q = self.db.query(Transaction).join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
        rows = q.filter(TransactionLine.account_id == into.id, TransactionLine.debit == amount, Transaction.source_type == "bank_entry", Transaction.date.between(on - NEAR, on + 3 * NEAR)).order_by(Transaction.date, Transaction.id).all()
        gone, payees = voided_transaction_ids(self.db, [t.id for t in rows]), payees_for(self.db, rows)
        mine = self.vendors(step)
        others = [v.name for v in self.db.query(Vendor.id, Vendor.name) if v.id not in mine]
        for t in rows:
            payee = payees[t.id]
            if t.id not in gone and (similar_payees(name, payee) or set(words) & set(payee_words(payee)) or not any(similar_payees(payee, o) for o in others)):
                self.say("look", "same_amount", f"Your books already have {money_text(amount)} that came into {self.books.name(into)} on {day(t.date)}, \"{quote(payee or 'without a name')}\". Is this the same one?", links=[_link("Bank entry", "journal", t.id)])
                return
        self.say("ok", "same_amount", f"Nothing else from {name or 'them'} came into {self.books.name(into)} with this amount.")

    def _bill(self, step):
        from app.routes.invoices.helpers import refuse_due_before_date

        data, money = self.books.parsed(step), self.books.money(step)
        self.whole(data.lines)
        if money.total <= 0:
            self.say("stop", "zero", "This bill comes to $0.00. Give the amount the vendor charged.")
        if data.due_date:
            self.refuses("due", refuse_due_before_date, data.date, data.due_date, "bill", step=step, field="body.due_date")
        self.number(step, data)
        self.again(step)
        self.enters_itself(step)

    def enters_itself(self, step) -> None:
        """A bill or an entry of Memorized Transactions that comes on its own
        in these days: the landlord's paper and that are one rent."""
        from app.edition import memorized

        on, total = self.books.dated(step), self.books.money(step).total
        if found := memorized.near(self.db, self.vendors(step), {a.id for a, v in self.books.money(step).lines if a is not None and v > 0}, total, on, getattr(self.books.parsed(step), "due_date", None)):
            how = "is entered by itself" if found.mode == "auto" else "is due"
            self.say("look", "memorized", f"{found.name}, {money_text(total)}, {how} on {day(found.next_date)}. Is this the same one? If it is, change its next date under Memorized Transactions, or it counts twice.", links=[{"text": "Memorized Transactions", "hash": "#/memorized"}])

    def _vendor_credit(self, step):
        from app.routes.invoices.helpers import warn_or_refuse_oversell

        data, money = self.books.parsed(step), self.books.money(step)
        if money.total <= 0:
            self.say("stop", "zero", "This credit comes to $0.00. Give the amount the vendor owes you.")
        self.whole(data.lines)
        self.short(self.refuses("stock", lambda: warn_or_refuse_oversell(self.db, data.lines, action="credit")))
        name, number = self.books.party_name(self.books.party(step)), plain_number(data.ref_number)
        for old in self.db.query(VendorCredit).filter(VendorCredit.vendor_id.in_(self.vendors(step)), VendorCredit.status != VendorCreditStatus.VOID).order_by(VendorCredit.id):
            text, link = f"Vendor credit {old.credit_number} of {day(old.date)}, {money_text(old.total)}", [_link(f"Vendor credit {old.credit_number}", "vendor-credits", old.id)]
            if number and plain_number(old.ref_number) == number:
                self.say("stop", "same_number", f"{text}, has the number {data.ref_number} already.", step, "body.ref_number", link)
                return
            if old.total == money.total and abs(old.date - data.date) <= NEAR:
                self.say("look", "same_amount", f"{text}, is for the same amount. Is this the same one?", links=link)
                return
        self.say("ok", "same_amount", f"No other credit from {name} has this number, or this amount within a week.")

    def number(self, step, data):
        """The vendor's own number is the best guard against paying twice.
        Upstream compares it letter by letter: "inv 0077" passes "INV-77"."""
        given = (data.bill_number or "").strip()
        if not plain_number(given):
            self.say("look", "no_number", "This bill has no bill number, so PraxeumBooks cannot tell whether it was entered before.", step, "body.bill_number")
            self.found[-1]["alone"] = not self.anything_near(step, data.date)
            return
        close, new = None, (self.books.id(data.vendor_id) or 0) <= 0
        name = self.books.party_name(self.books.party(step))
        for bill in self.db.query(Bill).filter(Bill.vendor_id.in_(self.vendors(step))).order_by(Bill.id):
            void, link = bill.status == BillStatus.VOID, [_link(f"Bill {bill.bill_number}", "bills", bill.id)]
            if void and bill.bill_number == given and not new:
                self.say("stop", "same_number", f"A void bill already has the number {given}. Give this one another number, such as {given} (2).", step, "body.bill_number", link)
                return
            if void:
                continue
            text = f"Bill {bill.bill_number} of {day(bill.date)}, {money_text(bill.total)}"
            if new:
                text = f"{bill.vendor.name}: {text[0].lower()}{text[1:]}"
            if plain_number(bill.bill_number) == plain_number(given) and new and payee_words(bill.vendor.name) != payee_words(name):
                close = f"{text}, has the same number. Is this the same bill?", link  # a vendor of a like name has numbers of their own
            elif plain_number(bill.bill_number) == plain_number(given):
                self.say("stop", "same_number", f"{text}, is in your books already.", step, "body.bill_number", link)
                return
            elif plain_number(bill.bill_number).replace(" ", "") == plain_number(given).replace(" ", "") or not new and one_in_the_other(bill.bill_number, given):
                close = f"{text}, has almost the same number. Is this the same bill?", link
        if close:
            self.say("look", "same_number", close[0], step, "body.bill_number", close[1])
            return
        self.say("ok", "number", f"No other bill from this vendor has the number {given}.")

    def anything_near(self, step, on) -> bool:
        """Another bill of this vendor, or money to them, in these weeks."""
        mine, near = self.vendors(step), (on - timedelta(days=20), on + timedelta(days=20))
        if not mine:
            return False
        billed = self.db.query(Bill.id).filter(Bill.vendor_id.in_(mine), Bill.status != BillStatus.VOID, Bill.date.between(*near))
        paid = self.db.query(Transaction.id).filter(Transaction.vendor_id.in_(mine), Transaction.date.between(*near))
        return billed.first() is not None or paid.first() is not None

    def _invoice(self, step):
        from app.edition import schedules
        from app.routes.invoices.helpers import negative_sale_sentence, refuse_due_before_date, refuse_negative_lines, warn_or_refuse_oversell
        from app.services.job_cost_billing import check_links

        books, data, money = self.books, self.books.parsed(step), self.books.money(step)
        try:
            refuse_negative_lines(self.db, data.lines)
        except RequestValidationError as exc:
            self.say("stop", "negative", exc.errors()[0]["msg"].removeprefix("Value error, "))
        if less := negative_sale_sentence(data.lines, data.tax_rate or 0, money.total):
            self.say("stop", "negative", str(less))
        elif money.total == 0:
            self.say("stop", "zero", "This invoice comes to $0.00. Give a quantity and a rate on a line.")
        if data.due_date:
            self.refuses("due", refuse_due_before_date, data.date, data.due_date, step=step, field="body.due_date")
        # what an invoice this item voids first took is there again
        old = self.freed(step, Invoice)
        self.whole(data.lines)
        self.short(self.refuses("stock", warn_or_refuse_oversell, self.db, data.lines, [ln for inv in old for ln in inv.lines]))
        self.refuses("billed", partial(check_links, self.db, customer_id=books.id(data.customer_id), lines=data.lines, currency_is_home=not money.currency, invoice_id=old[0].id if old else None))
        self.asked(step)
        if self.origin in ("ai", "document") and (note := " ".join((data.notes or "").split())):
            self.say("look", "note", f"The AI wrote a note your customer will read: \"{note[:120]}{'…' if len(note) > 120 else ''}\"", step, "body.notes")
        self.same_document(step, Invoice, Invoice.total, Invoice.status != InvoiceStatus.VOID, data.customer_id, data.date, money.total, "invoices")
        if not money.currency and (bills := schedules.running_for(self.db, books.id(data.customer_id), money.total)):
            self.say("look", "recurring", schedules.runs(bills, money.total), links=[{"text": "Recurring Invoices", "hash": "#/recurring"}])
        if not any(c["code"] == "credit_limit" for c in self.found) and books.get(Customer, data.customer_id).credit_limit:
            self.say("ok", "credit_limit", "The customer stays within their credit limit.")

    def whole(self, lines) -> None:
        """An item, or the company, can refuse a fraction of a piece."""
        from app.services.whole_quantities import fractional_line_sentence

        if said := fractional_line_sentence(self.db, lines):
            self.say("stop", "whole", str(said))

    def short(self, warnings):
        for text in warnings or ():
            self.say("look", "stock", str(text))

    def same_document(self, step, model, total, live, customer_id, on, amount, page):
        same = self.db.query(model).filter(model.customer_id == customer_id, live, total == amount, model.date.between(on - NEAR, on + NEAR)).order_by(model.id).first()
        if same is not None:
            what = self.books.called(same)
            self.say("look", "same_amount", f"This customer already has {'a ' if model is Payment else ''}{what} for {money_text(amount)}, dated {day(same.date)}.", links=[_link(what[0].upper() + what[1:], page, same.id)])

    def _recurring(self, step):
        from app.edition import schedules
        from app.routes.invoices.helpers import negative_sale_sentence, warn_or_refuse_oversell

        rec, money, on = self.books.target(step), self.books.money(step), self.books.occurrence(step)
        customer = self.db.get(Customer, rec.customer_id)
        if rec.lease_id is not None:
            self.say("stop", "lease", schedules.OF_A_LEASE)
        if rec.end_date and rec.next_due > rec.end_date:
            self.say("stop", "ended", f"This schedule ended on {day(rec.end_date)}.")
        elif not rec.is_active:
            self.say("stop", "paused", "This schedule is paused.")
        elif on is None or on < rec.next_due:
            self.say("stop", "not_next", f"This installment was made already: the schedule's next one is {day(rec.next_due)}.")
        elif on > rec.next_due and self.origin == "schedule" and self.said_no(rec):
            self.say("stop", "not_next", f"You said not this to the one of {day(rec.next_due)}, and it still comes first. To go on without it, open Recurring Invoices, press \"Prepare and ask me\" beside this schedule and choose \"Skip this one\".")
        elif on > rec.next_due and self.origin == "schedule" and (why := self.held_up(rec)):
            self.say("stop", "not_next", f"The one of {day(rec.next_due)} comes first, and it cannot be made as it is: {why}")
        elif on > rec.next_due and self.origin == "schedule":  # its own claim keeps the order, and a batch goes by date
            self.say("ok", "later", f"Due {day(on)}. The one of {day(rec.next_due)} comes first.")
        elif on > rec.next_due:
            self.say("stop", "not_next", f"An earlier installment comes first: the one of {day(rec.next_due)}.")
        elif on <= date.today():
            self.say("ok", "due", f"This is the schedule's next installment, due {day(on)}.")
        if on is not None and on > date.today() and not any(c["level"] == "stop" for c in self.found):  # also one that waits behind another
            self.say("look", "early", f"This installment is not due until {day(on)}.")
        if less := negative_sale_sentence(rec.lines, rec.tax_rate or 0, money.total):
            self.say("stop", "negative", str(less))
        elif money.total == 0:
            self.say("stop", "zero", "This schedule comes to $0.00. Open it and enter a rate on a line.")
        self.short(self.refuses("stock", warn_or_refuse_oversell, self.db, rec.lines))
        made = self.db.query(Invoice).filter(Invoice.recurring_invoice_id == rec.id, Invoice.date == self.books.dated(step), Invoice.status != InvoiceStatus.VOID).order_by(Invoice.id).first()
        if made is not None:
            self.say("look", "made", f"This schedule already made invoice {made.invoice_number} for that date.", links=[_link(f"Invoice {made.invoice_number}", "invoices", made.id)])
        elif not any(c["level"] == "stop" for c in self.found):
            self.billed_meanwhile(step, rec, on or rec.next_due, money.total)
        if (dated := self.books.dated(step)) and (due := schedules.owed_by(self.db, rec, dated)) < date.today() - LATE_ALREADY:
            self.say("look", "late_already", f"{schedules.late_already(dated, due)} To give them the usual time, change the invoice date.", step, "body.dated")
        with store.read() as c:
            rule = c and c.execute(sa.select(store.schedule_rules).where(store.schedule_rules.c.recurring_id == rec.id)).first()
        if why := schedules.other_tax(self.db, rule, rec):
            self.say("look", "tax_rate", why)
            self.found[-1]["rate"] = str(schedules.company_rate(self.db))  # a yes to this card answers it (schedules.concluded)
        self.item_prices(rec)
        if customer.is_active is False:
            self.say("look", "inactive", f"{customer.name} is not an active customer any more. Is this schedule still wanted?")
        if over := self.books.over_limit(customer, money.amount):  # upstream makes it without asking
            self.say("look", "credit_limit", over)

    def billed_meanwhile(self, step, rec, on, amount) -> None:
        """An invoice made by hand since the installment before this one, up
        to today: a copy of last month's is the quickest way to bill twice.
        And one another schedule made for just now, once."""
        from app.edition import schedules

        live, them = Invoice.status != InvoiceStatus.VOID, Invoice.customer_id.in_(schedules.family(self.db, rec.customer_id))
        dated = self.books.dated(step) or on
        q = self.db.query(Invoice).filter(them, live, Invoice.total == amount)
        near = lambda inv: abs((inv.date - on).days)  # noqa: E731
        by_hand = q.filter(Invoice.recurring_invoice_id.is_(None), Invoice.date.between(schedules.since_the_one_before(rec, on), max(date.today(), on + NEAR, dated + NEAR))).all()
        if by_hand:
            same = min(by_hand, key=lambda inv: (near(inv), inv.id))
            whose = "This customer" if same.customer_id == rec.customer_id else same.customer.full_name
            self.say("look", "same_amount", f"{whose} already has invoice {same.invoice_number} for {money_text(amount)}, dated {day(same.date)}.", links=[_link(f"Invoice {same.invoice_number}", "invoices", same.id)])
        others = q.filter(Invoice.recurring_invoice_id.is_not(None), Invoice.recurring_invoice_id != rec.id, Invoice.date.between(min(on, dated) - TWIN, max(on, dated) + TWIN)).all()
        if others and not schedules.other_one_sent(rec):
            same = min(others, key=lambda inv: (near(inv), inv.id))
            self.say("look", "other_schedule", f"Another recurring invoice of {same.customer.full_name} made invoice {same.invoice_number} for {money_text(amount)}, dated {day(same.date)}. Do you want both? You are asked this once.", links=[_link(f"Invoice {same.invoice_number}", "invoices", same.id)])
        if said := bank_money.came_early(self.db, rec.customer_id, amount, on, dated):
            self.say("look", "bank_line", said[0], links=[{"text": "Open your bank page", "hash": said[1]}])

    def held_up(self, rec) -> str | None:
        """Why the installment that comes first cannot have a yes as it waits
        now, a closed period for one. Those behind it wait for it."""
        from app.edition import proposals, schedules

        P, first = store.proposals, rec.next_due.isoformat()
        with store.read() as c:
            ref = c and c.execute(sa.select(P.c.ref).where(P.c.subject == schedules.key_of(rec.id, first), P.c.state.in_(proposals.WAITING))).scalar()
        steps = proposals.get(ref)["steps"] if ref else [schedules.generate(rec.id, first)]
        return next((c["text"] for c in _Check(self.db, steps, self.origin).all() if c["level"] == "stop"), None)

    def item_prices(self, rec) -> None:
        """Said and no more: a price agreed with one customer is normal."""
        for line in rec.lines:
            item = line.item_id and self.db.get(Item, line.item_id)
            if item and item.rate and item.rate != line.rate:
                self.say("ok", "price", f"{item.name} costs {cards.price_text(item.rate)} now. This schedule bills {cards.price_text(line.rate)}.")

    def _schedule(self, step):
        from app.edition import new_schedule

        new_schedule.check(self, step)

    def said_no(self, rec) -> bool:
        """Whether a person has turned down the card of the schedule's next
        date, and it has not been made anew since (schedules._make_cards)."""
        from app.edition import schedules

        P, R = store.proposals, store.schedule_rules
        with store.read() as c:
            if c is None:
                return False
            since = c.execute(sa.select(R.c.since).where(R.c.recurring_id == rec.id)).scalar() or 0
            rows = c.execute(sa.select(P).where(P.c.subject == schedules.key_of(rec.id, rec.next_due.isoformat()), P.c.id > since)).all()
        return any(r.state == "rejected" and r.decided_by for r in rows) and not any(r.state in store.OPEN for r in rows)

    def _payment(self, step):
        from app.services.customer_deposit_accounts import configured_ids, refuse_misuse
        from app.services.sub_customers import pays_for
        from app.services.undeposited_funds import uf_account_id

        books, data = self.books, self.books.parsed(step)
        into = books.get(Account, data.deposit_to_account_id)
        if into is not None and into.id != uf_account_id(self.db) and into.id not in configured_ids(self.db):
            self.bank(step, "body.deposit_to_account_id", into, "Choose the account the money went into.")
        self.settles(step, data, Invoice, "invoice_id", lambda inv: books.id(data.customer_id) == inv.customer_id or pays_for(self.db, data.customer_id, inv), "customer")
        applied = sum((a.amount for a in data.allocations), ZERO)
        # what a payment this item voids first took from that account is there again
        back = sum((p.amount for p in self.freed(step, Payment) if p.deposit_to_account_id == data.deposit_to_account_id), ZERO)
        self.refuses("deposit", refuse_misuse, self.db, data.deposit_to_account_id, data.amount, applied, data.amount - back, False)
        self.same_document(step, Payment, Payment.amount, Payment.is_voided.isnot(True), data.customer_id, data.date, data.amount, "payments")
        if into is not None and into.bank_kind and (said := bank_money.in_the_books(self.db, into.id, books.id(data.customer_id), data.amount, data.date)):
            self.say("look", "bank_line", said, links=[_link("Open your bank page", "banking", into.id)])
        elif into is not None and into.bank_kind:
            self.waits_at_the_bank(step, into, books.get(Customer, data.customer_id), data.amount)

    def _bill_payment(self, step):
        books, data = self.books, self.books.parsed(step)
        self.bank(step, "body.pay_from_account_id", books.pays_from(data), "Choose the account the money comes from.")
        self.settles(step, data, Bill, "bill_id", lambda bill: bill.vendor_id == data.vendor_id, "vendor")
        vendor = books.get(Vendor, data.vendor_id)
        if vendor.vendor_type == "sub" and vendor.coi_expires and data.date > vendor.coi_expires:
            self.say("stop", "insurance", f"{vendor.name}'s certificate of insurance expired on {day(vendor.coi_expires)}. Get a current one first.")
        self.asked(step)
        self.again(step)
        oldest = min((b.date for a in data.allocations if (b := books.get(Bill, a.bill_id)) is not None), default=None)
        self.waits_at_the_bank(step, books.pays_from(data), vendor, -data.amount, oldest)

    def waits_at_the_bank(self, step, account, party, amount, since=None) -> None:
        """The bank has this money already, on a day too far from this one."""
        called = [party] if isinstance(party, str) else [getattr(party, "name", None), getattr(party, "company", None)]
        if account is None or not getattr(account, "id", None) or not any(called):
            return
        if said := bank_money.on_another_day(self.db, account.id, called, amount, self.books.dated(step), since):
            self.say("look", "bank_line", said[0], step, "body.date", links=[{"text": "Open your bank page", "hash": said[1]}])

    def settles(self, step, data, model, key, theirs, party):
        """The bills or invoices a payment is for are open and owe enough."""
        from app.services import early_pay_discounts as early
        from app.services.bill_holds import refuse_if_draft, refuse_if_held
        from app.services.dimensions import require_dimensions
        from app.services.stripe_invoicing import held, refuse_payment

        def number(doc):
            return doc.bill_number if model is Bill else doc.invoice_number

        noun = "bill" if model is Bill else "invoice"
        if data.amount <= 0:
            self.say("stop", "zero", "A payment has to be more than $0.00.", step, "body.amount")
        self.refuses("refused", require_dimensions, self.db, data.class_id)
        self.refuses("discount", early.discount_account, self.db, data.discount_account_id, [a.discount for a in data.allocations])
        self.refuses("discount", early.refuse_doubled, data.allocations, key, noun, lambda i: number(self.books.get(model, i)))
        applied, owed = {}, {}
        for n, a in enumerate(data.allocations):
            doc, i = self.books.get(model, getattr(a, key)), getattr(a, key)
            name, field = self.books.name(doc), f"body.allocations.{n}.amount"
            code = self.books.foreign(doc.currency)
            applied[i] = applied.get(i, ZERO) + a.amount + a.discount
            back, discount_back = self.gives_back(step, doc)
            owed[i] = Decimal(str(doc.balance_due or 0)) + back
            if a.discount > 0 and code:
                self.refuses("discount", early.refuse_foreign, doc, code, None, number(doc), noun)
            elif a.discount > 0 and doc.id:
                # the old payment's discount goes with it: without its id the document has none "already taken"
                then = SimpleNamespace(id=None if discount_back else doc.id, date=doc.date, terms=doc.terms, payment_term_id=doc.payment_term_id)
                self.refuses("discount", early.check_against_terms, self.db, then, noun, number(doc), a.discount, doc.total, data.date, False, step=step, field=field)
            if not theirs(doc):
                self.say("stop", "not_theirs", f"{name} belongs to another {party}.")
            elif doc.status in (BillStatus.VOID, InvoiceStatus.VOID):
                self.say("stop", "void", f"{name} is void.")
            elif model is Invoice and doc.id and is_draft(doc):
                self.say("stop", "draft", str(draft_message(self.db, doc)))
            elif model is Invoice and doc.id and (sent := held(self.db, doc.id)) and not sent.paid_outside:
                self.refuses("stripe", refuse_payment, self.db, doc)
            elif owed[i] <= 0:
                self.say("stop", "paid", f"{name} is paid already.")
            elif a.amount <= 0 or applied[i] > owed[i]:
                self.say("stop", "too_much", f"{name} still owes {money_text(owed[i], code)}, and this pays {money_text(applied[i], code)}.", step, field)
            elif model is Bill and doc.id and (doc.on_hold or doc.status == BillStatus.DRAFT):
                self.refuses("hold", refuse_if_draft, doc)
                self.refuses("hold", refuse_if_held, doc)
            elif code != self.books.foreign(data.currency):
                self.say("stop", "currency", f"{name} is in another currency than this payment. Pay each currency with a payment of its own.")
            elif back:
                self.say("ok", OWED_AGAIN, f"{name} is open once the old payment is void, and then owes {money_text(owed[i], code)}.")
            else:
                self.say("ok", "owed", f"{name} is open and owes {money_text(owed[i], code)}.")
        paid = sum((a.amount for a in data.allocations), ZERO)
        if paid > data.amount:
            self.say("stop", "adds_up", f"It pays {money_text(paid)} of bills and invoices with {money_text(data.amount)}.", step, "body.amount")

    def freed(self, step, model) -> list:
        """The records of this kind that earlier steps of the item, still to
        be done, void."""
        gone = [self.books.target(s) for s in self.books.left if s["position"] < step["position"] and self.books.kind(s) == "void"]
        return [r for r in gone if isinstance(r, model)]

    def gives_back(self, step, doc) -> tuple:
        """(what a bill or an invoice owes again once those are void, how much
        of it was a discount)."""
        old = [p for p in self.freed(step, BillPayment if isinstance(doc, Bill) else Payment) if doc.id and not p.is_voided]
        ids = [p.id for p in old]
        if isinstance(doc, Bill):
            money = [a.amount for p in old for a in p.allocations if a.bill_id == doc.id]
            credits = self.db.query(VendorCredit).filter(VendorCredit.discount_bill_payment_id.in_(ids), VendorCredit.original_bill_id == doc.id, VendorCredit.status != VendorCreditStatus.VOID)
        else:
            money = [a.amount for p in old for a in p.allocations if a.invoice_id == doc.id]
            credits = self.db.query(CreditMemo).filter(CreditMemo.discount_payment_id.in_(ids), CreditMemo.original_invoice_id == doc.id, CreditMemo.status != CreditMemoStatus.VOID)
        discounts = sum((c.total for c in credits), ZERO)
        return sum(money, discounts), discounts

    def _journal(self, step):
        from app.routes.journal import _journal_lines

        data = self.books.parsed(step)
        lines = self.refuses("refused", _journal_lines, self.db, data)
        if lines is None:
            return
        debits, credits = sum((ln["debit"] for ln in lines), ZERO), sum((ln["credit"] for ln in lines), ZERO)
        if not lines:
            self.say("stop", "zero", "This journal entry has no amounts.")
        elif any(ln["debit"] and ln["credit"] or min(ln["debit"], ln["credit"]) < 0 for ln in lines):
            self.say("stop", "adds_up", "Each line has either a debit or a credit, more than $0.00.")
        elif debits != credits:
            self.say("stop", "adds_up", f"The debits come to {money_text(debits)} and the credits to {money_text(credits)}. They have to be the same.")
        same = self.db.query(Transaction).filter(Transaction.date == data.date, Transaction.source_type == "manual", Transaction.description == data.description).all()
        same = [t for t in same if self.books.total_of(t) == debits and not voided_transaction_ids(self.db, [t.id])]
        if same:
            self.say("look", "same_amount", f"Your books already have this journal entry on {day(data.date)}.", links=[_link("Journal entry", "journal", t.id) for t in same[:3]])

    def _vendor(self, step):
        self.asked(step)
        name = str((step["body"] or {}).get("name") or "")
        if self.books.question(step) is None:
            names = self.db.query(Vendor.id, Vendor.name).filter(Vendor.is_active.is_(True)).order_by(Vendor.id)
            alike = [v for v in names if similar_payees(name, v.name)]
            if alike:
                self.say("look", "similar_name", f"You already have a vendor called {alike[0].name}. Is this the same one?", links=[_link(v.name, "vendors", v.id) for v in alike[:3]])
            else:
                self.say("ok", "similar_name", "No vendor in your books has a name like this.")

    def _customer(self, step):
        self.asked(step)

    def _item(self, step):
        from app.routes.items import _refuse_duplicate_code, _refuse_duplicate_name

        body = step["body"] or {}
        self.refuses("same_name", _refuse_duplicate_name, self.db, body.get("name"), step=step, field="body.name")
        self.refuses("same_name", _refuse_duplicate_code, self.db, body.get("code"))

    def _invoice_email(self, step):
        from app.services.contacts import send_addresses
        from app.services.email_service import _get_smtp_settings, email_test_address, parse_addresses
        from app.services.stripe_invoicing import refuse_if_held

        db, books, invoice = self.db, self.books, self.books.target(step)
        name, body, who = books.name(invoice), step["body"] or {}, books.party_of(invoice)
        if invoice.status == InvoiceStatus.VOID:
            self.say("stop", "void", f"{name} is void, so it is not sent.")
        elif invoice.id and is_draft(invoice):
            self.say("stop", "draft", f"{name} is a draft. Post it on its own page first.")
        elif invoice.id and invoice.status == InvoiceStatus.PAID:
            self.say("look", "paid", f"{name} is paid already.")
        if invoice.id:
            self.refuses("stripe", refuse_if_held, db, invoice, "emailed")
        to, copies = books.email_to(step)
        kept, bad = parse_addresses(to)
        if not to:
            self.say("stop", "no_address", "There is no address to send it to. Give one.", step, "body.recipient")
        elif bad or len(kept) != 1:
            self.say("stop", "bad_address", f"\"{to}\" is not one email address.", step, "body.recipient")
        else:
            self.say("ok", "address", f"It goes to {to}.")
        known, now = self.addresses(who), None
        if self.origin == "schedule":  # what a person typed in the schedule's own dialog
            typed = self.typed_for(invoice)
            main, others = send_addresses(db, who, "invoice")
            known, now = known | typed, {a.lower() for a in (main, *others)} | typed
        for field, value in (("recipient", to), ("cc", body.get("cc")), ("bcc", body.get("bcc"))):
            kept, bad = parse_addresses(value)
            if bad and field != "recipient":
                self.say("stop", "bad_address", f"\"{bad[0]}\" is not an email address.", step, f"body.{field}")
            new = [a for a in kept if a.lower() not in known]
            if new:
                self.say("look", "new_address", f"{new[0]} is not an address you have on file for this customer.", step, f"body.{field}")
            elif now is not None and (gone := [a for a in kept if a.lower() not in now]):  # the card may be older than that
                self.say("look", "gets_none", f"{gone[0]} is on file, but does not get this customer's invoices.", step, f"body.{field}")
        # said before anything is made: an invoice would stay behind, unsent
        if not _get_smtp_settings(db).get("smtp_host"):
            self.say("stop", "no_email", "Email is not set up yet. An administrator can do it in Settings, Email.")
        test = email_test_address(db)
        if test is not None:
            self.say("look" if test else "stop", "test_mode", f"Email test mode is on: this goes to {test}, not to the customer." if test else "Email test mode is on without an address, so nothing can be sent.")
        if invoice.id:
            sent = db.query(EmailLog).filter(EmailLog.entity_type == "invoice", EmailLog.entity_id == invoice.id, EmailLog.status == "sent").order_by(EmailLog.id.desc()).first()
            if sent is not None:
                self.say("look", "sent_before", f"{name} was already sent to {sent.recipient} on {day(sent.sent_at)}.")

    def typed_for(self, invoice) -> set:
        """The addresses kept with the choice of the schedule it is of."""
        from app.services.email_service import parse_addresses

        R, rec = store.schedule_rules, next((self.books.target(s) for s in self.books.steps if self.books.kind(s) == "recurring"), None)
        with store.read() as c:
            rule = c and c.execute(sa.select(R).where(R.c.recurring_id == (rec.id if rec else invoice.recurring_invoice_id))).first()
        return {a.lower() for typed in (rule.recipient, rule.cc) for a in parse_addresses(typed)[0]} if rule else set()

    def addresses(self, customer) -> set:
        if customer is None or not customer.id:
            return set()
        rows = self.db.query(Contact.email).filter(Contact.customer_id == customer.id, Contact.is_active.is_(True))
        return {(e or "").strip().lower() for e in [customer.email, *(e for (e,) in rows)]} - {""}

    def _invoice_mark_sent(self, step):
        invoice = self.books.target(step)
        if invoice.id and is_draft(invoice):
            self.say("stop", "draft", f"{self.books.name(invoice)} is a draft. Post it on its own page first.")
        elif invoice.id and invoice.status != InvoiceStatus.OPEN:
            self.say("stop", "not_open", f"{self.books.name(invoice)} is {invoice.status.value}, so there is nothing to mark.")

    def _void(self, step):
        record = self.books.target(step)
        back = self.gives_back(step, record)[0] if isinstance(record, (Invoice, Bill)) else ZERO
        why = why_not_void(self.db, record, step["path"].split("/")[2], back)
        if why:
            self.say("stop", "void_refused", why)
        else:
            self.say("ok", "void_free", "Nothing depends on it: it is not void, paid or reconciled.")

    # -- entered before?

    def again(self, step):
        """The same money for a similar payee within a week, however it was
        entered. Only a person can tell the second fill-up from a mistake."""
        from app.services.bank_register import payees_for, source_link, source_word

        db, books, kind = self.db, self.books, self.books.kind(step)
        party, on, amount = books.party(step), books.dated(step), books.money(step).amount
        name = books.party_name(party)
        if not name or on is None or not amount:
            return
        near = (on - NEAR, on + NEAR)
        # a bill is paid weeks after its date, and that payment may be in the books before the bill is
        span = (on - NEAR, max(on, books.parsed(step).due_date or on) + PAID_LATER) if kind == "bill" else near
        out = (
            db.query(Transaction)
            .join(TransactionLine, TransactionLine.transaction_id == Transaction.id)
            .join(Account, Account.id == TransactionLine.account_id)
            .filter(Transaction.date.between(*span), TransactionLine.credit == amount, Account.bank_kind.isnot(None))
            .filter(~sa.func.coalesce(Transaction.source_type, "").like("%\\_void", escape="\\"))
            .order_by(Transaction.date, Transaction.id)
            .distinct()
            .all()
        )
        gone = voided_transaction_ids(db, [t.id for t in out]) | (self.for_other_bills(out) if kind == "bill" else set())
        payees, vendors = payees_for(db, out), self.vendors(step)
        paid = [t for t in out if t.id not in gone and similar_payees(name, payees[t.id])]

        def link(t):
            return {"text": f"{source_word(t.source_type)}, {day(t.date)}", "hash": (source_link(t) or f"/#/journal/{t.id}").removeprefix("/")}

        bills = db.query(Bill).filter(Bill.vendor_id.in_(vendors), Bill.status != BillStatus.VOID, Bill.total == amount, Bill.date.between(*near)).order_by(Bill.id).all() if kind != "bill_payment" else []
        links = [] if kind == "bill" else [link(t) for t in paid]
        links += [_link(f"Bill {b.bill_number}, {day(b.date)}", "bills", b.id) for b in bills]
        if links:
            self.say("look", "same_amount", f"Your books already have {money_text(amount)} for {name} within a week of {day(on)}. Is this the same one?", links=links[:5])
        if kind == "bill" and paid:
            self.say("look", "same_amount", f"You paid {money_text(amount)} to {name} on {day(paid[0].date)}. Was that this bill?", links=[link(t) for t in paid[:5]])
        elif not paid and (t := next((t for t in out if t.id not in gone and self.in_the_banks_words(t, payees[t.id], name, vendors, near)), None)):
            self.say("look", "same_amount", f"Your bank page has {money_text(amount)} on {day(t.date)}, \"{quote(payees[t.id])}\", in your books already. Is this the same one?", links=[link(t)])
        if kind == "expense":
            seen = {b.id for b in bills}
            for bill in db.query(Bill).filter(Bill.vendor_id.in_(vendors), Bill.balance_due == amount, Bill.status.in_((BillStatus.UNPAID, BillStatus.PARTIAL))).order_by(Bill.date.desc(), Bill.id):
                if bill.id not in seen:
                    self.say("look", "open_bill", f"Bill {bill.bill_number} from {name} is open for the same amount. If this paid it, pay the bill instead.", links=[_link(f"Bill {bill.bill_number}", "bills", bill.id)])
                    break
        posted = {t.id for t in paid} | gone
        for line in db.query(BankTransaction).filter(
            BankTransaction.date.between(*span), BankTransaction.amount == -amount, sa.or_(BankTransaction.transaction_id.isnot(None), BankTransaction.match_status.in_(MATCHED))
        ).order_by(BankTransaction.id):
            if line.transaction_id not in posted and (similar_payees(name, line.payee) or similar_payees(name, line.description)):
                links = [_link("The entry it belongs to", "journal", line.transaction_id)] if line.transaction_id else None
                self.say("look", "bank_line", f"The bank line of {day(line.date)} for {money_text(amount)} ({line.payee or line.description}) already belongs to an entry.", links=links)
                break
        if not any(c["code"] in ("same_amount", "open_bill", "bank_line") for c in self.found):
            self.in_other_words(step, kind, name, vendors, on, amount)
        if not any(c["code"] in ("same_amount", "open_bill", "bank_line") for c in self.found):
            when = f"from {day(span[0])} to {day(span[1])}" if kind == "bill" else "within a week"
            self.say("ok", "same_amount", f"Nothing else for {name} has this amount {when}.")

    def in_other_words(self, step, kind, name, vendors, on, amount) -> None:
        """The same thing in the books without its payee's name, or on a day
        further away: what a memorized one entered, and a bank line that was
        added before this slip came."""
        from app.edition import memorized

        books, data = self.books, self.books.parsed(step)
        if kind == "bill":
            if bill := memorized.made_already(self.db, vendors, amount, on, data.due_date):
                self.say("look", "same_amount", f"Bill {bill.bill_number} from {name}, dated {day(bill.date)}, is for the same amount, and Memorized Transactions entered it. Is this the same one?", links=[_link(f"Bill {bill.bill_number}", "bills", bill.id)])
            return
        if kind != "expense":
            return
        account, costs = data.paid_from_account_id, {a.id for a, v in books.money(step).lines if a is not None and v > 0}
        if t := memorized.entered(self.db, account, costs, amount, on):
            self.say("look", "same_amount", f"Your books have {money_text(amount)} on {day(t.date)} already ({quote(t.description or 'a journal entry')}). Is this the same one?", links=[_link("Journal entry", "journal", t.id)])
        elif found := bank_money.added_later(self.db, account, [name], amount, on):
            self.say("look", "bank_line", f"Your books have {money_text(amount)} from your bank page on {day(found.date)} already, \"{quote(found.payee or found.description or '')}\". Is this the same purchase?", links=[_link("The entry it belongs to", "journal", found.transaction_id)])

    def for_other_bills(self, out) -> set:
        """Payments that belong to a bill in the books. This one is not there
        yet, and last month's bill has the same amount."""
        A, paid = BillPaymentAllocation, {t.source_id: t.id for t in out if t.source_type == "bill_payment"}
        rows = self.db.query(A.bill_payment_id).join(Bill, Bill.id == A.bill_id).filter(A.bill_payment_id.in_(paid), Bill.status != BillStatus.VOID).distinct()
        return {paid[i] for (i,) in rows}

    def in_the_banks_words(self, t, payee, name, vendors, near) -> bool:
        """An entry made from a line of the bank page, whose words hide who it
        was: "CHECKCARD 1226 SHELL OIL", "AMZN MKTP". One that names another
        vendor of ours is theirs. Weeks after a bill it has to hold the name."""
        if t.source_type != "bank_entry" or t.vendor_id and t.vendor_id not in vendors:
            return False
        if any(ln.debit > 0 and ln.account.bank_kind for ln in t.lines):  # to another account of their own
            return False
        said, words = payee_words(payee), payee_words(name)
        if words and any(said[n : n + len(words)] == words for n in range(len(said))):
            return True
        if not near[0] <= t.date <= near[1]:
            return False
        return not any(similar_payees(payee, v.name) for v in self.db.query(Vendor.id, Vendor.name) if v.id not in vendors)

    def waiting(self, step):
        """Another item in the Inbox that says the same in other words. One
        that says exactly the same is never saved twice."""
        books, kind, on, amount = self.books, self.books.kind(step), self.books.dated(step), self.books.amount()
        if amount is None or on is None or kind == "void":
            return
        # a schedule's own cards are one for each of its dates: only an invoice somebody prepared beside them
        kinds = {"expense": ("expense", "bill"), "bill": ("expense", "bill"), "recurring": ("invoice",)}.get(kind, (kind,))
        P, T, mine = store.proposals, store.steps, [s["id"] for s in books.steps if s.get("id")]
        with store.read() as c:
            if c is None:
                return
            q = sa.select(P.c.ref, P.c.card).where(P.c.state.in_(store.OPEN), P.c.kind.in_(kinds), P.c.amount == amount)
            if mine:
                q = q.where(~P.c.id.in_(sa.select(T.c.proposal_id).where(T.c.id.in_(mine))))
            rows = c.execute(q.order_by(P.c.id)).all()
        name = books.party_name(books.party(step))
        for ref, card in rows:
            card = json.loads(card or "{}")
            if card.get("date") and abs(date.fromisoformat(card["date"]) - on) <= NEAR and similar_payees(name, card.get("party")):
                self.say("look", "in_inbox", f"Another item in the Inbox looks the same: {card.get('title')}.", links=[{"text": card.get("title") or ref, "hash": f"#/inbox/{ref}"}])
                return

    # -- who, and what for

    def known_party(self, step):
        kind, books = self.books.kind(step), self.books
        if kind not in ("expense", "bill", "vendor_credit", "bill_payment", "money_back"):
            return
        party = books.party(step)
        if party is None:
            self.say("look", "nobody", "It does not say who was paid.", step, "body.payee")
        elif isinstance(party, str):
            if not self.earlier(None, party):
                alike = [v for v in self.db.query(Vendor.id, Vendor.name).filter(Vendor.is_active.is_(True)).order_by(Vendor.id) if similar_payees(party, v.name)]
                text = f"You have a vendor called {alike[0].name}. If this is the same one, choose it." if alike else f"This is your first entry for {party}."
                self.say("look", "first_time", text, step, "body.vendor_id")
        elif not party.id:
            self.say("look", "first_time", f"{party.name} is a new vendor. Check that you know them.")
            self.found[-1]["alone"] = not self.vendors(step)
        elif not in_use(self.db, "vendor", party.id):
            self.say("look", "first_time", f"This is your first entry for {party.name}. Check that it is the right vendor.", step, "body.vendor_id")

    def categories(self, step):
        """A category is the person's own when their settings or their
        earlier entries say it. One only the AI chose is looked at."""
        kind, books = self.books.kind(step), self.books
        if kind in ("expense", "bill", "vendor_credit", "money_back"):
            for place, account_id in books.money(step).costs:
                account = books.get(Account, account_id)
                if AccountType(account.account_type) not in (AccountType.EXPENSE, AccountType.COGS):
                    self.say("look", "not_an_expense", f"{books.name(account)} is not an expense account. Is this something you own, a loan or a transfer?", step, f"body.{place}")
        if self.origin not in ("ai", "document"):
            return
        if kind == "journal":
            self.say("look", "category", "The AI chose the accounts of this journal entry.")
        if kind not in ("expense", "bill", "vendor_credit"):
            return
        from app.services.bank_rules_engine import rule_for

        party, money = books.party(step), books.money(step)
        name = books.party_name(party)
        vendor = party if isinstance(party, Vendor) and party.id else None
        rule = rule_for(self.db, name, -money.amount) if name else None
        before = self.earlier(vendor, name)
        times = {1: "entry", 2: "2 entries", 3: "3 entries"}.get(len(before))
        for place, account_id in money.costs:
            account = books.name(books.get(Account, account_id))
            chosen = vendor is None and isinstance(party, Vendor) and self.paper and str(self.paper.said.get("default_expense_account_id")) == str(account_id)
            if vendor is not None and vendor.default_expense_account_id == account_id:
                self.say("ok", "category", f"{account}, the usual category for {name}.")
            elif chosen and party.default_expense_account_id == account_id:
                self.say("ok", "category", f"{account}, which you chose as the usual category for {name}.")
            elif rule is not None and rule.account_id == account_id:
                self.say("ok", "category", f"{account}, as in your bank rule \"{rule.name}\".")
            elif before and all(account_id in used for used in before):
                self.say("ok", "category", f"{account}, as in your last {times} for {name}.")
            else:
                used = sorted({books.name(self.db.get(Account, a)) for one in before for a in one})
                why = f"Your last {times} for {name} went to {' and '.join(used)}." if used else "None of your own entries or rules says so yet."
                if self.paper and str(self.paper.said.get(place)) == str(account_id):
                    self.say("ok", "category", f"You chose {account}. {why if used else f'This is your first entry for {name}.'}")
                    continue
                who = f"The AI chose the category {account}." if self.origin == "ai" else f"The category {account} is only an idea."
                self.say("look", "category", f"{who} {why}", step, f"body.{place}")

    def earlier(self, vendor, payee) -> list:
        """The accounts of each of the last three entries for this vendor, or
        for a payee who is no vendor of ours."""
        key = vendor.id if vendor is not None else payee
        if key not in self._earlier:
            self._earlier[key] = _earlier(self.db, vendor, payee) if key else []
        return self._earlier[key]


@dataclass
class Purchase:
    text: str  # "the expense of Dec 1, $42.50"
    link: dict
    accounts: set  # its categories
    source: int | None  # the bank or card account that paid it


def purchase(db, vendors: list, payee, on, amount) -> Purchase | None:
    """What this money came back for: the last entry for them of that very
    amount, or else the one of more that it can be a part of. None when there
    is none, or several in different categories."""
    from app.services.bank_register import payees_for, source_link, source_word

    if not payee or on is None or not amount:
        return None
    span = on - OLD, on + timedelta(days=1)
    q = db.query(Transaction, TransactionLine).join(TransactionLine, TransactionLine.transaction_id == Transaction.id).join(Account, Account.id == TransactionLine.account_id)
    rows = q.filter(Transaction.source_type.in_(("expense", "bank_entry", "cc_charge")), Transaction.date.between(*span), Account.bank_kind.isnot(None), TransactionLine.credit >= amount).order_by(Transaction.date.desc(), Transaction.id.desc()).limit(500).all()
    gone, payees = voided_transaction_ids(db, [t.id for t, _ in rows]), payees_for(db, [t for t, _ in rows])
    found = []
    for t, line in rows:
        whose = t.vendor_id or (t.source_id if t.source_type == "expense" else None)
        if t.id not in gone and (whose in vendors if whose else similar_payees(payee, payees[t.id])):
            used = {ln.account_id for ln in t.lines if ln.debit > 0 and not ln.account.bank_kind}
            link = {"text": f"{source_word(t.source_type)}, {day(t.date)}", "hash": (source_link(t) or f"/#/journal/{t.id}").removeprefix("/")}
            word = "entry" if t.source_type == "bank_entry" else source_word(t.source_type).lower()
            found.append((t.date, line.credit, Purchase(f"your {word} of {day(t.date)} for {money_text(line.credit)}", link, used, line.account_id)))
    for b in db.query(Bill).filter(Bill.vendor_id.in_(vendors), Bill.status != BillStatus.VOID, Bill.total >= amount, Bill.date.between(*span)):
        used = {ln.account_id for ln in b.lines if ln.account_id}
        found.append((b.date, b.total, Purchase(f"your bill {b.bill_number} of {day(b.date)} for {money_text(b.total)}", _link(f"Bill {b.bill_number}", "bills", b.id), used, None)))
    found = [f for f in sorted(found, key=lambda f: f[0], reverse=True) if f[2].accounts]
    fits = [f for f in found if f[1] == amount] or found
    return fits[0][2] if fits and all(f[2].accounts == fits[0][2].accounts for f in fits) else None


def _link(text, page, i) -> dict:
    return {"text": text, "hash": f"#/{page}/{i}"}


def quote(line: str) -> str:
    """What stands on a paper or a bank page, in a sentence of ours: of a long
    number only its end, for an AI connection reads the sentence too."""
    plain = " ".join(line.split())
    return re.sub(r"\d(?:[ -]?\d){8,}", lambda m: "..." + m[0][-4:], plain[:100])


def plain_number(text) -> str:
    """A bill number without what people type differently: "inv-0077",
    "INV 77" and "Inv#77" are one bill, "77-1" and "771" are two."""
    parts = re.findall(r"[^\W\d_]+|\d+", (text or "").upper())
    return " ".join(p.lstrip("0") or "0" if p.isdigit() else p for p in parts)


def one_in_the_other(a, b) -> bool:
    """HP-20418 and HP-20418-R, 20418 and HP-20418: a corrected bill, or one typed without its letters."""
    short, long_ = sorted((plain_number(a).split(), plain_number(b).split()), key=len)
    return telling(short) and any(long_[n : n + len(short)] == short for n in range(len(long_) - len(short) + 1))


def telling(parts) -> bool:
    """Enough of a number to know a bill by: 3 digits, and more than a year."""
    return any(len(p) > 2 and p.isdigit() for p in parts) and not (len(parts) == 1 and re.fullmatch(r"(19|20)\d\d", parts[0]))


def _earlier(db, vendor, payee) -> list:
    entries = db.query(Transaction).filter(Transaction.source_type.in_(("expense", "bank_entry")))
    if vendor is not None:
        entries = entries.filter(sa.or_(sa.and_(Transaction.source_type == "expense", Transaction.source_id == vendor.id), Transaction.vendor_id == vendor.id))
        bills = db.query(Bill).filter(Bill.vendor_id == vendor.id, Bill.status != BillStatus.VOID).order_by(Bill.date.desc(), Bill.id.desc()).limit(3).all()
    else:
        entries, bills = entries.filter(Transaction.source_id.is_(None), sa.func.lower(Transaction.description) == f"expense: {payee}".lower()), []
    entries = entries.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(20).all()
    void = voided_transaction_ids(db, [t.id for t in entries])
    # a refund in the register debits the bank, which is no category
    found = [(t.date, {ln.account_id for ln in t.lines if ln.debit > 0 and not ln.account.bank_kind}) for t in entries if t.id not in void][:3]
    found += [(b.date, {ln.account_id for ln in b.lines if ln.account_id}) for b in bills]
    return [used for _, used in sorted(found, key=lambda e: e[0], reverse=True)[:3] if used]


# -- afterwards: taking it back ------------------------------------------------

# where a vendor, a customer or an item is used by something that still counts
_USES = {
    "vendor": (
        (Bill.vendor_id, Bill.status != BillStatus.VOID), (BillPayment.vendor_id, BillPayment.is_voided.isnot(True)),
        (VendorCredit.vendor_id, VendorCredit.status != VendorCreditStatus.VOID), (PurchaseOrder.vendor_id, None),
        (BankRule.vendor_id, None), (Transaction.vendor_id, None),
    ),
    "customer": (
        (Invoice.customer_id, Invoice.status != InvoiceStatus.VOID), (Payment.customer_id, Payment.is_voided.isnot(True)),
        (CreditMemo.customer_id, CreditMemo.status != CreditMemoStatus.VOID), (Estimate.customer_id, None),
        (RecurringInvoice.customer_id, None), (Job.customer_id, None),
    ),
    "item": (
        (InvoiceLine.item_id, InvoiceLine.invoice.has(Invoice.status != InvoiceStatus.VOID)),
        (BillLine.item_id, BillLine.bill.has(Bill.status != BillStatus.VOID)), (RecurringInvoiceLine.item_id, None),
    ),
}


def in_use(db, kind: str, i: int) -> bool:
    for column, counts in _USES[kind]:
        q = db.query(column).filter(column == i)
        if (q if counts is None else q.filter(counts)).first():
            return True
    if kind != "vendor":
        return False
    spent = [t for (t,) in db.query(Transaction.id).filter(Transaction.source_type == "expense", Transaction.source_id == i).order_by(Transaction.id.desc()).limit(500)]
    return len(voided_transaction_ids(db, spent)) < len(spent)


def gives_room(steps) -> bool:
    """Whether a void here gives back stock, credit or money received: what
    comes after it is sold, costed and allowed by what is there once it is
    done, so it stays first."""
    db = database.SessionLocal()
    try:
        books = cards.Books(db, steps)
        for old in (books.target(s) for s in books.steps if books.kind(s) == "void"):
            if isinstance(old, (Payment, BillPayment)):
                return True
            if isinstance(old, Invoice) and books.get(Customer, old.customer_id).credit_limit:
                return True
            if isinstance(old, (Invoice, Bill)) and any((i := ln.item_id and db.get(Item, ln.item_id)) and i.track_inventory for ln in old.lines):
                return True
        return False
    finally:
        db.close()


def why_not_void(db, record, page: str, back: Decimal = ZERO) -> str | None:
    """Why the app would not void this entry (`page` is the word in its
    address), before anyone has said yes to it. `back` is what was paid on it
    with payments that are void by then."""
    from app.routes import journal
    from app.routes import bills
    from app.services import customer_refunds, job_cost_billing, qbo_documents, returned_checks, stripe_invoicing
    from app.services.bank_posting import assert_not_reconciled
    from app.services.undeposited_funds import refuse_void_if_deposited

    try:
        if isinstance(record, Transaction):
            if page == "banking":
                if record.source_type != "bank_entry" or voided_transaction_ids(db, [record.id]):
                    return "This bank entry is void already."
            elif page == "expenses":
                if record.source_type != "expense":
                    return "There is no such expense in your books."
                if voided_transaction_ids(db, [record.id]):
                    return "This expense is void already."
                if billed := job_cost_billing.paid_void_blocker(db, record):
                    return str(billed)
            else:
                journal.assert_voidable_kind(record)
                journal.assert_not_voided(db, record)
            assert_not_reconciled(record)
        elif isinstance(record, VendorCredit):
            if record.status == VendorCreditStatus.VOID:
                return f"Vendor credit {record.credit_number} is void already."
            if record.amount_applied:
                return f"Vendor credit {record.credit_number} was used on a bill. Void it on its own page if that should be taken back too."
        elif isinstance(record, (Invoice, Bill)):
            name = f"Invoice {record.invoice_number}" if isinstance(record, Invoice) else f"Bill {record.bill_number}"
            if record.status in (InvoiceStatus.VOID, BillStatus.VOID):
                return f"{name} is void already."
            if isinstance(record, Invoice) and is_draft(record):
                return f"{name} is a draft, so it is not in your books. Delete it on its own page."
            if (record.amount_paid or ZERO) > back:
                return f"{name} has money applied to it. Void the payment first."
            if isinstance(record, Invoice) and record.pay_application_id is not None:
                return f"{name} was made by a pay application. Void that instead."
            if isinstance(record, Invoice) and stripe_invoicing.held(db, record.id):
                return f"{name} was sent by Stripe, which has to void it first. Void it on its own page."
            if isinstance(record, Bill):
                bills._refuse_a_closings_bill(db, record, "voided")
            if isinstance(record, Bill) and (billed := job_cost_billing.bill_void_blocker(db, record)):
                return str(billed)
        elif record.is_voided:
            return "This payment is void already."
        elif isinstance(record, BillPayment):
            if record.transaction is not None:
                assert_not_reconciled(record.transaction)
        else:
            if db.query(PayApplication.id).filter(PayApplication.deposit_payment_id == record.id, PayApplication.status == "approved").first():
                return "This payment is used by a pay application. Void that instead."
            customer_refunds.refuse_if_refunded(db, customer_refunds.PAYMENT_REFUND, record.id, "voided")
            returned_checks.refuse_if_returned(db, record.id, "voided")
            refuse_void_if_deposited(db, record, qbo_documents.money_in_posting(db, record))
    except Exception as exc:
        if (why := trouble(exc)) is None:
            raise
        return why
    return None


def undoable(step) -> bool:
    """Whether undo has something to take back here, and the books let it."""
    from app.edition.proposals import _record_of
    from app.services.closing_date import get_closing_date

    rule = policy.rule(step["method"], step["template"])
    record_id = _record_of(step, rule) if rule and rule.undo and step.get("state") == "applied" else None
    if record_id is None:
        return False
    if rule.kind == "schedule":
        return why_keep(rule.kind, record_id, step["answer"]) is None
    if rule.kind in _USES:
        return why_keep(rule.kind, record_id) is None
    if why_keep(rule.kind, record_id, step["answer"]):
        return False
    page = rule.undo[1].split("/")[2]
    db = database.SessionLocal()
    try:
        record, closed = db.get(cards.TARGETS[page], record_id), get_closing_date(db)
        return record is not None and not (closed and record.date <= closed) and why_not_void(db, record, page) is None
    finally:
        db.close()


def what_it_says(kind: str, record_id: int) -> list | None:
    """What tells an entry from another one, for those a person can rewrite
    in place under the same id. Not what a payment or a late email changes."""
    model = {"bill": Bill, "invoice": Invoice, "recurring": Invoice, "journal": Transaction, "money_back": Transaction, "schedule": RecurringInvoice}.get(kind)
    db = database.SessionLocal()
    try:
        record = model and db.get(model, record_id)
        if record is None:
            return None
        if model is RecurringInvoice:  # the number of a deleted one is used again
            return [str(record.created_at), record.customer_id]
        if model is Transaction:
            return [record.date.isoformat(), record.description, *sorted([ln.account_id, str(ln.debit), str(ln.credit)] for ln in record.lines)]
        number, whose = (record.bill_number, record.vendor_id) if model is Bill else (record.invoice_number, record.customer_id)
        return [record.date.isoformat(), number, whose, str(record.total)]
    finally:
        db.close()


def why_keep(kind: str, record_id: int, answer: dict | None = None) -> str | None:
    """Why undo leaves a record alone, where the app itself would not object:
    it lets a vendor with bills be taken off the list, says "void already" of
    an entry that was changed into a new one, and voids a bill whatever it
    has been made into. `answer` is what the step kept when it was made."""
    if kind == "schedule":
        from app.edition import new_schedule

        return new_schedule.why_keep(record_id, (answer or {}).get("says"))
    says = (answer or {}).get("says")
    if says and says != what_it_says(kind, record_id):
        return "This entry was changed since, so it stays as it is now. Open it and void it there if it should go."
    model = {"vendor": Vendor, "customer": Customer, "item": Item, "expense": Transaction, "payment": Payment, "bill_payment": BillPayment, "vendor_credit": VendorCredit}.get(kind)
    db = database.SessionLocal()
    try:
        record = model and db.get(model, record_id)
        if getattr(record, "replaced_by_id", None):
            return "This entry was changed since, and a new one took its place. Void that one if it should go."
        if record is not None and kind in _USES and in_use(db, kind, record_id):
            return f"{record.name} is used by other entries, so it stays."
        return None
    finally:
        db.close()


# -- afterwards: was the email sent? -------------------------------------------


def last_email() -> int:
    db = database.SessionLocal()
    try:
        return db.query(sa.func.max(EmailLog.id)).scalar() or 0
    finally:
        db.close()


NOT_KNOWN = "PraxeumBooks does not know whether this email went out. Ask the customer, or look in your sent mail, before you send it again."


def email_outcome(path: str, before: int | None, answer, since: str | None = None) -> tuple[str, str | None]:
    """What became of an email, from the app's own list of what it sent. The
    HTTP status alone does not say: a message can be handed over and the
    answer lost. `before` is the last entry of the list before the send; after
    a restart there is only `since`, when it was started."""
    from app.services.email_errors import FailureReader

    invoice = re.fullmatch(r"/api/invoices/(\d+)/email", path)
    db = database.SessionLocal()
    try:
        q = db.query(EmailLog).filter(EmailLog.entity_type == "invoice", EmailLog.entity_id == int(invoice[1])) if invoice else None
        rows = q.filter(EmailLog.id > (before or 0)).order_by(EmailLog.id).all() if q is not None else []
        if since is not None:
            started = datetime.fromisoformat(since)
            # SQLite gives the time back without its zone, which is UTC
            rows = [r for r in rows if (r.sent_at if r.sent_at.tzinfo else r.sent_at.replace(tzinfo=timezone.utc)) >= started]
        if any(r.status == "sent" for r in rows):
            return "applied", None
        read = FailureReader(db).read
        for r in rows:
            failure = read(r, admin=False)
            if failure.unsure or failure.reached or failure.general:
                return "unclear", NOT_KNOWN
        if rows:
            return "failed", f"The email was not sent. {read(rows[-1], admin=False).sentence}"
    finally:
        db.close()
    if answer is not None and answer.ok:
        return "applied", None
    if answer is not None and 400 <= answer.status < 500:  # refused before anything was handed over
        return "failed", answer.sentence()
    return "unclear", NOT_KNOWN
