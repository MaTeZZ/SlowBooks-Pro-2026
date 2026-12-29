"""The Analytics page's AI analyses and AI Insights: what is sent to the AI,
held against the app's own reports, asked for over HTTP as the pages ask."""

import hashlib
import inspect
import json
import re
from datetime import date, timedelta

import pytest

from app import database
from app.edition import analyses
from app.models.bills import Bill, BillStatus
from app.routes import analytics
from app.services import ai_actions, ai_service, ai_tools
from tests.edition.ai_server import far_away
from tests.edition.ask_books import LAST, THIS, books  # noqa: F401

PERIODS = {
    "this year": (f"{THIS}-01-01", f"{THIS}-12-31"),
    "last year": (f"{LAST}-01-01", f"{LAST}-12-31"),
    "a month in between": (f"{LAST}-06-01", f"{LAST}-06-30"),
    "a period with nothing": ("2019-01-01", "2019-12-31"),
}


@pytest.fixture
def shop(books, db_session, monkeypatch):  # noqa: F811
    """With what stands open over the turn of the year: a taxed sale and a
    bill paid the year after, tax paid to the state, euros received at
    another rate, a draft bill."""
    analytics._clear_ai_cache()
    late = books.post("/api/invoices", customer_id=books.bob, date=f"{LAST}-11-05", tax_rate="0.10",
                      lines=[{"description": "Part", "quantity": 1, "rate": 200, "is_taxable": True}])  # fmt: skip
    books.post("/api/payments", customer_id=books.bob, date=f"{THIS}-01-10", amount=220, allocations=[{"invoice_id": late["id"], "amount": 220}])
    owed = books.bill(books.zeta, f"{LAST}-12-01", 60, "5000")
    books.post("/api/bill-payments", vendor_id=books.zeta, date=f"{THIS}-01-15", amount=60, allocations=[{"bill_id": owed["id"], "amount": 60}])
    books.post("/api/reports/sales-tax/pay", amount=15, date=f"{THIS}-02-01", pay_from_account_id=books.account["1000"])
    books.post("/api/payments", customer_id=books.bob, date=f"{THIS}-04-20", amount=40, currency="EUR", exchange_rate="1.25", allocations=[])
    db_session.add(Bill(bill_number="D-1", vendor_id=books.zeta, date=date(THIS, 6, 1), status=BillStatus.DRAFT, subtotal=5000, total=5000, balance_due=5000))
    db_session.commit()
    saved = books.client.put("/api/analytics/ai-config", json={"provider": "openai", "model": "gpt-x", "api_key": "sk-0"})
    assert saved.status_code == 200, saved.text
    books.far = far_away(monkeypatch)
    return books


@pytest.fixture(params=["accrual", "cash"])
def either(request, shop):
    shop.basis = request.param
    assert shop.client.put("/api/settings", json={"report_basis": request.param}).status_code == 200
    return shop


def sent(shop, path, days) -> tuple:
    """(the answer, the text the AI was sent)"""
    answer = shop.client.post(f"/api/analytics/{path}", params={"start_date": days[0], "end_date": days[1]})
    assert answer.status_code == 200, answer.text
    return answer.json(), json.loads(shop.far.seen[-1].content)["messages"][1]["content"]


def analysis(shop, key, days) -> dict:
    answer, prompt = sent(shop, f"ai-actions/{key}", days)
    assert "(truncated)" not in prompt and f"Period: {days[0]} to {days[1]}\n" in prompt
    data = json.loads(prompt.split("Data:\n", 1)[1].rsplit("\n\nWrite the analysis.", 1)[0])
    assert data == answer["data"] and data["currency"] == "USD"
    assert answer["analysis"] == "ok" and answer["period"]["end"] == days[1]
    return data


def between(days) -> dict:
    return {"start_date": days[0], "end_date": days[1]}


def money(rows, name="account", amount="amount") -> dict:
    return {r[name]: r[amount] for r in rows if r[amount]}


# -- the analyses are the reports ----------------------------------------------


def test_profit_expenses_and_sales(either):
    for days in PERIODS.values():
        report = either.get("/api/reports/profit-loss", **between(days))
        told = analysis(either, "pl_analysis", days)
        totals = ("basis", "total_income", "total_cogs", "gross_profit", "total_expenses", "net_income")
        assert {k: told[k] for k in totals} == {k: report[k] for k in totals} and told["basis"] == either.basis
        told = analysis(either, "expenses_by_category", days)
        assert told["total"] == round(report["total_cogs"] + report["total_expenses"], 2)
        assert money(told["results"]) == money([*report["cogs"], *report["expenses"], *report["other_expense"]], "account_label")
        sales = either.get("/api/reports/income-by-customer", **between(days))
        told = analysis(either, "top_customers", days)
        assert told["basis"] == sales["basis"] == either.basis
        assert told["total_sales_before_tax"] == sales["total_sales"] == report["total_income"]
        assert money(told["customers"], "customer", "sales_before_tax") == money(sales["items"], "customer_name", "total_sales")


def test_the_balance_sheet_and_the_cash_on_it(either):
    for days in PERIODS.values():
        report = either.get("/api/reports/balance-sheet", as_of_date=days[1])
        told = analysis(either, "balance_sheet", days)
        totals = ("as_of_date", "basis", "total_assets", "total_liabilities", "total_equity")
        assert {k: told[k] for k in totals} == {k: report[k] for k in totals} and told["basis"] == either.basis
        assert told["accounting_equation_balanced"] is True
        cash = analysis(either, "cash_position", days)
        assert cash["as_of_date"] == days[1]
        on_it = money([a for a in report["assets"] if a["account_number"] in ("1000", "1200")], "account_label")
        assert money(cash["accounts"]) == on_it and cash["total_cash"] == round(sum(on_it.values()), 2)


def test_sales_tax(either):
    for days in PERIODS.values():
        report = either.get("/api/reports/sales-tax", **between(days))
        told = analysis(either, "sales_tax", days)
        for k in ("basis", "total_sales", "total_taxable", "tax_on_sales", "tax_credited", "total_tax"):
            assert told[k] == report[k]
        assert told["paid_to_the_state_in_the_period"] == report["ledger"]["payments"]
        assert told["owed_to_the_state_in_all_on_the_end_date"] == report["ledger"]["balance"]


@pytest.mark.parametrize("aging, unpaid, path, name", [
    ("ar_aging", "unpaid_invoices", "ar-aging", "customer_name"),
    ("ap_aging", "unpaid_bills", "ap-aging", "vendor_name"),
])  # fmt: skip
def test_what_was_owed_on_the_last_day(shop, aging, unpaid, path, name):
    for days in PERIODS.values():
        report = shop.get(f"/api/reports/{path}", as_of_date=days[1])
        told = analysis(shop, aging, days)
        rows = told.get("owed_by_customers", told.get("owed_to_vendors"))
        columns = {"not_yet_due": "current", "late_1_to_30_days": "over_30", "late_31_to_60_days": "over_60", "late_over_60_days": "over_90", "total": "total"}
        assert told["as_of_date"] == days[1]
        assert {r["name"]: {k: r[k] for k in columns} for r in rows} == {r[name]: {k: r[c] for k, c in columns.items()} for r in report["items"]}
        assert told["totals"] == {k: report["totals"][c] for k, c in columns.items()}
        told = analysis(shop, unpaid, days)
        assert told["as_of_date"] == days[1] and told["count"] == len(told["results"])
        assert told["total_after_credits"] == report["totals"]["total"]
        assert told["total_outstanding"] - told["credits_not_used_yet"] == pytest.approx(told["total_after_credits"])
        assert sum(r["balance_due"] for r in told["results"]) == pytest.approx(told["total_outstanding"])
        assert [r["balance_due"] for r in told["results"]] == sorted((r["balance_due"] for r in told["results"]), reverse=True)


def test_payments_received(shop):
    for days in PERIODS.values():
        told = analysis(shop, "recent_payments", days)
        listed = [p for p in shop.get("/api/payments") if days[0] <= p["date"] <= days[1]]
        kept = [p for p in listed if not p["is_voided"]]
        assert told["count"] == len(told["results"]) == len(kept) and told["voided_and_not_counted"] == len(listed) - len(kept)
        assert told["total"] == pytest.approx(sum(float(p["amount"]) * (1.25 if p["currency"] == "EUR" else 1) for p in kept))


def test_the_figures_by_hand(shop):
    """What the reports are held against above, once worked out on paper."""
    year, last = PERIODS["this year"], PERIODS["last year"]
    assert analysis(shop, "pl_analysis", year)["net_income"] == 713.0
    assert analysis(shop, "pl_analysis", last)["net_income"] == 1000 + 200 - 60
    owed = analysis(shop, "unpaid_invoices", year)
    assert [(r["balance_due"], r.get("in_its_own_currency")) for r in owed["results"]] == [(300.0, None), (120.0, "EUR 100.00")]
    assert (owed["credits_not_used_yet"], owed["total_after_credits"]) == (100.0, 320.0), "a refund of 50, and EUR 40 at 1.25"
    assert [r["balance_due"] for r in analysis(shop, "unpaid_invoices", last)["results"]] == [220.0], "paid the year after"
    assert [r["balance_due"] for r in analysis(shop, "unpaid_bills", last)["results"]] == [60.0]
    assert [r["balance_due"] for r in analysis(shop, "unpaid_bills", year)["results"]] == [40.0, 12.0], "no draft of 5,000"
    paid = analysis(shop, "recent_payments", year)
    assert (paid["total"], paid["count"], paid["voided_and_not_counted"]) == (500 + 220 + 50.0, 3, 1)
    assert analysis(shop, "sales_tax", last)["owed_to_the_state_in_all_on_the_end_date"] == 20.0
    assert analysis(shop, "sales_tax", last)["owed_to_the_state_today"] == 5.0, "15 of it were paid this year"
    assert analysis(shop, "sales_tax", year)["owed_to_the_state_in_all_on_the_end_date"] == 5.0


def test_each_answer_says_where_it_was_made(shop):
    """The page may have been drawn while another AI was in use."""
    paths = ("ai-insights", "ai-actions/top_customers")
    year = PERIODS["this year"]
    assert [sent(shop, path, year)[0]["where_text"] for path in paths] == ["Sent to OpenAI"] * 2
    config = {"provider": "custom", "model": "m", "api_key": "sk-0", "endpoint_url": "https://93.184.216.34/v1"}
    assert shop.client.put("/api/analytics/ai-config", json=config).status_code == 200
    for _ in range(2):  # the second time, the kept Insights
        assert [sent(shop, path, year)[0]["where_text"] for path in paths] == ["Sent to 93.184.216.34"] * 2


def test_a_long_list_is_cut_at_a_row_and_keeps_the_largest_and_the_total(shop, db_session):
    from app.models.invoices import Invoice, InvoiceStatus

    day = date(THIS, 5, 1)
    db_session.add_all(
        [Invoice(invoice_number=f"L{n}", customer_id=shop.bob, date=day, due_date=day, status=InvoiceStatus.SENT, subtotal=n, total=n, balance_due=n) for n in range(1, 401)]
    )
    db_session.commit()
    told = analysis(shop, "unpaid_invoices", PERIODS["this year"])
    assert told["count"] == 402 and told["total_outstanding"] == 420 + 400 * 401 / 2
    assert told["results"][0]["balance_due"] == 400.0
    assert told["left_out"] == f"{402 - len(told['results'])} more rows are not shown. The totals count them."


def test_no_tax_id_goes_with_an_analysis_or_insights(shop):
    pat = shop.post("/api/customers", name="Pat SSN 123-45-6789")["id"]
    shop.invoice(pat, f"{THIS}-05-01", 900)
    for path in ("ai-actions/top_customers", "ai-actions/unpaid_invoices", "ai-insights"):
        _, prompt = sent(shop, path, PERIODS["this year"])
        assert "123-45-6789" not in prompt and "Pat SSN" in prompt


def test_dates_the_wrong_way_round_are_said(shop):
    answer = shop.client.post("/api/analytics/ai-actions/pl_analysis", params={"start_date": f"{THIS}-05-01", "end_date": f"{THIS}-01-01"})
    assert answer.status_code == 400 and answer.json()["detail"] == "start_date is after end_date."
    assert not shop.far.seen


# -- AI Insights ---------------------------------------------------------------


def dollars(prompt, line) -> float:
    return float(re.search(rf"^\s*{re.escape(line)}\s*\$(-?[\d,]+)", prompt, re.M)[1].replace(",", ""))


def test_insights_are_the_reports(either):
    for days in list(PERIODS.values())[:3]:
        _, prompt = sent(either, "ai-insights", days)
        report = either.get("/api/reports/profit-loss", **between(days))
        spent = round(report["total_cogs"] + report["total_expenses"], 2)
        assert [dollars(prompt, k) for k in ("Revenue:", "Expenses:", "Net income:")] == [round(report["total_income"]), round(spent), round(report["net_income"])]
        for r in either.get("/api/reports/income-by-customer", **between(days))["items"]:
            assert dollars(prompt, r["customer_name"] + ":") == round(r["total_sales"])
        for r in [*report["cogs"], *report["expenses"]]:
            if r["amount"]:
                assert dollars(prompt, r["account_label"] + ":") == round(r["amount"])
        today = date.today().isoformat()
        for heading, path, name in (("RECEIVABLE", "ar-aging", "customer_name"), ("PAYABLE", "ap-aging", "vendor_name")):
            part = prompt.split(f"ACCOUNTS {heading} (worst outstanding balances on {today}, credits taken off) ===\n")[1].split("\n\n")[0]
            owed = {r[name]: r["total"] for r in either.get(f"/api/reports/{path}", as_of_date=today)["items"] if r["total"] > 0}
            assert part.splitlines() == [f"  {n}: ${a:,.0f} open" for n, a in sorted(owed.items(), key=lambda i: -i[1])]
        open_now = [analysis(either, key, ("2019-01-01", today))["total_outstanding"] for key in ("unpaid_invoices", "unpaid_bills")]
        assert "(collections ${:,.0f} − payments ${:,.0f})".format(*open_now) in prompt, "all of it is due by now"
        assert ("cash basis; the cards on the page are on accrual" in prompt) == (either.basis == "cash")
        assert "paid in full) ===" not in prompt and "paid basis" not in prompt


def test_the_trend_of_insights_is_on_the_companys_basis(either):
    """Six months; the last one that is whole, against its own report."""
    first = date.today().replace(day=1)
    before = (first - timedelta(days=1)).replace(day=1)
    due = either.invoice(either.ann, before.isoformat(), 640)
    either.post("/api/payments", customer_id=either.ann, date=first.isoformat(), amount=640, allocations=[{"invoice_id": due["id"], "amount": 640}])
    _, prompt = sent(either, "ai-insights", PERIODS["this year"])
    shown = prompt.split("(last 6 months) ===\n")[1].split("\n\n")[0].splitlines()
    end = (first - timedelta(days=1)).isoformat()
    expected = either.get("/api/reports/profit-loss", start_date=before.isoformat(), end_date=end)["total_income"]
    assert len(shown) == 6 and shown[-2].endswith(f": ${expected:,.0f}")
    assert (expected >= 640) == (either.basis == "accrual")


def test_the_trend_on_a_calendar_of_periods(shop):
    page = shop.client.put("/api/settings", json={"report_basis": "cash", "fiscal_calendar": "445"})
    assert page.status_code == 200, page.text
    sale = shop.invoice(shop.ann, (date.today() - timedelta(days=60)).isoformat(), 640)
    shop.post("/api/payments", customer_id=shop.ann, date=(date.today() - timedelta(days=50)).isoformat(), amount=640, allocations=[{"invoice_id": sale["id"], "amount": 640}])
    _, prompt = sent(shop, "ai-insights", PERIODS["this year"])
    shown = prompt.split("(last 6 periods) ===\n")[1].split("\n\n")[0].splitlines()
    assert len(shown) == 6 and [line[-4:] for line in shown].count("$640") == 1, shown


def test_the_page_keeps_its_own_figures(either):
    page = either.get("/api/analytics/dashboard", **between(PERIODS["this year"]))
    assert "edition_words" not in page and page["totals"]["revenue"] == 870.0, "accrual, as its cards say"


# -- the question address ------------------------------------------------------


def test_the_old_address_for_questions_points_to_the_box(shop):
    answer = shop.client.post("/api/analytics/ai-query", params={"question": "How much did we make?"})
    assert answer.status_code == 410 and answer.json()["detail"] == analyses.ASK_INSTEAD
    assert not shop.far.seen
    page = open("app/static/edition/ai.js", encoding="utf-8").read()
    assert "Ask about your books" in analyses.ASK_INSTEAD and "Ask about your books" in page


# -- upstream's, whose place is taken ------------------------------------------


def test_every_analysis_has_figures_of_ours():
    assert list(ai_actions.ACTIONS) == list(analyses.RUNNERS), "upstream has an analysis nobody has looked at, or has dropped one"
    assert analytics.AI_ACTIONS is ai_actions.ACTIONS
    for key, spec in ai_actions.ACTIONS.items():
        assert (spec.runner.figures, spec.framing) == analyses.RUNNERS[key]
    before = dict(ai_actions.ACTIONS), ai_service.build_insights_prompt, analytics.ai_generate_insights
    analyses.install()
    assert before == (ai_actions.ACTIONS, ai_service.build_insights_prompt, analytics.ai_generate_insights), "once is enough"
    prompt = ai_service.build_insights_prompt.__wrapped__({"revenue_trend": {}})
    for theirs in (analyses._PAID, analyses._PAID_NOTE, analyses._LEDGER):
        assert prompt.count(theirs) == 1, "upstream says it in other words now"
    assert prompt.count(analyses._OPEN) == 2


def test_what_is_wrong_with_upstreams(shop):
    """When one of these fails, upstream has put that analysis right: take ours out."""
    days = [date.fromisoformat(d) for d in PERIODS["last year"]]
    with database.SessionLocal() as db:
        theirs = {name[5:]: run(db, *days) for name, run in inspect.getmembers(ai_actions, inspect.isfunction) if name.startswith("_run_")}
        this = [date.fromisoformat(d) for d in PERIODS["this year"]]
        assert ai_actions._run_top_customers(db, *this)["total"] == 7900.0, "a void invoice of 7,000, euros as dollars"
        assert ai_actions._run_recent_payments(db, *this)["count"] == 4, "a voided one, and nothing says so"
        assert ai_actions._run_sales_tax(db, *this)["expenses_by_account"] == {"6000 Advertising & Marketing": 130.0}, "of 157"
    # right since 2.34.0, but totals alone: ours name the accounts
    assert theirs["pl_summary"]["net_income"] == 1140 and "expenses" not in theirs["pl_summary"]
    assert theirs["balance_sheet"]["accounting_equation_balanced"] is True and "assets" not in theirs["balance_sheet"]
    assert theirs["unpaid_invoices"]["total_outstanding"] == 400.0, "not 220 then, nor 420 now: euros as dollars"
    assert theirs["unpaid_bills"]["total_outstanding"] == 50.0
    assert theirs["ar_aging"]["total_outstanding"] == 320.0, "today's"


# The functions ours stand for. After an update that changes one: read what it
# does now, compare it with ours, and put its new number here.
UPSTREAMS = {
    "_run_ap_aging": "32b834288b3c",
    "_run_ar_aging": "b1bf391cd177",
    "_run_balance_sheet": "ec425a1ffe46",
    "_run_cash_position": "eac20c4837dc",
    "_run_expenses_by_category": "59487fbaed91",
    "_run_pl_summary": "f4895aa035ed",
    "_run_recent_payments": "a3ef9e56e331",
    "_run_sales_tax": "26c9adcb7215",
    "_run_top_customers": "6b352104a6fe",
    "_run_unpaid_bills": "0daf570e320f",
    "_run_unpaid_invoices": "7423812ef341",
    "get_aging_report": "1409acb39952",
    "get_balance_sheet": "65e7e465a84e",
    "get_expenses_by_category": "b660b075580a",
    "get_pl_summary": "d756f27e22af",
    "get_sales_by_customer": "c1c0f7034631",
    "get_tax_summary": "e4d597144a42",
    "list_accounts": "20d47801c368",
    "search_bills": "65edbee994ae",
    "search_invoices": "c73628491cde",
    "search_payments": "1767f4ff736f",
    "build_insights_prompt": "14bccb024dfc",
}


def test_upstream_has_not_changed_the_functions_ours_stand_for():
    runs = [f for name, f in inspect.getmembers(ai_actions, inspect.isfunction) if name.startswith("_run_")]
    tools = [getattr(ai_tools, n) for n in sorted({n for f in runs for n in re.findall(r"ai_tools\.(\w+)", inspect.getsource(f))})]
    now = {
        f.__name__: hashlib.sha256(inspect.getsource(inspect.unwrap(f)).encode()).hexdigest()[:12]
        for f in [*runs, *tools, ai_service.build_insights_prompt]
    }
    assert {name: number for name, number in now.items() if UPSTREAMS.get(name) != number} == {}
    assert set(UPSTREAMS) == set(now), "one is gone"
