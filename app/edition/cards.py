"""An Inbox item in plain words: what it does to the books, every field that
was sent with names in place of ids, and what a person may change on it.

What an entry posts is worked out with upstream's own functions (line totals,
sales tax, use tax, the account a bill line lands on), so a card says what
approving it will do. Nothing here writes: the session is closed uncommitted.
"""

import copy
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError

from app import database
from app.edition import policy
from app.edition.gatekeeper import _DATES, _REF_IN
from app.edition.rhythm import OFTEN
from app.models.accounts import Account, AccountType
from app.models.bills import Bill, BillPayment
from app.models.classes import TxnClass
from app.models.contacts import Contact, Customer, Vendor
from app.models.cost_categories import CostCategory
from app.models.cost_codes import CostCode
from app.models.credit_memos import CreditMemo, CreditMemoStatus
from app.models.invoices import Invoice
from app.models.items import Item
from app.models.job_costing import Equipment
from app.models.jobs import Job
from app.models.payment_terms import PaymentTerm
from app.models.payments import Payment
from app.models.purchase_orders import PurchaseOrder
from app.models.recurring import RecurringInvoice
from app.models.transactions import Transaction, TransactionLine
from app.models.vendor_credits import VendorCredit, VendorCreditStatus
from app.services import control_accounts
from app.services.accounting import _q, compute_line_totals, taxed_copy_lines
from app.services.control_accounts import MissingControlAccount

ZERO = Decimal("0")
DONE_ALREADY = "Done already: "


class BadField(ValueError):
    """A field the card does not have, or a value it cannot take."""


# -- words ---------------------------------------------------------------------


def money_text(value, currency: str | None = None) -> str:
    value = Decimal(str(value))
    sign = "-" if value < 0 else ""
    return f"{sign}{currency + ' ' if currency else '$'}{abs(value):,.2f}"


def price_text(rate) -> str:
    """A price for one: bulk goods are priced like $0.045."""
    rate = Decimal(str(rate)).normalize()
    return money_text(rate) if rate == _q(rate) else f"${rate:f}"


def day(value) -> str:
    """Dec 5, 2026."""
    if isinstance(value, str):
        value = date.fromisoformat(value)
    return f"{value:%b} {value.day}, {value.year}"


def one_stop(text: str) -> str:
    """A name can end in a full stop, and so does the sentence it ends."""
    return re.sub(r"(?<!\.)\.\.(?!\.)", ".", text)


def percent(rate) -> str:
    return f"{(Decimal(str(rate)) * 100).normalize():f}%"


def trouble(exc: Exception) -> str | None:
    """The sentence of a refusal the app itself would give, else None."""
    if isinstance(exc, HTTPException):
        detail = exc.detail.get("message") if isinstance(exc.detail, dict) else exc.detail
        # what it tells a program to send says nothing to a person
        return re.sub(r" Send allow_\w+ to take it anyway\.| \(\w+_id\)", "", str(detail))
    if isinstance(exc, ValidationError):
        said = []
        for e in exc.errors():
            place = next((label(p) for p in reversed(e["loc"]) if isinstance(p, str)), None)
            text = str(e["msg"]).removeprefix("Value error, ").rstrip(".")
            said.append(f"{place}: {text}." if place else f"{text}.")
        return " ".join(said)
    if isinstance(exc, MissingControlAccount):
        return str(exc)
    return None


_LABELS = {
    "vendor_id": "Vendor", "customer_id": "Customer", "item_id": "Item", "account_id": "Account",
    "expense_account_id": "Category", "category_account_id": "Category", "paid_from_account_id": "Paid from", "pay_from_account_id": "Paid from",
    "deposit_to_account_id": "Deposit to", "discount_account_id": "Discount account",
    "default_expense_account_id": "Usual category", "income_account_id": "Income account", "asset_account_id": "Inventory account",
    "class_id": "Class", "job_id": "Job", "cost_code_id": "Cost code", "cost_category_id": "Cost category", "is_category_markup": "Is the category's markup", "payment_term_id": "Terms", "contact_id": "Attention",
    "equipment_id": "Equipment", "po_id": "Purchase order", "parent_customer_id": "Belongs under", "invoice_id": "Invoice", "bill_id": "Bill",
    "address1": "Address", "address2": "Address, second line", "bill_address1": "Billing address",
    "bill_address2": "Billing address, second line", "bill_city": "Billing city", "bill_state": "Billing state", "bill_zip": "Billing ZIP",
    "ship_address1": "Shipping address", "ship_address2": "Shipping address, second line", "ship_city": "Shipping city",
    "ship_state": "Shipping state", "ship_zip": "Shipping ZIP", "zip": "ZIP",
    "due_date": "Due", "bill_number": "Bill number", "ref_number": "Reference", "po_number": "PO number", "reference": "Reference",
    "tax_rate": "Tax rate", "is_1099_vendor": "Gets a 1099", "vendor_1099_type": "1099 type", "w9_on_file": "W-9 on file",
    "tax_id": "Tax ID", "coi_expires": "Insurance expires", "coi_carrier": "Insurance carrier", "coi_policy_number": "Insurance policy",
    "is_billable": "Billable", "is_taxable": "Taxable", "tax_exempt": "Tax exempt", "bill_with_parent": "Billed with the parent",
    "frequency": "How often", "start_date": "First invoice", "end_date": "No invoice after", "occurrence": "Installment", "dated": "Invoice date", "recipient": "To", "cc": "Copy to", "bcc": "Blind copy to",
    "check_number": "Check number", "no_online_payment": "No online payment", "fee_refunded": "The fee came back too",
    "force": "Add it even though the name is alike", "allow_over_credit_limit": "Go over the credit limit",
    "allow_duplicate_check_number": "Use this check number again",
}
MODELS = {
    "vendor_id": Vendor, "customer_id": Customer, "parent_customer_id": Customer, "item_id": Item, "invoice_id": Invoice, "bill_id": Bill,
    "class_id": TxnClass, "job_id": Job, "cost_code_id": CostCode, "cost_category_id": CostCategory, "payment_term_id": PaymentTerm, "contact_id": Contact,
    "equipment_id": Equipment, "po_id": PurchaseOrder,
} | {k: Account for k in _LABELS if k.endswith("account_id")}
_MONEY = {"amount", "debit", "credit", "discount", "retainage_held", "credit_limit", "fair_value_amount"}
_LISTS = ("lines", "allocations")
_PRINTED = {"terms", "po_number", "notes", "ship_to_country", "fair_value_description"} | {k for k in _LABELS if k.startswith(("bill_", "ship_")) and not k.endswith("_id")}
_LABELS_OF = {"money_back": {"account_id": "Came back to", "description": "Memo"}}  # a word that means something else there
_NOUNS = {
    "expense": "Expense", "money_back": "Money back", "bill": "Bill", "vendor_credit": "Vendor credit", "invoice": "Invoice", "vendor": "Vendor", "customer": "Customer", "item": "Item",
    "journal": "Journal entry", "payment": "Payment", "bill_payment": "Bill payment", "recurring": "Recurring invoice", "schedule": "New recurring invoice",
    "invoice_email": "Email", "invoice_mark_sent": "Mark as sent", "void": "Void",
}
# what a void, an email or "mark as sent" is about
TARGETS = {"invoices": Invoice, "bills": Bill, "expenses": Transaction, "journal": Transaction, "payments": Payment, "bill-payments": BillPayment, "vendor-credits": VendorCredit, "recurring": RecurringInvoice, "banking": Transaction}

# What a person may change, in the order shown: key, type, whether it must be
# there. A key not sent is offered too, so that what is missing can be added.
_TEXT = "text"
_FIELDS = {
    "expense": (("date", "date", 1), ("vendor_id", "vendor", 0), ("payee", _TEXT, 0), ("expense_account_id", "account", 1), ("amount", "money", 1),
                ("paid_from_account_id", "account", 1), ("reference", _TEXT, 0), ("memo", "longtext", 0)),
    "bill": (("vendor_id", "vendor", 1), ("bill_number", _TEXT, 0), ("date", "date", 1), ("due_date", "date", 0), ("tax_rate", "percent", 0), ("notes", "longtext", 0)),
    "vendor_credit": (("vendor_id", "vendor", 1), ("ref_number", _TEXT, 0), ("date", "date", 1), ("tax_rate", "percent", 0), ("notes", "longtext", 0)),
    "money_back": (("date", "date", 1), ("vendor_id", "vendor", 0), ("payee", _TEXT, 0), ("category_account_id", "account", 1), ("amount", "money", 1), ("account_id", "account", 1), ("description", "longtext", 0)),
    "invoice": (("customer_id", "customer", 1), ("date", "date", 1), ("due_date", "date", 0), ("po_number", _TEXT, 0), ("tax_rate", "percent", 0), ("notes", "longtext", 0)),
    "schedule": (("customer_id", "customer", 1), ("frequency", "often", 1), ("start_date", "date", 1), ("end_date", "date", 0), ("terms", _TEXT, 0), ("tax_rate", "percent", 0), ("notes", "longtext", 0)),
    "vendor": (("name", _TEXT, 1), ("email", _TEXT, 0), ("phone", _TEXT, 0), ("address1", _TEXT, 0), ("address2", _TEXT, 0), ("city", _TEXT, 0), ("state", _TEXT, 0),
               ("zip", _TEXT, 0), ("terms", _TEXT, 0), ("default_expense_account_id", "account", 0), ("notes", "longtext", 0)),
    "customer": (("name", _TEXT, 1), ("email", _TEXT, 0), ("phone", _TEXT, 0), ("bill_address1", _TEXT, 0), ("bill_address2", _TEXT, 0), ("bill_city", _TEXT, 0),
                 ("bill_state", _TEXT, 0), ("bill_zip", _TEXT, 0), ("terms", _TEXT, 0), ("credit_limit", "money", 0), ("notes", "longtext", 0)),
    "item": (("name", _TEXT, 1), ("description", "longtext", 0), ("rate", "money", 0), ("cost", "money", 0), ("income_account_id", "account", 0), ("expense_account_id", "account", 0), ("is_taxable", "yesno", 0)),
    "journal": (("date", "date", 1), ("description", _TEXT, 1), ("reference", _TEXT, 0)),
    "payment": (("date", "date", 1), ("amount", "money", 1), ("deposit_to_account_id", "account", 0), ("method", _TEXT, 0), ("check_number", _TEXT, 0), ("reference", _TEXT, 0), ("notes", "longtext", 0)),
    "bill_payment": (("date", "date", 1), ("amount", "money", 1), ("pay_from_account_id", "account", 0), ("method", _TEXT, 0), ("check_number", _TEXT, 0), ("notes", "longtext", 0)),
    "recurring": (("dated", "date", 0),),
    "invoice_email": (("recipient", _TEXT, 0), ("cc", _TEXT, 0), ("subject", _TEXT, 0), ("message", "longtext", 0)),
}
_LINE_FIELDS = {
    "expense": (("account_id", "account", 1), ("amount", "money", 1), ("description", _TEXT, 0)),
    "bill": (("account_id", "account", 0), ("description", _TEXT, 0), ("quantity", _TEXT, 0), ("rate", "money", 0), ("amount", "money", 0)),
    "vendor_credit": (("account_id", "account", 0), ("description", _TEXT, 0), ("quantity", _TEXT, 0), ("rate", "money", 0)),
    "invoice": (("item_id", "item", 0), ("description", _TEXT, 0), ("quantity", _TEXT, 0), ("rate", "money", 0)),
    "schedule": (("item_id", "item", 0), ("description", _TEXT, 0), ("quantity", _TEXT, 0), ("rate", "money", 0)),
    "journal": (("account_id", "account", 1), ("debit", "money", 0), ("credit", "money", 0), ("description", _TEXT, 0)),
    "payment": (("amount", "money", 1),),
    "bill_payment": (("amount", "money", 1),),
}


def lines_of(body: dict):
    """(which list, place in it, line) of a body's lines or allocations."""
    for name in _LISTS:
        for n, line in enumerate(body.get(name) if isinstance(body.get(name), list) else ()):
            if isinstance(line, dict):
                yield name, n, line


def label(key: str, kind: str | None = None) -> str:
    return _LABELS_OF.get(kind, {}).get(key) or _LABELS.get(key) or key.removesuffix("_id").replace("_", " ").capitalize()


# -- reading the books ---------------------------------------------------------


@dataclass
class Money:
    """What one step moves: (account, debit less credit) in home currency."""

    lines: list = field(default_factory=list)
    amount: Decimal | None = None
    notes: list = field(default_factory=list)
    currency: str | None = None  # of a document that is not in home currency
    total: Decimal = ZERO  # the document's own total
    costs: list = field(default_factory=list)  # (place in the body, account id) a category was chosen for


class Books:
    """The steps of one item, read against the books as they are now."""

    def __init__(self, db, steps):
        self.db = db
        self.steps = [{**s, "position": s.get("position") or n} for n, s in enumerate(steps, 1)]
        self.at = {s["position"]: s for s in self.steps}
        # what is left to do; a step that is in the books already only names things
        self.left = [s for s in self.steps if s.get("state") != "applied"] or self.steps
        self.main = next((s for s in self.left if self.kind(s) not in ("vendor", "customer", "item")), self.left[0])
        # what it enters, all of it: the title names each. A new vendor for a
        # bill, or the email of an invoice made here, goes with its entry.
        own = [s for s in self.steps if self.kind(s) not in ("vendor", "customer", "item") and not self._follows(s)]
        self.entries = own or self.steps
        self._money: dict = {}
        self._asked: dict = {}
        self.missing: list = []  # accounts the app posts to that the chart does not have

    @staticmethod
    def kind(step) -> str:
        return policy.rule(step["method"], step["template"]).kind

    def _follows(self, step) -> bool:
        return self.kind(step) in ("invoice_email", "invoice_mark_sent") and step["path"].split("/")[3].startswith("$")

    def id(self, value) -> int | None:
        """The id a field holds. "$2.id" is what step 2 made, or minus 2 while
        it has not been made: get() then answers with what it will be."""
        ref = _REF_IN.fullmatch(value) if isinstance(value, str) else None
        if ref is None:
            whole = isinstance(value, int) and not isinstance(value, bool) or isinstance(value, str) and value.isdigit()
            return int(value) if whole else None
        step = self.at.get(int(ref[1]))
        if step is None:
            return None
        if step.get("state") != "applied":
            return -step["position"]
        found = step.get("answer")
        for part in ref[2].split("."):
            found = found[int(part)] if isinstance(found, list) and part.isdigit() and int(part) < len(found) else found.get(part) if isinstance(found, dict) else None
        return found if isinstance(found, int) else None

    def get(self, model, value):
        i = self.id(value)
        if i is None or i >= 0:
            return None if i is None else self.db.get(model, i)
        step = self.at.get(-i)
        if step is None:
            return None
        body, kind = step["body"] or {}, self.kind(step)
        if model in (Vendor, Customer, Item) and policy.rule(step["method"], step["template"]).makes == model.__tablename__:
            return model(**{k: v for k, v in body.items() if hasattr(model, k)})
        if model is Bill and kind == "bill" or model is Invoice and kind in ("invoice", "recurring"):
            total, dated = self.priced(step).total, self.dated(step)
            new = {"date": dated, "total": total, "balance_due": total, "amount_paid": ZERO}
            new |= {k: body.get(k) for k in ("currency", "exchange_rate")}
            if model is Bill:
                return Bill(vendor_id=self.id(body.get("vendor_id")), bill_number=body.get("bill_number"), **new)
            whose = {"customer_id": getattr(self.target(step), "customer_id", None)} if kind == "recurring" else body
            return Invoice(customer_id=self.id(whose.get("customer_id")), **new)
        return None

    def target(self, step):
        """The record in the step's own address."""
        parts = step["path"].strip("/").split("/")
        model = TARGETS.get(parts[1])
        return self.get(model, parts[2]) if model and len(parts) > 3 else None

    def control(self, number: str, name: str, kind=AccountType.ASSET, made_when_needed=False) -> Account:
        """An account the app posts to by its number."""
        found = control_accounts.find(self.db, number)
        if found:
            return self.db.get(Account, found)
        if not made_when_needed:
            self.missing.append(f"{number} {name}")
        return Account(name=name, account_type=kind)

    def parsed(self, step):
        """The body as upstream's own schema reads it."""
        from app.schemas import banking, bills, expenses, invoices, journal, payments, recurring, vendor_credits

        schema = {
            "expense": expenses.ExpenseCreate, "bill": bills.BillCreate, "vendor_credit": vendor_credits.VendorCreditCreate, "invoice": invoices.InvoiceCreate, "schedule": recurring.RecurringCreate,
            "money_back": banking.BankTransactionCreate, "payment": payments.PaymentCreate, "bill_payment": bills.BillPaymentCreate, "journal": journal.JournalEntryCreate,
        }[self.kind(step)]
        data = schema.model_validate(self._numbers(step["body"] or {}))
        if schema is bills.BillPaymentCreate:  # upstream reads these as floats
            for part in (data, *data.allocations):
                part.amount = Decimal(str(part.amount))
        return data

    def _numbers(self, value):
        if isinstance(value, dict):
            return {k: self._numbers(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._numbers(v) for v in value]
        return self.id(value) if isinstance(value, str) and _REF_IN.fullmatch(value) else value

    def ids(self, step):
        """(place in the body, key, value) of every id that was sent."""
        body = step["body"] or {}
        for k, v in body.items():
            if k in MODELS and v is not None:
                yield k, k, v
        for name, n, line in lines_of(body):
            for k, v in line.items():
                if k in MODELS and v is not None:
                    yield f"{name}.{n}.{k}", k, v

    # -- names

    def name(self, record) -> str:
        from app.services.account_names import account_path

        if isinstance(record, Account):
            return account_path(record).replace(":", ": ")
        if isinstance(record, Customer):
            text = record.full_name
        elif isinstance(record, Invoice):
            return f"Invoice {record.invoice_number}" if record.id else "the new invoice"
        elif isinstance(record, Bill):
            return f"Bill {record.bill_number}" if record.bill_number else "the new bill"
        elif isinstance(record, VendorCredit):
            return f"Vendor credit {record.credit_number}"
        elif isinstance(record, Contact):
            text = " ".join(p for p in (record.first_name, record.last_name) if p) or record.email or "a contact"
        elif isinstance(record, CostCode):
            text = f"{record.code} {record.name}"
        elif isinstance(record, PurchaseOrder):
            text = record.po_number
        else:
            text = record.name
        return text if record.id else f"the new {record.__tablename__.removesuffix('s')} {text}"

    def shown(self, key: str, value) -> str:
        if value is None or value == "":
            return "Left empty"
        if key in MODELS:
            record = self.get(MODELS[key], value)
            return self.name(record) if record is not None else f"Number {value}, which is not in the books"
        if isinstance(value, bool):
            return "Yes" if value else "No"
        try:
            if key in _DATES:
                return day(value)
            if key in _MONEY:
                return money_text(value)
            if key == "tax_rate":
                return percent(value)
            if key == "frequency":
                return OFTEN.get(value, value).capitalize()
        except (ValueError, InvalidOperation, TypeError):
            pass
        return value if isinstance(value, str) else json.dumps(value)

    def party(self, step):
        """The vendor or customer a step is about, a payee's name, or None."""
        kind, body = self.kind(step), step["body"] or {}
        if kind in ("vendor", "customer"):
            return body.get("name")
        if kind in ("recurring", "void", "invoice_email", "invoice_mark_sent"):
            return self.party_of(self.target(step))
        found = self.get(Vendor, body.get("vendor_id")) or self.get(Customer, body.get("customer_id"))
        return found or (body.get("payee") or "").strip() or None

    def party_of(self, record):
        if record is None:
            return None
        if isinstance(record, Transaction):
            if record.source_type == "bank_entry":
                return record.vendor_id and self.db.get(Vendor, record.vendor_id) or record.description or None
            if record.source_type != "expense":
                return None
            return (record.source_id and self.db.get(Vendor, record.source_id)) or (record.description or "").removeprefix("Expense").removeprefix(": ") or None
        if hasattr(record, "vendor_id"):
            return self.get(Vendor, record.vendor_id)
        return self.get(Customer, record.customer_id)

    @staticmethod
    def party_name(party) -> str | None:
        return getattr(party, "full_name", None) or getattr(party, "name", None) or party

    # -- what it posts

    def money(self, step) -> Money:
        """Raises what `trouble` puts into words when upstream would refuse it."""
        n = step["position"]
        if n not in self._money:
            find = getattr(self, "_" + self.kind(step), None)
            self._money[n] = find(step) if find else Money()
        return self._money[n]

    def priced(self, step) -> Money:
        """The same, and nothing for a step the app would refuse: the checks
        say so, and a card must not claim what will not happen."""
        try:
            return self.money(step)
        except Exception as exc:
            if trouble(exc) is None:
                raise
            return Money()

    def amount(self) -> str | None:
        """What the steps that are left move in all; None when no money does.
        Never a net amount: the password and the limits go by it."""
        moved = [m for s in self.left if (m := self.priced(s).amount) is not None]
        return f"{sum(map(abs, moved)):.2f}" if moved else None

    def foreign(self, currency) -> str | None:
        """A document's currency when it is not the home one."""
        from app.services.currency import home_currency

        code = (currency or "").upper()
        return None if code == home_currency(self.db) else code or None

    def _rate(self, data) -> tuple[str | None, Decimal]:
        """(currency when it is not the home one, the rate). Upstream looks a
        missing rate up on the internet; that waits for the approval."""
        code = self.foreign(data.currency)
        if code and data.exchange_rate is not None and data.exchange_rate <= 0:
            raise HTTPException(400, "The exchange rate has to be more than 0.")
        return code, Decimal(str(data.exchange_rate)) if code and data.exchange_rate else Decimal(1)

    def _document(self, lines, total, data, **more) -> Money:
        code, rate = self._rate(data)
        booked = [(a, _q(v * rate)) for a, v in lines]
        if code and (drift := sum((v for _, v in booked), ZERO)):
            # the odd cent goes on the largest line, as in currency.convert_lines
            n = max(range(len(booked)), key=lambda i: abs(booked[i][1]))
            booked[n] = (booked[n][0], booked[n][1] - drift)
        return self._in_currency(booked, total, data, **more)

    def _in_currency(self, booked, total, data, **more) -> Money:
        code, rate = self._rate(data)
        out = Money(booked, _q(total * rate), currency=code, total=total, **more)
        if code:
            known = f"at {rate.normalize():f}" if data.exchange_rate else "at a rate PraxeumBooks looks up when you approve, so the amounts here are not final"
            out.notes.append(f"This is in {code}. It is booked {known}.")
        return out

    def _expense(self, step) -> Money:
        from app.routes.expenses import _line_specs
        from app.services.job_costing import line_cost_type

        data = self.parsed(step)
        specs = _line_specs(data)
        for s in specs:
            line_cost_type(self.db, s["cost_code_id"], s["cost_type"])  # refuses one that is not in the list
        total = sum((s["amount"] for s in specs), ZERO)
        lines = [(self.get(Account, s["account_id"]), s["amount"]) for s in specs]
        costs = [(f"lines.{n}.account_id" if data.lines else "expense_account_id", s["account_id"]) for n, s in enumerate(specs)]
        return Money(lines + [(self.get(Account, data.paid_from_account_id), -total)], total, total=total, costs=costs)

    def _money_back(self, step) -> Money:
        """As routes/banking posts an entry of the register with money in."""
        data = self.parsed(step)
        for key, words in (("account_id", "the card or account the money came back to"), ("category_account_id", "a category")):
            if getattr(data, key) is None:
                raise HTTPException(422, f"Choose {words}.")
        amount = _q(data.amount)
        lines = [(self.get(Account, data.account_id), amount), (self.get(Account, data.category_account_id), -amount)]
        return Money(lines, amount, total=amount, costs=[("category_account_id", data.category_account_id)])

    def _bill(self, step) -> Money:
        """As routes/bills._post_bill_lines posts it."""
        from app.services import inventory_service, purchase_posting as buying
        from app.services.job_costing import line_cost_type

        data = self.parsed(step)
        vendor = self.get(Vendor, data.vendor_id)
        _subtotal, tax, total = compute_line_totals(data.lines, data.tax_rate)
        amounts = [_q(Decimal(str(ln.quantity)) * Decimal(str(ln.rate))) for ln in data.lines]
        lines, costs, oversold, use_tax = [], [], [], ZERO
        for n, (ln, amount, share) in enumerate(zip(data.lines, amounts, buying.spread(tax, amounts))):
            item = self.get(Item, ln.item_id)
            cost_type = line_cost_type(self.db, ln.cost_code_id, ln.cost_type)
            if amount <= 0:
                continue
            if item is not None and item.track_inventory:
                account = inventory_service.get_inventory_asset_account_id(self.db, item)
                if (item.quantity_on_hand or 0) < 0:
                    oversold.append(f"You sold more {item.name} than you had, so part of this may go to Cost of Goods Sold.")
            else:
                account = buying.expense_account_for(
                    self.db, line_no=n + 1, description=ln.description, account_id=ln.account_id, item=item, vendor=vendor,
                    cost_code_id=ln.cost_code_id, cost_type=cost_type, refuse_controls=True,
                )
                costs.append((f"lines.{n}.account_id", account))
                owed = buying.use_tax_for(self.db, amount=amount, job_id=ln.job_id or data.job_id, cost_type=cost_type, bill_taxed=tax > 0, use_tax=ln.use_tax)
                use_tax += owed
                share += owed
            lines.append((self.get(Account, account), amount + share))
        held = _q(data.retainage_held or 0)
        lines.append((self.control("2000", "Accounts Payable", AccountType.LIABILITY), held - total))
        if held:
            lines.append((self.control("2050", "Retainage Payable", AccountType.LIABILITY, made_when_needed=True), -held))
        if use_tax:
            lines.append((self.control("2220", "Use Tax Payable", AccountType.LIABILITY, made_when_needed=True), -use_tax))
        out = self._document(lines, total, data, costs=costs)
        out.notes += oversold
        if not (data.bill_number or "").strip():
            out.notes.append("No bill number was given: PraxeumBooks makes one from the date and the vendor's initials.")
        if data.due_date is None:
            from app.routes.bills import _due_date_from_terms

            terms = data.terms if "terms" in data.model_fields_set and (data.terms or "").strip() else getattr(vendor, "terms", None) or "Net 30"
            out.notes.append(f"It is due {day(_due_date_from_terms(self.db, data.date, terms))} ({terms}).")
        return out

    def _vendor_credit(self, step) -> Money:
        """As routes/vendor_credits posts it: a bill the other way round."""
        from app.services import inventory_service, purchase_posting as buying
        from app.services.job_costing import line_cost_type

        data = self.parsed(step)
        vendor = self.get(Vendor, data.vendor_id)
        _subtotal, tax, total = compute_line_totals(data.lines, data.tax_rate)
        amounts = [_q(Decimal(str(ln.quantity)) * Decimal(str(ln.rate))) for ln in data.lines]
        lines, costs = [], []
        for n, (ln, amount, share) in enumerate(zip(data.lines, amounts, buying.spread(tax, amounts))):
            item, cost_type = self.get(Item, ln.item_id), line_cost_type(self.db, ln.cost_code_id, ln.cost_type)
            if amount <= 0:
                continue
            if item is not None and item.track_inventory:
                account = inventory_service.get_inventory_asset_account_id(self.db, item)
            else:
                account = buying.expense_account_for(
                    self.db, line_no=n + 1, description=ln.description, account_id=ln.account_id, item=item, vendor=vendor,
                    cost_code_id=ln.cost_code_id, cost_type=cost_type,
                )
                costs.append((f"lines.{n}.account_id", account))
            lines.append((self.get(Account, account), -amount - share))
        lines.append((self.control("2000", "Accounts Payable", AccountType.LIABILITY), total))
        out = Money(lines, total, total=total, costs=costs)
        out.notes.append("It waits as a credit with this vendor until you use it on one of their bills.")
        return out

    def _sale(self, lines, tax, total, categories=()) -> list:
        """An invoice's postings, as invoices/helpers builds them. A line in a
        cost category can post to that category's accounts."""
        from app.services.cost_categories import line_parts

        plain = self.control("4000", "Service Income", AccountType.INCOME)
        out = [(self.control("1100", "Accounts Receivable"), total)]
        for ln, said in zip_longest(lines, categories):
            item = self.get(Item, ln.item_id)
            amount = _q(Decimal(str(ln.quantity)) * Decimal(str(ln.rate)))
            usual = self.get(Account, item.income_account_id) or plain if item is not None else plain
            parts = line_parts(SimpleNamespace(**said, billed_costs=getattr(ln, "billed_costs", None)), amount) if said else [(None, amount)]
            out += [(self.db.get(Account, i) if i else usual, -part) for i, part in parts]
        if tax > 0:
            out.append((self.control("2200", "Sales Tax Payable", AccountType.LIABILITY), -tax))
        return out

    def _sale_notes(self, lines) -> list:
        out = ["The invoice gets its number when you approve it.", "It counts in your books at once. It shows as Open until it is sent."]
        stock = sorted({i.name for ln in lines if (i := self.get(Item, ln.item_id)) is not None and i.track_inventory})
        if stock:
            out.append(f"{' and '.join(stock)} also {'leaves' if len(stock) == 1 else 'leave'} your inventory, at cost.")
        return out

    def _invoice(self, step) -> Money:
        from app.routes.invoices.helpers import _due_date_from_terms, resolve_line_taxable
        from app.services.cost_categories import settle_lines
        from app.services.settings_service import default_sales_tax_rate
        from app.services.tax_exemption import settle_tax_exempt

        data = self.parsed(step)
        customer = self.get(Customer, data.customer_id)
        exempt = settle_tax_exempt(self.db, data.tax_exempt, customer, data.job_id)
        for ln in data.lines:  # one made by an earlier step is not there to be asked
            if ln.is_taxable is None and (self.id(ln.item_id) or 0) < 0:
                ln.is_taxable = self.get(Item, ln.item_id).is_taxable
        resolve_line_taxable(self.db, data.lines, customer, exempt)
        default = data.tax_rate is None
        if default:
            data.tax_rate = default_sales_tax_rate(self.db)
        _subtotal, tax, total = compute_line_totals(data.lines, data.tax_rate)
        out = self._document(self._sale(data.lines, tax, total, settle_lines(self.db, data.lines)), total, data)
        out.notes += self._sale_notes(data.lines)
        if default and tax:
            out.notes.append(f"The company's sales tax of {percent(data.tax_rate)} was added ({money_text(tax)}): no tax was stated.")
        elif default and exempt and data.tax_rate:
            out.notes.append("No sales tax was added: this sale is marked tax exempt.")
        if data.due_date is None:
            out.notes.append(f"It is due {day(_due_date_from_terms(self.db, data.date, data.terms))} ({data.terms}).")
        return out

    def _recurring(self, step) -> Money:
        """As recurring_service prices an installment: from the schedule's
        lines and the customer's tax treatment today."""
        from app.services.cost_categories import item_fields
        from app.services.tax_exemption import default_tax_exempt

        rec = self.target(step)
        if rec is None:
            return Money()
        customer = self.db.get(Customer, rec.customer_id)
        lines = taxed_copy_lines(rec.lines, customer, default_tax_exempt(self.db, customer, rec.job_id))
        for priced, own in zip(lines, rec.lines):
            priced.item_id = own.item_id
        _subtotal, tax, total = compute_line_totals(lines, rec.tax_rate or 0)
        categories = item_fields(self.db, lines)
        if step.get("state") == "applied" and (made := self.get(Invoice, f"${step['position']}.invoice_ids.0")):
            lines, tax, total = made.lines, made.tax_amount, made.total  # the schedule can have changed since
            categories = [{k: getattr(ln, k) for k in ("post_account_id", "markup_account_id", "is_category_markup")} for ln in lines]
        out = Money(self._sale(lines, tax, total, categories), total, self._sale_notes(lines), total=total)
        out.notes.append("The schedule then moves on to its next date. Undoing this voids the invoice but does not move the schedule back.")
        return out

    def _schedule(self, step) -> Money:
        """A new recurring invoice posts nothing: `total` is what each of its
        invoices comes to, as routes/recurring.create_recurring takes it and
        recurring_service prices it."""
        from app.edition import new_schedule

        return Money(**new_schedule.priced(self, step))

    def occurrence(self, step) -> date | None:
        sent = dict(map(tuple, step["query"] or [])).get("occurrence") or (step["body"] or {}).get("occurrence")
        return date.fromisoformat(sent) if sent else None

    def dated(self, step) -> date | None:
        """The day the step's entry carries: a void's is its original's."""
        kind, body = self.kind(step), step["body"] or {}
        try:
            if kind == "recurring":
                sent = dict(map(tuple, step["query"] or [])).get("dated") or body.get("dated")
                return date.fromisoformat(sent) if sent else self.occurrence(step)
            if kind == "void":
                return getattr(self.target(step), "date", None)
            return date.fromisoformat(body["date"]) if body.get("date") else None
        except (TypeError, ValueError):
            return None

    def _payment(self, step) -> Money:
        data = self.parsed(step)
        into = self.get(Account, data.deposit_to_account_id) or self.control("1200", "Undeposited Funds")
        out = self._settled(data, into, self.control("1100", "Accounts Receivable"), 1, Invoice, "invoice_id")
        if data.deposit_to_account_id is None:
            out.notes.append(f"No account was named, so the money goes to {self.name(into)}, where it waits until you record the bank deposit.")
        if (left := data.amount - sum(a.amount for a in data.allocations)) > 0:
            out.notes.append(f"{money_text(left, out.currency)} is not applied to an invoice. It stays as a credit for the customer.")
        return out

    def pays_from(self, data) -> Account | None:
        from app.routes.bill_payments import _default_pay_from_account_id

        if data.pay_from_account_id is not None:
            return self.get(Account, data.pay_from_account_id)
        usual = _default_pay_from_account_id(self.db)
        return self.db.get(Account, usual) if usual else self.control("1000", "Checking")

    def _bill_payment(self, step) -> Money:
        data = self.parsed(step)
        source = self.pays_from(data)
        out = self._settled(data, source, self.control("2000", "Accounts Payable", AccountType.LIABILITY), -1, Bill, "bill_id")
        if data.pay_from_account_id is None:
            out.notes.append(f"No account was named, so it is paid from {self.name(source)}, the usual account for paying bills.")
        if (left := data.amount - sum(a.amount for a in data.allocations)) > 0:
            out.notes.append(f"{money_text(left, out.currency)} is not applied to a bill. It stays as a prepayment to the vendor.")
        out.notes.append("This records the payment. PraxeumBooks does not send any money.")
        return out

    def _settled(self, data, bank, owed, sign, model, key) -> Money:
        """Money in (1) or out (-1), against what was owed. A discount taken
        with it settles its share without money; upstream takes none in a
        foreign currency. What was owed counts at the rate each document was
        booked at, the money at today's: the rest is an exchange difference."""
        from app.services.currency import FX_ACCOUNT_NAME, FX_ACCOUNT_NUMBER

        code, rate = self._rate(data)
        discount = sum((a.discount for a in data.allocations), ZERO)
        settled = _q((data.amount - sum((a.amount for a in data.allocations), ZERO)) * rate) + discount
        for a in data.allocations:
            doc = self.get(model, getattr(a, key))
            # without a rate for the payment there is no difference to tell yet
            at = Decimal(str(doc.exchange_rate or 1)) if code and data.exchange_rate and doc is not None else rate
            settled += _q(a.amount * at)
        cash = _q(data.amount * rate)
        lines = [(bank, sign * cash), (owed, -sign * settled)]
        if discount:
            lines.append((self.get(Account, data.discount_account_id), sign * discount))
        if difference := settled - discount - cash:
            lines.append((self.control(FX_ACCOUNT_NUMBER, FX_ACCOUNT_NAME, AccountType.EXPENSE, made_when_needed=True), sign * difference))
        return self._in_currency(lines, data.amount, data)

    def _journal(self, step) -> Money:
        data = self.parsed(step)
        lines = [(self.get(Account, ln.account_id), ln.debit - ln.credit) for ln in data.lines]
        total = sum((ln.debit for ln in data.lines), ZERO)
        return Money(lines, total, total=total)

    def _void(self, step) -> Money:
        record = self.target(step)
        if record is None:
            return Money()
        lines = [(ln.account, ln.credit - ln.debit) for ln in self._posted(record)]
        amount = self.total_of(record)
        out = Money(lines, amount, total=amount)
        out.notes.append("The entry stays in your books, marked void, with a second entry that cancels it.")
        if isinstance(record, Bill):
            out.notes.append(f"The number {record.bill_number} stays taken: to enter the bill again, give it another one, such as {record.bill_number} (2).")
        return out

    def total_of(self, record) -> Decimal:
        if isinstance(record, Transaction):
            return sum((ln.debit for ln in self._posted(record)), ZERO)
        amount = record.amount if isinstance(record, (Payment, BillPayment)) else record.total
        return _q(Decimal(str(amount or 0)) * Decimal(str(getattr(record, "exchange_rate", None) or 1)))  # a vendor credit has none

    def _posted(self, record) -> list:
        """The ledger lines a void of `record` reverses."""
        from app.services.payments.clearing import PROVIDER_NAMES, is_fee_line
        from app.services.qbo_documents import reversed_already

        db = self.db
        ids = [record.id if isinstance(record, Transaction) else record.transaction_id]
        if isinstance(record, Invoice):  # its cost of goods, and late fees not voided yet
            more = db.query(Transaction).filter(Transaction.source_id == record.id, Transaction.source_type.in_(("invoice", "late_fee")))
            ids += [t.id for t in more if t.source_type == "invoice" or not reversed_already(db, t)]
        elif isinstance(record, Payment):
            ids += [t for (t,) in db.query(CreditMemo.transaction_id).filter(CreditMemo.discount_payment_id == record.id, CreditMemo.status != CreditMemoStatus.VOID)]
        elif isinstance(record, BillPayment):
            ids += [t for (t,) in db.query(VendorCredit.transaction_id).filter(VendorCredit.discount_bill_payment_id == record.id, VendorCredit.status != VendorCreditStatus.VOID)]
        lines = db.query(TransactionLine).filter(TransactionLine.transaction_id.in_({i for i in ids if i})).order_by(TransactionLine.id).all()
        if isinstance(record, Payment) and record.method in PROVIDER_NAMES:
            lines = [ln for ln in lines if not is_fee_line(ln.description, record.method)]  # the provider keeps its fee
        return lines

    # -- one step in words

    def title(self, step) -> str:
        kind, body, target = self.kind(step), step["body"] or {}, self.target(step)
        who = self.party_name(self.party(step))
        amount = self.priced(step).amount
        cost = f", {money_text(amount)}" if amount is not None else ""
        if kind in ("vendor", "customer", "item"):
            return f"New {kind}: {body.get('name')}"
        if kind == "journal":
            return f"Journal entry: {body.get('description')}{cost}"
        if kind == "payment":
            return f"Payment from {who or 'a customer'}{cost}"
        if kind == "bill_payment":
            return f"Payment to {who or 'a vendor'}{cost}"
        if kind == "invoice_email":
            return f"Email {self.called(target)} to {who or 'the customer'}"
        if kind == "invoice_mark_sent":
            return f"Mark {self.called(target)} as sent"
        if kind == "void":
            return f"Void {self.called(target)}" + (f": {who}" if who else "") + cost
        if kind == "schedule":
            total, often = self.priced(step).total, OFTEN.get(body.get("frequency"), "")
            return f"{_NOUNS[kind]}: {who or 'nobody named'}{f', {money_text(total)}' if total else ''} {often}".rstrip()
        number = body.get("bill_number") or (body.get("ref_number") if kind == "vendor_credit" else None)
        what = _NOUNS[kind] + (f" {number}" if number else "")
        return f"{what}: {who or 'nobody named'}{cost}"

    def called(self, record) -> str:
        """A record in the middle of a sentence."""
        if record is None:
            return "an entry that is not in the books"
        if isinstance(record, Transaction):
            return "expense" if record.source_type == "expense" else f"journal entry {record.id}" + (f" ({record.description})" if record.description else "")
        if isinstance(record, (Payment, BillPayment)):
            return "customer payment" if isinstance(record, Payment) else "bill payment"
        name = self.name(record)
        return name[0].lower() + name[1:]

    def effect(self, step) -> list:
        """What the step does, a line each."""
        kind, body = self.kind(step), step["body"] or {}
        # beside a step that moves some it would be untrue, also before its amount or category is known
        still = " No money moves." if all(self.kind(s) in ("vendor", "customer", "item", "invoice_email", "invoice_mark_sent") for s in self.left) else ""
        if kind in ("vendor", "customer", "item"):
            return [f"Adds {body.get('name')} to your {kind}s.{still}"]
        if kind == "invoice_email":
            to, copies = self.email_to(step)
            copy = f", with a copy to {', '.join(copies)}" if copies else ""
            return [f"Sends {self.called(self.target(step))} by email to {to or 'nobody: there is no address'}{copy}"]
        if kind == "invoice_mark_sent":
            return [f"Marks {self.called(self.target(step))} as sent.{still}"]
        if kind == "schedule":
            from app.edition import new_schedule

            return new_schedule.effect(self, step)
        moved: dict = {}
        for account, value in self.priced(step).lines:
            name = self.name(account) if account is not None else "An account that is not in the books"
            # an asset or a cost goes up with a debit, everything else with a credit
            up = account is None or AccountType(account.account_type) in (AccountType.ASSET, AccountType.EXPENSE, AccountType.COGS)
            key = (getattr(account, "id", None), name)
            moved[key] = moved.get(key, ZERO) + (value if up else -value)
        out = [f"{name} {'up' if v > 0 else 'down'} {money_text(abs(v))}" for (_, name), v in moved.items() if v]
        if kind == "invoice" and (words := [str(w) for w in self.for_the_customer(body) if w]):
            out.append(f"Your customer reads: {'; '.join(words)}")
        if kind == "void":
            record = self.target(step)
            what = self.called(record) + (f" of {day(record.date)}" if record is not None else "")
            out.insert(0, f"Cancels {'the ' if not isinstance(record, (Invoice, Bill)) and record is not None else ''}{what}")
        return out

    @staticmethod
    def for_the_customer(body) -> list:
        """Every free text of an invoice that is printed on it."""
        texts = [ln.get("description") for name, _, ln in lines_of(body) if name == "lines"]
        return texts + [v for k, v in body.items() if k in _PRINTED]

    def email_to(self, step) -> tuple[str, list]:
        """(the address, the copies) the email goes to: what was sent with it,
        else what upstream looks up when it sends."""
        from app.services.contacts import send_addresses
        from app.services.email_service import parse_addresses

        body, invoice = step["body"] or {}, self.target(step)
        to, copies = send_addresses(self.db, self.party_of(invoice), "invoice")
        to = (body.get("recipient") or "").strip() or to
        copies = parse_addresses(body.get("cc"))[0] if "cc" in body else [c for c in copies if c.lower() != to.lower()]
        return to, copies

    def notes(self, step) -> list:
        kind, body = self.kind(step), step["body"] or {}
        if kind != "invoice_email":
            return self.priced(step).notes
        out = ["An email cannot be taken back."]
        to = self.email_to(step)[0]
        if to and not (body.get("recipient") or "").strip():
            out.append(f"No address was given, so it goes to {to}, the address you have on file.")
        return out

    def rows(self, step) -> list:
        out, target = [], self.target(step)
        if isinstance(target, RecurringInvoice):
            from app.services.recurring_service import frequency_label

            out.append(("Schedule", f"{self.party_name(self.party(step))}, {frequency_label(target.frequency).lower()}"))
            for n, ln in enumerate(target.lines, 1):
                what = ln.description or getattr(self.get(Item, ln.item_id), "name", None) or "No description"
                out.append((f"Line {n}", f"{what}, {Decimal(str(ln.quantity)).normalize():f} x {price_text(ln.rate)}"))
            if target.tax_rate:
                out.append(("Tax rate", percent(target.tax_rate)))
        elif self.kind(step) in ("void", "invoice_email", "invoice_mark_sent"):
            called = self.called(target)
            parts = [called[0].upper() + called[1:], self.party_name(self.party(step))]
            if target is not None:
                parts += [target.date and day(target.date), money_text(self.total_of(target))]
            out.append(("Which one", ", ".join(p for p in parts if p)))
        asked = [(k, {"true": True, "false": False}.get(v, v)) for k, v in step["query"] or []]
        for k, v in [*asked, *(step["body"] or {}).items()]:
            if k in _LISTS and isinstance(v, list):
                for n, line in enumerate(v, 1):
                    if isinstance(line, dict):
                        out += [(f"Line {n}, {label(a).lower()}", self.shown(a, b)) for a, b in line.items()]
            elif k == "pending_attachments":
                out.append(("Files attached", str(len(v or []))))
            else:
                out.append((label(k, self.kind(step)), self.shown(k, v)))
        return out

    # -- what can be changed

    def question(self, step) -> tuple | None:
        """(the answer's key, what the app asks, the names alike) where
        upstream asks a person before it goes on. An AI's answer is taken out
        at the gate, so an answer that is there is a person's own."""
        n = step["position"]
        if n not in self._asked:
            self._asked[n] = self._question(step)
        return self._asked[n]

    def _question(self, step) -> tuple | None:
        from app.services.check_numbers import refuse_duplicate
        from app.services.duplicate_detection import find_duplicates
        from app.services.sub_customers import likely_duplicates

        kind, body = self.kind(step), step["body"] or {}
        if kind in ("vendor", "customer"):
            name = str(body.get("name") or "")
            if kind == "vendor":
                alike = find_duplicates(name, self.db.query(Vendor.id, Vendor.name).filter(Vendor.is_active.is_(True)))
            else:
                alike = likely_duplicates(self.db, name, self.id(body.get("parent_customer_id")))
            if alike:
                return "query.force", f"You already have a {kind} called {alike[0]['name']}.", alike
        elif kind == "invoice":
            asked = self.over_limit(self.get(Customer, body.get("customer_id")), self.money(step).amount)
            if asked:
                return "body.allow_over_credit_limit", asked, []
        elif kind in ("expense", "bill_payment"):
            data = self.parsed(step)
            source = self.get(Account, data.paid_from_account_id) if kind == "expense" else self.pays_from(data)
            if source is not None and source.id:
                try:
                    refuse_duplicate(self.db, source.id, data.reference if kind == "expense" else data.check_number)
                except HTTPException as exc:
                    return "query.allow_duplicate_check_number", trouble(exc), []
        return None

    def over_limit(self, customer, amount) -> str | None:
        from app.routes.invoices.helpers import confirm_credit_limit

        if customer is None or not customer.id:
            return None
        try:
            confirm_credit_limit(self.db, customer, amount, False)
        except HTTPException as exc:
            return trouble(exc)
        return None

    def answered(self, step, key: str) -> bool:
        where, _, name = key.partition(".")
        given = dict(map(tuple, step["query"] or [])).get(name) if where == "query" else (step["body"] or {}).get(name)
        return str(given).lower() == "true"

    def fields(self, step) -> list:
        kind, body, n = self.kind(step), step["body"] or {}, step["position"]
        out = []

        def add(path, key, type_, required, holder, line=None):
            value = holder.get(key)
            if isinstance(value, str) and "$" in value and _REF_IN.fullmatch(value):
                return  # what an earlier step makes is not a choice
            if type_ == "percent":
                type_, value = "text", None if value is None else percent(value)
            text = f"Line {line}, {label(key).lower()}" if line else label(key, kind)
            choices = {"choices": [[k, v.capitalize()] for k, v in OFTEN.items()]} if type_ == "often" else {}
            out.append({"key": f"{n}.body.{path}{key}", "label": text, "type": type_, "value": value, "required": bool(required), **choices})

        if kind == "recurring":  # the date it carries now, unless it was sent where a change does not reach it
            if "dated" in dict(map(tuple, step["query"] or [])):
                return out
            body = {"dated": on.isoformat() if (on := self.dated(step)) else None}
        for key, type_, required in _FIELDS.get(kind, ()):
            if kind == "expense" and "lines" in body and key in ("expense_account_id", "amount") and key not in body:
                continue  # split: each line has its own
            add("", key, type_, required, body)
        for name, i, line in lines_of(body):
            # a bill line is an amount, or a quantity at a rate
            counted = line.get("quantity") is not None or line.get("rate") is not None
            for key, type_, required in _LINE_FIELDS.get(kind, ()):
                if kind != "bill" or key in line or key not in (("amount",) if counted else ("quantity", "rate")):
                    add(f"{name}.{i}.", key, type_, required, line, i + 1)
        try:
            asked = self.question(step)
        except Exception as exc:
            if trouble(exc) is None:
                raise
            asked = None
        if asked:
            out.append({"key": f"{n}.{asked[0]}", "label": label(asked[0].split(".")[1]), "type": "yesno", "value": self.answered(step, asked[0]), "required": False})
        return out


# -- the card ------------------------------------------------------------------


def describe(steps) -> dict:
    db = database.SessionLocal()
    try:
        return _card(Books(db, steps))
    finally:
        db.close()


def _card(books: Books) -> dict:
    steps, main = books.left, books.main
    title, dated = books.title(main), books.dated(main)
    if len(books.entries) > 1:  # none of them behind another's name
        title = f"{len(books.entries)} entries: " + "; ".join(books.title(s).replace(": ", " ", 1) for s in books.entries)
    several = len(books.steps) > 1
    nouns = Counter(books.kind(s) for s in books.steps)
    lines, rows, fields, notes = [], [], [], []
    for s in books.steps:
        if s not in steps:
            notes.append(f"{DONE_ALREADY}{books.title(s)}.")
    for s in steps:
        kind = books.kind(s)
        # several steps have a "Date" each: say whose
        whose = (_NOUNS[kind] + (f" {s['position']}" if nouns[kind] > 1 else "") + ": ") if several else ""
        rows += [{"label": whose + (k.lower() if whose else k), "value": v} for k, v in books.rows(s)]
        fields += [{**f, "label": whose + (f["label"].lower() if whose else f["label"])} for f in books.fields(s)]
        lines += books.effect(s)
        notes += books.notes(s)
    card = {
        "title": title,
        "party": books.party_name(books.party(main)),
        "date": dated.isoformat() if dated else None,
        "amount": books.amount(),
        "lines": lines,
        "rows": rows,
        "fields": fields,
        "notes": list(dict.fromkeys(map(one_stop, notes))),
    }
    if several:
        card["steps"] = [{"position": s["position"], "title": books.title(s)} for s in books.steps]
    return card


def with_fields(steps, fields: dict) -> list:
    """The steps with a person's values in place. Only what the card offers."""
    offered = {f["key"]: f for f in describe(steps)["fields"]}
    out = copy.deepcopy(list(steps))
    at = {s.get("position") or n: s for n, s in enumerate(out, 1)}
    for key, value in fields.items():
        if key not in offered:
            raise BadField(f"{key} is not something that can be changed here.")
        spec = offered[key]
        value = _taken(spec, key, value)
        position, where, *path = key.split(".")
        step = at[int(position)]
        if where == "query":
            step["query"] = [q for q in step["query"] or [] if q[0] != path[0]] + ([[path[0], "true"]] if value else [])
            continue
        if step["body"] is None:
            step["body"] = {}
        holder = step["body"]
        for part in path[:-1]:
            holder = holder[int(part)] if isinstance(holder, list) else holder[part]
        if value is None:
            holder.pop(path[-1], None)  # left empty: the app's own default
        else:
            holder[path[-1]] = value
    return out


def with_new_vendors_category(steps: list) -> list:
    """The usual category of a vendor who is added here is the category of
    what they are added for, when nothing says another one."""
    usual = {f"${n}.id": s["body"].get("default_expense_account_id") for n, s in enumerate(steps, 1) if s["template"] == "/api/vendors" and s["body"]}
    out = []
    for s in steps:
        body, account = s["body"], usual.get((s["body"] or {}).get("vendor_id")) if s.get("state") != "applied" else None
        lines = (body or {}).get("lines")
        if account and s["template"] == "/api/expenses" and not lines and not body.get("expense_account_id"):
            s = {**s, "body": {**body, "expense_account_id": account}}
        elif account and s["template"] in ("/api/bills", "/api/vendor-credits") and isinstance(lines, list):
            own = ("account_id", "item_id", "cost_code_id")
            s = {**s, "body": {**body, "lines": [{**ln, "account_id": account} if isinstance(ln, dict) and not any(ln.get(k) for k in own) else ln for ln in lines]}}
        out.append(s)
    return out


def _taken(spec: dict, key: str, value):
    """`value` as the request takes it, or BadField in a sentence."""
    name, type_ = spec["label"], spec["type"]
    if isinstance(value, str):
        value = value.strip()
    if value is None or value == "":
        if spec["required"]:
            raise BadField(f"{name} cannot be left empty.")
        return None
    if type_ == "yesno":
        if str(value).lower() not in ("true", "false"):
            raise BadField(f"{name} is yes or no.")
        return str(value).lower() == "true"
    if isinstance(value, (bool, dict, list)):
        raise BadField(f"{name} cannot be that.")
    if type_ in ("account", "vendor", "customer", "item"):
        if not str(value).isdigit():
            raise BadField(f"Choose the {type_} from the list.")
        return int(value)
    if type_ == "often" and value not in OFTEN:
        raise BadField("Choose how often from the list.")
    if type_ == "date":
        try:
            return date.fromisoformat(str(value)).isoformat()
        except ValueError:
            raise BadField(f"{name} is not a date.") from None
    if type_ == "money" or key.endswith((".quantity", ".tax_rate")):
        try:
            number = Decimal(str(value).replace("$", "").replace(",", "").rstrip("%").strip())
        except InvalidOperation:
            number = Decimal("NaN")
        if not number.is_finite():
            raise BadField(f"{name} is not a number.")
        return f"{number / 100 if key.endswith('.tax_rate') else number:f}"
    return str(value)
