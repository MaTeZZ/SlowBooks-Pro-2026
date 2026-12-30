"""Money a shop gave back: a card of its own, on the account it came to, in
the category of the purchase, and always with a question."""

from datetime import date

import pytest

from app.edition import checks, documents, policy
from app.models.accounts import Account, AccountType
from app.models.attachments import Attachment
from app.models.banking import BankAccount
from app.models.transactions import Transaction
from app.services.settings_service import set_setting
from tests.edition.papers_fake import change, codes, item, paper, pdf, read, shell, yes
from tests.edition.test_cards import _made, books  # noqa: F401
from tests.edition.test_checks import DAY, ago, bill, known, step  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401
from tests.edition.test_paper_cards import said

BACK = ["SHELL", "REFUND", DAY, "Subtotal   29.00", "Sales tax   2.00", "Total   31.00", "Visa ending 0021"]


@pytest.fixture
def shop(desk, known, db_session):  # noqa: F811
    """Shell's three fill-ups of 31, 32 and 33 dollars, and a Visa ending 0021."""
    db_session.add(BankAccount(name="Business Visa", account_id=known["visa"], last_four="0021"))
    db_session.commit()
    desk.db = db_session
    return desk


def body(one):
    return one["steps"][-1]["body"]


def test_a_refund_becomes_a_card_with_a_question(shop, known):  # noqa: F811
    seen = read(shop, pdf(BACK), "refund.pdf")
    one = item(shop, seen)
    assert (one["kind"], one["tier"], one["state"], one["amount"]) == ("money_back", "single", "needs_you", "31.00"), seen
    assert body(one) == {"vendor_id": known["shell"], "date": DAY, "amount": "31.00", "category_account_id": known["fuel"], "account_id": known["visa"]}
    assert one["card"]["title"] == "Money back: Shell, $31.00" and one["card"]["lines"] == ["Visa down $31.00", "Fuel down $31.00"]
    assert not codes(one, "stop")
    level, text = said(one, "money_back")
    on = f"{date.fromisoformat(ago(30)):%b} {date.fromisoformat(ago(30)).day}, {date.fromisoformat(ago(30)).year}"
    assert (level, text) == ("look", f"$31.00 came back from Shell. The purchase seems to be your expense of {on} for $31.00, so it comes off Fuel again. Is that right?")
    assert said(one, "paid_from") == ("ok", "The paper says the card or account ending 0021, which is Visa.")
    assert {f["key"]: f["label"] for f in one["card"]["fields"]}["1.body.account_id"] == "Came back to"

    done = yes(shop, seen)
    assert done.json()["state"] == "applied", done.text
    made = next(i for t, i in item(shop, seen)["steps"][0]["records"] if t == "transactions")
    entry = shop.db.get(Transaction, made)
    assert entry.source_type == "bank_entry" and entry.vendor_id == known["shell"]
    assert sorted((ln.account_id, str(ln.debit), str(ln.credit)) for ln in entry.lines) == sorted([(known["visa"], "31.00", "0.00"), (known["fuel"], "0.00", "31.00")])
    # its paper is kept with it
    kept = paper(shop, seen["ref"])
    assert (kept["shown"], kept["entry"]) == ("entered", {"kind": "bank_entry", "id": made, "hash": f"#/journal/{made}"})
    assert shop.db.query(Attachment).filter_by(entity_type="bank_entry", entity_id=made).count() == 1
    # and it can be taken back
    one = item(shop, seen)
    assert one["can_undo"] and shop.post(f"/api/edition/proposals/{one['ref']}/undo").json()["state"] == "undone"
    assert paper(shop, seen["ref"])["shown"] == "undone"


def test_a_part_of_a_purchase_and_one_that_is_not_found(shop, known):  # noqa: F811
    part = item(shop, read(shop, pdf([*BACK[:3], "Total   12.00", BACK[-1]])))
    assert body(part)["category_account_id"] == known["fuel"] and "for $33.00, so it comes off Fuel again" in said(part, "money_back")[1]
    more = read(shop, pdf([*BACK[:3], "Total   99.00", BACK[-1]]))
    one = item(shop, more)
    assert "category_account_id" not in body(one) and one["kind"] == "money_back"
    assert said(one, "needs") == ("stop", "Choose the category that the purchase was in. PraxeumBooks did not find it by itself.")
    one = change(shop, more, category_account_id=known["fuel"])
    assert one["state"] == "needs_you" and not codes(one, "stop"), one["checks"]
    assert said(one, "money_back")[1].startswith("$99.00 came back from Shell. PraxeumBooks found no purchase from them that it could be for. Check that Fuel is where you put it.")
    # a shop that nobody knows is not made a vendor by it
    new = item(shop, read(shop, pdf(["NEW SHOP", *BACK[1:]])))
    assert [s["path"] for s in new["steps"]] == ["/api/banking/transactions"] and body(new)["payee"] == "New Shop"


def test_a_purchase_that_was_a_bill_or_in_two_categories(shop, known):  # noqa: F811
    _made(shop, "/api/bills", bill(known, bill_number="Z-9", date=ago(9), lines=[{"account_id": known["6400"] if "6400" in known else known["fuel"], "amount": "55.00", "description": "Paint"}]))
    one = item(shop, read(shop, pdf(["ZETA SUPPLY", *BACK[1:3], "Total   55.00", BACK[-1]])))
    assert "seems to be your bill Z-9 of" in said(one, "money_back")[1]
    _made(shop, "/api/expenses", {"date": ago(3), "payee": "Two Ways", "paid_from_account_id": known["1000"], "lines": [{"account_id": known["fuel"], "amount": "5.00"}, {"account_id": known["5300"], "amount": "5.00"}]})
    two = item(shop, read(shop, pdf(["TWO WAYS", *BACK[1:3], "Total   10.00"])))
    assert "category_account_id" not in body(two) and "needs" in codes(two, "stop")
    assert body(two)["account_id"] == known["1000"] and "The purchase was paid from Checking" in said(two, "paid_from")[1]


def test_two_purchases_it_could_be_for(shop, known):  # noqa: F811
    """Of the same amount in two categories: nobody can tell which came back."""
    for account in ("fuel", "5300"):
        _made(shop, "/api/expenses", {"date": ago(3), "payee": "Two Ways", "paid_from_account_id": known["1000"], "expense_account_id": known[account], "amount": "10.00"})
    seen = read(shop, pdf(["TWO WAYS", *BACK[1:3], "Total   10.00"]))
    assert "category_account_id" not in body(item(shop, seen)) and "needs" in codes(item(shop, seen), "stop")


def test_a_refund_that_came_with_its_receipt(shop, known):  # noqa: F811
    """The purchase is not in the books when the refund is read. The yes to it
    says the category, without anybody opening the refund."""
    from app.edition import proposals

    back = read(shop, pdf(["NEW SHOP", *BACK[1:]]))
    bought = read(shop, pdf(["NEW SHOP", ago(2), "Subtotal   29.00", "Sales tax   2.00", "Total   31.00", "Visa ending 0021"]))
    assert "needs" in codes(item(shop, back), "stop")
    change(shop, bought, expense_account_id=known["fuel"])
    assert yes(shop, bought).json()["state"] == "applied"
    listed = next(i for i in proposals.listed(("ready", "needs_you")) if i["ref"] == back["item"]["ref"])
    assert not codes(listed, "stop") and listed["amount"] == "31.00" and listed["state"] == "needs_you"


def test_the_statements_line_finds_it_whichever_came_first(shop, known):  # noqa: F811
    from app.edition import statements
    from tests.edition.statement_books import reading

    on = date.fromisoformat(DAY)
    seen = read(shop, pdf(BACK))
    ref = statements.propose("PAGES1", reading([(DAY, "31.00", "SHELL OIL 0044 REFUND")], last4="0021", card=True, days=(on, on)), None, "admin")
    [line] = shop.get(f"/api/edition/statements/{ref}").json()["lines"]
    assert (line["fate"], line["how"]) == ("ask", "double") and "Money back: Shell, $31.00" in line["why"], "it waits beside it, and is not entered twice"
    before = shop.db.query(Transaction).count()
    assert yes(shop, seen).json()["state"] == "applied"
    [line] = shop.get(f"/api/edition/statements/{ref}").json()["lines"]
    assert (line["fate"], line["how"]) == ("there", "match"), line
    assert yes(shop, ref).json()["state"] == "applied"
    assert shop.db.query(Transaction).count() == before + 1


def test_the_banks_own_line_was_entered_first(shop, known):  # noqa: F811
    _made(shop, "/api/banking/transactions", {"account_id": known["visa"], "date": DAY, "amount": "31.00", "category_account_id": known["fuel"], "payee": "SHELL OIL 0044 RETURN"})
    level, text = said(item(shop, read(shop, pdf([*BACK[:2], ago(4), *BACK[3:]]))), "same_amount")
    assert level == "look" and text.startswith("Your books already have $31.00 that came into Visa on") and "Is this the same one?" in text


def test_money_given_to_a_customer_is_no_money_back(shop):
    set_setting(shop.db, "company_name", "Harbor Light Bakery")
    shop.db.commit()
    seen = read(shop, pdf(["HARBOR LIGHT BAKERY", *BACK[1:]]))
    assert seen["item"] is None and "gave back to a customer" in seen["why"]
    assert item(shop, read(shop, pdf(BACK)))["kind"] == "money_back"


@pytest.mark.parametrize("change_, says", [
    ({"amount": "-31.00"}, "Money back is more than $0.00"), ({"customer_id": "acme"}, "What a customer paid you goes under Receive Payment"), ({"category_account_id": "1000"}, "is a bank or card account. Choose the category"),
    ({"category_account_id": "4000"}, "is income. Money back lowers what you spent"), ({"account_id": "fuel"}, "is not a bank or card account"), ({"category_account_id": None}, "Choose a category."),
    ({"account_id": None}, "Choose the card or account the money came back to."), ({"category_account_id": "1100"}, "can't post to"),
    ({"splits": [{"category_account_id": 1, "amount": "31.00"}]}, "in one category"),
])  # fmt: skip
def test_nothing_else_goes_through_the_banks_register(shop, known, change_, says):  # noqa: F811
    """An assistant may prepare money back, and with it no deposit, transfer or income."""
    fine = {"account_id": known["visa"], "date": DAY, "amount": "31.00", "category_account_id": known["fuel"], "vendor_id": known["shell"]}
    got = {**fine, **{k: known.get(v, v) if isinstance(v, str) else v for k, v in change_.items()}}
    found = checks.run([step("/api/banking/transactions", got)], "ai")
    assert any(says in c["text"] for c in found if c["level"] == "stop"), found
    found = checks.run([step("/api/banking/transactions", fine)], "ai")
    assert not [c for c in found if c["level"] == "stop"] and "money_back" in {c["code"] for c in found if c["level"] == "look"}


def test_a_refund_that_the_shop_keeps(shop):
    one = item(shop, read(shop, pdf([*BACK[:-1], "Refunded to store credit"])))
    assert "none came back to" in said(one, "paid_from")[1]


def test_a_person_can_say_that_it_is_a_receipt_or_the_other_way_round(shop, known):  # noqa: F811
    seen = read(shop, pdf(BACK))
    one = item(shop, seen)
    assert shop.post(f"/api/edition/proposals/{one['ref']}/reject", json={"content_hash": one["content_hash"]}).status_code == 200
    again = shop.post(f"/api/edition/documents/{seen['ref']}/enter", json={"kind": "receipt"}).json()
    assert item(shop, again)["kind"] == "expense" and "Check that this money was really spent." in str(item(shop, again)["checks"])
    slip = read(shop, shell(DAY))
    one = item(shop, slip)
    shop.post(f"/api/edition/proposals/{one['ref']}/reject", json={"content_hash": one["content_hash"]})
    back = item(shop, shop.post(f"/api/edition/documents/{slip['ref']}/enter", json={"kind": "refund"}).json())
    assert back["kind"] == "money_back" and "not_this_kind" not in codes(back)


def test_what_upstream_still_has():
    import inspect

    from app.routes import banking

    assert policy.rule("POST", "/api/banking/transactions").undo[1] == "/api/banking/entries/{id}/void"
    assert "allow_duplicate_check_number" in inspect.signature(banking.create_bank_transaction).parameters and callable(banking.void_bank_entry)
    assert documents.RECORDS["/api/banking/transactions"][0] == "bank_entry"
    assert Account and AccountType


def test_a_refund_of_a_shop_that_was_added_with_its_purchase(shop, known):  # noqa: F811
    """Both papers dropped together. After the yes to the purchase the shop is
    a vendor, and the refund's card is theirs."""
    slip = read(shop, pdf(["FERN & OAK OFFICE", DAY, "Subtotal   180.00", "Sales tax   6.42", "Total   186.42", "Visa ending 0021"]))
    back = read(shop, pdf(["FERN & OAK OFFICE", "REFUND", DAY, "Subtotal   88.00", "Sales tax   2.17", "Total   90.17", "Visa ending 0021"]))
    assert body(item(shop, back)).get("payee") and not body(item(shop, back)).get("vendor_id")
    change(shop, slip, expense_account_id=known["6000"])
    assert yes(shop, slip).json()["state"] == "applied"
    one = item(shop, back)
    assert one["kind"] == "money_back" and body(one).get("vendor_id") and "payee" not in body(one)
    texts = [c["text"] for c in one["checks"]]
    assert not any("is not one of your vendors" in t or "You have a vendor called" in t for t in texts), texts


def test_what_the_page_does_not_say_is_not_shown_as_printed(shop, monkeypatch):
    seen = read(shop, pdf(BACK))
    assert paper(shop, seen["ref"])["facts"]["total"]["there"] is True
    real = documents.of

    def another(ref):
        found = real(ref)
        found.facts.total = found.facts.total._replace(printed="63.20")
        return found

    monkeypatch.setattr(documents, "of", another)
    assert paper(shop, seen["ref"])["facts"]["total"]["there"] is False
