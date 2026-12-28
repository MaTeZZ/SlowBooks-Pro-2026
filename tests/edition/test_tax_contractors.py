"""Who gets a 1099, for how much, on which form, and what is asked."""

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
    assert small not in [q["about"] for q in full.get("2026")["questions"]]  # below the limit: not asked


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
