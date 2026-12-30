"""What the question box looks up, held against the app's own reports. The
sample company's figures are worked out by hand in ask_books.py's comments."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa

from app import database
from app.edition import ask_tools
from app.services import ai_tools
from tests.edition.ask_books import LAST, THIS, books  # noqa: F401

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
    assert told["owed_to_the_state_in_all_on_the_end_date"] == report["ledger"]["balance"] == 10.0


def test_sales_tax_paid_since_is_not_owed(books):  # noqa: F811
    for day in (f"{LAST}-12-05", f"{THIS}-02-05"):
        books.post("/api/invoices", customer_id=books.ann, date=day, tax_rate="0.10", lines=[{"description": "Part", "quantity": 1, "rate": 100, "is_taxable": True}])
    books.post("/api/reports/sales-tax/pay", amount=20, date=f"{THIS}-04-10", pay_from_account_id=books.account["1000"])
    told = look("sales_tax", start_date=f"{THIS}-01-01", end_date=f"{THIS}-03-31")
    assert (told["total_tax"], told["owed_to_the_state_in_all_on_the_end_date"], told["owed_to_the_state_today"]) == (10.0, 20.0, 0.0)


def test_what_stock_had_cost_is_not_what_it_was_sold_for(books):  # noqa: F811
    widget = books.post("/api/items", name="Widget", item_type="product", rate=100, cost=60, track_inventory=True, quantity_on_hand=50)["id"]

    def sold(quantity, path="/api/invoices", **more):
        return books.post(path, customer_id=books.bob, date=f"{THIS}-06-01", lines=[{"item_id": widget, "description": "Widget", "quantity": quantity, "rate": 100}], **more)

    kept, wrong = sold(10), sold(1)
    books.post(f"/api/invoices/{wrong['id']}/void")
    sold(1, "/api/credit-memos", original_invoice_id=kept["id"])
    back = sold(1, "/api/credit-memos", original_invoice_id=kept["id"])
    books.post(f"/api/credit-memos/{back['id']}/void")
    named = look("search_transactions", description="Widget")
    assert named["totals_by_kind"] == {"cost_of_goods_sold": 600.0, "item_opening": 3000.0}
    assert [r["amount"] for r in named["results"] if r.get("void")] == [60.0, 60.0], "the void sale's cost, and its reversal"
    june = look("search_transactions", start_date=f"{THIS}-06-01", end_date=f"{THIS}-06-01")["totals_by_kind"]
    assert june == {"invoice": 1000.0, "cost_of_goods_sold": 600.0, "credit_memo": 100.0, "cost_of_goods_returned": 60.0}
    # fewer sold than was written, and then more
    for quantity in (7, 8):
        line = {"item_id": widget, "description": "Widget", "quantity": quantity, "rate": 100}
        assert books.client.put(f"/api/invoices/{kept['id']}", json={"lines": [line]}).status_code == 200
    june = look("search_transactions", start_date=f"{THIS}-06-01", end_date=f"{THIS}-06-01")["totals_by_kind"]
    assert june["invoice"] == 800.0 and "invoice_edit" not in june
    assert (june["cost_of_goods_sold"], june["cost_of_goods_returned"]) == (660.0, 240.0)


def test_what_the_stock_itself_is_worth_anew_is_no_sale(books):  # noqa: F811
    """Sold before it was bought, and bought dearer: the bill posts the rest."""
    part = books.post("/api/items", name="Bolt", item_type="product", rate=100, cost=60, track_inventory=True)["id"]
    books.post("/api/invoices", customer_id=books.bob, date=f"{THIS}-06-01", lines=[{"item_id": part, "description": "Bolt", "quantity": 1, "rate": 100}])
    books.post("/api/bills", vendor_id=books.zeta, date=f"{THIS}-06-02", lines=[{"item_id": part, "description": "Bolt", "quantity": 1, "rate": 75}])
    kinds = look("search_transactions", start_date=f"{THIS}-06-01", end_date=f"{THIS}-06-02")["totals_by_kind"]
    assert kinds["bill"] == 75.0 and kinds["stock_value_adjustment"] == 15.0


def test_a_search_says_what_is_void_and_foreign_and_adds_up_the_rest(books):  # noqa: F811
    told = look("search_invoices", **YEAR)
    assert told["totals"] == {"total": 920.0, "balance_due": 420.0, "currency": "USD", "not_counted": "void and draft"}
    euros = next(r for r in told["results"] if r["total"] == "EUR 100.00")
    assert euros["currency"] == "EUR" and euros["due_date"] and euros["total_in_USD"] == euros["balance_due_in_USD"] == 120.0
    assert list(euros).index("total_in_USD") == list(euros).index("total") + 1, "side by side"
    assert all("total_in_USD" not in r and isinstance(r["total"], float) for r in told["results"] if r is not euros)
    bills = look("search_bills", vendor_name="zeta")
    assert bills["totals"]["total"] == 120.0 and bills["totals"]["balance_due"] == 40.0
    paid = look("search_payments", customer_name="Ann", **YEAR)
    assert paid["totals"]["amount"] == 500.0, "the voided payment is not counted"
    assert [r.get("status") for r in paid["results"]] == ["void", None]


def test_an_amount_in_another_currency_says_so_everywhere(books):  # noqa: F811
    """Three models read EUR 10.00 as "total": 10.0 and wrote "$10.00"."""
    bill = next(r for r in look("search_bills")["results"] if r["vendor_name"] == "Lumen GmbH")
    assert (bill["total"], bill["total_in_USD"], bill["balance_due"], bill["balance_due_in_USD"]) == ("EUR 10.00", 12.0, "EUR 10.00", 12.0)
    invoice = books.get("/api/invoices")
    euros = next(i for i in invoice if i["currency"] == "EUR")
    books.post("/api/payments", customer_id=books.bob, date=f"{THIS}-06-01", amount=100, currency="EUR", exchange_rate="1.20", allocations=[{"invoice_id": euros["id"], "amount": 100}])
    paid = look("search_payments", customer_name="Bob")["results"][0]
    assert (paid["amount"], paid["amount_in_USD"]) == ("EUR 100.00", 120.0)
    books.bill(books.lumen, f"{THIS}-06-02", "1234.5678", "6000", currency="EUR", exchange_rate="1.20")

    def earlier(name):
        told, _ = ask_tools.look_up("earlier_entries", {"name": name}, may=True)
        return told["entries"]

    assert [(e["amount"], e["amount_in_USD"]) for e in earlier("Lumen")] == [("EUR 1,234.57", 1481.48), ("EUR 10.00", 12.0)]
    abroad, home = earlier("Bob")[:2]
    assert (abroad["amount"], abroad["amount_in_USD"], abroad["lines"][0]["rate"]) == ("EUR 100.00", 120.0, "EUR 100.00")
    assert (home["amount"], home["lines"][0]["rate"]) == (300.0, 300.0) and "amount_in_USD" not in home


@pytest.mark.parametrize("key, text, found", [
    ("total", "EUR 1,234.50", ("EUR", Decimal("1234.50"))), ("balance", "-GBP 7.00", ("GBP", Decimal(7))), ("rate", "EUR 0.1234", ("EUR", Decimal("0.1234"))),
    ("description", "EUR 9,999.00", None), ("total", "pay EUR 9,999.00", None), ("total", "EUR 9999", None), ("total", 9999.0, None),
])  # fmt: skip
def test_only_our_own_writing_is_an_amount(key, text, found):
    assert ask_tools.in_another_currency(key, text) == found


def test_a_total_for_one_name_is_not_somebody_elses(books):  # noqa: F811
    people = {n: books.post("/api/customers", name=n)["id"] for n in ("Ann", "Joanna Smith", "Hannah")}
    books.invoice(people["Ann"], f"{THIS}-05-01", 120)
    books.invoice(people["Joanna Smith"], f"{THIS}-05-02", 1000)
    told = look("search_invoices", customer_name="ann", **YEAR)
    assert (told["totals"]["total"], told["totals"]["balance_due"]) == (120.0, 120.0) and "ann alone" in told["totals"]["note"]
    assert {r["name"]: r["total"] for r in told["totals_by_name"]} == {"Joanna Smith": 1000.0, "Ann's Bakery": 500.0, "Ann": 120.0}
    assert told["totals_by_name"][0]["name"] == "Joanna Smith", "the largest first"
    told = look("search_invoices", customer_name="an", **YEAR)
    assert told["totals"]["total"] == 1620.0 and "3 names together" in told["totals"]["note"] and len(told["totals_by_name"]) == 3
    told = look("search_invoices", customer_name="joan", **YEAR)
    assert told["totals"]["note"] == "Of Joanna Smith, the only name found." and "totals_by_name" not in told
    void = books.invoice(people["Hannah"], f"{THIS}-05-03", 9)
    books.post(f"/api/invoices/{void['id']}/void")
    books.invoice(books.post("/api/customers", name="Hannah Lee")["id"], f"{THIS}-05-04", 70)
    assert look("search_invoices", customer_name="Hannah")["totals"]["total"] == 0.0, "all of hers is void"
    assert "note" not in look("search_invoices", customer_name="Bob Builders")["totals"]
    assert "totals_by_name" not in look("search_invoices", **YEAR), "nobody asked for one"


@pytest.mark.parametrize("tool, field, path", [
    ("search_invoices", "customer_name", "customers"), ("search_payments", "customer_name", "customers"), ("list_customers", "name_filter", "customers"),
    ("search_bills", "vendor_name", "vendors"), ("search_bill_payments", "vendor_name", "vendors"), ("list_vendors", "name_filter", "vendors"),
])  # fmt: skip
def test_a_company_is_found_by_the_name_it_is_kept_under(books, tool, field, path):  # noqa: F811
    books.post(f"/api/{path}", name="Lee, Pat", company="Sunrise 100% Bakery")
    assert "Ask with this name: Lee, Pat." in look(tool, **{field: "sunrise"})["hint"]
    for nobody in ("Nobody", "100_"):
        assert "hint" not in look(tool, **{field: nobody}), nobody
    assert "hint" not in look(tool, **{field: "Lee"}), "the name is right, and there is nothing"


def test_the_largest_debt_is_shown_however_many_there_are(books, db_session):  # noqa: F811
    from app.models.contacts import Customer
    from app.models.invoices import Invoice, InvoiceStatus

    day = date(THIS, 5, 1)
    for n in range(170):
        db_session.add(Customer(id=1000 + n, name=f"Customer {n:03}"))
    db_session.add(Customer(id=2000, name="Zed Holdings"))
    db_session.flush()
    for n, (who, owed) in enumerate([(1000 + n, 10) for n in range(170)] + [(2000, 9000)]):
        db_session.add(Invoice(invoice_number=f"L{n}", customer_id=who, date=day, due_date=day, status=InvoiceStatus.SENT, subtotal=owed, total=owed, balance_due=owed))
    db_session.commit()
    told = look("who_owes", who="customers")
    assert told["owed_by_customers"][0]["name"] == "Zed Holdings" and "The totals count them." in told["left_out"]
    assert "the largest first" in ask_tools.offered()["who_owes"]["description"]


def test_a_balance_says_what_it_counts(books):  # noqa: F811
    ahead = (date.today() + timedelta(days=40)).isoformat()
    books.post("/api/expenses", date=ahead, expense_account_id=books.account["6000"], paid_from_account_id=books.account["1000"], amount="333", payee="Later")
    told = look("list_accounts", account_type="asset")
    assert next(r["balance"] for r in told["results"] if r["account_number"] == "1000") == -438.0
    assert {"account": "1000 - Checking", "amount": -105.0} in look("balance_sheet")["assets"]
    for one in (told, look("get_account_balance", account_id=books.account["1000"])):
        assert "after today" in one["note"] and "balance_sheet" in one["note"]
    assert "profit_and_loss" in look("get_account_balance", account_id=books.account["6000"])["note"]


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
    # right since 2.34.0, but totals alone: ours name the accounts
    assert upstreams("get_pl_summary")["net_income"] == 713.0 and upstreams("get_balance_sheet")["accounting_equation_balanced"] is True
    assert not any(isinstance(v, list) for name in ("get_pl_summary", "get_balance_sheet") for v in upstreams(name).values())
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
    assert told["left_out"] == f"{452 - len(told['results'])} more rows are not shown. Ask with a name or a higher limit.", "it has no totals"
    assert told["count"] == 452
    assert look("search_bills", limit=1)["left_out"].endswith("The totals count them.")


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


def test_the_cash_basis_is_read_and_still_nothing_is_written(books, db_session):  # noqa: F811
    """Upstream keeps a copy of the cash basis in a temporary table while it is
    read (app/cash_reading.py). That one table is let through, before and
    after it nothing."""
    from sqlalchemy.exc import OperationalError

    books.client.put("/api/settings", json={"report_basis": "cash"})
    db_session.commit()
    with ask_tools._reading() as db:
        for _ in range(2):
            assert ask_tools.profit_and_loss(db, **YEAR)["basis"] == "cash"
            with pytest.raises(OperationalError, match="readonly"):
                db.execute(sa.text("UPDATE vendors SET name = 'Mallory'"))
            db.rollback()
    assert not [v for v in books.get("/api/vendors") if v["name"] == "Mallory"]
    # for the app itself the reading is upstream's own, untouched
    assert books.client.get("/api/reports/profit-loss", params=YEAR).json()["basis"] == "cash"
