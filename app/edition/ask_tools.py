"""What the question box's AI may look up: reading only.

Nine are upstream's (app/services/ai_tools.py), with what their answers leave
out put in. Two of upstream's are not offered because ours say more: the
totals of get_pl_summary and get_balance_sheet are the reports' since 2.34.0,
and ours name the accounts too. Five are not, because in a sample company their
figures were not the reports' (tests/edition/test_ask_tools.py):

    get_sales_by_customer     counts void invoices and the sales tax, leaves out
                              credit memos, adds euros to dollars
    get_tax_summary           expenses from bills alone, tax on credit memos left in
    get_expenses_by_category  not on the company's report basis: on cash it
                              contradicts the Profit & Loss
    get_aging_report          "30" is what is 1 to 30 days late, and no names
    get_current_date          its time is London's: tomorrow, on an American evening

In their place are the app's own reports, asked for by the function each
report's page asks.
"""

import functools
import json
import logging
import re
from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cash_reading, database
from app.edition import masking, names
from app.services import ai_tools

log = logging.getLogger("praxeumbooks.edition")

ROWS = 200
CHARACTERS = 24_000
TEXT = 300  # of one description
# An amount in another currency goes to the model as text, "EUR 10.00", or it
# says "$10.00". Only under these names: a description is somebody else's words.
_AMOUNTS = ("total", "balance_due", "amount", "balance", "rate")
_FOREIGN = re.compile(r"-?([A-Z]{3}) ((?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2,4})")
MOST = 5000  # rows read for a total

KEPT = {
    "search_invoices": "Invoices: number, customer, date, due date, total (sales tax included), what is still owed, status (open and sent: nothing is paid yet; draft: saved, but not in the books, so nothing is owed on it), and totals of all that match, without the void ones and the drafts.",
    "search_bills": "Bills from vendors: number, date, due date, total, what is still owed, status, and totals of all that match. What was paid straight from the bank or a card is not here: see search_transactions.",
    "search_payments": "Payments received from customers, with totals of all that match.",
    "search_bill_payments": "Payments made on vendors' bills, with totals of all that match.",
    "search_transactions": "Every entry in the books whose description or reference has a text in it (a payee's name is in the description), with its amount, and totals for each kind of entry. An invoice's entry names its number and customer, not what was sold: a product's name finds only what the stock sold had cost (cost_of_goods_sold), never the sales. A bill and the payment of that bill are two entries: do not add them together.",
    "list_customers": "Customers, with what each owes now. Below zero: they have a credit.",
    "list_vendors": "Vendors, with what is owed to each now. Below zero: a credit with them.",
    "list_accounts": "The accounts, with the balance of those that have one (cards, loans, equity). For what is in the bank use balance_sheet, for income and expenses profit_and_loss.",
    "get_account_balance": "One account's balance, by its account_id from list_accounts.",
}
_PERIOD = {
    "start_date": {"type": "string", "description": "First day (YYYY-MM-DD). Left out: the start of this fiscal year."},
    "end_date": {"type": "string", "description": "Last day (YYYY-MM-DD). Left out: today."},
}
_DAY = {"date": {"type": "string", "description": "The day (YYYY-MM-DD). Left out: today."}}
# {upstream's tool: (the model, its amounts, what is not counted)}
_DOCUMENTS = {
    "search_invoices": ("invoices.Invoice", ("total", "balance_due"), ("void", "draft")),
    "search_bills": ("bills.Bill", ("total", "balance_due"), ("void", "draft")),
    "search_payments": ("payments.Payment", ("amount",), ("void",)),
    "search_bill_payments": ("bills.BillPayment", ("amount",), ("void",)),
}
# what an earlier look-up is called on the page
WORDS = {
    "search_invoices": "Invoices",
    "search_bills": "Bills",
    "search_payments": "Payments received",
    "search_bill_payments": "Bill payments",
    "search_transactions": "Entries in the books",
    "list_customers": "Customers",
    "list_vendors": "Vendors",
    "list_accounts": "Accounts",
    "get_account_balance": "Account balance",
    "profit_and_loss": "Profit & Loss",
    "balance_sheet": "Balance Sheet",
    "sales_by_customer": "Income by Customer",
    "sales_tax": "Sales Tax",
    "who_owes": "Who owes",
}


# -- the app's reports ---------------------------------------------------------


def _period(db, start_date=None, end_date=None) -> tuple[date, date]:
    from app.services.fiscal_year import fiscal_year_start

    end = _day(end_date) if end_date else date.today()
    start = _day(start_date) if start_date else fiscal_year_start(db, end)
    if start > end:
        raise BadRequest("start_date is after end_date.")
    return start, end


def _lines(rows: list) -> list:
    return [{"account": r["account_label"], "amount": r["amount"]} for r in rows]


def profit_and_loss(db, start_date=None, end_date=None) -> dict:
    from app.routes.reports.financial import profit_loss

    start, end = _period(db, start_date, end_date)
    found = profit_loss(start, end, db)
    out = {k: found[k] for k in ("start_date", "end_date", "basis")}
    for part in ("income", "cogs", "expenses", "other_income", "other_expense"):
        if found[part]:
            out[part] = _lines(found[part])
    totals = ("total_income", "total_cogs", "gross_profit", "total_expenses", "total_other_income", "total_other_expense", "net_income")
    return {**out, **{k: found[k] for k in totals}}


def balance_sheet(db, date=None) -> dict:
    from app.routes.reports import financial

    found = financial.balance_sheet(_day(date) if date else _today(), db)
    out = {k: found[k] for k in ("as_of_date", "basis")}
    for part in ("assets", "liabilities", "equity"):
        out[part] = [r for r in _lines(found[part]) if r["amount"]]
        out[f"total_{part}"] = found[f"total_{part}"]
    return out


def sales_by_customer(db, start_date=None, end_date=None) -> dict:
    from app.routes.reports.receivables import income_by_customer_report

    found = income_by_customer_report(db, *_period(db, start_date, end_date))
    return {
        **{k: found[k] for k in ("start_date", "end_date", "basis")},
        "customers": [
            {"customer": r["customer_name"], "sales_before_tax": r["total_sales"], "sales_tax": r["total_tax"], "paid": r["total_paid"]}
            for r in found["items"]
        ],
        "total_sales_before_tax": found["total_sales"],
        "total_sales_tax": found["total_tax"],
        "total_paid": found["total_paid"],
    }


def sales_tax(db, start_date=None, end_date=None) -> dict:
    from app.routes.reports.payables_tax import sales_tax_report

    found = sales_tax_report(*_period(db, start_date, end_date), None, db)
    today = _today()
    owed_today = (sales_tax_report(today, today, None, db).get("ledger") or {}).get("balance")
    keep = ("start_date", "end_date", "basis", "total_sales", "total_taxable", "tax_on_sales", "tax_credited", "total_tax")
    ledger = found.get("ledger") or {}
    return {
        **{k: found[k] for k in keep if k in found},
        "paid_to_the_state_in_the_period": ledger.get("payments"),
        "owed_to_the_state_in_all_on_the_end_date": ledger.get("balance"),
        "owed_to_the_state_today": owed_today,
    }


def who_owes(db, who, day=None) -> dict:
    from app.routes.reports.payables_tax import ap_aging_report
    from app.routes.reports.receivables import ar_aging_report

    today = day or _today()
    found = (ar_aging_report if who == "customers" else ap_aging_report)(db, today)

    def row(r):
        return {
            "not_yet_due": r["current"], "late_1_to_30_days": r["over_30"], "late_31_to_60_days": r["over_60"],
            "late_over_60_days": r["over_90"], "total": r["total"],
        }  # fmt: skip

    name = "customer_name" if who == "customers" else "vendor_name"
    return {
        "as_of_date": today.isoformat(),
        "owed_by_customers" if who == "customers" else "owed_to_vendors": [
            {"name": r[name], **row(r)} for r in sorted(found["items"], key=lambda r: -r["total"])
        ],
        "totals": row(found["totals"]),
        "note": "Credits not used yet are taken off not_yet_due.",
    }


def _today() -> date:
    return date.today()


OWN = {
    "profit_and_loss": (profit_and_loss, "The Profit & Loss report for a period: income, costs and expenses by account (category), and the net income (the profit). For what was earned or spent, in all or on one category.", _PERIOD, []),
    "balance_sheet": (balance_sheet, "The Balance Sheet report on a day: what the business has (bank accounts too), what it owes, and the owner's equity.", _DAY, []),
    "sales_by_customer": (sales_by_customer, "Sales to each customer in a period, the largest first, after credit memos and before sales tax.", _PERIOD, []),
    "sales_tax": (sales_tax, "Sales tax charged in a period; what was owed to the state in all, earlier periods included, on its last day; and what is owed today.", _PERIOD, []),
    "who_owes": (who_owes, "Who owes the business money now, or whom it owes, by name and by how late, the largest first.", {"who": {"type": "string", "enum": ["customers", "vendors"], "description": "customers: who owes us. vendors: whom we owe."}}, ["who"]),
}  # fmt: skip


# -- for preparing entries: only for those who decide in the Inbox -------------

AHEAD = 62  # days a recurring invoice can be prepared before it is due
LAST = 3


def earlier_entries(db, name) -> dict:
    """The last three entries that show how the person enters this: by whom
    it is for, else by its memo, else by its category."""
    from app.edition import paper
    from app.models.bills import Bill, BillStatus
    from app.models.invoices import Invoice, InvoiceStatus
    from app.models.transactions import Transaction, TransactionLine
    from app.services.currency import home_currency
    from app.services.voids import voided_transaction_ids

    def account(a):
        return names.shown_account(a)

    home = home_currency(db)
    vendor, customer, found, rows = names.find(db, "vendor", name), names.find(db, "customer", name), None, []
    T, spent = Transaction, sa.select(Transaction).where(Transaction.source_type.in_(("expense", "bank_entry", "cc_charge")))
    if vendor.id:
        found = vendor.name
        q = spent.where(sa.or_(sa.and_(T.source_type == "expense", T.source_id == vendor.id), T.vendor_id == vendor.id))
        for b in db.scalars(sa.select(Bill).where(Bill.vendor_id == vendor.id, Bill.status != BillStatus.VOID).order_by(Bill.date.desc(), Bill.id.desc()).limit(LAST)):
            row = _put_amounts({"kind": "bill", "date": b.date}, b, {"amount": b.total}, home)
            rows.append(row | {"number": b.bill_number, "category": ", ".join(dict.fromkeys(account(ln.account) for ln in b.lines if ln.account))})
    elif customer.id:
        found, q = customer.name, None
        for i in db.scalars(sa.select(Invoice).where(Invoice.customer_id == customer.id, Invoice.status.notin_((InvoiceStatus.VOID, InvoiceStatus.DRAFT))).order_by(Invoice.date.desc(), Invoice.id.desc()).limit(LAST)):
            lines = [_put_amounts({"item": ln.item.name if ln.item else None, "description": ln.description, "quantity": float(ln.quantity)}, i, {"rate": ln.rate}, home) for ln in i.lines[:10]]
            rows.append(_put_amounts({"kind": "invoice", "date": i.date}, i, {"amount": i.total}, home) | {"number": i.invoice_number, "lines": lines})
    else:
        q = spent.where(T.description.icontains(str(name), autoescape=True))
        if not db.scalar(q.limit(1)) and (kind := names.find(db, "account", name)).id:
            found, q = kind.name, spent.where(T.id.in_(sa.select(TransactionLine.transaction_id).where(TransactionLine.account_id == kind.id, TransactionLine.debit > 0)))
    entries = db.scalars(q.order_by(T.date.desc(), T.id.desc()).limit(20)).all() if q is not None else []
    void = voided_transaction_ids(db, [t.id for t in entries])
    for t in [t for t in entries if t.id not in void][:LAST]:
        spent_on = [ln for ln in t.lines if ln.debit > 0 and not ln.account.bank_kind]
        source = next((ln.account for ln in t.lines if ln.credit > 0 and ln.account.bank_kind), None)
        rows.append({
            "kind": "expense", "date": t.date, "payee": (t.description or "").removeprefix("Expense: "), "amount": float(sum(ln.debit for ln in spent_on)),
            "category": ", ".join(dict.fromkeys(account(ln.account) for ln in spent_on)), "paid_from": source and account(source),
        })
    rows = sorted(rows, key=lambda r: r["date"], reverse=True)[:LAST]
    out = {"of": found or name, "entries": [{**r, "date": r["date"].isoformat()} for r in rows]}
    if not rows and (others := vendor.others + customer.others):
        out["hint"] = f"Several could be meant: {', '.join(others[:names.MOST])}."
    if vendor.id and (usual := paper.category(db, _vendor(db, vendor.id), None, Decimal(0))):
        out["usual_category"] = account(_account(db, usual))
    return out


def _vendor(db, i):
    from app.models.contacts import Vendor

    return db.get(Vendor, i)


def _account(db, i):
    from app.models.accounts import Account

    return db.get(Account, i)


def items_and_prices(db, name=None) -> dict:
    from app.models.items import Item

    q = sa.select(Item).where(Item.is_active.isnot(False)).order_by(Item.name)
    if name:
        q = q.where(sa.or_(Item.name.icontains(name, autoescape=True), Item.description.icontains(name, autoescape=True), Item.code.icontains(name, autoescape=True)))
    rows = db.scalars(q.limit(ROWS + 1)).all()
    return {"items": [{"item": i.name, "price": float(i.rate or 0), "description": i.description} for i in rows], "note": "A price of 0: none is set, so the person has to give one."}


def recurring_due(db, through=None) -> dict:
    from app.edition import schedules

    rows = schedules.ahead(through_day(through))
    return {"through": through_day(through).isoformat(), "due": [
        {"customer": r["customer"], "date": r["occurrence"], "amount": float(r["amount"]), "how_often": r["frequency"], **({"not_prepared_because": r["why"]} if r["why"] else {})} for r in rows
    ]}  # fmt: skip


def _put_amounts(row: dict, record, amounts: dict, home: str) -> dict:
    """The row with these amounts of a record. In another currency each is a
    text with its currency, and stands in the company's own beside that."""
    from app.services.currency import to_home

    amounts = {k: Decimal(v or 0) for k, v in amounts.items()}
    foreign, out = record.currency and record.currency != home, {}
    for key, value in (row | amounts).items():
        if key not in amounts or not foreign:
            out[key] = float(value) if key in amounts else value
            continue
        places = max(2, -value.normalize().as_tuple().exponent)  # a price can have four
        out[key] = f"{'-' if value < 0 else ''}{record.currency} {abs(value):,.{places}f}"
        if key != "rate":  # what a line comes to is in the entry's amount
            out[f"{key}_in_{home}"] = float(to_home(value, record.exchange_rate or 1))
    return out


def in_another_currency(key: str, value) -> tuple[str, Decimal] | None:
    """("EUR", 10) of an amount as _put_amounts and the reminders write it."""
    found = _FOREIGN.fullmatch(value) if key in _AMOUNTS and isinstance(value, str) else None
    return found and (found[1], Decimal(found[2].replace(",", "")))


def through_day(through) -> date:
    today = _today()
    until = _day(through, "through") if through else today
    if until > today + timedelta(days=AHEAD):
        raise BadRequest(f"through can be at most {AHEAD} days from today: {(today + timedelta(days=AHEAD)).isoformat()}.")
    return max(until, today)


def waiting_in_inbox(db, text=None, start_date=None, end_date=None) -> dict:
    """What waits for the person's yes, and the papers without an entry yet."""
    from app.edition import documents, proposals, store

    rows = []
    for item in proposals.listed(store.OPEN, 500):
        if item["kind"] == "statement":  # a bank statement is for the person alone
            continue
        card = item["card"]
        category = next((r["value"] for r in card.get("rows") or [] if re.search(r"(?i)\b(category|account)$", r["label"]) and "paid" not in r["label"].lower()), None)
        rows.append({"code": item["ref"], "title": card.get("title"), "date": card.get("date"), "amount": item["amount"] and float(item["amount"]), "category": category, "why_it_waits": item["reason"] or "Ready for a yes"})
    for d in documents.for_assistants():
        if d["item"] is None:
            rows.append({"code": d["ref"], "title": f"Paper: {d['vendor'] or d['name']}", "date": d["date"], "amount": d["amount"] and float(d["amount"]), "why_it_waits": d["why"] or "It is being read"})
    words = names.words_of(text)
    rows = [r for r in rows if all(any(w in part for part in names.words_of(f"{r['title']} {r.get('category')} {r['amount']} {r['code']}")) for w in words)]
    rows = [r for r in rows if (not start_date or (r["date"] or "") >= start_date) and (not end_date or r["date"] and r["date"] <= end_date)]
    return {"waiting": [{k: v for k, v in r.items() if v is not None} for r in rows], "count": len(rows)}


def late_customers(db) -> dict:
    from app.edition import reminders

    said = reminders.summary(db)
    for row in said["customers"] + said.get("late_without_a_reminder", []) + [o for c in said["customers"] for o in c.get("also_open", ())]:
        try:
            row["balance"] = float(str(row["balance"]).lstrip("$").replace(",", ""))
        except ValueError:
            pass  # in another currency: as it is written
    return said


_NAME = {"name": {"type": "string", "description": "A name, or a part of it."}}
PREPARING = {
    "earlier_entries": (earlier_entries, "Earlier entries", "The last 3 entries for a vendor, customer, memo or category: date, amount, category, the account that paid, an invoice's lines. Look here before you prepare something like it.", {"name": {"type": "string", "description": "The vendor, customer, a word of the memo, or the category."}}, ["name"]),
    "items_and_prices": (items_and_prices, "Items and prices", "The products and services with their prices.", _NAME, []),
    "recurring_due": (recurring_due, "Recurring invoices", "The recurring invoices that are due, or will be by a day.", {"through": {"type": "string", "description": f"The last day (YYYY-MM-DD), at most {AHEAD} days ahead. Left out: today."}}, []),
    "waiting_in_inbox": (waiting_in_inbox, "What waits in the Inbox", "What waits in the Inbox for the person's yes, and papers (receipts, bills) without an entry yet. Each has a code.", {"text": {"type": "string", "description": "A word of the title, a category or an amount."}, "start_date": {"type": "string", "description": "First day (YYYY-MM-DD)."}, "end_date": {"type": "string", "description": "Last day (YYYY-MM-DD)."}}, []),
    "late_customers": (late_customers, "Customers who are late", "The payment reminders written for customers who are late, and who is late without one and why. A reminder waits in the Inbox for the person: you cannot send one. When its answer has no customers but a reason, who_owes says who is late.", {}, []),
}  # fmt: skip
# What an AI on the person's own computer is given: more would not leave it
# room to think (prepare.py says how much there is)
FEW = ("profit_and_loss", "who_owes", "search_invoices", "search_bills", "search_transactions", "earlier_entries", "items_and_prices", "recurring_due", "waiting_in_inbox", "late_customers")


def offered(may: bool = False, local: bool = False) -> dict:
    """The tools as call_with_tools takes them. `may`: also those for
    preparing entries. `local`: only the few that a small AI has room for."""
    out = {}
    for name, words in KEPT.items():
        if name not in ai_tools.TOOLS:
            continue
        shape = json.loads(json.dumps(ai_tools.TOOLS[name]["parameters"]))
        if "limit" in shape["properties"]:
            shape["properties"]["limit"]["description"] = f"Most rows to show, 1 to {ROWS}." + (" Totals count them all." if name.startswith("search_") else "")
        out[name] = {"name": name, "description": words, "parameters": shape}
    for name, (_, words, takes, needs) in OWN.items():
        out[name] = {"name": name, "description": words, "parameters": {"type": "object", "properties": takes, "required": needs}}
    for name, (_, _said, words, takes, needs) in PREPARING.items() if may else ():
        out[name] = {"name": name, "description": words, "parameters": {"type": "object", "properties": takes, "required": needs}}
    return {k: v for k, v in out.items() if k in FEW} if may and local else out


# -- one look-up ---------------------------------------------------------------


class BadRequest(ValueError):
    """What is wrong with a request, in words for the model."""


def look_up(name, given: dict, may: bool = False, local: bool = False, most: int = CHARACTERS) -> tuple[dict, str | None]:
    """(the answer for the model, the look-up in words or None). Never raises."""
    try:
        there = offered(may, local)
        tool = there.get(name)
        if tool is None:
            raise BadRequest(f"There is no tool named {str(name)[:60]}. There are: {', '.join(there)}.")
        args = check(tool["parameters"], given)
        with _reading() as db:
            own = OWN.get(name) or PREPARING.get(name)
            found = own[0](db, **args) if own else _upstreams(db, name, args)
        if "error" in found:
            return {"error": "This could not be looked up."}, None
        found = json.loads(json.dumps(found, default=str))
        return _fit(masking.hide(found), most), _words(name, args)
    except BadRequest as exc:
        return {"error": str(exc)}, None
    except Exception as exc:
        log.warning("The question box: %s failed (%s)", name, type(exc).__name__)
        return {"error": "This could not be looked up."}, None


@contextmanager
def _reading():
    """A session on which the database itself refuses every write: on one
    connection, held to the end, so that no one else gets it like that."""
    with database.SessionLocal() as own:
        bind = own.get_bind()  # it follows the company
    c = bind.connect() if isinstance(bind, sa.Engine) else bind
    lite = c.connection.dbapi_connection if c.dialect.name == "sqlite" else None
    c.info[_ONLY_READS] = True
    try:
        if lite is None:
            c.execution_options(postgresql_readonly=True)
        else:
            lite.execute("PRAGMA query_only=ON")
        with Session(bind=c, autoflush=False, join_transaction_mode="create_savepoint") as db:
            yield db
    finally:
        if lite is not None:
            lite.execute("PRAGMA query_only=OFF")
        c.info.pop(_ONLY_READS, None)
        if c is not bind:
            c.close()


_ONLY_READS = "edition_only_reads"


def install() -> None:
    """Upstream keeps a copy of the cash basis in a temporary table while a
    report is made, and a session that writes nothing cannot make one."""
    keep = cash_reading._kept
    if hasattr(keep, "__wrapped__"):
        return

    @functools.wraps(keep)
    def kept(conn, cursor):
        if not conn.info.get(_ONLY_READS):
            return keep(conn, cursor)
        if conn.dialect.name != "sqlite":
            return cash_reading.LEDGER  # worked out at each question, which is slower
        lite = cursor.connection
        lite.execute("PRAGMA query_only=OFF")  # for that table alone
        try:
            return keep(conn, cursor)
        finally:
            lite.execute("PRAGMA query_only=ON")

    cash_reading._kept = kept


def check(shape: dict, given: dict) -> dict:
    """The arguments as the tool takes them, or BadRequest."""
    known, out = shape["properties"], {}
    for key, value in given.items():
        if key not in known:
            raise BadRequest(f"There is no argument {str(key)[:60]}. This tool takes: {', '.join(known) or 'none'}.")
        if value is None or value == "":
            continue  # some models send every argument, filled in or not
        out[key] = _one(key, known[key], value)
    for key in shape.get("required") or []:
        if key not in out:
            raise BadRequest(f"{key} is needed.")
    if out.get("start_date", "") > out.get("end_date", "9"):
        raise BadRequest("start_date is after end_date.")
    return out


def _one(key: str, takes: dict, value):
    if takes["type"] == "integer":
        most = ROWS if key == "limit" else 2**63 - 1
        number = str(value)[:-2] if isinstance(value, float) and value.is_integer() else str(value)
        if isinstance(value, bool) or not (number.isascii() and number.isdigit()) or not 1 <= int(number[:20]) <= most:
            raise BadRequest(f"{key} is a whole number from 1 to {most}.")
        return int(number)
    if not isinstance(value, str):
        raise BadRequest(f"{key} is a text.")
    value = value.strip()
    if "enum" in takes and value not in takes["enum"]:
        raise BadRequest(f"{key} is one of: {', '.join(takes['enum'])}.")
    if key.endswith("date") or key == "through":
        return _day(value, key).isoformat()
    if len(value) > 100 or "\x00" in value:
        raise BadRequest(f"{key} is too long.")
    return value


def _day(value: str, key: str = "The date") -> date:
    try:
        found = date.fromisoformat(value) if len(value) == 10 else None
    except ValueError:
        found = None
    if found is None or not 1900 <= found.year <= 2200:
        raise BadRequest(f"{key} is written YYYY-MM-DD, such as 2026-01-31.")
    return found


def _words(name: str, args: dict) -> str:
    words = WORDS.get(name) or PREPARING[name][1]
    if who := args.get("who"):
        words = "What customers owe" if who == "customers" else "What is owed to vendors"
    about = next((args[k] for k in ("customer_name", "vendor_name", "name_filter", "description", "name", "text") if args.get(k)), None)
    if about:
        words += f', "{about[:60]}"'
    if status := args.get("status") or args.get("account_type"):
        words += f", {status}"
    start, end = args.get("start_date"), args.get("end_date") or args.get("date")
    if start or end:
        words += f", {start} to {end}" if start and end else f", from {start}" if start else f", to {end}"
    return words


# -- upstream's, with what they leave out --------------------------------------


def _upstreams(db, name: str, args: dict) -> dict:
    show = args.get("limit", 50)
    if "limit" in ai_tools.TOOLS[name]["parameters"]["properties"]:
        args = {**args, "limit": MOST + 1}  # all of them, for the totals
    found = ai_tools.call_tool(name, db, **args)
    if "error" in found:
        if name == "get_account_balance":
            raise BadRequest("There is no such account. Its account_id is in list_accounts.")
        return found
    rows = found.get("results", [found] if "balance" in found else [])
    if len(rows) > MOST:
        raise BadRequest(f"More than {MOST} match. Ask for a shorter period or one name.")
    asked = next((args[k] for k in ("customer_name", "vendor_name", "name_filter") if args.get(k)), None)
    if asked and not rows and (hint := _by_company(db, name, asked)):
        found["hint"] = hint
    if name in _DOCUMENTS:
        found.update(_documents(db, name, rows, asked))
    elif name == "search_transactions":
        found["totals_by_kind"] = _entries(db, rows)
    elif name in ("list_accounts", "get_account_balance"):
        for row in rows:
            if row["account_type"] in ("income", "expense", "cogs"):
                # since the books began: no one means that by "advertising"
                row["balance"] = None
                row["note"] = "Ask profit_and_loss for a period."
        found.setdefault("note", "All entries, also those dated after today, on the accrual basis. For a balance on a day use balance_sheet.")
    if name in _DOCUMENTS or name == "search_transactions":
        found["period"] = f"{args.get('start_date', 'the first entry')} to {args.get('end_date', 'the last entry')}"
    if len(rows) > show:
        found["results"] = rows[:show]
        found["left_out"] = len(rows) - show
    return found


def _by_company(db, name: str, asked: str) -> str | None:
    """Upstream looks at the name only, and many are known by their company."""
    from app.models.contacts import Customer, Vendor

    who = Customer if name in ("list_customers", "search_invoices", "search_payments") else Vendor
    if db.scalar(sa.select(who.id).where(who.name.icontains(asked, autoescape=True)).limit(1)):
        return None
    names = db.scalars(sa.select(who.name).where(who.company.icontains(asked, autoescape=True)).order_by(who.name).limit(5)).all()
    return f"No name matches, but a company does. Ask with this name: {', or '.join(names)}." if names else None


def _documents(db, name: str, rows: list, asked: str | None) -> dict:
    """Puts due date, currency and "void" on each row; the totals of the rest
    in the company's own currency, and of each name when several match."""
    from importlib import import_module

    from app.services.currency import home_currency, to_home

    where, amounts, not_counted = _DOCUMENTS[name]
    module, cls = where.split(".")
    model = getattr(import_module(f"app.models.{module}"), cls)
    records = {r.id: r for r in db.scalars(sa.select(model).where(model.id.in_([r["id"] for r in rows])))}
    home, by_name = home_currency(db), {}
    for row in rows:
        record = records[row["id"]]
        if getattr(record, "is_voided", False):
            row["status"] = "void"
        if getattr(record, "due_date", None):
            row["due_date"] = record.due_date.isoformat()
        if record.currency and record.currency != home:
            with_both = _put_amounts(row, record, {k: getattr(record, k) for k in amounts}, home)
            row.clear()
            row.update(with_both, currency=record.currency)
        own = by_name.setdefault(row.get("customer_name") or row.get("vendor_name"), dict.fromkeys(amounts, 0))
        if row.get("status") not in not_counted:
            for key in amounts:
                own[key] += to_home(getattr(record, key) or 0, record.exchange_rate or 1)

    def added(of) -> dict:
        return {k: float(sum(own[k] for own in of)) for k in amounts}

    out = {"totals": {**added(by_name.values()), "currency": home, "not_counted": " and ".join(not_counted)}}
    if asked is None or not by_name:
        return out
    exact = [own for who, own in by_name.items() if (who or "").strip().casefold() == asked.casefold()]
    if len(by_name) == 1:
        if not exact:  # "Ann" finds Joanna too
            out["totals"]["note"] = f"Of {next(iter(by_name))}, the only name found."
        return out
    if exact:
        out["totals"].update(added(exact), note=f"Of {asked} alone. Other names that have this in them are in totals_by_name.")
    else:
        out["totals"]["note"] = f"Of {len(by_name)} names together. Say which: totals_by_name has each one."
    out["totals_by_name"] = sorted(({"name": who, **added([own])} for who, own in by_name.items()), key=lambda r: -r[amounts[0]])
    return out


def _entries(db, rows: list) -> dict:
    """Puts its amount on each entry; the totals by kind, void ones left out."""
    from app.models.transactions import TransactionLine
    from app.services.inventory_service import RESIDUE_MARK
    from app.services.voids import voided_transaction_ids

    ids = [r["id"] for r in rows]
    line = TransactionLine
    amounts = dict(
        db.execute(
            sa.select(line.transaction_id, sa.func.sum(line.debit))
            .where(line.transaction_id.in_(ids))
            .group_by(line.transaction_id)
        ).all()
    )
    void, totals = voided_transaction_ids(db, ids), {}
    stock, void_stock = _stock_entries(db, ids)
    void |= void_stock
    for row in rows:
        if row["id"] in stock:
            row["source_type"] = stock[row["id"]]
        elif RESIDUE_MARK in (row["description"] or "") and not str(row["source_type"]).endswith("_void"):
            row["source_type"] = "stock_value_adjustment"
        amount = amounts.get(row["id"]) or 0
        kind = str(row["source_type"] or "journal")
        row["amount"] = float(amount)
        if row["id"] in void or kind.endswith("_void"):
            row["void"] = True
        else:
            totals[kind] = totals.get(kind, 0) + amount
    return {k: float(v) for k, v in totals.items()}


def _stock_entries(db, ids: list) -> tuple[dict, set]:
    """({entry: its kind}, the void ones). An invoice or credit memo of stock
    items posts a second entry under the same source, with what they had cost."""
    from app.models.credit_memos import CreditMemo, CreditMemoStatus
    from app.models.invoices import Invoice, InvoiceStatus
    from app.models.items import InventoryMovement as Moved

    kinds = {"invoice": "cost_of_goods_sold", "invoice_edit": "cost_of_goods_returned", "credit_memo": "cost_of_goods_returned"}
    found = db.execute(
        sa.select(Moved.transaction_id, Moved.source_type, Invoice.status, CreditMemo.status)
        .outerjoin(Invoice, sa.and_(Moved.source_type != "credit_memo", Invoice.id == Moved.source_id))
        .outerjoin(CreditMemo, sa.and_(Moved.source_type == "credit_memo", CreditMemo.id == Moved.source_id))
        .where(Moved.transaction_id.in_(ids), Moved.source_type.in_(kinds))
    ).all()
    void = {entry for entry, _, sold, returned in found if sold == InvoiceStatus.VOID or returned == CreditMemoStatus.VOID}
    return {entry: kinds[source] for entry, source, *_ in found}, void


# -- its size ------------------------------------------------------------------


def as_text(answer: dict) -> str:
    return json.dumps(answer, ensure_ascii=False, default=str)


def _short(value):
    if isinstance(value, str) and len(value) > TEXT:
        return value[:TEXT] + "..."
    if isinstance(value, dict):
        return {k: _short(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_short(v) for v in value]
    return value


def _fit(answer: dict, most: int = CHARACTERS, written=as_text) -> dict:
    """No more than a model can read at once, saying what was left out."""
    out = _short(answer)
    left = out.pop("left_out", 0)
    while True:
        lists = [k for k, v in out.items() if isinstance(v, list) and v]
        longest = max(lists, key=lambda k: len(out[k]), default=None)
        if longest is None or (len(out[longest]) <= ROWS and len(written(out)) <= most):
            break
        rows = out[longest]
        keep = min(ROWS, len(rows) - max(1, len(rows) // 5))
        out[longest] = rows[:keep]
        left += len(rows) - keep
    if left:
        counted = any(k.startswith("total") for k in out)
        out["left_out"] = f"{left} more rows are not shown. " + ("The totals count them." if counted else "Ask with a name or a higher limit.")
    return out
