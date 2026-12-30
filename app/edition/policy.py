"""What an AI connection may propose, and what it may not read.

A write that is not in PROPOSABLE is refused, and so is a read that is not in
reads.LOOKED_AT: a route that comes with an upstream update stays closed to AI
until someone has looked at it. The keys are upstream's own route templates
with the parameter names left out.

Looked at in 2.34.0 and left out of PROPOSABLE on purpose: refunds to customers
and returned checks (money leaves the bank, and the bank's own paper is the proof), posting
or deleting a draft (an item in the Inbox is the draft), everything of Stripe
and LedgerSync (another company's service), leases, cost categories, brokerages,
timesheets, automatic emails, the sandbox, and the notice on Books Check.
"""

import re
from dataclasses import dataclass

from app.edition.reads import LOOKED_AT


@dataclass(frozen=True)
class Rule:
    kind: str
    # batch: can be approved together with others. single: one at a time.
    # password: one at a time, and the person's password is asked.
    tier: str
    makes: str | None = None  # the table of the record it makes
    undo: tuple | None = None  # (method, path) that takes it back, "{id}" the record
    alone: bool = False  # the app's no to this step does not stop the steps after it


PROPOSABLE = {
    ("POST", "/api/expenses"): Rule("expense", "batch", "transactions", ("POST", "/api/expenses/{id}/void")),
    ("POST", "/api/bills"): Rule("bill", "batch", "bills", ("POST", "/api/bills/{id}/void")),
    ("POST", "/api/vendor-credits"): Rule("vendor_credit", "batch", "vendor_credits", ("POST", "/api/vendor-credits/{id}/void")),
    # money a shop gave back: checks.py refuses every other entry of the register
    ("POST", "/api/banking/transactions"): Rule("money_back", "single", "transactions", ("POST", "/api/banking/entries/{id}/void")),
    ("POST", "/api/invoices"): Rule("invoice", "batch", "invoices", ("POST", "/api/invoices/{id}/void")),
    ("POST", "/api/vendors"): Rule("vendor", "single", "vendors", ("DELETE", "/api/vendors/{id}")),
    ("POST", "/api/customers"): Rule("customer", "single", "customers", ("DELETE", "/api/customers/{id}")),
    ("POST", "/api/items"): Rule("item", "single", "items", ("DELETE", "/api/items/{id}")),
    ("POST", "/api/journal"): Rule("journal", "password", "transactions", ("POST", "/api/journal/{id}/void")),
    ("POST", "/api/payments"): Rule("payment", "password", "payments", ("POST", "/api/payments/{id}/void")),
    ("POST", "/api/bill-payments"): Rule("bill_payment", "password", "bill_payments", ("POST", "/api/bill-payments/{id}/void")),
    # sets up a recurring invoice, which then asks each time (new_schedule.py)
    ("POST", "/api/recurring"): Rule("schedule", "single", "recurring_invoices", ("DELETE", "/api/recurring/{id}")),
    ("POST", "/api/recurring/{}/generate"): Rule("recurring", "batch", "invoices", ("POST", "/api/invoices/{id}/void")),
    ("POST", "/api/invoices/{}/email"): Rule("invoice_email", "single"),
    ("POST", "/api/invoices/{}/send"): Rule("invoice_mark_sent", "batch"),
    ("POST", "/api/invoices/{}/void"): Rule("void", "password"),
    ("POST", "/api/bills/{}/void"): Rule("void", "password"),
    ("POST", "/api/expenses/{}/void"): Rule("void", "password"),
    ("POST", "/api/journal/{}/void"): Rule("void", "password"),
    ("POST", "/api/payments/{}/void"): Rule("void", "password"),
    ("POST", "/api/bill-payments/{}/void"): Rule("void", "password"),
}
# The steps of a bank statement (statements.py). The app itself makes them,
# from a paper a person dropped: they are no part of PROPOSABLE, and so not an
# AI connection's to send.
OF_A_STATEMENT = {
    ("POST", "/api/bank-import/import-csv/{}"): Rule("statement", "single"),
    ("POST", "/api/banking/transactions/{}/restore"): Rule("statement_line", "single", alone=True),
    ("POST", "/api/banking/transactions/{}/match"): Rule("statement_line", "single", alone=True),
    ("POST", "/api/banking/transactions/{}/unmatch"): Rule("statement_line", "single", alone=True),
    ("POST", "/api/banking/transactions/{}/add"): Rule("statement_line", "single", alone=True),
}
_STRICTER = ("batch", "single", "password")

# Questions the app asks a person ("this looks like a vendor you have"): the
# answer is the approver's, so an AI's is taken out of what it sends.
ANSWERS_IN_QUERY = {"force", "allow_duplicate_check_number"}
ANSWERS_IN_BODY = {
    "allow_over_credit_limit",
    "allow_zero_total",
    "allow_discount_override",
    "allow_overdraw",
    "coi_override",
    "bank_feed_rule",
}

# Fields an item cannot have, and what the assistant is told instead.
NOT_IN_AN_ITEM = {
    "status": (
        ("open",),
        "An item in the Inbox is not in the books until a person says yes, so it needs no draft. Leave status out.",
    ),
    "ledger_applications": (
        (),
        "The Inbox cannot check money that is applied to a journal entry. The person can do that on the payment's own page. Leave ledger_applications out.",
    ),
}

# Reads refused to an AI whatever its role and grants. By template: a prefix
# (it, and what goes on from it with "/" or "-"), or an ending.
NOT_READ_UNDER = (
    "/api/backups",
    "/api/tax-forms",
    "/api/payroll",
    "/api/union",
    "/api/benefits",
    "/api/deductions",
    "/api/onboarding",
    "/api/document-audits",
    "/api/audit",
    "/api/collections/reminders/due",  # these two mark a stuck email to go again
    "/api/collections/statements/due",
    "/api/attachments/download",
    "/api/ocr",
    "/api/edition/statements",  # a bank's own paper, line by line
    "/api/csv/export",
    "/api/iif/export",
    "/api/reports/accountants-package",
    "/api/users",
    "/api/tokens",
    "/api/edition/documents",
    "/api/edition/folder",
    "/api/edition/tax",  # payroll figures and tax numbers
    "/api/edition/reminders",
    "/api/edition/month",
    "/api/brokerage",  # what each agent earns, and other people's money in trust
    "/api/reports/brokerage",
    "/api/time-entries/weekly",  # the employees' own timesheets
    "/api/time-entries/hours-report",
    "/api/ledgersync",  # names and balances at the bank, its statements and checks
    "/api/stripe-invoicing",  # the address of Stripe's page is the way to pay
    "/api/payments/payment-link",
    "/api/csv/templates",  # a file with nothing in it
)
# but for these two: the list is cut down for it, and a page comes with its
# bank and tax numbers covered (document_routes.py)
_READ_AFTER_ALL = {"/api/edition/documents", "/api/edition/documents/{}/pages/{}"}
NOT_READ_ENDING = ("/pdf", "/csv", "/print", "/print-preview", ".csv", ".pdf")


def bare(template: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", template)


def rule(method: str, template: str | None) -> Rule | None:
    return PROPOSABLE.get((method, bare(template))) if template else None


def of_step(method: str, template: str) -> Rule | None:
    """The rule of a step that is in the Inbox already."""
    return rule(method, template) or OF_A_STATEMENT.get((method, bare(template)))


def strictest(rules: list[Rule]) -> str:
    return max((r.tier for r in rules), key=_STRICTER.index)


def may_read(template: str | None) -> bool:
    if template is None:
        return True  # no such route: the app says so
    if bare(template) in _READ_AFTER_ALL:
        return True
    if refused(template):
        return False
    # what is not the API answers in pages, which masking.py refuses
    return not template.startswith("/api/") or bare(template) in LOOKED_AT


def refused(template: str) -> bool:
    """Whether it is one of those above."""
    return template.endswith(NOT_READ_ENDING) or any(
        template.startswith(p) and template[len(p):][:1] in ("", "/", "-") for p in NOT_READ_UNDER
    )
