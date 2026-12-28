"""What an AI connection may propose, and what it may not read.

A write that is not in PROPOSABLE is refused, so a route that comes with an
upstream update stays closed to AI until someone has looked at it. The keys
are upstream's own route templates with the parameter names left out.
"""

import re
from dataclasses import dataclass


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
    ("POST", "/api/invoices"): Rule("invoice", "batch", "invoices", ("POST", "/api/invoices/{id}/void")),
    ("POST", "/api/vendors"): Rule("vendor", "single", "vendors", ("DELETE", "/api/vendors/{id}")),
    ("POST", "/api/customers"): Rule("customer", "single", "customers", ("DELETE", "/api/customers/{id}")),
    ("POST", "/api/items"): Rule("item", "single", "items", ("DELETE", "/api/items/{id}")),
    ("POST", "/api/journal"): Rule("journal", "password", "transactions", ("POST", "/api/journal/{id}/void")),
    ("POST", "/api/payments"): Rule("payment", "password", "payments", ("POST", "/api/payments/{id}/void")),
    ("POST", "/api/bill-payments"): Rule("bill_payment", "password", "bill_payments", ("POST", "/api/bill-payments/{id}/void")),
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

# Reads refused to an AI whatever its role and grants. By template: a prefix
# (it and everything under it), or an ending.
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
    if template.endswith(NOT_READ_ENDING):
        return False
    return not any(template == p or template.startswith(p + "/") for p in NOT_READ_UNDER)
