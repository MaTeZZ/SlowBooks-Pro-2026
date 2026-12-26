"""The figures of the Analytics page's AI analyses and of AI Insights.

Upstream's analyses take them from app/services/ai_tools.py, and there they are
not the reports' (what is wrong with each: tests/edition/test_analyses.py).
install() puts a runner of ours on each of upstream's ActionSpecs: the app's
own reports, for the period chosen, on the company's report basis and in its
currency. What an analysis is called, how it is asked and what the page gets
back stay upstream's.
"""

import functools
import json
from dataclasses import replace
from datetime import date, timedelta

from app.edition import ai_use, ask_tools, masking
from app.services import ai_actions, ai_service

ASK_INSTEAD = 'Questions are not answered at this address any more. Ask in the box "Ask about your books" on the Inbox page.'
_LEFT_OUT = 200  # characters kept for the line that says so


# -- one function for each analysis --------------------------------------------


def _iso(day: date | None) -> str | None:
    return day and day.isoformat()


def _top_customers(db, start, end) -> dict:
    return ask_tools.sales_by_customer(db, _iso(start), _iso(end))


def _profit_and_loss(db, start, end) -> dict:
    return ask_tools.profit_and_loss(db, _iso(start), _iso(end))


def _expenses(db, start, end) -> dict:
    found = _profit_and_loss(db, start, end)
    rows = [r for part in ("cogs", "expenses", "other_expense") for r in found.get(part, [])]
    return {
        **{k: found[k] for k in ("start_date", "end_date", "basis")},
        "results": rows,
        "total": round(found["total_cogs"] + found["total_expenses"], 2),
    }


def _balance_sheet(db, _start, end) -> dict:
    found = ask_tools.balance_sheet(db, _iso(end))
    apart = found["total_assets"] - found["total_liabilities"] - found["total_equity"]
    return {**found, "accounting_equation_balanced": abs(apart) < 0.01}


def _sales_tax(db, start, end) -> dict:
    return ask_tools.sales_tax(db, _iso(start), _iso(end))


def _receivable(db, _start, end) -> dict:
    return ask_tools.who_owes(db, "customers", end)


def _payable(db, _start, end) -> dict:
    return ask_tools.who_owes(db, "vendors", end)


def _unpaid_invoices(db, _start, end) -> dict:
    from app.routes.reports.receivables import ar_aging_report
    from app.services.open_balances import open_invoices_as_of

    end = end or date.today()
    rows = [
        {"invoice_number": i.invoice_number, "customer_name": i.customer.name if i.customer else None, **_owed(db, i, left, end)}
        for i, left in open_invoices_as_of(db, end)
    ]
    return _unpaid(rows, end, ar_aging_report(db, end)["totals"])


def _unpaid_bills(db, _start, end) -> dict:
    from app.routes.reports.payables_tax import ap_aging_report
    from app.services.open_balances import open_bills_as_of

    end = end or date.today()
    rows = []
    for b, left in open_bills_as_of(db, end):
        row = {"bill_number": b.bill_number, "vendor_name": b.vendor.name if b.vendor else None, **_owed(db, b, left, end)}
        rows.append({**row, "on_hold": True} if b.on_hold else row)
    return _unpaid(rows, end, ap_aging_report(db, end)["totals"])


def _owed(db, document, left, end) -> dict:
    from app.services.contact_balances import home_amount
    from app.services.payment_terms import document_due_date

    due = document.due_date or document_due_date(db, document)
    return {
        "date": document.date.isoformat(),
        "due_date": due.isoformat(),
        "days_late": max(0, (end - due).days),
        "balance_due": float(home_amount(left, document.exchange_rate)),
        **_foreign(db, document, left),
    }


def _foreign(db, document, amount) -> dict:
    from app.services.currency import home_currency

    if not document.currency or document.currency == home_currency(db):
        return {}
    return {"in_its_own_currency": f"{document.currency} {amount:.2f}"}


def _unpaid(rows: list, end: date, aging: dict) -> dict:
    """With what brings the documents' total to the aging report's."""
    rows.sort(key=lambda r: -r["balance_due"])
    total = round(sum(r["balance_due"] for r in rows), 2)
    entries = round(aging["total"] - total + aging["unapplied_credits"], 2)
    return {
        "as_of_date": end.isoformat(),
        "count": len(rows),
        "total_outstanding": total,
        "credits_not_used_yet": aging["unapplied_credits"],
        **({"owed_by_journal_entries": entries} if entries else {}),
        "total_after_credits": aging["total"],
        "results": rows,
    }


def _cash(db, _start, end) -> dict:
    import sqlalchemy as sa

    from app.models.accounts import Account
    from app.routes.reports.financial import balance_sheet
    from app.services.undeposited_funds import uf_account_id

    end = end or date.today()
    cash = {*db.scalars(sa.select(Account.id).where(Account.bank_kind == "bank")), uf_account_id(db)}
    rows = [r for r in balance_sheet(end, db)["assets"] if r["account_id"] in cash]
    return {
        "as_of_date": end.isoformat(),
        "accounts": ask_tools._lines(rows),
        "total_cash": round(sum(r["amount"] for r in rows), 2),
    }


def _payments(db, start, end) -> dict:
    import sqlalchemy as sa

    from app.models.contacts import Customer
    from app.models.payments import Payment
    from app.services.contact_balances import home_amount

    start, end = ask_tools._period(db, _iso(start), _iso(end))
    found = db.execute(
        sa.select(Payment, Customer.name)
        .join(Customer, Payment.customer_id == Customer.id)
        .where(Payment.date >= start, Payment.date <= end)
        .order_by(Payment.date.desc(), Payment.id.desc())
    ).all()
    kept = [(p, name) for p, name in found if not p.is_voided]
    amounts = [home_amount(p.amount, p.exchange_rate) for p, _ in kept]
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "count": len(kept),
        "total": float(sum(amounts)),
        "voided_and_not_counted": len(found) - len(kept),
        "results": [
            {"date": p.date.isoformat(), "customer_name": name, "received": float(amount), "method": p.method, "reference": p.reference, **_foreign(db, p, p.amount)}
            for (p, name), amount in zip(kept, amounts)
        ],
    }


_BASIS = "on the company's report basis (accrual or cash, as the data says)"
# {upstream's analysis: (its figures, what they are)}
RUNNERS = {
    "top_customers": (_top_customers, f"Sales to each customer in the period, after credit memos and before sales tax, {_BASIS}: the Income by Customer report."),
    "unpaid_invoices": (_unpaid_invoices, "Invoices not fully paid on the last day of the period, sorted by amount due. Credits customers have not used yet are apart."),
    "ar_aging": (_receivable, "What each customer owed on the last day of the period, by how late it was: the A/R Aging report. Below zero: they have a credit."),
    # its first and last words are upstream's (tests/test_analytics_ledger.py)
    "expenses_by_category": (_expenses, f"Expenses for the period by account, from the ledger as the Profit & Loss counts them, {_BASIS}: bills (on accrual when dated, on cash when paid), expenses, register entries, card charges, payroll and journal entries. Not vendor bills alone."),
    "unpaid_bills": (_unpaid_bills, "Vendor bills not fully paid on the last day of the period, sorted by amount due. Credits not used yet are apart."),
    "ap_aging": (_payable, "What was owed to each vendor on the last day of the period, by how late it was: the A/P Aging report. Below zero: a credit with them."),
    "cash_position": (_cash, "Balance of each bank account, and of the payments not deposited yet, on the last day of the period, as on the Balance Sheet."),
    "recent_payments": (_payments, "Customer payments received during the period. Voided ones are left out."),
    "pl_analysis": (_profit_and_loss, f"The Profit & Loss report for the period, {_BASIS}."),
    "balance_sheet": (_balance_sheet, f"The Balance Sheet report on the last day of the period, {_BASIS}, with the accounting-equation check."),
    "sales_tax": (_sales_tax, f"Sales tax for the period, {_BASIS}: the Sales Tax report. What is owed to the state counts everything up to the day named, earlier periods included."),
}  # fmt: skip


def _ready(figures):
    """A runner as upstream calls it. What it gives fits upstream's prompt: that
    would otherwise cut it off anywhere, a total as soon as a row."""

    def run(db, start, end) -> dict:
        from app.services.currency import home_currency

        found = {"currency": home_currency(db), **json.loads(json.dumps(figures(db, start, end), default=str))}
        for rows in found.values():
            if isinstance(rows, list) and rows and "amount" in rows[0]:
                rows.sort(key=lambda r: -abs(r["amount"]))  # what is left out is the smallest
        return ask_tools._fit(masking.hide(found), ai_actions._MAX_DATA_CHARS - _LEFT_OUT, _as_upstream_writes_it)

    run.figures = figures
    return run


def _as_upstream_writes_it(data: dict) -> str:
    return json.dumps(data, default=str, indent=2)


# -- AI Insights ---------------------------------------------------------------

# {upstream's words for a figure that is another one now: ours}
_PAID = "(invoices and sales receipts paid in full)"
_PAID_NOTE = (
    "Revenue by customer is a paid basis and can total less than Revenue; "
    "the difference is unpaid or uninvoiced income, not a loss."
)
_LEDGER = "(the ledger, as the Profit & Loss counts them)"
_OPEN = "(worst outstanding balances)"
WORDS = {
    _PAID: "(sales in the period, before sales tax, after credit memos)",
    _PAID_NOTE: "Revenue by customer can total less than Revenue: some income names no customer.",
}


def insights(db, dashboard: dict) -> dict:
    """The page's figures, with the reports' in the place of those that are not
    theirs. On accrual the totals and the expenses are the same ones."""
    start, end = (date.fromisoformat(dashboard["period"][k]) for k in ("start", "end"))
    report = _profit_and_loss(db, start, end)
    revenue, net = report["total_income"], report["net_income"]
    spent = _expenses(db, start, end)
    today = date.today()
    words = {**WORDS, _OPEN: f"(worst outstanding balances on {today.isoformat()}, credits taken off)"}
    out = {
        **dashboard,
        "totals": {"revenue": revenue, "expenses": spent["total"], "net_income": net, "margin_pct": round(net / revenue * 100, 1) if revenue > 0 else None},
        "revenue_by_customer": _added((r["customer"], r["sales_before_tax"]) for r in _top_customers(db, start, end)["customers"]),
        "expenses_by_category": _added((r["account"], r["amount"]) for r in spent["results"]),
        "ar_aging": _owing(dashboard["ar_aging"]),
        "ap_aging": _owing(dashboard["ap_aging"]),
        "edition_words": words,
    }
    if report["basis"] == "cash":
        page = dashboard["totals"]
        out["revenue_trend"] = _trend(db, today)
        words[_LEDGER] = (
            f"(the Profit & Loss report, cash basis; the cards on the page are on accrual: revenue ${page['revenue']:,.0f}, "
            f"expenses ${page['expenses']:,.0f}, net income ${page['net_income']:,.0f})"
        )
    return out


def _added(pairs) -> dict:
    """Two customers can have one name."""
    out = {}
    for name, amount in pairs:
        out[name] = round(out.get(name, 0) + amount, 2)
    return out


def _owing(aging: dict) -> dict:
    """Without those who owe nothing or have a credit: the prompt lists the
    largest three as "open", and in a small company that reaches them."""
    owed = _added((name, amount) for names in aging.values() for name, amount in names.items())
    return {late: {n: a for n, a in names.items() if owed[n] > 0} for late, names in aging.items()}


def _trend(db, today: date) -> dict:
    """Income of each month, or fiscal period, on the cash basis. Upstream's is
    on accrual. It shows the last six; 210 days have at least that many whole."""
    from app.routes.reports.financial import profit_loss
    from app.services.fiscal_year import fiscal_calendar

    by = "period" if fiscal_calendar(db).is_weeks else "month"
    found = profit_loss(today - timedelta(days=210), today, db, columns=by)
    return {c["name"]: c["income"] for c in found["columns"][1:]}


# -- in the place of upstream's ------------------------------------------------


def _said_where(answer: dict, provider: str, named: dict) -> dict:
    """With where the books' words went for this very answer: the AI in use may
    have been changed since the page was drawn."""
    return {**answer, "where_text": ai_use.where_text(provider, named.get("endpoint_url"), named.get("worker_url"))}


def install() -> None:
    from fastapi import HTTPException

    from app.routes import analytics

    if hasattr(ai_service.build_insights_prompt, "__wrapped__"):
        return
    for key, (figures, framing) in RUNNERS.items():
        if key in ai_actions.ACTIONS:
            ai_actions.ACTIONS[key] = replace(ai_actions.ACTIONS[key], runner=_ready(figures), framing=framing, uses_period=True)

    build, generate, run = ai_service.build_insights_prompt, analytics.ai_generate_insights, analytics.ai_run_action

    @functools.wraps(build)
    def build_insights_prompt(dashboard, company_name=""):
        prompt = build(dashboard, company_name)
        words = dashboard.get("edition_words")
        if words is None:
            return prompt
        for theirs, ours in words.items():
            prompt = prompt.replace(theirs, ours)
        return masking.hide(prompt)

    @functools.wraps(generate)
    def ai_generate_insights(*, dashboard, **named):
        with ask_tools._reading() as db:
            dashboard = insights(db, dashboard)
        return _said_where(generate(dashboard=dashboard, **named), named["provider_key"], named)

    @functools.wraps(run)
    def ai_run_action(**named):
        return _said_where(run(**named), named["provider"], named)

    def call_with_tools(**_asked):
        raise HTTPException(410, ASK_INSTEAD)

    ai_service.build_insights_prompt = build_insights_prompt
    analytics.ai_generate_insights = ai_generate_insights
    analytics.ai_run_action = ai_run_action
    # The end of POST /api/analytics/ai-query, which no page uses. What
    # upstream asks first (signed in, an AI chosen) it still asks.
    analytics.call_with_tools = call_with_tools
