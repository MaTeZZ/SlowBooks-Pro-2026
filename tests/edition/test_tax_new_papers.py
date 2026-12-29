"""What SlowBooks 2.34.0 brought into the books, on the Tax season page: the
1099-MISC box of a vendor, money that goes back to customers, returned checks,
payments applied to a journal entry, and the commissions and trust accounts of
a real estate brokerage."""

import re
from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.edition.tax import contractors
from app.models.transactions import Transaction, TransactionLine
from app.services.accounting import create_journal_entry
from tests.edition.tax_books import Workshop


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Workshop(client, db_session)


def form(shop, kind, name) -> dict:
    return shop.get(f"2026/forms/{kind}?who={shop.vendors[name]}")


def line(made, n, part="Amounts") -> tuple:
    row = next(ln for ln in made["lines"] if (ln["part"], ln["line"]) == (part, n))
    return row["value"], row["state"]


def asked(shop) -> list:
    return [(q["about"], q["key"]) for q in shop.get("2026")["questions"]]


# -- the box of the vendor's page ---------------------------------------------------


def misc(shop, name, amount, account=None, **more):
    shop.vendor(name, vendor_1099_type="MISC", **more)
    shop.bill(name, amount, account=account or shop.rent)
    return f"vendor:{shop.vendors[name]}", "sort_1099"


def test_a_box_that_the_books_agree_with_is_not_asked_again(shop):
    shop.files("accountant")
    rent = misc(shop, "Mill Yard", "24000.00", vendor_1099_misc_box="1")
    law = misc(shop, "Quill Law", "650.00", shop.ids["6950"], vendor_1099_misc_box="10", tax_id="33-1112222")
    prize = misc(shop, "Ida Prize", "2400.00", shop.supplies, vendor_1099_misc_box="3")
    now = shop.people_now()
    assert {n: (p["box"], p["needed"], p["sure"], p["exact"], p["asks_sort"]) for n, p in now.items()} == {
        "Mill Yard": ("misc:1", True, True, True, False), "Quill Law": ("misc:10", True, True, True, False), "Ida Prize": ("misc:3", True, True, True, False),
    }  # fmt: skip
    assert not {rent, law, prize} & set(asked(shop))
    made = form(shop, "misc", "Mill Yard")
    assert line(made, "1") == ("24000.00", "exact") and made["differs"] == []
    # an answer from before there was a box, and another word on the vendor's page since
    shop.say((*misc(shop, "Sol Wirt", "2400.00", shop.work), "nec"))
    shop.put(f"/api/vendors/{shop.vendors['Sol Wirt']}", vendor_1099_type="MISC", vendor_1099_misc_box="3")
    made = form(shop, "nec", "Sol Wirt")
    assert line(made, "1a") == ("2400.00", "exact")
    assert made["differs"] == [["Form", "1099-MISC, box 3", "The vendor's page says so. This page has it as 1099-NEC, box 1a. Change the 1099 Type or the box there, and the two agree."]]


def test_box_1_alone_says_nothing(shop):
    """The vendor's page puts it there for every 1099-MISC until somebody
    chooses another."""
    shop.files("accountant")
    work = misc(shop, "Odd Job Otto", "3000.00", shop.work, vendor_1099_misc_box="1")
    law = misc(shop, "Quill Law", "2650.00", shop.ids["6950"], vendor_1099_misc_box="1")
    bare = misc(shop, "Mill Yard", "2650.00")  # marked before there was a box
    royalty = misc(shop, "Rents As Royalty", "2650.00", vendor_1099_misc_box="2")  # booked as rent
    now = shop.people_now()
    assert all(p["asks_sort"] and not p["sure"] for p in now.values()) and {work, law, bare, royalty} <= set(asked(shop))
    q = {q["about"]: q for q in shop.get("2026")["questions"]}
    assert q[work[0]]["help"].startswith("The vendor's page says 1099-MISC, box 1: Rents. The accounts you booked it to do not show that.")
    assert q[work[0]]["suggested"] is None and q[law[0]]["suggested"] == "misc:10" and "vendor's page" not in q[bare[0]]["help"]
    for name in ("Odd Job Otto", "Rents As Royalty"):
        assert line(form(shop, "misc", name), "1")[1] != "exact"


def test_two_vendors_of_one_person_are_one_form_and_the_page_says_why_the_app_has_two(shop):
    for name, amount in (("Reed One", "1200.00"), ("Reed Two", "1100.00")):
        shop.vendor(name, tax_id="98-7654321")
        shop.bill(name, amount)
    made = form(shop, "nec", "Reed One")
    assert ["warn", "Reed Two has the same tax number. If that is right it is one person, and one form with all of the money, $2,300.00, not one for each vendor."] in made["checks"]
    assert [d for d in made["differs"] if d[0] == "Form"] == [["Form", None, "The Tax Forms page makes a form for each vendor with this tax number. The IRS wants one for each person."]]
    cover = shop.get("2026/forms/1096?period=nec")
    assert line(cover, "3", "Boxes")[0] == "1" and [(d[0], d[1]) for d in cover["differs"]] == [("3", "2")]


def test_an_unmarked_vendor_who_gets_a_form(shop):
    shop.vendor("Pier 9", is_1099_vendor=False)
    shop.bill("Pier 9", "9600.00", account=shop.rent)
    shop.say((f"vendor:{shop.vendors['Pier 9']}", "sort_1099", "misc:1"))
    made = form(shop, "misc", "Pier 9")
    assert line(made, "1") == ("9600.00", "exact") and [d[0] for d in made["differs"]] == ["Form"] and "no 1099 mark" in made["differs"][0][2]
    shop.put(f"/api/vendors/{shop.vendors['Pier 9']}", is_1099_vendor=True, vendor_1099_type="INT")
    assert "says 1099-INT. Set 1099 Vendor to Yes there, and the 1099 Type to MISC." in form(shop, "misc", "Pier 9")["differs"][0][2]


# -- money that goes to customers, or comes back from them --------------------------


def test_a_refund_and_a_returned_check_are_no_pay(shop):
    """Nora works for the shop and buys from it, under one name."""
    shop.vendor("Nora Finch")
    shop.bill("Nora Finch", "2100.00")
    who = shop.post("/api/customers", name="Nora Finch")["id"]
    paid = [shop.post("/api/payments", customer_id=who, date=day, amount="900.00", method="check", deposit_to_account_id=shop.ids["1000"]) for day in ("2026-03-02", "2026-03-03")]
    shop.post(f"/api/payments/{paid[0]['id']}/refund", amount="900.00", date="2026-03-20", account_id=shop.ids["1000"], reference="1101")
    shop.post(f"/api/payments/{paid[1]['id']}/return", date="2026-03-20", bank_fee="35.00", bank_fee_account_id=shop.ids["6950"])
    kinds = {t.source_type for t in shop.db.query(Transaction)}
    assert {"payment_refund", "payment_return"} <= kinds
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["exact"], p["came_in"], len(p["payments"])) == ("2100.00", True, [], 1)
    assert not [k for _, k in asked(shop) if k.startswith(("also_paid", "came_back", "unnamed_1099"))]


def test_every_paper_of_the_app_is_known():
    """An entry of a kind nobody has looked at would be read as a payment by
    its text. Look at a new one: is it pay to a vendor, and is it counted by
    itself?"""
    known = contractors._OTHER_PAPERS | {
        "adjustment", "asset_acquisition", "asset_disposal", "bank_entry", "check", "depreciation", "expense", "functional_allocation", "iif_import", "in_kind_gift", "inventory_adjustment", "item_opening",
        "job_cost", "late_fee", "manual", "qbo_ledger", "restriction_release", "bill_edit", "invoice_edit", "payment_apply",
    }  # fmt: skip
    app = Path(contractors.__file__).resolve().parents[2]
    found = {word for path in app.rglob("*.py") if "edition" not in path.parts for word in re.findall(r"source_type=[\"']([a-z_]+)[\"']", path.read_text(encoding="utf-8"))}
    found |= set(__import__("app.services.trust", fromlist=["SOURCES"]).SOURCES)
    assert {w for w in found if not w.endswith("_void")} <= known


# -- a payment applied to a journal entry -------------------------------------------


def test_a_payment_of_a_journal_entry_is_what_the_entry_was_for(shop):
    """Rent that another program had entered as a journal entry, paid here."""
    shop.vendor("Mill Yard", vendor_1099_type="MISC", vendor_1099_misc_box="1")
    shop.vendor("Old Debt")
    payable = shop.ids["2000"]
    for name, against in (("Mill Yard", shop.rent), ("Old Debt", shop.ids["3000"])):
        entry = create_journal_entry(shop.db, date(2026, 1, 5), f"From before: {name}", [{"account_id": against, "debit": D(3000), "credit": D(0)}, {"account_id": payable, "debit": D(0), "credit": D(3000)}], source_type="qbo_export_import")
        entry.vendor_id = shop.vendors[name]
        shop.db.commit()
        owed = shop.db.query(TransactionLine).filter_by(transaction_id=entry.id, account_id=payable).one()
        shop.post("/api/bill-payments", vendor_id=shop.vendors[name], date="2026-02-02", amount="3000.00", allocations=[], ledger_applications=[{"transaction_line_id": owed.id, "amount": "3000.00"}])
    now = shop.people_now()
    assert (now["Mill Yard"]["box"], now["Mill Yard"]["total"], now["Mill Yard"]["exact"], now["Mill Yard"]["payments"][0]["account"]) == ("misc:1", "3000.00", True, "Rent or Lease")
    assert (now["Old Debt"]["total"], now["Old Debt"]["needed"], now["Old Debt"]["came_in"]) == ("3000.00", True, [])  # paid this year, whenever it was owed


@pytest.mark.parametrize("name, back", [("Opening Balance Equity", False), ("Owner's Purse", True)])
def test_what_was_owed_before_is_no_money_back(shop, name, back):
    """Against the owner's equity a balance that another program had looks the
    same as money back that the owner kept. The account's name tells them apart."""
    shop.vendor("Nora Finch")
    shop.bill("Nora Finch", "4000.00")
    equity = shop.post("/api/accounts", account_number="3950", name=name, account_type="equity")["id"]
    entry = create_journal_entry(shop.db, date(2026, 5, 5), "x", [{"account_id": equity, "debit": D(500), "credit": D(0)}, {"account_id": shop.ids["2000"], "debit": D(0), "credit": D(500)}], source_type="qbo_export_import")
    entry.vendor_id = shop.vendors["Nora Finch"]
    shop.db.commit()
    shop.files("accountant")
    assert bool([k for _, k in asked(shop) if k.startswith("came_back")]) is back and shop.people_now()["Nora Finch"]["exact"] is not back


# -- a real estate brokerage --------------------------------------------------------


@pytest.fixture
def broker(shop):
    shop.put("/api/settings", company_type="real_estate", feature_brokerage="true")
    shop.plan = shop.post("/api/brokerage/plans", name="Seventy", agent_percent=70)["id"]
    return shop


def agent(shop, name) -> int:
    made = shop.post("/api/brokerage/agents", name=name, plan_id=shop.plan)
    shop.vendors[name] = made["vendor_id"]
    shop.put(f"/api/vendors/{made['vendor_id']}", tax_id=f"{len(shop.vendors) + 40}-7654321", w9_on_file=True, address1="5 Fake Road", city="Reno", state="NV", zip="89501")
    return made["id"]


def deal(shop, who, address, on="2026-06-15", **more):
    customer = shop.post("/api/customers?force=true", name=f"Seller of {address}")["id"]
    made = shop.post("/api/brokerage/deals", customer_id=customer, property_address=address, side="listing", price=400000, commission_percent=3, agents=[{"agent_id": who, "share_percent": 100, **more}])
    shop.post(f"/api/brokerage/deals/{made['id']}/close", date=on)
    return made["id"]


def test_a_commission_that_went_around_the_bank_is_counted_and_not_called_certain(broker):
    """12,000 a deal, 70% to the agent. Avery is paid at the closing table;
    Blair gets a bill, and 100 of it is kept for a desk fee."""
    avery, blair = agent(broker, "Avery Agent"), agent(broker, "Blair Broker")
    deal(broker, avery, "1 Test Lane", paid_at_closing=True)
    broker.post(f"/api/brokerage/agents/{blair}/charges", date="2026-01-01", description="Desk fee", amount=100)
    two = deal(broker, blair, "2 Test Lane")
    now = broker.people_now()
    assert (now["Avery Agent"]["total"], now["Avery Agent"]["needed"], now["Avery Agent"]["exact"]) == ("8400.00", True, False)
    assert [(r["what"], r["amount"]) for r in now["Avery Agent"]["payments"]] == [("Commission, paid at the closing", "8400.00")]
    assert now["Avery Agent"]["came_in"] == [] and not [k for _, k in asked(broker) if k.startswith(("came_back", "also_paid", "unnamed_1099"))]
    assert "Blair Broker" not in now or now["Blair Broker"]["total"] == "100.00"  # the bill is not paid yet
    bill = next(b for b in broker.client.get("/api/bills").json() if b["vendor_id"] == broker.vendors["Blair Broker"])
    broker.post("/api/bill-payments", vendor_id=broker.vendors["Blair Broker"], date="2026-06-20", amount="8300.00", allocations=[{"bill_id": bill["id"], "amount": "8300.00"}])
    made = form(broker, "nec", "Blair Broker")
    assert line(made, "1a") == ("8400.00", "proposal")
    assert ["1a", "8300.00", "The Tax Forms page leaves out commissions that did not go through your bank."] in made["differs"]
    broker.files("accountant")
    assert [t for t in broker.get("2026")["for_accountant"] if "$100.00 of it did not go through your bank" in t and t.startswith("Blair Broker")]
    # another year's, and a deal that is open again, are not in it
    deal(broker, avery, "3 Test Lane", on="2025-06-15", paid_at_closing=True)
    assert broker.people_now()["Avery Agent"]["total"] == "8400.00"
    first = next(d["id"] for d in broker.client.get("/api/brokerage/deals").json() if d["property_address"] == "1 Test Lane")
    assert broker.client.post(f"/api/brokerage/deals/{first}/reopen").status_code == 200
    assert "Avery Agent" not in {n for n, p in broker.people_now().items() if p["needed"]} and two


def test_money_held_for_others_is_no_pay(broker):
    avery = agent(broker, "Avery Agent")
    trust = broker.post("/api/accounts", name="Trust Checking", account_type="asset", bank_kind="bank")["id"]
    broker.post("/api/brokerage/trust-accounts", account_id=trust)
    customer = broker.post("/api/customers", name="A Seller")["id"]
    made = broker.post("/api/brokerage/deals", customer_id=customer, property_address="1 Test Lane", side="listing", price=400000, commission_percent=3, agents=[{"agent_id": avery, "share_percent": 100}])["id"]
    for kind, day in (("receipt", "2026-05-01"), ("other", "2026-05-20")):
        broker.post(f"/api/brokerage/deals/{made}/trust", kind=kind, account_id=trust, amount=5000, date=day, party="Avery Agent")
    assert "Avery Agent" not in broker.people_now()
    assert not [k for _, k in asked(broker) if k.startswith(("also_paid", "came_back", "unnamed_1099"))]
