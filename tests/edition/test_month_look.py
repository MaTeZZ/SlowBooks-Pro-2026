"""The month in short: every figure computed a second time from a notebook
that was written beside the app, in both ways to count."""

import calendar
from decimal import Decimal

import pytest

from app.edition import month as m
from tests.edition.month_books import MONTHS, TODAY, Shop, at_random, said
from tests.edition.tax_books import Workshop
from tests.edition.test_tax_season import as_role


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(m, "today", lambda: TODAY)


@pytest.fixture
def shop(client, seed_accounts, db_session):
    return Shop(client, db_session)


def end(month):
    return f"{month}-{calendar.monthrange(int(month[:4]), int(month[5:]))[1]}"


def by_hand(shop, month, basis) -> dict:
    """What the page has to say, from the notebook alone."""
    on, last = end(month), end(m.moved(month, -1))
    earned, spent = shop.total(shop.earned, month, basis), shop.total(shop.spent, month, basis)
    left = earned - spent
    before = shop.total(shop.earned, m.moved(month, -1), basis) - shop.total(shop.spent, m.moved(month, -1), basis)
    owed = shop.open_on(shop.owed, on)
    out = {
        "earned": earned, "spent": spent, "bank": shop.balance(shop.in_bank, on), "cards": shop.balance(shop.on_card, on), "customers": sum(a for _, a in owed), "late": sum(a for due, a in owed if due < on),
        "vendors": sum(a for _, a in shop.open_on(shop.owe, on)), "bank_change": abs(shop.balance(shop.in_bank, on) - shop.balance(shop.in_bank, last)),
    }  # fmt: skip
    out |= {"left": left, "left_change": abs(left - before)} if left >= 0 else {"short": -left, ("left_before" if before >= 0 else "short_before"): abs(before)}
    ago = m.moved(month, -12)
    out |= {"earned_year_ago": shop.total(shop.earned, ago, basis), "spent_year_ago": shop.total(shop.spent, ago, basis)}
    for account in shop.names:  # those with 50 or more to tell, the three largest
        side = shop.earned if account in (shop.sales, shop.advice) else shop.spent
        out[f"changed:{account}"] = side[basis][month, account] - side[basis][m.moved(month, -1), account]
    most = sorted((k for k in out if k.startswith("changed:") and abs(out[k]) >= 50), key=lambda k: -abs(out[k]))[:3]
    return {k: abs(v) if k.startswith("changed:") else v for k, v in out.items() if not k.startswith("changed:") or k in most}


def compare(shop, month, basis):
    figures, hand = shop.page(month)["look"]["figures"], by_hand(shop, month, basis)
    for key in ("new_vendors", "voided", "largest", "credits"):
        figures.pop(key, None)
    figures = {k: v for k, v in figures.items() if not k.startswith("changed:") or int(k[8:]) in shop.names}
    for key, value in hand.items():
        if key in figures:
            assert Decimal(figures[key]) == value, (month, basis, key)
        else:  # left out is only what is nothing, or has no month to be held against
            assert not value or key.endswith("year_ago") or key.startswith(("left_change", "left_before", "short_before", "changed", "bank_change")) and month == first(shop), (month, basis, key, value)
    assert set(figures) <= set(hand), (month, basis)


def first(shop):
    return min(day for day, _ in shop.in_bank)[:7]


# -- the figures ---------------------------------------------------------------


def test_every_month_of_the_year_a_second_way(shop):
    shop.year()
    for basis in ("accrual", "cash"):
        shop.put("/api/settings", report_basis=basis)
        for month in MONTHS[1:]:
            compare(shop, month, basis)


@pytest.mark.parametrize("seed", range(4))
def test_a_random_shop_a_second_way(shop, seed):
    at_random(shop, seed)
    for basis in ("accrual", "cash"):
        shop.put("/api/settings", report_basis=basis)
        for month in ("2026-09", "2026-10", "2026-11"):
            compare(shop, month, basis)


def test_each_figure_is_the_one_of_the_report_behind_its_link(shop):
    shop.year()
    look = shop.page()["look"]
    links = {p["key"]: p["hash"] for parts in look["parts"] for p in parts if not isinstance(p, str)}
    assert set(links) == set(look["figures"]) - {"new_vendors", "voided"}

    def report(key):
        name, _, query = links[key].removeprefix("#/reports/").partition("?")
        return shop.get(f"/api/reports/{name}", **dict(q.split("=") for q in query.split("&")))

    f = {k: float(v) for k, v in look["figures"].items()}
    pl = report("earned")
    assert (f["earned"], f["spent"], f["left"]) == (pl["total_income"], pl["total_expenses"] + pl["total_cogs"], pl["net_income"])
    assert f["earned_year_ago"] == report("earned_year_ago")["total_income"]
    assert (f["customers"], f["vendors"]) == (report("customers")["totals"]["total"], report("vendors")["totals"]["total"])
    assert f["late"] == report("late")["totals"]["over_30"]
    account = next(k for k in links if k.startswith("changed:"))
    assert int(account[8:]) == report(account)["account"]["id"]
    assert links["bank"] == f"#/banking/{shop.bank}" and links["cards"] == f"#/banking/{shop.card}"


# -- the words -----------------------------------------------------------------


def test_the_seven_sentences(shop):
    shop.year()
    void = shop.post("/api/expenses", date="2026-11-14", expense_account_id=shop.rent, paid_from_account_id=shop.bank, amount="99999", payee="Mistake")
    shop.post(f"/api/expenses/{void['id']}/void")
    look = shop.page()["look"]
    assert said(look) == [
        "You earned $2,270.25 and spent $1,932.40. $337.85 is left, $339.85 more than in October.",
        "In November 2025 you earned $2,000.00 and spent $2,055.00.",
        "On November 30 there was $9,717.60 in the bank, $1,497.60 more than a month before, and $1,092.00 was owed on cards.",
        "Customers owed you $2,270.25. $150.25 of it was late.",
        "You owed vendors $900.00.",
        "What changed most: Rent, $1,800.00 less; Utilities, $645.00 more; Small tools, $612.40 more.",
        "Also: 1 new vendor (Quarry Tools), 1 entry voided, the largest payment was $612.40 to Quarry Tools.",
    ]
    assert look["basis"] == "Counted by the date of each invoice and bill, paid or not."


def test_an_entry_that_was_changed_is_no_voided_one(shop):
    shop.start("2026-10-01")
    made = shop.post("/api/expenses", date="2026-11-14", expense_account_id=shop.rent, paid_from_account_id=shop.bank, amount="80", payee="Elm")
    shop.post(f"/api/expenses/{made['id']}/replace", date="2026-11-14", expense_account_id=shop.rent, paid_from_account_id=shop.bank, amount="90", payee="Elm")
    assert "voided" not in shop.page()["look"]["figures"]
    assert shop.page()["look"]["figures"]["largest"] == "90.00"


def test_more_spent_than_earned_and_credits_a_customer_holds(shop):
    shop.start("2026-10-01")
    shop.invoice("Ash", "2026-11-02", 100, due="2026-11-05")
    shop.post("/api/payments", customer_id=shop.customer("Ash"), date="2026-11-20", amount="30", allocations=[])
    shop.expense("Shell", "2026-11-03", 400, shop.fuel)
    first_, _, owed, *_ = said(shop.page()["look"])
    assert first_ == "You earned $100.00 and spent $400.00. That is $300.00 more than you earned."
    assert "October" not in first_  # there was nothing but the money it began with
    assert owed == "Customers owed you $70.00. $100.00 was late, and $30.00 of theirs is not used yet."


def test_a_month_with_nothing_in_it(shop):
    assert said(shop.page()["look"]) == ["Nothing was entered for November."]
    assert shop.page()["look"]["figures"] == {}
    assert said(shop.page("2026-12")["look"]) == ["Nothing was entered for December so far."]


def test_a_month_that_still_runs_is_held_against_nothing(shop):
    shop.year()
    shop.expense("Shell", "2026-12-02", 40, shop.fuel)
    page = shop.page("2026-12")
    first_, bank, *_ = said(page["look"])
    assert not page["over"] and first_ == "You earned $0.00 and spent $40.00 so far. That is $40.00 more than you earned."
    assert bank.startswith("On December 9 there was $9,677.60 in the bank, and ")
    assert not any("more than in" in s or "What changed most" in s or "2025" in s for s in said(page["look"]))


# -- payroll -------------------------------------------------------------------


def test_what_people_earn_is_an_administrators_to_read(shop):
    shop.start("2026-09-30", 90000)
    work = Workshop.__new__(Workshop)
    work.client = shop.client
    work.payroll(months=(10,))
    shop.expense("Shell", "2026-11-03", 60, shop.fuel)
    mine = " ".join(said(shop.page()["look"]))
    assert "Wages" in mine
    for role in ("bookkeeper", "accountant", "readonly"):
        page = shop.page(client=as_role(shop.client, role))
        theirs = " ".join(said(page["look"]))
        assert "Fuel, $60.00 more" in theirs and "Wages" not in theirs and "Payroll" not in theirs, role
        assert not any(key.startswith("changed:") and key != f"changed:{shop.fuel}" for key in page["look"]["figures"]), role
        assert "payroll_taxes" not in {i["key"] for i in page["items"]}, role
    assert "payroll_taxes" in shop.items_of()
