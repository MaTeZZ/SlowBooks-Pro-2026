"""What the question box looks up, held against the app's own reports. The
sample company's figures are worked out by hand in ask_books.py's comments."""

import json

import pytest

from app import database
from app.edition import ask_tools
from app.services import ai_tools
from tests.edition.ask_books import THIS, books  # noqa: F401

YEAR = {"start_date": f"{THIS}-01-01", "end_date": f"{THIS}-12-31"}


def look(tool, **given):
    told, _ = ask_tools.look_up(tool, given)
    assert "error" not in told, told
    return told


def upstreams(tool, **given):
    with database.SessionLocal() as db:
        return ai_tools.call_tool(tool, db, **given)


# -- the figures ---------------------------------------------------------------


def test_the_profit_is_the_profit_and_loss_reports(books):  # noqa: F811
    told, report = look("profit_and_loss", **YEAR), books.get("/api/reports/profit-loss", **YEAR)
    assert (told["total_income"], told["total_expenses"], told["net_income"]) == (870.0, 157.0, 713.0)
    assert all(told[k] == report[k] for k in ("total_income", "total_cogs", "gross_profit", "total_expenses", "net_income"))
    assert told["expenses"] == [{"account": "6000 - Advertising & Marketing", "amount": 157.0}]


def test_the_balance_sheet_balances(books):  # noqa: F811
    told, report = look("balance_sheet", date=f"{THIS}-12-31"), books.get("/api/reports/balance-sheet", as_of_date=f"{THIS}-12-31")
    assert (told["total_assets"], told["total_liabilities"], told["total_equity"]) == (1765.0, 52.0, 1713.0)
    assert all(told[k] == report[k] for k in ("total_assets", "total_liabilities", "total_equity"))
    assert {"account": "1000 - Checking", "amount": -105.0} in told["assets"]


def test_sales_by_customer_leave_out_void_invoices_and_take_off_refunds(books):  # noqa: F811
    told = look("sales_by_customer", **YEAR)
    assert {c["customer"]: c["sales_before_tax"] for c in told["customers"]} == {"Ann's Bakery": 450.0, "Bob Builders": 420.0}
    assert told["total_sales_before_tax"] == look("profit_and_loss", **YEAR)["total_income"] == 870.0


def test_who_owes_by_name(books):  # noqa: F811
    told = look("who_owes", who="customers")
    assert {r["name"]: r["total"] for r in told["owed_by_customers"]} == {"Ann's Bakery": -50.0, "Bob Builders": 420.0}
    assert told["totals"]["total"] == books.get("/api/reports/ar-aging")["totals"]["total"] == 370.0
    told = look("who_owes", who="vendors")
    assert {r["name"]: r["total"] for r in told["owed_to_vendors"]} == {"Zeta Fuel": 40.0, "Lumen GmbH": 12.0}


def test_sales_tax_is_the_reports(books):  # noqa: F811
    books.post("/api/invoices", customer_id=books.ann, date=f"{THIS}-06-01", tax_rate="0.10",
               lines=[{"description": "Part", "quantity": 1, "rate": 100, "is_taxable": True}])  # fmt: skip
    told, report = look("sales_tax", **YEAR), books.get("/api/reports/sales-tax", **YEAR)
    assert told["total_tax"] == report["total_tax"] == 10.0
    assert told["still_to_pay_on_the_end_date"] == report["ledger"]["balance"] == 10.0


def test_a_search_says_what_is_void_and_foreign_and_adds_up_the_rest(books):  # noqa: F811
    told = look("search_invoices", **YEAR)
    assert told["totals"] == {"total": 920.0, "balance_due": 420.0, "currency": "USD", "not_counted": "void"}
    euros = next(r for r in told["results"] if r["total"] == 100.0)
    assert euros["currency"] == "EUR" and euros["due_date"]
    bills = look("search_bills", vendor_name="zeta")
    assert bills["totals"]["total"] == 120.0 and bills["totals"]["balance_due"] == 40.0
    paid = look("search_payments", customer_name="Ann", **YEAR)
    assert paid["totals"]["amount"] == 500.0, "the voided payment is not counted"
    assert [r.get("status") for r in paid["results"]] == ["void", None]


def test_entries_have_amounts_and_a_total_for_each_kind(books):  # noqa: F811
    told = look("search_transactions", description="Corner Gas")
    assert told["results"][0]["amount"] == 25.0 and told["totals_by_kind"] == {"expense": 25.0}
    told = look("search_transactions", description="Zeta")
    assert told["totals_by_kind"] == {"bill": 120.0, "bill_payment": 80.0}, "the void bill of 9,000 is not in it"


def test_an_income_accounts_balance_since_the_books_began_is_not_given(books):  # noqa: F811
    accounts = {r["account_number"]: r for r in look("list_accounts")["results"]}
    assert accounts["4000"]["balance"] is None and accounts["6000"]["balance"] is None
    assert accounts["1000"]["balance"] == -105.0
    assert look("get_account_balance", account_id=books.account["6000"])["balance"] is None


def test_what_is_wrong_with_the_tools_not_offered(books):  # noqa: F811
    """When one of these fails, upstream has put that tool right: offer it."""
    assert upstreams("get_pl_summary")["net_income"] == 1713.0, "with last year's"
    assert upstreams("get_balance_sheet")["accounting_equation_balanced"] is False, "of books that balance"
    assert upstreams("get_sales_by_customer", **YEAR)["total"] == 7900.0, "with a void invoice of 7,000"
    assert upstreams("get_tax_summary", **YEAR)["expenses_by_account"] == {"6000 Advertising & Marketing": 130.0}, "not 157"
    assert "30" in upstreams("get_aging_report")["ar_aging"], "1 to 30 days late"
    assert upstreams("get_current_date")["timestamp"].endswith("+00:00")
    books.client.put("/api/settings", json={"report_basis": "cash"})
    assert upstreams("get_expenses_by_category", **YEAR)["total"] == 157.0
    assert look("profit_and_loss", **YEAR)["total_expenses"] == 105.0
    assert set(ai_tools.TOOLS) - set(ask_tools.KEPT) == {
        "get_pl_summary", "get_balance_sheet", "get_sales_by_customer", "get_tax_summary", "get_expenses_by_category", "get_aging_report", "get_current_date",
    }, "upstream has a tool nobody has looked at"  # fmt: skip


# -- what a model may send -----------------------------------------------------


@pytest.mark.parametrize("tool, given, word", [
    ("drop_table", {}, "no tool"),
    ("get_pl_summary", {}, "no tool"),
    ("search_bills", {"vendor": "Zeta"}, "no argument vendor"),
    ("search_bills", {"db": 1}, "no argument db"),
    ("search_bills", {"start_date": "last year"}, "YYYY-MM-DD"),
    ("search_bills", {"start_date": "2026-02-30"}, "YYYY-MM-DD"),
    ("search_bills", {"start_date": "20260101"}, "YYYY-MM-DD"),
    ("search_bills", {"start_date": "2026-05-01", "end_date": "2026-01-01"}, "after"),
    ("profit_and_loss", {"start_date": "2199-05-01"}, "after"),
    ("search_bills", {"status": "overdue"}, "one of"),
    ("search_bills", {"limit": -1}, "whole number"),
    ("search_bills", {"limit": 10**400}, "whole number"),
    ("search_bills", {"limit": True}, "whole number"),
    ("search_bills", {"vendor_name": {"a": 1}}, "text"),
    ("search_bills", {"vendor_name": "z" * 5000}, "too long"),
    ("get_account_balance", {}, "needed"),
    ("get_account_balance", {"account_id": 999999}, "list_accounts"),
    ("who_owes", {"who": "everyone"}, "one of"),
])  # fmt: skip
def test_a_wrong_request_is_explained_to_the_model(books, tool, given, word):  # noqa: F811
    told, words = ask_tools.look_up(tool, given)
    assert list(told) == ["error"] and word in told["error"] and words is None


def test_what_small_models_send_is_understood(books):  # noqa: F811
    assert look("search_bills", vendor_name="Zeta", status="", start_date=None, limit="2")["left_out"].startswith("1 more")
    assert look("get_account_balance", account_id=float(books.account["1000"]))["balance"] == -105.0


def test_a_long_answer_is_cut_and_says_so(books, db_session):  # noqa: F811
    from app.models.contacts import Vendor

    db_session.add_all([Vendor(name=f"Vendor {n:04} " + "x" * 120, company="y" * 200) for n in range(450)])
    db_session.commit()
    told = look("list_vendors", limit=200)
    assert len(ask_tools.as_text(told)) <= ask_tools.CHARACTERS
    assert told["left_out"] == f"{452 - len(told['results'])} more rows are not shown. The totals count them."
    assert told["count"] == 452


def test_numbers_that_are_nobodys_business_stay_here(books):  # noqa: F811
    books.post("/api/vendors", name="Pat Doe SSN 123-45-6789", notes="routing number 021000021")
    told = json.dumps(look("list_vendors"))
    assert "123-45-6789" not in told and "021000021" not in told and "[hidden from AI]" in told


def test_a_tool_that_writes_cannot(books, monkeypatch):  # noqa: F811
    """Should an update of upstream's ever bring one: the database refuses it."""
    from app.models.contacts import Vendor

    def writes(db, name_filter=None, limit=1):
        db.add(Vendor(name="Mallory"))
        db.commit()
        return {"results": [], "count": 0}

    monkeypatch.setitem(ai_tools.TOOLS["list_vendors"], "func", writes)
    assert ask_tools.look_up("list_vendors", {}) == ({"error": "This could not be looked up."}, None)
    assert "Mallory" not in [v["name"] for v in books.get("/api/vendors")]
    books.post("/api/vendors", name="After")  # the connection writes again for the app
