"""Money that came back from a contractor, and the answers about payments: a
refund lowers a 1099 only where the books show the ordinary case, and what a
person said of a payment holds whatever becomes of the vendors' names."""

import csv
import io
import zipfile

import pytest
import sqlalchemy as sa

from tests.edition.tax_books import Workshop
from tests.edition.test_tax_contractors import asked, bank, box, slip


@pytest.fixture
def acme(client, seed_accounts, db_session):
    shop = Workshop(client, db_session)
    shop.files("accountant")
    return shop


def account(shop, name, number, kind="asset", **more):
    return shop.post("/api/accounts", account_number=number, name=name, account_type=kind, **more)["id"]


def about(shop, name):
    return f"vendor:{shop.vendors[name]}"


def credit(shop, name, amount, to, on="2026-06-01"):
    return shop.post("/api/vendor-credits", vendor_id=shop.vendors[name], date=on, lines=[{"account_id": to, "description": "x", "quantity": 1, "rate": amount}])


def table(shop, name="contractors.csv"):
    with zipfile.ZipFile(io.BytesIO(shop.pack().content)) as z:
        return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))))


def rename(shop, old, new):
    shop.put(f"/api/vendors/{shop.vendors[old]}", name=new)
    shop.vendors[new] = shop.vendors[old]


# -- money back --------------------------------------------------------------------


def is_open(shop, name, total, back, line="1a", form="nec"):
    """The sum as it is without the refund, not certain, with the refund named."""
    p = shop.people_now()[name]
    note = next(text for text in p["missing"] if " came back from " in text)
    assert (p["total"], p["needed"], p["sure"]) == (total, float(total) >= 2000, False)
    assert note.startswith(f"${back} came back from {name}") and all(word in note for word in ("rent", "work", "deposit", "card", "last year", "not taken off"))
    assert box(shop, name, line, form) == (total, "proposal")
    pays = [r for r in table(shop, "contractor-payments.csv") if r["Name"] == name]
    assert {r["Counted"] for r in pays if r["Amount"].startswith("-")} - {"no, the client says that it was something else"} == {"not taken off: please check"}
    assert sum(float(r["Amount"]) for r in pays if r["Counted"] == "yes") == float(total)


def money_back(shop, name, word="yes"):
    """The owner says whether what came in was money back of this year."""
    shop.say((about(shop, name), shop.key("came_back", about(shop, name)), word))


def goes_to_the_accountant(shop, name, back):
    text = f"${back} came back from {name}"
    assert any(text in line for line in shop.get("2026")["for_accountant"])
    row = next(r for r in table(shop, "questions.csv") if text in r["Question"])
    assert (row["About"], row["State"], row["Who can say"]) == (name, "open", "the client or the accountant")


def test_an_ordinary_refund_comes_off_once_the_owner_has_said_so(acme):
    for name, back in (("Work Wes", acme.work), ("Rent Rae", acme.rent)):
        acme.vendor(name, vendor_1099_type="MISC" if back == acme.rent else None)
        acme.bill(name, "5000.00", account=back)
        slip(acme, name, "400.00", back)
        credit(acme, name, "100.00", back)
        bank(acme, name, 100, acme.ids["2000"], on="2026-06-02")
    acme.say((about(acme, "Rent Rae"), "sort_1099", "misc:1"))
    is_open(acme, "Work Wes", "5000.00", "500.00")
    money_back(acme, "Work Wes")
    money_back(acme, "Rent Rae")
    assert box(acme, "Work Wes") == ("4500.00", "exact") and box(acme, "Rent Rae", "1", "misc") == ("4500.00", "exact")
    assert not acme.get("2026")["for_accountant"]


def test_money_back_of_last_year_is_not_taken_for_this_years(acme):
    """It came when enough was paid this year already, on the same account:
    the books cannot tell, and without the refund a form is due."""
    acme.vendor("Old Olly")
    acme.expense("Old Olly", "2100.00", on="2026-01-05")
    slip(acme, "Old Olly", "400.00", acme.work, on="2026-01-20", memo="overpaid in 2025")
    is_open(acme, "Old Olly", "2100.00", "400.00")
    money_back(acme, "Old Olly", "no")
    p = acme.people_now()["Old Olly"]
    assert (p["total"], p["needed"], p["exact"]) == ("2100.00", True, True)


def test_money_back_that_names_nobody_is_pointed_out(acme):
    for name, to in (("Nora Finch", acme.work), ("Pier Landlord", acme.rent)):
        acme.vendor(name)
        acme.expense(name, "5000.00", account=to)
    acme.say((about(acme, "Pier Landlord"), "sort_1099", "misc:1"))
    bank(acme, None, 30, acme.supplies, on="2026-07-01", payee="STAPLES RETURN")  # nobody who gets a 1099
    assert not [key for _, key in asked(acme) if key.startswith("unnamed_1099")]
    slip(acme, None, "50.00", acme.work, on="2026-05-01")  # before she was paid
    assert box(acme, "Nora Finch") == ("5000.00", "exact")
    slip(acme, None, "1000.00", acme.work, on="2026-06-20")
    bank(acme, None, -380, acme.work, payee="CHECK 1099")
    text = "1 payment names no vendor, $380.00 in all, and $1,050.00 came in that names nobody"
    now = acme.people_now()
    assert "$1,000.00 came in that names nobody. If Nora Finch paid it back" in " ".join(now["Nora Finch"]["missing"])
    assert not any("came in" in m for m in now["Pier Landlord"]["missing"])  # nobody was paid there on the rent
    assert any(c["text"] == f"{text}. A 1099 may be missing or wrong." for c in acme.get("2026")["checklist"])
    q = next(q for (_, key), q in asked(acme).items() if key.startswith("unnamed_1099"))
    assert q["text"] == f"{text}. Did any of it go to somebody who worked for you, or to a landlord, or come back from one?" and "who paid it back" in q["help"]
    assert q["key"] == "unnamed_1099:143000"  # one more in and one more out is another question
    back = next(i["id"] for i in q["items"] if i["amount"] == "-1000.00")
    acme.say(("company", q["key"], [f"{back}={acme.vendors['Nora Finch']}", *(f"{i['id']}=no" for i in q["items"] if i["id"] != back)]))
    assert [r["What the client says"] for r in table(acme, "payments-without-a-vendor.csv") if r["Amount"] == "-1000.00"] == ["from Nora Finch"]
    money_back(acme, "Nora Finch")
    assert box(acme, "Nora Finch") == ("4000.00", "exact") and acme.people_now()["Pier Landlord"]["exact"]
    assert "from Nora Finch" in [r["What the client says"] for r in table(acme, "payments-without-a-vendor.csv")]  # and it can still be changed
    acme.say(("company", "unnamed_1099=named", "no"))
    assert box(acme, "Nora Finch") == ("5000.00", "exact")


def test_money_back_on_the_bills_without_a_name_may_be_anybodys(acme):
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "5000.00")
    bank(acme, None, 700, acme.ids["2000"], on="2026-06-20")
    assert box(acme, "Nora Finch") == ("5000.00", "proposal")
    acme.say(("company", "unnamed_1099:-70000", "no"))
    assert box(acme, "Nora Finch") == ("5000.00", "exact")


def test_how_it_was_paid_is_nobodys_name(acme):
    """A vendor called "Zelle" did not get what a bank's text says was sent with it."""
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "1500.00")
    acme.vendor("Zelle", is_1099_vendor=False)
    bank(acme, None, -850, acme.work, payee="ZELLE TO N FINCH PAINTING")
    assert not acme.people_now()["Nora Finch"]["exact"]
    q = asked(acme)["company", "unnamed_1099:85000"]
    acme.say(("company", q["key"], [f"{q['items'][0]['id']}={acme.vendors['Nora Finch']}"]))
    assert box(acme, "Nora Finch") == ("2350.00", "exact")


@pytest.mark.parametrize("how", ["PayPal", "Venmo", "a card without its kind"])
def test_what_does_not_look_like_a_check_or_a_transfer_is_asked_about(acme, how):
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "1500.00")
    if how.startswith("a card"):
        acme.expense("Nora Finch", "900.00", by=account(acme, "American Express", "2991", "liability"))
    else:
        bank(acme, "Nora Finch", -900, acme.work, payee=f"{how.upper()} *NORAFINCH")
    assert box(acme, "Nora Finch") == ("2400.00", "proposal")
    assert "PayPal" in asked(acme)[about(acme, "Nora Finch"), "card_paid:90000"]["text"]
    acme.say((about(acme, "Nora Finch"), "card_paid:90000", "yes"))
    p = acme.people_now()["Nora Finch"]
    assert (p["total"], p["needed"], p["exact"]) == ("1500.00", False, True)
    acme.say((about(acme, "Nora Finch"), "card_paid=yes", "no"))  # a loan, or a transfer all the same
    assert box(acme, "Nora Finch") == ("2400.00", "exact")


def test_a_deposit_that_was_no_pay_does_not_lower_the_rent(acme):
    deposits, name = account(acme, "Security Deposits", "1810"), "Pier Landlord"
    acme.vendor(name, vendor_1099_type="MISC")
    bank(acme, name, -4000, acme.rent, on="2026-02-01")
    bank(acme, name, -2500, deposits, on="2026-02-01")
    acme.say((about(acme, name), "sort_1099", "misc:1"))
    slip(acme, name, "2500.00", deposits, on="2026-11-02")
    # while the deposit is not settled, its return is not asked about by itself
    assert not [key for _, key in asked(acme) if key.startswith("came_back")]
    assert box(acme, name, "1", "misc") == ("4000.00", "proposal")
    acme.say((about(acme, name), f"was_pay:{deposits}:250000", "no"))
    assert box(acme, name, "1", "misc") == ("4000.00", "exact")
    assert not [key for _, key in asked(acme) if key.startswith("came_back")]
    assert {r["Counted"] for r in table(acme, "contractor-payments.csv") if "2500" in r["Amount"]} == {"no, it is no pay for work", "no, it belongs to what is left out"}
    # more than was given is something else
    slip(acme, name, "50.00", deposits, on="2026-11-03")
    assert box(acme, name, "1", "misc") == ("4000.00", "proposal")
    assert [r["Counted"] for r in table(acme, "contractor-payments.csv")][-1] == "not taken off: please check"


def test_a_refund_of_somebody_paid_for_two_things_is_the_accountants(acme):
    name = "Both Bo"
    acme.vendor(name)
    acme.bill(name, "5000.00", account=acme.rent)
    acme.bill(name, "4000.00")
    acme.say((about(acme, name), "sort_1099", "both"))
    credit(acme, name, "3500.00", acme.rent)
    bank(acme, name, 3500, acme.ids["2000"], on="2026-06-02")
    rows = [p for p in acme.get("2026/contractors")["people"] if p["name"] == name]
    assert [(p["box"], p["total"], p["needed"], p["sure"]) for p in rows] == [("misc:1", "5000.00", True, False), ("nec:1a", "4000.00", True, False)]
    key = acme.key("came_back", about(acme, name))
    acme.say((about(acme, name), key, "yes"))
    assert box(acme, name) == ("4000.00", "proposal") and box(acme, name, "1", "misc") == ("5000.00", "proposal")
    goes_to_the_accountant(acme, name, "3,500.00")
    acme.say((about(acme, name), "came_back=yes", "no"))  # it was for something else
    assert box(acme, name) == ("4000.00", "exact") and box(acme, name, "1", "misc") == ("5000.00", "exact")
    assert not acme.get("2026")["for_accountant"]


def test_a_refund_never_makes_a_form_disappear_by_a_name(acme):
    """ "Equipment Rental", and the owner said that it was work."""
    crane, name = account(acme, "Equipment Rental", "6511", "expense"), "Crane Carl"
    acme.vendor(name)
    acme.bill(name, "5000.00", account=crane)
    acme.say((about(acme, name), "sort_1099", "nec"))
    back = bank(acme, name, 500, acme.ids["2000"], on="2026-06-06")  # no vendor credit says what for
    is_open(acme, name, "5000.00", "500.00")
    assert acme.client.post(f"/api/banking/entries/{back['id']}/void", json={}).status_code == 200
    slip(acme, name, "80.00", acme.supplies)  # not what he was paid on
    is_open(acme, name, "5000.00", "80.00")
    acme.say((about(acme, name), "came_back:-8000", "no"))
    slip(acme, name, "300.00", crane)
    is_open(acme, name, "5000.00", "300.00")
    money_back(acme, name)
    assert box(acme, name) == ("4700.00", "exact")


def test_a_landlords_refund_on_the_bills_needs_a_credit_that_shows_it(acme):
    name = "Lan Lord"
    acme.vendor(name, vendor_1099_type="MISC")
    acme.bill(name, "3000.00", account=acme.rent)
    acme.say((about(acme, name), "sort_1099", "misc:1"))
    bank(acme, name, 1500, acme.ids["2000"], on="2026-06-06")
    is_open(acme, name, "3000.00", "1,500.00", "1", "misc")
    money_back(acme, name)
    is_open(acme, name, "3000.00", "1,500.00", "1", "misc")
    credit(acme, name, "1500.00", acme.rent, on="2026-06-05")
    p = acme.people_now()[name]
    assert (p["total"], p["needed"], p["sure"], p["missing"]) == ("1500.00", False, True, [])


def test_money_back_through_a_payment_app_stays_with_what_was_paid_there(acme):
    name = "Pat Pay"
    acme.vendor(name)
    acme.expense(name, "2300.00")
    for amount, text, on in ((-1000, "PAT PAY WEBSITE", "2026-05-05"), (500, "PAT PAY REFUND", "2026-06-05")):
        acme.post("/api/banking/transactions", account_id=acme.paypal, date=on, amount=amount, category_account_id=acme.work, payee=text)
    acme.say((about(acme, name), "also_paid:100000", "yes"), ("company", "pay_app_account", [str(acme.paypal)]))
    assert box(acme, name) == ("2300.00", "exact") and acme.people_now()[name]["needed"]
    line = {"account_id": acme.work, "amount": "500.00", "vendor_id": acme.vendors[name]}
    acme.post("/api/deposits", date="2026-06-06", deposit_to_account_id=acme.paypal, total="500.00", other_lines=[line])
    assert box(acme, name) == ("2300.00", "exact")
    # into the bank: it may be of the check or of PayPal
    slip(acme, name, "100.00", acme.work)
    assert acme.people_now()[name]["total"] == "2300.00" and not acme.people_now()[name]["sure"]


@pytest.mark.parametrize("beside", ["card", "app", "deposit", "cash", "loan"])
def test_beside_anything_else_a_refund_is_open(acme, beside):
    name = "Nora Finch"
    acme.vendor(name)
    acme.expense(name, "3000.00")
    if beside in ("card", "app"):
        acme.expense(name, "900.00", by=acme.card if beside == "card" else acme.paypal)
        if beside == "app":
            acme.say(("company", "pay_app_account", [str(acme.paypal)]))
    else:
        to = {"deposit": account(acme, "Deposits Paid", "1810"), "loan": account(acme, "Loan from Nora", "2450", "liability"), "cash": acme.work}[beside]
        acme.expense(name, "900.00", account=to, **({"by": account(acme, "Petty Cash", "1020")} if beside == "cash" else {}))
        if beside == "deposit":
            acme.say((about(acme, name), f"was_pay:{to}:90000", "no"))
    slip(acme, name, "200.00", acme.work)
    p = acme.people_now()[name]
    assert (p["total"], p["sure"]) == ("3900.00" if beside == "cash" else "3000.00", False), beside


def test_money_of_last_year_does_not_lower_this_year(acme):
    name = "Old Olly"
    acme.vendor(name)
    slip(acme, name, "700.00", acme.work, on="2026-01-20")
    p = acme.people_now()[name]
    assert (p["total"], p["needed"], [r["amount"] for r in p["came_in"]]) == ("0.00", False, ["-700.00"])
    acme.expense(name, "2500.00")  # in May
    is_open(acme, name, "2500.00", "700.00")
    q = asked(acme)[about(acme, name), "came_back:-70000"]
    assert "last year" in q["help"] and "in 2026" in q["text"]
    acme.say((about(acme, name), "came_back:-70000", "no"))
    assert box(acme, name) == ("2500.00", "exact")


def test_more_than_was_paid_is_never_taken_off_twice(acme):
    name = "Nora Finch"
    acme.vendor(name)
    acme.expense(name, "2500.00")
    for amount in ("1500.00", "1400.00"):
        slip(acme, name, amount, acme.work)
    money_back(acme, name)
    p = acme.people_now()[name]
    assert (p["total"], p["exact"], p["came_in"][0]["amount"]) == ("1000.00", False, "-1400.00")
    assert box(acme, name) == ("1000.00", "proposal") and "can only get smaller" in p["missing"][-1]


# -- an answer decides before any name -----------------------------------------------


def test_an_answer_holds_when_the_vendor_is_renamed(acme):
    name, petty = "Nora Finch", account(acme, "Petty Cash", "1020")
    acme.vendor(name)
    acme.expense(name, "1500.00")
    for by, amount in ((acme.ids["3000"], "3000"), (petty, "900")):
        acme.post("/api/journal", date="2026-06-06", description="Nora Finch, paid by me", lines=[{"account_id": acme.work, "debit": amount, "credit": "0"}, {"account_id": by, "debit": "0", "credit": amount}])
    bank(acme, None, -700, acme.ids["1500"], payee="CHECK 88 NORA FINCH")
    acme.say((about(acme, name), "also_paid:460000", "yes"), (about(acme, name), f"was_pay:{acme.ids['1500']}:70000", "yes"))
    assert box(acme, name) == ("6100.00", "exact")
    rename(acme, name, "Finch Fencing LLC")
    assert box(acme, "Finch Fencing LLC") == ("6100.00", "exact")
    q = asked(acme)[about(acme, name), "also_paid=yes"]
    assert q["value"] == "yes" and "in the text" not in q["text"] and "Finch Fencing LLC" in q["text"]
    acme.say((about(acme, name), "also_paid=yes", "no"))
    assert box(acme, "Finch Fencing LLC") == ("1500.00", "proposal")  # somebody got it, and nobody has said who
    assert asked(acme)["company", "unnamed_1099:390000"]["value"] is None
    acme.say((about(acme, name), "also_paid=no", "yes"))
    acme.vendor("Nora Finch Rentals", is_1099_vendor=False)  # and when somebody else has the name now
    assert box(acme, "Finch Fencing LLC") == ("6100.00", "exact") and "Nora Finch Rentals" not in acme.people_now()


def test_a_refund_that_was_said_to_be_one_stays_one_after_a_rename(acme):
    name = "Nora Finch"
    acme.vendor(name)
    acme.expense(name, "5000.00")
    bank(acme, None, 600, acme.work, on="2026-06-06", payee="NORA FINCH REFUND")
    assert acme.people_now()[name]["total"] == "5000.00" and not acme.people_now()[name]["sure"]
    acme.say((about(acme, name), "came_back:-60000", "yes"))
    assert box(acme, name) == ("4400.00", "exact")
    rename(acme, name, "Finch LLC")
    assert box(acme, "Finch LLC") == ("4400.00", "exact")


def test_who_got_it_holds_when_a_vendor_with_a_name_in_the_text_is_added(acme):
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "1500.00")
    bank(acme, None, -850, acme.work, payee="ZELLE TO N FINCH PAINTING")
    pay = asked(acme)["company", "unnamed_1099:85000"]["items"][0]["id"]
    acme.say(("company", "unnamed_1099:85000", [f"{pay}={acme.vendors['Nora Finch']}"]))
    assert box(acme, "Nora Finch") == ("2350.00", "exact")
    acme.vendor("Zelle", is_1099_vendor=False)
    acme.vendor("Finch Painting")
    assert box(acme, "Nora Finch") == ("2350.00", "exact") and set(acme.people_now()) == {"Nora Finch"}
    named = asked(acme)["company", "unnamed_1099=named"]
    assert named["items"][0]["who"] == str(acme.vendors["Nora Finch"])
    acme.say(("company", "unnamed_1099=named", None))  # taken back: then the text counts again
    assert not acme.people_now()["Nora Finch"]["needed"]


@pytest.mark.parametrize("key", ["also_paid", "unnamed_1099"])
def test_a_payment_whose_vendor_is_gone_is_asked_about_again(acme, db_session, key):
    acme.vendor("Nora Finch")
    acme.vendor("Gone Gil")
    acme.expense("Nora Finch", "2500.00")
    gil = acme.vendors["Gone Gil"]
    if key == "also_paid":  # from the owner's own money: without the name nothing would show it
        acme.post("/api/journal", date="2026-06-06", description="Gone Gil, paid by me", lines=[{"account_id": acme.work, "debit": "3000", "credit": "0"}, {"account_id": acme.ids["3000"], "debit": "0", "credit": "3000"}])
        acme.say((f"vendor:{gil}", "also_paid:300000", "yes"))
    else:
        bank(acme, None, -3000, acme.work, payee="CHECK 1344")
        pay = asked(acme)["company", "unnamed_1099:300000"]["items"][0]["id"]
        acme.say(("company", "unnamed_1099:300000", [f"{pay}={gil}"]))
    assert box(acme, "Gone Gil") == ("3000.00", "exact") and box(acme, "Nora Finch") == ("2500.00", "exact")
    db_session.execute(sa.text("DELETE FROM vendors WHERE id = :i"), {"i": gil})  # as a later version may, when two are made one
    db_session.commit()
    assert asked(acme)["company", "unnamed_1099:300000"]["value"] is None
    assert box(acme, "Nora Finch") == ("2500.00", "proposal")


def test_with_another_sum_an_answered_payment_is_asked_about_again(acme):
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "2500.00")
    entry = bank(acme, None, -700, acme.work, payee="CHECK NORA FINCH")
    acme.say((about(acme, "Nora Finch"), "also_paid:70000", "yes"))
    rename(acme, "Nora Finch", "Finch LLC")
    assert box(acme, "Finch LLC") == ("3200.00", "exact")
    acme.put(f"/api/banking/entries/{entry['id']}", amount="-750")
    assert box(acme, "Finch LLC") == ("2500.00", "proposal") and asked(acme)["company", "unnamed_1099:75000"]["value"] is None


# -- several payments in one question ---------------------------------------------------


def test_each_of_several_payments_can_have_its_own_answer(acme):
    name = "Tomas Reed"
    acme.vendor(name)
    acme.expense(name, "2500.00")
    for amount in (-100, -200, -300):
        bank(acme, None, amount, acme.work, payee=f"ZELLE TOMAS REED {-amount}")
    q = asked(acme)[about(acme, name), "also_paid:60000"]
    assert (q["kind"], q["choices"], [r["amount"] for r in q["items"]]) == ("payments", [["yes", "Yes"], ["no", "No"]], ["100.00", "200.00", "300.00"])
    ids = [r["id"] for r in q["items"]]
    acme.say((about(acme, name), "also_paid:60000", [f"{ids[0]}=maybe"]), status=422)
    acme.say((about(acme, name), "also_paid:60000", [f"{ids[0]}=yes", f"{ids[1]}=no"]))
    now = asked(acme)
    assert now[about(acme, name), "also_paid=yes"]["kind"] == "yesno" and now[about(acme, name), "also_paid=no"]["value"] == "no"
    assert now[about(acme, name), "also_paid:30000"]["value"] is None  # nobody has said anything of the third
    acme.say((about(acme, name), "also_paid:30000", "yes"), ("company", "unnamed_1099:20000", "no"))
    assert box(acme, name) == ("2900.00", "exact")
    both = asked(acme)[about(acme, name), "also_paid=yes"]
    assert (both["kind"], both["value"], [r["who"] for r in both["items"]]) == ("payments", "yes", ["yes", "yes"])
    acme.say((about(acme, name), "also_paid=yes", "no"))
    assert acme.people_now()[name]["total"] == "2500.00"


# -- the words on paper -------------------------------------------------------------------


def test_rent_and_work_below_their_limits_have_a_row_each(acme):
    name = "Mix Mo"
    acme.vendor(name)
    acme.expense(name, "1180.89")
    acme.expense(name, "712.80", account=acme.rent)
    assert [(r["Form"], r["Box"], r["Amount"]) for r in table(acme)] == [("1099-MISC", "1", "712.80"), ("1099-NEC", "1a", "1180.89")]
    assert box(acme, name) == ("1180.89", "exact") and acme.get("2026")["below"].startswith("1 contractor was paid")
    # the account alone says what is rent: when both together are enough for a form, the owner says it
    acme.expense(name, "700.00")
    row = table(acme)[0]
    assert (row["Form"], row["Amount"], row["State"]) == ("", "2593.69", "to decide") and asked(acme)[about(acme, name), "sort_1099"]["suggested"] == "both"
    acme.say((about(acme, name), "sort_1099", "both"))
    assert [(r["Form"], r["Amount"], r["State"]) for r in table(acme)] == [("1099-MISC", "712.80", "below the limit so far"), ("1099-NEC", "1880.89", "below the limit so far")]


def test_an_answer_from_a_page_of_before_says_what_to_do(acme):
    acme.vendor("Nora Finch")
    acme.expense("Nora Finch", "2500.00")
    said = acme.say(("company", "unnamed_1099:1", "no"), status=404)
    assert "changed" in said["detail"]
