"""What a paper's card does with what it knows: a new vendor's own category,
a card that was learned for papers of other shops, and its sentences."""

import json

import pytest

from app.edition import cards, checks, proposals
from app.edition.said import Said
from app.models.contacts import Vendor
from tests.edition.papers_fake import change, codes, item, pdf, read, shell, yes
from tests.edition.test_cards import books  # noqa: F401
from tests.edition.test_checks import DAY, ago, known, step  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401


def said(one, code):
    return next((c["level"], c["text"]) for c in one["checks"] if c["code"] == code)


# -- the two categories of a new vendor's card ---------------------------------


@pytest.mark.parametrize("paper", ["receipt", "bill"])
def test_the_usual_category_of_a_new_vendor_is_the_one_of_its_first_entry(desk, known, paper):  # noqa: F811
    data = shell(DAY, shell="NEW SHOP") if paper == "receipt" else pdf(["NEW SHOP", "Invoice Z-101", DAY, "Subtotal   100.00", "Total   100.00"])
    seen = read(desk, data)
    assert "needs" in codes(item(desk, seen), "stop")
    one = change(desk, seen, default_expense_account_id=known["fuel"])
    values = {f["key"]: f["value"] for f in one["card"]["fields"]}
    assert values["2.body.expense_account_id" if paper == "receipt" else "2.body.lines.0.account_id"] == known["fuel"], "and it is shown so"
    assert not codes(one, "stop") and said(one, "category") == ("ok", "Fuel, which you chose as the usual category for New Shop.")
    # what they choose for this one entry alone is not touched by the other
    one = change(desk, seen, **{"expense_account_id" if paper == "receipt" else "lines.0.account_id": known["6400"]}) if "6400" in known else one
    assert yes(desk, seen).json()["state"] == "applied"


def test_a_category_that_is_there_already_stays(known):  # noqa: F811
    vendor = step("/api/vendors", {"name": "Zed", "default_expense_account_id": 5})
    spent = step("/api/expenses", {"vendor_id": "$1.id", "expense_account_id": 7, "amount": "1"})
    split = step("/api/expenses", {"vendor_id": "$1.id", "lines": [{"account_id": 7, "amount": "1"}]})
    other = step("/api/expenses", {"vendor_id": 3, "amount": "1"})
    owed = step("/api/bills", {"vendor_id": "$1.id", "lines": [{"amount": "1", "item_id": 4}, {"amount": "2"}, {"amount": "3", "account_id": 9}]})
    for alone in (spent, split, other):
        assert cards.with_new_vendors_category([vendor, alone]) == [vendor, alone]
    assert [ln.get("account_id") for ln in cards.with_new_vendors_category([vendor, owed])[1]["body"]["lines"]] == [None, 5, 9]
    assert cards.with_new_vendors_category([{**vendor, "body": {"name": "Zed"}}, owed]) == [{**vendor, "body": {"name": "Zed"}}, owed]


# -- a card that was learned ---------------------------------------------------


def _listed(client, ref):
    """As the list has it, without anybody having opened it."""
    return next(i for i in proposals.listed(("ready", "needs_you")) if i["ref"] == ref)


def test_after_one_card_is_learned_the_papers_of_every_shop_know_it(desk, known):  # noqa: F811
    first = read(desk, shell(ago(3), shell="NEW SHOP", visa="Visa ending 5555"))
    others = [read(desk, shell(ago(n), visa=f"Visa ending {last}", total="Total   42.50")) for n, last in ((1, "5555"), (2, "5556"))]
    looks = lambda seen: said({"checks": _listed(desk, seen["item"]["ref"])["checks"]}, "paid_from")  # noqa: E731
    assert [looks(seen)[0] for seen in others] == ["look", "look"]
    change(desk, first, paid_from_account_id=known["1010"], expense_account_id=known["fuel"])
    assert yes(desk, first).json()["state"] == "applied"
    assert looks(others[0]) == ("ok", "Paid from Savings, as you chose before for the card or account ending 5555."), "a paper of Shell's, and not opened yet"
    assert looks(others[1])[0] == "look", "another card is still another"


# -- its sentences -------------------------------------------------------------


def test_a_name_that_ends_in_a_full_stop(known, db_session):  # noqa: F811
    db_session.add(Vendor(name="Juniper Lane Print Co."))
    db_session.commit()
    vendor = db_session.query(Vendor).filter_by(name="Juniper Lane Print Co.").one()
    body = {"date": DAY, "vendor_id": vendor.id, "expense_account_id": known["fuel"], "paid_from_account_id": known["1000"], "amount": "9.00"}
    texts = [c["text"] for c in checks.run([step("/api/expenses", body)], "ai")]
    assert "This is your first entry for Juniper Lane Print Co. Check that it is the right vendor." in texts
    assert not any(".." in t.replace("...", "") for t in texts), texts
    done = cards.describe([{**step("/api/vendors", {"name": "Print Co."}), "state": "applied", "answer": {"id": vendor.id}}, step("/api/expenses", {**body, "vendor_id": "$1.id"})])
    assert "Done already: New vendor: Print Co." in done["notes"]
    assert cards.one_stop("a number ending ...4417.. Then ... so.") == "a number ending ...4417. Then ... so."


def test_words_are_quoted_as_they_were_typed():
    """Miller & Sons is no customer here, so the words were cut at the "&"."""
    [piece] = Said(["invoice Miller & Sons $500"]).pieces
    assert piece.quoted == "invoice Miller & Sons $500"
    several = Said(["pay Shell & Son, $42 and Costco plus Co $18; thanks"]).pieces
    assert [" ".join(p.quoted.split()) for p in several][0].startswith("pay Shell & Son, $42")
    assert json.dumps([p.quoted for p in several]).count("&") == 1
