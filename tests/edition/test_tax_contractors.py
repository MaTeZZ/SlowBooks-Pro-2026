"""Who gets a 1099, for how much, on which form, and what is asked."""

from datetime import date
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from app.edition.tax import contractors, season
from app.services import form_1099
from tests.edition.tax_books import Workshop


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Workshop(client, db_session)


@pytest.fixture
def full(shop):
    return shop.everybody()


def lines(shop, form, name, **more) -> dict:
    made = shop.get(f"2026/forms/{form}?who={shop.vendors[name]}")
    return {(ln["part"], ln["line"]): ln for ln in made["lines"]} | {"form": made} | more


def test_everybody_is_where_they_belong(full):
    now = full.people_now()
    seen = {n: (p["box"], p["total"], p["needed"], p["marked"], p["sure"]) for n, p in now.items()}
    assert seen == {
        "Nora Finch": ("nec:1a", "4200.00", True, True, True),
        "Tomas Reed": ("nec:1a", "2950.00", True, True, True),
        "Pier 9 Storage": ("misc:1", "9600.00", True, False, False),
        "Cobalt Supply Inc": (None, "5000.00", True, False, False),
        "Ada Finch": ("nec:1a", "1999.99", False, True, True),
        "Quill Law Office": ("nec:1a", "650.00", False, False, False),
        "Mill Yard": (None, "24000.00", True, True, False),
        "Pablo Wen": ("nec:1a", "2500.00", True, True, False),
    }
    assert now["Cobalt Supply Inc"]["suggested"] == "none:corporation" and "corporation" in now["Cobalt Supply Inc"]["why_not"]
    assert now["Tomas Reed"]["missing"] == ["No Form W-9 on file.", "No tax number.", "The address has no ZIP code."]
    assert now["Nora Finch"]["missing"] == [] and now["Nora Finch"]["tin"] == "6789" and now["Nora Finch"]["tin_kind"] == "ssn"


def test_the_money_is_the_apps_own_and_adds_up(full, db_session):
    """Payment by payment, against the app's own total and against the ledger."""
    given = season.answers(2026)
    app = form_1099.vendor_payment_totals(db_session, 2026)
    paid = dict(db_session.execute(sa.text("SELECT vendor_id, SUM(amount) FROM bill_payments WHERE pay_from_account_id IS NULL AND NOT is_voided GROUP BY vendor_id")).all())
    for p in contractors.people(db_session, 2026, given):
        assert p["total"] == app[p["vendor_id"]] == sum((r["amount"] for r in p["payments"]), D(0)), p["name"]
        assert D(str(paid[p["vendor_id"]])).quantize(D("0.01")) + sum((r["amount"] for r in p["payments"] if r["what"] == "Expense"), D(0)) == p["total"]
    nora = full.people_now()["Nora Finch"]
    assert [(r["date"], r["what"], r["number"], r["amount"]) for r in nora["payments"]] == [("2026-03-04", "Bill payment", "1044", "2100.00"), ("2026-07-19", "Expense", "", "2100.00")]
    assert [(r["what"], r["amount"]) for r in nora["left_out"]] == [("Business Visa", "300.00")]


def test_exactly_the_limit_is_enough_and_a_void_payment_is_gone(shop):
    shop.vendor("Even")
    shop.bill("Even", "1999.99")
    assert not shop.people_now()["Even"]["needed"]
    last = shop.expense("Even", "0.01")
    assert shop.people_now()["Even"]["needed"]
    assert shop.client.post(f"/api/expenses/{last['id']}/void").status_code == 200
    assert not shop.people_now()["Even"]["needed"]


def test_what_nobody_was_paid_for_is_not_on_the_page(shop):
    shop.vendor("Never Paid")
    shop.vendor("Just a Shop", is_1099_vendor=False)
    shop.bill("Just a Shop", "1999.99")
    assert shop.people_now() == {}
    assert shop.get("2026")["has"] == {"contractors": False, "payroll": False}
    assert shop.get("2026")["dates"] == [] and shop.get("2026")["questions"] == []


def test_an_answer_puts_a_vendor_where_it_says(full):
    v = full.vendors
    full.say((f"vendor:{v['Pier 9 Storage']}", "sort_1099", "misc:1"), (f"vendor:{v['Cobalt Supply Inc']}", "sort_1099", "none:corporation"),
             (f"vendor:{v['Mill Yard']}", "sort_1099", "nec"), (f"vendor:{v['Quill Law Office']}", "sort_1099", "misc:10"))  # fmt: skip
    seen = {n: (p["box"], p["needed"], p["marked"], p["sure"]) for n, p in full.people_now().items()}
    assert seen["Pier 9 Storage"] == ("misc:1", True, True, True) and seen["Cobalt Supply Inc"] == (None, False, True, True)
    assert seen["Mill Yard"] == ("nec:1a", True, True, True)
    # a settlement counts from $600, and a lawyer's own bill from $2,000
    assert seen["Quill Law Office"] == ("misc:10", True, True, True)
    full.say((f"vendor:{v['Quill Law Office']}", "sort_1099", "nec"))
    assert full.people_now()["Quill Law Office"]["needed"] is False


def test_i_dont_know_leaves_it_open(full):
    about = f"vendor:{full.vendors['Cobalt Supply Inc']}"
    full.say((about, "sort_1099", "unknown"))
    p = full.people_now()["Cobalt Supply Inc"]
    assert p["needed"] and not p["marked"] and not p["sure"]


def test_the_shops_are_asked_about_together(full):
    """One question for all of them; a vendor who comes later was not in it and
    is asked about."""
    for name in ("Birch Hardware Inc", "Dorset Paper"):
        full.vendor(name, is_1099_vendor=False)
        full.bill(name, "3000.00", account=full.supplies)
    full.files("accountant")
    asked = {(q["about"], q["key"]): q for q in full.get("2026")["questions"]}
    together = asked["company", "others_1099"]
    assert [words for _, words in together["choices"]] == ["Birch Hardware Inc, $3,000.00", "Cobalt Supply Inc, $5,000.00", "Dorset Paper, $3,000.00"]
    of = {name: f"vendor:{full.vendors[name]}" for name in ("Birch Hardware Inc", "Cobalt Supply Inc", "Dorset Paper")}
    assert all((about, "sort_1099") in asked for about in of.values())  # and one by one, for whoever likes
    full.say(("company", "others_1099", [str(full.vendors["Dorset Paper"])]))
    now = full.people_now()
    assert [(now[n]["answer"], now[n]["needed"]) for n in of] == [("none:corporation", False), ("none:corporation", False), (None, True)]
    asked = {(q["about"], q["key"]): q for q in full.get("2026")["questions"]}
    assert ("company", "others_1099") not in asked and asked[of["Dorset Paper"], "sort_1099"]["value"] == ""  # open
    for name in ("Late One Inc", "Second Mill Supply"):
        full.vendor(name, is_1099_vendor=False)
        full.bill(name, "2000.00", account=full.supplies)
    assert [words for _, words in next(q for q in full.get("2026")["questions"] if q["key"] == "others_1099")["choices"]] == ["Late One Inc, $2,000.00", "Second Mill Supply, $2,000.00"]


def test_rent_is_no_work(shop):
    """A vendor with the plain 1099 mark whose bills are all rent: a proposal,
    and never a figure on a 1099-NEC. Half rent, half work: two forms."""
    shop.vendor("Land Lord")
    shop.bill("Land Lord", "12000.00", account=shop.rent)
    p = shop.people_now()["Land Lord"]
    assert (p["box"], p["sure"]) == ("misc:1", False) and "what the money was for" in p["missing"][0]
    assert lines(shop, "nec", "Land Lord")["Amounts", "1a"]["value"] is None
    shop.vendor("Both Ways")
    shop.bill("Both Ways", "3000.00", account=shop.rent)
    shop.bill("Both Ways", "4000.00")
    p = shop.people_now()["Both Ways"]
    assert not p["sure"] and "$3,000.00 of it is booked as rent and $4,000.00 is not" in p["missing"][-1]
    assert lines(shop, "nec", "Both Ways")["Amounts", "1a"]["state"] == "proposal"


def test_a_sum_that_is_not_the_apps_own_is_stopped(full, monkeypatch):
    nora = full.vendors["Nora Finch"]
    assert not [text for level, text in lines(full, "nec", "Nora Finch")["form"]["checks"] if level == "stop"]
    monkeypatch.setattr(form_1099, "vendor_payment_totals", lambda db, year: {nora: D("4200.01")})
    assert [text for level, text in lines(full, "nec", "Nora Finch")["form"]["checks"] if level == "stop"]


def test_a_lawyer_marked_for_a_1099_misc(shop):
    shop.vendor("Quill Law Office", vendor_1099_type="MISC")
    shop.bill("Quill Law Office", "650.00")
    p = shop.people_now()["Quill Law Office"]
    assert (p["box"], p["needed"], p["sure"]) == ("misc:10", True, False)


def test_abroad_and_in_another_currency_is_not_certain(shop, db_session):
    shop.vendor("Lucie Marchand", country="CA")
    shop.bill("Lucie Marchand", "3000.00")
    shop.vendor("Euro Paid")
    shop.bill("Euro Paid", "3000.00")
    db_session.execute(sa.text("UPDATE bill_payments SET currency = 'EUR' WHERE vendor_id = :v"), {"v": shop.vendors["Euro Paid"]})
    db_session.commit()
    now = shop.people_now()
    assert not now["Lucie Marchand"]["sure"] and "outside the United States" in now["Lucie Marchand"]["missing"][0]
    assert not now["Euro Paid"]["sure"] and "another currency" in now["Euro Paid"]["missing"][0]
    assert lines(shop, "nec", "Euro Paid")["Amounts", "1a"]["state"] == "proposal"


def test_somebody_below_the_limit_is_nothing_to_file(shop):
    shop.vendor("Ada")
    shop.bill("Ada", "1999.99")
    assert shop.get("2026")["has"]["contractors"] is False and shop.people_now()["Ada"]["needed"] is False


def test_royalties_count_from_ten_dollars(shop, client):
    royalty = shop.post("/api/accounts", account_number="6970", name="Royalties", account_type="expense")["id"]
    shop.vendor("Song Writer", vendor_1099_type="MISC")
    shop.bill("Song Writer", "10.00", account=royalty)
    p = shop.people_now()["Song Writer"]
    assert (p["box"], p["needed"], p["limit"]) == ("misc:2", True, "10.00")


def test_a_payment_app_is_asked_about_and_then_left_out(full):
    p = full.people_now()["Pablo Wen"]
    assert not p["sure"] and "$800.00 was paid from a payment app" in p["missing"][0]
    assert lines(full, "nec", "Pablo Wen")["Amounts", "1a"]["state"] == "proposal"
    full.say(("company", "pay_app_account", [str(full.paypal)]))
    p = full.people_now()["Pablo Wen"]
    assert (p["total"], p["needed"], [r["what"] for r in p["left_out"]]) == ("1700.00", False, ["PayPal"])
    made = lines(full, "nec", "Pablo Wen")["form"]
    assert made["differs"] == [["1a", "2500.00", "The Tax Forms page also counts what you paid through a payment app."]]
    full.say(("company", "pay_app_account", []))  # ticked none: they are ordinary accounts
    p = full.people_now()["Pablo Wen"]
    assert (p["total"], p["needed"], p["sure"], p["missing"]) == ("2500.00", True, True, [])


def test_a_1099_nec_line_by_line(full):
    full.say(("company", "withheld_24", "no"), ("company", "legal_name_ok", "Lena Ortiz"))
    seen = lines(full, "nec", "Nora Finch")
    got = {k: ln["value"] for k, ln in seen.items() if k != "form" and ln["value"] is not None}
    assert got == {
        ("Payer", "Name"): "Lena Ortiz", ("Payer", "Street"): "1 Test Street", ("Payer", "Room"): "Suite 9", ("Payer", "City"): "Fresno", ("Payer", "Phone"): "555-0100",
        ("Payer", "State"): "CA", ("Payer", "ZIP"): "93650", ("Payer", "TIN"): "12-3456789",
        ("Recipient", "TIN"): "123-45-6789", ("Recipient", "Kind"): "SSN", ("Recipient", "Name"): "Nora Finch", ("Recipient", "Street"): "5 Fake Road",
        ("Recipient", "City"): "Reno", ("Recipient", "State"): "NV", ("Recipient", "ZIP"): "89501", ("Amounts", "Year"): "2026", ("Amounts", "1a"): "4200.00",
    }  # fmt: skip
    for box in ("1b", "1c", "1d", "2", "3", "4", "5", "6", "7"):
        assert seen["Amounts", box]["state"] == "blank" and seen["Amounts", box]["note"], box
    assert "$300.00 paid by card" in seen["Amounts", "1a"]["note"]
    assert ["ok", "2 payments add up to $4,200.00."] in seen["form"]["checks"]


def test_what_is_not_known_is_never_blank_or_certain(full):
    seen = lines(full, "nec", "Tomas Reed")
    assert seen["Recipient", "TIN"]["state"] == seen["Recipient", "ZIP"]["state"] == seen["Amounts", "4"]["state"] == "ask"
    assert (seen["Amounts", "4"]["about"], seen["Amounts", "4"]["key"]) == ("company", "withheld_24")
    assert seen["Recipient", "Name"]["state"] == "proposal" and seen["Recipient", "Name 2"]["value"] == "Reed Finishing"
    assert seen["Payer", "Name"]["state"] == "proposal" and seen["Payer", "Name"]["key"] == "legal_name_ok"
    assert {q["key"] for q in seen["form"]["questions"]} == {"withheld_24", "legal_name_ok"}


def test_a_nonsense_tax_number_is_none(shop):
    for n, bad in enumerate(("000-00-0000", "12-34567", "ask him", "12-3456789 or 98-7654321", "111111111")):
        shop.vendor(f"V{n}", tax_id=bad)
        shop.bill(f"V{n}", "2500.00")
    for p in shop.people_now().values():
        assert p["tin"] is None and "nine digits" in p["missing"][0]


def test_tax_held_back(full):
    nora = f"vendor:{full.vendors['Nora Finch']}"
    small = f"vendor:{full.vendors['Ada Finch']}"
    assert "945" not in [d["item"] for d in full.get("2026")["dates"]]
    full.say(("company", "withheld_24", "yes"), (nora, "withheld_24", "1,008"))
    assert lines(full, "nec", "Nora Finch")["Amounts", "4"]["value"] == "1008.00"
    assert "945" in [d["item"] for d in full.get("2026")["dates"]]
    assert small not in [q["about"] for q in full.get("2026")["questions"]]  # below the limit: one question for all of those


def test_a_1099_misc_has_the_sum_in_the_right_box(full):
    pier = f"vendor:{full.vendors['Pier 9 Storage']}"
    seen = lines(full, "misc", "Pier 9 Storage")
    assert (seen["Amounts", "1"]["value"], seen["Amounts", "1"]["state"], seen["Amounts", "1"]["key"]) == ("9600.00", "proposal", "sort_1099")
    full.say((pier, "sort_1099", "misc:1"))
    seen = lines(full, "misc", "Pier 9 Storage")
    assert seen["Amounts", "1"]["state"] == "exact"
    assert [k for k, ln in seen.items() if k != "form" and k[0] == "Amounts" and ln["value"]] == [("Amounts", "Year"), ("Amounts", "1")]
    seen = lines(full, "misc", "Mill Yard")  # nobody has said what it was for
    assert ["stop", "First say what the money was for."] in seen["form"]["checks"]
    assert not [k for k, ln in seen.items() if k != "form" and k[0] == "Amounts" and k[1] != "Year" and ln["value"]]


def test_form_1096_counts_what_is_decided(full):
    v = full.vendors
    made = {ln["line"]: ln for ln in full.get("2026/forms/1096?period=nec")["lines"]}
    assert (made["3"]["value"], made["5"]["value"], made["5"]["state"]) == ("3", "9650.00", "proposal")  # 4200 + 2950 + 2500
    assert "Pier 9 Storage" in made["3"]["note"] and made["6"]["label"] == "1099-NEC, 71"
    full.say((f"vendor:{v['Pier 9 Storage']}", "sort_1099", "misc:1"), (f"vendor:{v['Cobalt Supply Inc']}", "sort_1099", "none:goods"), (f"vendor:{v['Mill Yard']}", "sort_1099", "misc:3"),
             (f"vendor:{v['Quill Law Office']}", "sort_1099", "nec"), ("company", "pay_app_account", []), ("company", "withheld_24", "no"))  # fmt: skip
    made = full.get("2026/forms/1096?period=misc")
    by = {ln["line"]: ln for ln in made["lines"]}
    assert (by["3"]["value"], by["5"]["value"], by["5"]["state"], by["6"]["label"]) == ("2", "33600.00", "exact", "1099-MISC, 95")
    assert any("Ogden, UT 84201" in text for _, text in made["checks"])  # California, typed out in Settings


def test_ten_forms_go_online(shop):
    for n, name in enumerate("Abbot Brandt Cuevas Dorsey Eklund Farrow Gomez Hughes Irving Jansen".split()):
        shop.vendor(name)
        shop.bill(name, "2000.00")
        if n == 8:
            shop.files("me")
            assert not [w for w in shop.get("2026")["warnings"] if "sent online" in w]
    made = shop.get("2026/forms/1096")
    assert any(level == "stop" and "10 forms or more" in text for level, text in made["checks"])
    assert [w for w in shop.get("2026")["warnings"] if "sent online" in w]
    assert "order" not in [d["item"] for d in shop.get("2026")["dates"]]


def test_forms_made_elsewhere_count_too(shop):
    shop.vendor("Helper")
    shop.bill("Helper", "2000.00")
    shop.files("me")
    assert not [w for w in shop.get("2026")["warnings"] if "sent online" in w]
    for bad in ("nine", "²", "-1", "99999"):
        shop.say(("company", "other_forms", bad), status=422)
    shop.say(("company", "other_forms", "9"))
    assert [w for w in shop.get("2026")["warnings"] if "sent online" in w]


# -- payments booked anywhere, and payments that name nobody ---------------------


def asked(shop) -> dict:
    return {(q["about"], q["key"]): q for q in shop.get("2026")["questions"]}


def box(shop, name, line="1a", form="nec"):
    ln = lines(shop, form, name)["Amounts", line]
    return ln["value"], ln["state"]


def bank(shop, name, amount, account, on="2026-05-05", **more):
    return shop.post("/api/banking/transactions", account_id=shop.ids["1000"], date=on, amount=amount, category_account_id=account, **({"vendor_id": shop.vendors[name]} if name else {}), **more)


def journal(shop, text, amount, account=None, on="2026-07-07"):
    return shop.post("/api/journal", date=on, description=text, lines=[{"account_id": account or shop.work, "debit": amount, "credit": "0"}, {"account_id": shop.ids["1000"], "debit": "0", "credit": amount}])


def test_work_booked_as_equipment_counts_in_full_and_is_asked_about(shop):
    """The IRS asks what was paid, not how it was booked: an expense, a bank
    entry and a bill on Equipment are the same money."""
    equipment = shop.ids["1500"]
    shop.vendor("Deck Half")
    shop.expense("Deck Half", "2500.00")
    shop.expense("Deck Half", "7000.00", account=equipment)
    shop.vendor("Bank Paid")
    bank(shop, "Bank Paid", -9000, equipment)
    shop.vendor("Billed Bob")
    shop.bill("Billed Bob", "15000.00", account=equipment)
    shop.vendor("Nobody Marked", is_1099_vendor=False)
    shop.expense("Nobody Marked", "15000.00", account=equipment)
    now = shop.people_now()
    assert {n: (p["total"], p["needed"], p["sure"]) for n, p in now.items()} == {
        "Deck Half": ("9500.00", True, False), "Bank Paid": ("9000.00", True, False), "Billed Bob": ("15000.00", True, False), "Nobody Marked": ("15000.00", True, False),
    }  # fmt: skip
    assert "$7,000.00 of it is booked as Equipment" in now["Deck Half"]["missing"][0] and now["Deck Half"]["payments"][1]["account"] == "Equipment"
    assert "Booked as Equipment" in now["Nobody Marked"]["why_not"]
    assert box(shop, "Deck Half") == ("9500.00", "proposal")
    differs = lines(shop, "nec", "Deck Half")["form"]["differs"]
    assert differs == [["1a", "2500.00", "The Tax Forms page leaves out what is booked as Equipment."]]
    shop.files("accountant")
    half, billed = (f"vendor:{shop.vendors[n]}" for n in ("Deck Half", "Billed Bob"))
    assert "Was that pay" in asked(shop)[half, f"was_pay:{equipment}:700000"]["text"]
    shop.say((half, f"was_pay:{equipment}:700000", "yes"), (billed, f"was_pay:{equipment}:1500000", "no"))
    assert box(shop, "Deck Half") == ("9500.00", "exact")
    billed_now = shop.people_now()["Billed Bob"]
    assert (billed_now["total"], billed_now["needed"], billed_now["sure"]) == ("0.00", False, True)
    assert asked(shop)[billed, f"was_pay:{equipment}=no"]["value"] == "no"  # and can be taken back
    assert "$15,000.00 booked as Equipment is not in it" in lines(shop, "nec", "Billed Bob")["Amounts", "1a"]["note"]


def test_a_loan_paid_back_and_the_owners_money_are_no_pay(shop):
    loan = shop.post("/api/accounts", account_number="2450", name="Loan from Ray", account_type="liability")["id"]
    shop.vendor("Ray Lender")
    shop.expense("Ray Lender", "2100.00")
    bank(shop, "Ray Lender", -5000, loan)
    bank(shop, "Ray Lender", -400, shop.ids["3100"])
    p = shop.people_now()["Ray Lender"]
    assert (p["total"], p["sure"], [r["amount"] for r in p["payments"]]) == ("2100.00", True, ["2100.00"])
    assert "$5,400.00 booked as Loan from Ray, Owner's Draw is not in it" in lines(shop, "nec", "Ray Lender")["Amounts", "1a"]["note"]


def test_the_part_held_back_in_a_split_makes_the_pay_no_smaller(shop):
    shop.vendor("Split Sue")
    shop.post("/api/banking/transactions", account_id=shop.ids["1000"], date="2026-05-05", amount=-1900, vendor_id=shop.vendors["Split Sue"],
              splits=[{"category_account_id": shop.work, "amount": "-2500"}, {"category_account_id": shop.ids["2500"], "amount": "600"}])  # fmt: skip
    assert shop.people_now()["Split Sue"]["total"] == "2500.00"


def test_a_bill_paid_straight_from_the_bank_counts(shop):
    shop.vendor("Open Bill")
    shop.post("/api/bills", vendor_id=shop.vendors["Open Bill"], bill_number="AP1", date="2026-05-01", lines=[{"account_id": shop.work, "description": "x", "quantity": 1, "rate": "3000.00"}])
    bank(shop, "Open Bill", -3000, shop.ids["2000"])
    p = shop.people_now()["Open Bill"]
    assert (p["total"], p["needed"], p["sure"]) == ("3000.00", True, True)
    assert "bills paid straight from the bank" in lines(shop, "nec", "Open Bill")["form"]["differs"][0][2]


IIF = "\n".join("\t".join(row) for row in [
    ["!TRNS", "TRNSID", "TRNSTYPE", "DATE", "ACCNT", "NAME", "AMOUNT", "DOCNUM", "MEMO"], ["!SPL", "SPLID", "TRNSTYPE", "DATE", "ACCNT", "NAME", "AMOUNT", "DOCNUM", "MEMO"], ["!ENDTRNS"],
    ["TRNS", "1", "CHECK", "3/4/2026", "Checking", "Oak Framing", "-8000.00", "1201", "framing"], ["SPL", "2", "CHECK", "3/4/2026", "Subcontractor Costs", "Oak Framing", "8000.00", "1201", "framing"], ["ENDTRNS"],
    ["TRNS", "3", "BILLPMT", "4/4/2026", "Checking", "Oak Framing", "-5000.00", "1202", "bill"], ["SPL", "4", "BILLPMT", "4/4/2026", "Accounts Payable", "Oak Framing", "5000.00", "1202", "bill"], ["ENDTRNS"],
]) + "\n"  # fmt: skip


def test_what_quickbooks_and_a_journal_entry_paid_is_found_by_the_name(shop):
    shop.vendor("Oak Framing")
    answer = shop.client.post("/api/iif/import", files={"file": ("x.iif", IIF, "text/plain")})
    assert answer.status_code == 200 and answer.json()["ledger_entries"] == 2
    journal(shop, "Paid Oak Framing for the porch", "6000.00")
    gone = journal(shop, "Paid Oak Framing twice", "700.00")
    assert shop.client.post(f"/api/journal/{gone['id']}/void", json={}).status_code == 200
    shop.files("accountant")
    p = shop.people_now()["Oak Framing"]
    assert (p["total"], p["needed"], p["sure"], len(p["payments"])) == ("19000.00", True, False, 3)
    about, key = f"vendor:{shop.vendors['Oak Framing']}", "also_paid:1400000"  # the import kept the vendor of the bill payment
    assert "2 payments have the name Oak Framing in the text, $14,000.00" in asked(shop)[about, key]["text"]
    shop.say((about, key, "yes"))
    assert box(shop, "Oak Framing") == ("19000.00", "exact")
    journal(shop, "Oak Framing, the last part", "100.00", on="2026-12-30")  # what comes later is asked about by itself
    assert not shop.people_now()["Oak Framing"]["sure"] and asked(shop)[about, "also_paid=yes"]["value"] == "yes"
    assert asked(shop)[about, "also_paid:10000"]["text"].startswith("1 payment has the name Oak Framing in the text since ")
    shop.say((about, "also_paid:10000", "no"))
    p = shop.people_now()["Oak Framing"]
    assert p["total"] == "19000.00" and "$100.00 of payments name nobody" in p["missing"][0]
    shop.say((about, "also_paid=yes", "no"))  # and all of it was somebody else's
    assert shop.people_now()["Oak Framing"]["total"] == "5000.00" and [k for a, k in asked(shop) if k.startswith("also_paid")] == ["also_paid=no"]


def test_payments_that_name_nobody_leave_every_sum_open_until_somebody_says(shop, db_session):
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "2500.00")
    bank(shop, None, -4000, shop.work, payee="Zelle O. Framer")
    shop.post("/api/expenses", date="2026-05-05", payee="Jane Nobody", expense_account_id=shop.rent, paid_from_account_id=shop.ids["1000"], amount="7000.00")
    bank(shop, None, -900, shop.ids["6900"], payee="City Power")  # nobody gets a 1099 for utilities
    shop.expense("Nora Finch", "10.00", on="2025-12-31")
    found = contractors.unnamed(db_session, 2026, season.answers(2026))
    assert (found["total"], len(found["payments"]), found["open"]) == (D("11000.00"), 2, True) and list(found["accounts"]) == ["Rent or Lease", "Subcontractor Costs"]
    assert box(shop, "Nora Finch") == ("2500.00", "proposal")
    shop.files("accountant")
    key = ("company", "unnamed_1099:1100000")
    q = asked(shop)[key]
    assert "2 payments name no vendor, $11,000.00 in all" in q["text"] and q["kind"] == "payments"
    assert [(r["date"], r["text"], r["account"], r["amount"], r["who"]) for r in q["items"]] == [("2026-05-05", "Expense: Jane Nobody", "Rent or Lease", "7000.00", None), ("2026-05-05", "Zelle O. Framer", "Subcontractor Costs", "4000.00", None)]
    shop.say((*key, "yes"), status=422)
    shop.say((*key, "unknown"))
    assert not shop.people_now()["Nora Finch"]["sure"]  # they still name nobody
    shop.say(("company", "unnamed_1099=unknown", "no"))
    assert box(shop, "Nora Finch") == ("2500.00", "exact")


def test_with_nobody_on_the_page_the_payments_without_a_name_are_asked_about(shop, db_session):
    bank(shop, None, -1999, shop.work, payee="Zelle O. Framer")
    assert asked(shop) == {}  # too little for a form, whoever got it
    bank(shop, None, -1, shop.work, payee="Zelle O. Framer")
    given = season.answers(2026)
    assert [q.key for q in contractors.questions(db_session, 2026, given, contractors.people(db_session, 2026, given))] == ["unnamed_1099:200000"]
    assert contractors.asks_anyway(db_session, 2026, given, [])
    shop.files("accountant")
    shop.say(("company", "unnamed_1099:200000", "no"))
    assert not contractors.asks_anyway(db_session, 2026, season.answers(2026), [])


def test_a_shop_in_the_text_of_a_bank_line_is_nobody_for_a_1099(shop):
    shop.vendor("Corner Hardware", is_1099_vendor=False)
    bank(shop, None, -5000, shop.supplies, payee="CORNER HARDWARE 0442")
    assert shop.people_now() == {}


# -- one person, one limit; one form for each kind --------------------------------


def test_two_vendor_pages_with_one_tax_number_are_one_person(shop):
    for name, amount, tin in (("Joe Smith", "1500.00", "123-45-6789"), ("Hilltop Painting", "1500.00", "123 45 6789"), ("Lone Wolf", "1500.00", "123-45-6780")):
        shop.vendor(name, tax_id=tin)
        shop.expense(name, amount)
    now = shop.people_now()
    assert [(now[n]["total"], now[n]["needed"], now[n]["sure"]) for n in now] == [("1500.00", True, False), ("1500.00", True, False), ("1500.00", False, True)]
    assert "Joe Smith has the same tax number" in now["Hilltop Painting"]["missing"][-1] and "$3,000.00" in now["Hilltop Painting"]["missing"][-1]
    made = {ln["line"]: ln for ln in shop.get("2026/forms/1096")["lines"]}
    assert (made["3"]["value"], made["5"]["value"], made["5"]["state"]) == ("1", "3000.00", "proposal")
    shop.vendor("Joe Again", tax_id="123-45-6789", is_1099_vendor=False)
    shop.expense("Joe Again", "10.00")
    assert shop.people_now()["Joe Again"]["marked"] is False  # nobody marked him, and he is on the page


def test_rent_and_work_each_have_their_own_limit(shop):
    for name, rent, work in (("Even Split", "1500.00", "1500.00"), ("Mostly Work", "1500.00", "4500.00"), ("Rent Mostly", "9000.00", "3000.00")):
        shop.vendor(name)
        shop.expense(name, rent, account=shop.rent)
        shop.expense(name, work)
    now = shop.people_now()
    # by their accounts each is too little; if it was one kind of money, a form is due
    assert (now["Even Split"]["needed"], now["Even Split"]["asks_sort"], now["Even Split"]["sure"]) == (False, True, False) and "Together it is enough for one" in now["Even Split"]["missing"][0]
    assert box(shop, "Even Split") == ("1500.00", "proposal")
    assert "$1,500.00 for the rent is too little for a form" in now["Mostly Work"]["missing"][0]
    assert "two forms" in now["Rent Mostly"]["missing"][0] and now["Rent Mostly"]["suggested"] == "both"
    assert box(shop, "Rent Mostly") == ("3000.00", "proposal") and box(shop, "Rent Mostly", "1", "misc") == ("9000.00", "proposal")
    rows = contractors.people(shop.db, 2026, {})
    assert contractors.count(rows) == 3  # one for Mostly Work, two for Rent Mostly
    shop.say(*((f"vendor:{shop.vendors[n]}", "sort_1099", "both") for n in ("Even Split", "Mostly Work", "Rent Mostly")))
    rows = [(p["name"], p["box"], p["total"], p["needed"], p["sure"]) for p in shop.get("2026/contractors")["people"]]
    assert rows == [
        ("Even Split", "misc:1", "1500.00", False, True), ("Even Split", "nec:1a", "1500.00", False, True), ("Mostly Work", "misc:1", "1500.00", False, True), ("Mostly Work", "nec:1a", "4500.00", True, True),
        ("Rent Mostly", "misc:1", "9000.00", True, True), ("Rent Mostly", "nec:1a", "3000.00", True, True),
    ]  # fmt: skip
    assert box(shop, "Rent Mostly") == ("3000.00", "exact") and box(shop, "Rent Mostly", "1", "misc") == ("9000.00", "exact")
    assert shop.get("2026/forms/1096")["lines"][-2]["value"] == "7500.00"
    about = f"vendor:{shop.vendors['Rent Mostly']}"
    shop.say((about, "sort_1099", "misc:1"))  # all of it was rent
    rows = lambda: [(p["box"], p["total"], p["sure"]) for p in shop.get("2026/contractors")["people"] if p["name"] == "Rent Mostly"]  # noqa: E731
    assert rows() == [("misc:1", "9000.00", False), ("nec:1a", "3000.00", False)]
    shop.files("accountant")
    assert "$3,000.00 that you paid Rent Mostly is not booked as rent. Was it rent all the same?" == asked(shop)[about, "all_one:300000"]["text"]
    shop.say((about, "all_one:300000", "yes"))
    assert rows() == [("misc:1", "12000.00", True)]
    shop.expense("Rent Mostly", "1400.00")  # work that comes after the answer is no rent unseen
    assert rows() == [("misc:1", "12000.00", False), ("nec:1a", "1400.00", False)]
    assert "$1,400.00 that you paid Rent Mostly since " in asked(shop)[about, "all_one:140000"]["text"]
    shop.say((about, "all_one:140000", "no"))
    assert rows() == [("misc:1", "12000.00", True), ("nec:1a", "1400.00", True)]
    shop.say((about, "all_one=yes", "no"))
    assert rows() == [("misc:1", "9000.00", True), ("nec:1a", "4400.00", True)]


# -- 24% held back ----------------------------------------------------------------


def test_the_form_wants_the_price_before_the_tax_was_held_back(shop):
    shop.vendor("Net Big")
    shop.expense("Net Big", "7600.00")
    about = f"vendor:{shop.vendors['Net Big']}"
    shop.say(("company", "withheld_24", "yes"))
    assert box(shop, "Net Big") == ("7600.00", "proposal")  # nobody has said how much
    shop.say((about, "withheld_24", "2400"))
    assert box(shop, "Net Big") == ("10000.00", "proposal")
    assert "$7,600.00 paid out and $2,400.00 held back" in lines(shop, "nec", "Net Big")["Amounts", "1a"]["note"]
    shop.files("me")
    assert asked(shop)[about, "withheld_in"]["suggested"] == "net"
    shop.say((about, "withheld_in", "net"))
    assert box(shop, "Net Big") == ("10000.00", "exact") and box(shop, "Net Big", "4") == ("2400.00", "exact")
    assert {ln["line"]: ln["value"] for ln in shop.get("2026/forms/1096")["lines"]}["5"] == "10000.00"
    shop.say((about, "withheld_in", "gross"))
    assert box(shop, "Net Big") == ("7600.00", "exact")
    shop.say(("company", "withheld_24", "no"))  # and it was a mistake
    assert box(shop, "Net Big") == ("7600.00", "exact") and box(shop, "Net Big", "4") == (None, "blank")
    assert "945" not in [d["item"] for d in shop.get("2026")["dates"]]


def test_tax_held_back_from_somebody_small_makes_a_form_due(shop):
    shop.vendor("Small Held")
    shop.expense("Small Held", "1140.00")
    shop.vendor("Small Free")
    shop.expense("Small Free", "100.00")
    small = f"vendor:{shop.vendors['Small Held']}"
    shop.files("me")
    shop.say(("company", "withheld_24", "yes"), ("company", "withheld_small", [str(shop.vendors["Small Held"])]), (small, "withheld_24", "360"), (small, "withheld_in", "net"))
    now = shop.people_now()
    assert (now["Small Held"]["needed"], now["Small Held"]["total"], now["Small Held"]["sure"]) == (True, "1500.00", True) and not now["Small Free"]["needed"]
    assert box(shop, "Small Held", "4") == ("360.00", "exact") and "945" in [d["item"] for d in shop.get("2026")["dates"]]
    shop.say((f"vendor:{shop.vendors['Small Free']}", "withheld_24", "24"), status=404)  # not ticked


# -- cards, currencies, the year ----------------------------------------------------


def test_a_bill_paid_by_card_from_a_bank_account_is_asked_about(shop):
    shop.vendor("Debit Method")
    shop.expense("Debit Method", "2010.00")
    for n, how in enumerate(("credit_card", "debit_card", "check")):
        bill = shop.post("/api/bills", vendor_id=shop.vendors["Debit Method"], bill_number=f"C{n}", date="2026-06-01", lines=[{"account_id": shop.work, "description": "x", "quantity": 1, "rate": "3000.00"}])
        shop.post("/api/bill-payments", vendor_id=shop.vendors["Debit Method"], date="2026-06-01", amount="3000.00", method=how, allocations=[{"bill_id": bill["id"], "amount": "3000.00"}])
    about = f"vendor:{shop.vendors['Debit Method']}"
    assert box(shop, "Debit Method") == ("11010.00", "proposal")
    shop.files("accountant")
    assert "$6,000.00 that you paid Debit Method looks as if it was paid by card" in asked(shop)[about, "card_paid:600000"]["text"]
    shop.say((about, "card_paid:600000", "yes"))
    p = shop.people_now()["Debit Method"]
    assert (p["total"], p["sure"], [(r["what"], r["amount"]) for r in p["left_out"]]) == ("5010.00", True, [("Paid by card or payment app", "3000.00")] * 2)
    assert "by card or payment app from a bank account" in lines(shop, "nec", "Debit Method")["form"]["differs"][0][2]
    shop.say((about, "card_paid=yes", "no"))
    assert box(shop, "Debit Method") == ("11010.00", "exact")


def test_another_currency_is_counted_in_dollars(shop):
    for name, rate, amount in (("London Lad", "1.33", "1900.00"), ("Merida Works", "0.055", "30000.00")):
        shop.vendor(name)
        bill = shop.post("/api/bills", vendor_id=shop.vendors[name], bill_number=name, date="2026-06-01", currency="GBP" if rate == "1.33" else "MXN", exchange_rate=rate, lines=[{"account_id": shop.work, "description": "x", "quantity": 1, "rate": amount}])
        shop.post("/api/bill-payments", vendor_id=shop.vendors[name], date="2026-06-02", amount=amount, currency=bill["currency"], exchange_rate=rate, allocations=[{"bill_id": bill["id"], "amount": amount}])
    now = shop.people_now()
    assert (now["London Lad"]["total"], now["London Lad"]["needed"], now["London Lad"]["sure"]) == ("2527.00", True, True)
    assert (now["Merida Works"]["total"], now["Merida Works"]["needed"]) == ("1650.00", False)
    assert now["London Lad"]["payments"][0]["what"] == "Bill payment, 1,900.00 GBP at 1.33"
    assert "as if they were dollars" in lines(shop, "nec", "London Lad")["form"]["differs"][0][2]


@pytest.fixture
def july(client, seed_accounts, db_session, monkeypatch):
    """A company that came in the middle of the year."""
    monkeypatch.setattr(Workshop, "starts", lambda self: self.post("/api/opening-balances", date="2026-06-30", lines=[{"account_id": self.ids["1000"], "amount": "40000.00"}], auto_balance_account_id=self.ids["3200"]))
    made = Workshop(client, db_session)
    made.vendor("Lark Lane Rentals", vendor_1099_type="MISC")
    for month in range(7, 13):
        made.bill("Lark Lane Rentals", "1200.00", f"2026-{month:02d}-01", account=made.rent)
    made.vendor("Hugo Penn")
    made.expense("Hugo Penn", "1500.00", "2026-08-02")
    made.vendor("Spring Only")
    return made


def test_books_that_start_in_july_ask_for_the_first_half_of_the_year(july):
    lark, hugo, spring = (f"vendor:{july.vendors[n]}" for n in ("Lark Lane Rentals", "Hugo Penn", "Spring Only"))
    july.files("accountant")
    july.say((lark, "sort_1099", "misc:1"))
    now = july.people_now()
    assert not now["Lark Lane Rentals"]["sure"] and not now["Hugo Penn"]["sure"]
    assert "The books start after June 30, 2026" in now["Hugo Penn"]["missing"][-1]
    assert "from January 1 to June 30, 2026" in asked(july)["company", "earlier_1099"]["text"]
    july.say(("company", "earlier_1099", "yes"))
    assert {a for a, k in asked(july) if k == "earlier_1099"} == {"company", lark, hugo, spring}
    assert not july.people_now()["Hugo Penn"]["sure"]
    july.say((lark, "earlier_1099", "7200"), (hugo, "earlier_1099", "600"), (spring, "earlier_1099", "0"))
    now = july.people_now()
    assert {n: (p["total"], p["needed"], p["sure"]) for n, p in now.items()} == {"Lark Lane Rentals": ("14400.00", True, True), "Hugo Penn": ("2100.00", True, True), "Spring Only": ("0.00", False, True)}
    assert (now["Hugo Penn"]["payments"][0]["date"], now["Hugo Penn"]["payments"][0]["amount"]) == ("2026-06-30", "600.00")
    assert "before the books start" in lines(july, "nec", "Hugo Penn")["form"]["differs"][0][2]
    july.expense("Lark Lane Rentals", "2500.00", "2026-11-02")  # and some work: nobody knows what the money before was for
    assert "Some of it may be rent" in " ".join(july.people_now()["Lark Lane Rentals"]["missing"])
    july.say(("company", "earlier_1099", "no"))
    assert july.people_now()["Hugo Penn"]["total"] == "1500.00" and july.people_now()["Hugo Penn"]["sure"]


@pytest.mark.parametrize("opened, first, answer", [
    ("2025-12-31", "2026-03-04", None), ("2026-01-01", "2026-03-04", None), ("2026-06-30", "2026-07-01", date(2026, 6, 30)), ("2026-06-30", "2026-02-01", date(2026, 1, 31)),
    (None, "2026-03-04", date(2026, 3, 3)), (None, "2026-01-31", None), (None, "2025-11-01", None), (None, None, None),
])  # fmt: skip
def test_where_the_books_start(client, seed_accounts, db_session, monkeypatch, opened, first, answer):
    monkeypatch.setattr(Workshop, "starts", lambda self: None)
    shop = Workshop(client, db_session)
    if opened:
        shop.post("/api/opening-balances", date=opened, lines=[{"account_id": shop.ids["1000"], "amount": "40.00"}], auto_balance_account_id=shop.ids["3200"])
    shop.vendor("Nora Finch")
    if first:
        shop.expense("Nora Finch", "10.00", first)
        shop.expense("Nora Finch", "10.00", "2026-12-01")
    assert contractors.books_from(db_session, 2026) == answer


def test_form_1096_counts_the_w2s_and_then_gives_no_address(full):
    """Ten together, 1099 and W-2: paper is not allowed (26 CFR 301.6011-2)."""
    given = season.answers(2026)
    n = contractors.count(contractors.people(full.db, 2026, given))
    full.payroll(months=[1])  # two people
    full.files("me")
    full.say(("company", "other_forms", str(7 - n)))
    assert not any(level == "stop" for level, _ in full.get("2026/forms/1096")["checks"])
    full.say(("company", "other_forms", str(8 - n)))
    checks = full.get("2026/forms/1096")["checks"]
    assert checks[-1][0] == "stop" and "W-2s and forms made elsewhere counted" in checks[-1][1] and not any("Mail it" in text for _, text in checks)


# -- what the accountant reads ----------------------------------------------------


def test_the_words_beside_the_question(shop):
    shop.vendor("Dale Moss Hauling", is_1099_vendor=False)
    shop.expense("Dale Moss Hauling", "3400.00")
    shop.vendor("Metro Property Management LLC", vendor_1099_type="MISC")
    shop.expense("Metro Property Management LLC", "9000.00", account=shop.rent)
    shop.vendor("Travel Tia")
    shop.expense("Travel Tia", "1500.00")
    shop.expense("Travel Tia", "900.00", account=shop.ids["6140"])
    shop.vendor("Quill Law Office", vendor_1099_type="MISC")
    shop.expense("Quill Law Office", "50000.00")
    shop.files("accountant")
    now, asks = shop.people_now(), asked(shop)
    assert now["Dale Moss Hauling"]["why_not"].startswith("Booked as Subcontractor Costs. A person or a partnership that worked for you gets one.")
    assert "property manager" in asks[f"vendor:{shop.vendors['Metro Property Management LLC']}", "sort_1099"]["help"]
    assert not now["Travel Tia"]["sure"] and "$900.00 of it is booked as" in now["Travel Tia"]["missing"][0]
    tia = f"vendor:{shop.vendors['Travel Tia']}"
    assert "receipts" in asks[tia, f"was_pay:{shop.ids['6140']}:90000"]["help"]
    shop.say((tia, f"was_pay:{shop.ids['6140']}:90000", "no"))
    assert (shop.people_now()["Travel Tia"]["total"], shop.people_now()["Travel Tia"]["needed"]) == ("1500.00", False)
    assert "may need a 1099-MISC too" in asks[f"vendor:{shop.vendors['Quill Law Office']}", "sort_1099"]["help"]
    shop.say((f"vendor:{shop.vendors['Quill Law Office']}", "sort_1099", "misc:10"))
    assert any("The person the settlement was for" in text for _, text in lines(shop, "misc", "Quill Law Office")["form"]["checks"])


def test_the_united_states_of_america_are_not_abroad(shop):
    shop.vendor("Long Address", country="United States of America")
    shop.expense("Long Address", "2500.00")
    assert shop.people_now()["Long Address"]["sure"]


# -- money that came back -----------------------------------------------------------


def slip(shop, name, amount, account, on="2026-06-01", **more):
    """A line of Make Deposits that is no customer's payment."""
    line = {"account_id": account, "amount": amount, **({"vendor_id": shop.vendors[name]} if name else {}), **more}
    return shop.post("/api/deposits", date=on, deposit_to_account_id=shop.ids["1000"], total=amount, other_lines=[line])


def test_what_a_contractor_paid_back_comes_off(shop):
    for name in ("Slip Sue", "Credit Cy"):
        shop.vendor(name)
        shop.bill(name, "5000.00")
    made = slip(shop, "Slip Sue", "3500.00", shop.work, memo="overpaid")
    shop.post("/api/vendor-credits", vendor_id=shop.vendors["Credit Cy"], date="2026-06-01", lines=[{"account_id": shop.work, "description": "x", "quantity": 1, "rate": "3500"}])
    bank(shop, "Credit Cy", 3500, shop.ids["2000"], on="2026-06-02")
    shop.files("accountant")
    for name in ("Slip Sue", "Credit Cy"):
        p, his = shop.people_now()[name], f"vendor:{shop.vendors[name]}"
        assert (p["total"], p["needed"], p["sure"]) == ("5000.00", True, False), name  # nobody has said yet that it is
        shop.say((his, "came_back:-350000", "yes"))
        p = shop.people_now()[name]
        assert (p["total"], p["needed"], p["sure"], p["payments"][-1]["amount"]) == ("1500.00", False, True, "-3500.00"), name
        assert "does not take off the money that came back" in lines(shop, "nec", name)["form"]["differs"][0][2]
    assert shop.client.delete(f"/api/deposits/{made['transaction_id']}").status_code in (200, 204) or shop.client.post(f"/api/deposits/{made['transaction_id']}/void", json={}).status_code == 200
    assert shop.people_now()["Slip Sue"]["total"] == "5000.00"


def test_money_in_that_only_its_text_names_is_asked_about(shop):
    shop.vendor("Nora Finch")
    bank(shop, None, -5000, shop.work, payee="CHECK NORA FINCH 3331")
    bank(shop, None, 3500, shop.work, payee="NORA FINCH REFUND")
    slip(shop, None, "200.00", shop.work, received_from="Nora Finch")
    slip(shop, "Nora Finch", "900.00", shop.ids["4900"], memo="old saw, sold to her")  # on an income account it may be a sale
    shop.files("accountant")
    nora = f"vendor:{shop.vendors['Nora Finch']}"
    assert any("$4,600.00 came back from Nora Finch" in text for text in shop.people_now()["Nora Finch"]["missing"])
    q = asked(shop)[nora, "came_back:-460000"]
    assert "NORA FINCH REFUND" in [r["text"] for r in q["items"]] and "Was that money back" in q["text"]
    shop.say((nora, shop.key("also_paid", nora), "yes"), (nora, "came_back:-460000", "yes"))
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["exact"]) == ("1300.00", False)  # a sale is no refund of what was paid for work, whatever is said
    shop.say((nora, "came_back=yes", "no"))
    assert box(shop, "Nora Finch") == ("5000.00", "exact")


# -- an answer is about what was there --------------------------------------------------


def test_no_pay_is_said_of_a_payment_and_not_of_an_account(shop):
    shop.vendor("Nora Finch")
    back, nora = shop.ids["6140"], f"vendor:{shop.vendors['Nora Finch']}"
    shop.expense("Nora Finch", "5000.00")
    shop.expense("Nora Finch", "120.00", account=back)
    shop.files("accountant")
    shop.say((nora, f"was_pay:{back}:12000", "no"))
    assert box(shop, "Nora Finch") == ("5000.00", "exact")
    shop.expense("Nora Finch", "3000.00", "2026-12-30", account=back)
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["sure"]) == ("8000.00", False) and "$3,000.00 of it is booked as Employee Expense Reimbursements" in p["missing"][0]
    assert asked(shop)[nora, f"was_pay:{back}:300000"]["value"] is None and asked(shop)[nora, f"was_pay:{back}=no"]["value"] == "no"


def test_a_second_payment_app_is_asked_about(shop):
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "4000.00")
    shop.expense("Nora Finch", "500.00", by=shop.paypal)
    shop.files("accountant")
    shop.say(("company", "pay_app_account", [str(shop.paypal)]))
    assert box(shop, "Nora Finch") == ("4000.00", "exact")
    venmo = shop.post("/api/accounts", account_number="1095", name="Venmo Business", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
    shop.expense("Nora Finch", "2500.00", "2026-12-30", by=venmo)
    assert box(shop, "Nora Finch") == ("6500.00", "proposal")
    now = asked(shop)
    assert [v for v, _ in now["company", "pay_app_account:new"]["choices"]] == [str(venmo)] and now["company", "pay_app_account"]["value"] == [str(shop.paypal)]
    shop.say(("company", "pay_app_account:new", [str(venmo)]))
    assert box(shop, "Nora Finch") == ("4000.00", "exact") and ("company", "pay_app_account:new") not in asked(shop)
    assert asked(shop)["company", "pay_app_account"]["value"] == [str(shop.paypal), str(venmo)]


def test_tax_held_back_is_asked_again_after_another_payment(shop):
    shop.vendor("Nora Finch")
    nora = f"vendor:{shop.vendors['Nora Finch']}"
    shop.expense("Nora Finch", "3800.00")
    shop.files("accountant")
    shop.say(("company", "withheld_24", "yes"), (nora, "withheld_24", "1200"), (nora, "withheld_in", "net"))
    assert box(shop, "Nora Finch") == ("5000.00", "exact")
    shop.expense("Nora Finch", "1000.00", "2026-12-30")
    assert box(shop, "Nora Finch") == ("6000.00", "proposal")
    q = asked(shop)[nora, "withheld_24"]
    assert (q["value"], q["suggested"]) == (None, "1200.00") and "in the whole year" in q["text"]
    shop.say((nora, "withheld_24", "1440"))
    assert box(shop, "Nora Finch") == ("6240.00", "exact")


def test_the_months_before_the_books_are_asked_again_when_the_books_grow(client, seed_accounts, db_session, monkeypatch):
    monkeypatch.setattr(Workshop, "starts", lambda self: None)
    shop = Workshop(client, db_session)
    shop.vendor("Nora Finch")
    nora = f"vendor:{shop.vendors['Nora Finch']}"
    shop.expense("Nora Finch", "4000.00", "2026-07-02")
    shop.files("accountant")
    shop.say(("company", "earlier_1099", "yes"), (nora, "earlier_1099", "3000"))
    assert box(shop, "Nora Finch") == ("7000.00", "exact")
    shop.expense("Nora Finch", "1000.00", "2026-06-05")  # it was among the 3,000
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["sure"]) == ("5000.00", False) and "before these books start" in p["missing"][0]
    q = asked(shop)[nora, "earlier_1099"]
    assert (q["value"], q["suggested"]) == (None, "3000.00") and "to June 4, 2026" in q["text"] and "another day" in q["help"]
    assert asked(shop)["company", "earlier_1099"]["value"] == "yes"
    shop.say((nora, "earlier_1099", "2000"))
    assert box(shop, "Nora Finch") == ("7000.00", "exact")


def test_only_new_payments_are_asked_about(shop):
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "4000.00")
    repairs = shop.ids["6600"]
    for month in range(3, 8):
        bank(shop, None, -90, repairs, on=f"2026-0{month}-05", payee=f"HANDY {month}")
    shop.files("accountant")
    shop.say(("company", "unnamed_1099:45000", "no"))
    assert box(shop, "Nora Finch") == ("4000.00", "exact")
    bank(shop, None, -12, repairs, on="2026-12-30", payee="HARDWARE")
    now = asked(shop)
    assert now["company", "unnamed_1099:1200"]["text"].startswith("1 new payment names no vendor since ") and "$12.00 in all" in now["company", "unnamed_1099:1200"]["text"]
    assert now["company", "unnamed_1099=no"]["value"] == "no" and len(now["company", "unnamed_1099=no"]["items"]) == 5
    row = next(c for c in shop.get("2026")["checklist"] if c["key"] == "unnamed")
    assert (row["n"], row["go"]) == (1, "question:unnamed_1099")
    shop.say(("company", "unnamed_1099:45000", "no"), status=404)  # the page of before: nobody has seen the new one there


def test_who_got_a_payment_that_names_nobody_can_be_said(shop):
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "1500.00")
    bank(shop, None, -850, shop.work, payee="CHECK 1344")
    bank(shop, None, -700, shop.ids["6800"], payee="MILL TOOLS")
    bank(shop, None, -60, shop.work, payee="DEBIT CARD CHEVRON")
    shop.files("accountant")
    q = asked(shop)["company", "unnamed_1099:155000"]  # the card is not among them
    assert [r["text"] for r in q["items"]] == ["CHECK 1344", "MILL TOOLS"] and [str(shop.vendors["Nora Finch"]), "Nora Finch"] in q["choices"]
    check = q["items"][0]["id"]
    for bad in ([], ["x=1"], [f"{check}=999"], ["DEBIT"]):
        shop.say(("company", "unnamed_1099:155000", bad), status=422)
    shop.say(("company", "unnamed_1099:155000", [f"{check}={shop.vendors['Nora Finch']}"]))
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["needed"], p["sure"]) == ("2350.00", True, False)  # the other one is still open
    shop.say(("company", "unnamed_1099:70000", "no"))
    assert box(shop, "Nora Finch") == ("2350.00", "exact")
    assert "payments that you said went to this vendor" in lines(shop, "nec", "Nora Finch")["form"]["differs"][0][2]
    named = asked(shop)["company", "unnamed_1099=named"]
    assert named["value"] == [str(shop.vendors["Nora Finch"])] and named["items"][0]["who"] == str(shop.vendors["Nora Finch"])
    shop.say(("company", "unnamed_1099=named", "no"))
    assert shop.people_now()["Nora Finch"]["total"] == "1500.00"


# -- paid from elsewhere, and by card ------------------------------------------------------


def test_what_petty_cash_and_the_owner_paid_is_asked_about(shop):
    petty = shop.post("/api/accounts", account_number="1020", name="Petty Cash", account_type="asset")["id"]
    building = shop.post("/api/accounts", account_number="1550", name="Shop Building Improvements", account_type="asset", detail_type="fixed_asset")["id"]
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "2500.00")
    shop.post("/api/expenses", date="2026-05-05", payee="Nora Finch", expense_account_id=shop.work, paid_from_account_id=petty, amount="1500.00")
    for account, amount in ((shop.ids["3000"], "3000"), (petty, "800")):
        shop.post("/api/journal", date="2026-06-06", description="Nora Finch, paid by me", lines=[{"account_id": shop.work, "debit": amount, "credit": "0"}, {"account_id": account, "debit": "0", "credit": amount}])
    bank(shop, None, -9000, building, payee="CHECK 1201 NORA FINCH")
    # what is only owed, or only booked elsewhere, was not paid
    for account in (shop.ids["2010"], shop.supplies):
        shop.post("/api/journal", date="2026-06-07", description="Nora Finch, to be billed", lines=[{"account_id": shop.work, "debit": "70", "credit": "0"}, {"account_id": account, "debit": "0", "credit": "70"}])
    shop.files("accountant")
    nora = f"vendor:{shop.vendors['Nora Finch']}"
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["sure"], len(p["payments"])) == ("16800.00", False, 5)
    assert "4 payments have the name Nora Finch in the text, $14,300.00" in asked(shop)[nora, "also_paid:1430000"]["text"]
    shop.say((nora, "also_paid:1430000", "yes"))
    shop.say((nora, f"was_pay:{building}:900000", "yes"))  # asked once it is known to be hers
    assert box(shop, "Nora Finch") == ("16800.00", "exact")


def test_a_card_in_the_banks_own_words_is_asked_about(shop):
    shop.vendor("Nora Finch")
    shop.expense("Nora Finch", "1500.00")
    bank(shop, "Nora Finch", -2600, shop.work, payee="DEBIT CARD PURCHASE NORA FINCH")
    shop.files("accountant")
    nora = f"vendor:{shop.vendors['Nora Finch']}"
    assert box(shop, "Nora Finch") == ("4100.00", "proposal")
    assert "DEBIT CARD PURCHASE NORA FINCH" in asked(shop)[nora, "card_paid:260000"]["help"]
    shop.say((nora, "card_paid:260000", "yes"))
    p = shop.people_now()["Nora Finch"]
    assert (p["total"], p["needed"], p["left_out"][0]["amount"]) == ("1500.00", False, "2600.00")


# -- what it was for ---------------------------------------------------------------------------


def test_a_lawyers_account_that_others_share(shop):
    mixed = shop.post("/api/accounts", account_number="6971", name="Legal & Professional Fees", account_type="expense")["id"]
    law = shop.post("/api/accounts", account_number="6972", name="Legal Fees", account_type="expense")["id"]
    for name, amount, account in (("Hale CPA", "700.00", mixed), ("Bright Web Design", "900.00", mixed), ("Burke and Sons", "700.00", law), ("Quill Law Office", "700.00", mixed)):
        shop.vendor(name, is_1099_vendor=False)
        shop.expense(name, amount, account=account)
    assert set(shop.people_now()) == {"Burke and Sons", "Quill Law Office"}  # from $600: a settlement
    shop.expense("Hale CPA", "1400.00", account=mixed)
    p = shop.people_now()["Hale CPA"]
    assert p["needed"] and "lawyer" not in p["why_not"]


def test_a_bill_for_the_owners_own_house_is_no_pay(shop):
    shop.vendor("Nora Finch")
    shop.bill("Nora Finch", "5000.00", account=shop.ids["3000"])
    shop.bill("Nora Finch", "2500.00")
    assert box(shop, "Nora Finch") == ("2500.00", "exact")
    made = lines(shop, "nec", "Nora Finch")
    assert "$5,000.00 booked as Owner's Equity is not in it." in made["Amounts", "1a"]["note"]
    assert made["form"]["differs"] == [["1a", "7500.00", "The Tax Forms page also counts bills booked as Owner's Equity."]]


def test_a_little_beside_the_rent_is_no_question(shop):
    shop.vendor("Pier 9", vendor_1099_type="MISC")
    pier, rents = shop.vendors["Pier 9"], [shop.post("/api/accounts", account_number=f"65{n}1", name=name, account_type="expense")["id"] for n, name in enumerate(("Yard Rent", "Truck Rental"), 1)]

    def bill(on, *parts, paid=None):
        shop.n += 1
        made = shop.post("/api/bills", vendor_id=pier, bill_number=f"R{shop.n}", date=on, lines=[{"account_id": a, "description": "x", "quantity": 1, "rate": rate} for a, rate in parts])
        whole = paid or str(sum(D(rate) for _, rate in parts))
        shop.post("/api/bill-payments", vendor_id=pier, date=on, amount=whole, allocations=[{"bill_id": made["id"], "amount": min(whole, str(sum(D(rate) for _, rate in parts)), key=D)}])

    for month in range(1, 12):
        bill(f"2026-{month:02d}-01", (shop.rent, "1850.00"), (shop.ids["6900"], "40.00"))
    bill("2026-11-15", *((a, "1000.00") for a in (shop.rent, *rents)), paid="2500.00")  # a cent stays over
    bill("2026-11-20", (shop.rent, "100.00"), paid="150.00")  # 50 ahead, on no bill yet
    shop.files("accountant")
    about = f"vendor:{pier}"
    assert [k for a, k in asked(shop) if a == about] == ["sort_1099"]
    shop.say((about, "sort_1099", "misc:1"))
    assert box(shop, "Pier 9", "1", "misc") == ("23440.00", "exact")
    assert [k for a, k in asked(shop) if a == about] == ["sort_1099"]
    bill("2026-12-01", (shop.rent, "1850.00"), (shop.ids["6900"], "44.00"))
    assert box(shop, "Pier 9", "1", "misc") == ("25334.00", "exact")
    shop.vendor("Lift Lou")
    shop.expense("Lift Lou", "9000.00")
    shop.expense("Lift Lou", "60.00", account=rents[1])
    assert box(shop, "Lift Lou") == ("9060.00", "proposal")  # nobody has said what the 60 was for
    text = "$60.00 of it is booked as rent and counted as work, because it is little. Please check."
    assert text in lines(shop, "nec", "Lift Lou")["Amounts", "1a"]["note"] and [k for a, k in asked(shop) if a == f"vendor:{shop.vendors['Lift Lou']}"] == []
    assert f"Lift Lou gets a 1099. {text}" in shop.get("2026")["for_accountant"]


def test_rent_and_work_of_one_person_on_two_vendor_pages(shop):
    for name, amount, account in (("Reed Carpentry", "1500.00", shop.work), ("Reed Garage", "900.00", shop.rent)):
        shop.vendor(name, tax_id="98-7654321", vendor_1099_type="MISC" if account == shop.rent else None)
        shop.expense(name, amount, account=account)
    now = shop.people_now()
    assert [(p["needed"], p["sure"], p["missing"]) for p in now.values()] == [(False, True, [])] * 2
    assert not [c for c in shop.get("2026")["checklist"] if c["key"] == "same_tin"]
    shop.expense("Reed Carpentry", "600.00")
    now = shop.people_now()
    assert (now["Reed Carpentry"]["needed"], now["Reed Garage"]["needed"]) == (True, False)
    text = now["Reed Carpentry"]["missing"][-1]
    assert "Reed Garage has the same tax number" in text and "$3,000.00" in text and "The work goes on a 1099-NEC, $2,100.00" in text and "$900.00 for the rent is too little" in text
