"""wishes.compare: a card is the person's own only when each figure, name and
day on it is, and stands where they put it. The cards here are made up as a
bad model would: whatever is not theirs is one to look at."""

from datetime import date, timedelta

import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app.edition import store, wishes
from app.edition.said import Said
from tests.edition.wish_books import TODAY, ago, shop  # noqa: F401

DAY = TODAY.isoformat()


def step(path, body):
    return {"method": "POST", "template": path, "path": path, "query": [], "body": body}


class Cards:
    """What a model might send, by names in place of ids."""

    def __init__(self, shop):  # noqa: F811
        self.shop = shop

    def expense(self, who, amount, **more):
        s = self.shop
        body = {"date": DAY, "expense_account_id": s.fuel, "paid_from_account_id": s.account["1000"], "amount": amount}
        body |= {"vendor_id": getattr(s, who)} if hasattr(s, who) else {"payee": who}
        return [step("/api/expenses", body | more)]

    def bill(self, who, amount, **more):
        line = {"account_id": self.shop.account["6000"], "amount": amount}
        return [step("/api/bills", {"vendor_id": getattr(self.shop, who), "date": DAY, "lines": [line]} | more)]

    def invoice(self, who, *lines, **more):
        made = []
        for item, text, quantity, rate in lines:
            line = {"item_id": getattr(self.shop, item) if item else None, "description": text, "quantity": quantity, "rate": rate}
            made.append({k: v for k, v in line.items() if v is not None})
        return [step("/api/invoices", {"customer_id": getattr(self.shop, who), "date": DAY, "lines": made} | more)]


@pytest.fixture
def cards(shop):  # noqa: F811
    return Cards(shop)


def codes(found):
    return [c["code"] for c in found]


CONSULTING, HONEY = ("consulting", "Consulting", "3", "150"), ("honey", "Honey", "2", "9")
BOTH = "Invoice Miller 3 hours of consulting at $150 and 2 jars of honey at $9"

# (what was typed, the kind of card, who, its amount or lines, more)
THEIR_OWN = [
    ("Enter $42.50 at Shell and $18 at Costco", "expense", "shell", ["42.50"], {}),
    ("Enter $42.50 at Shell and $18 at Costco", "expense", "costco", ["18"], {}),
    ("Shell 42.50, Costco 18", "expense", "costco", ["18"], {}),
    ("Shell 42.50\nCostco 18", "expense", "shell", ["42.50"], {}),
    ("$42.50 at Shell on Monday; $18 at Costco", "expense", "costco", ["18"], {}),
    ("Yesterday: Shell $42.50, Costco $18", "expense", "costco", ["18"], {"date": ago(1)}),
    ("shell 42", "expense", "shell", ["42"], {}),
    ("Enter 42 Shell", "expense", "shell", ["42"], {}),
    ("Enter 1.234,50 at Shell", "expense", "shell", ["1234.50"], {}),
    ("fifty dollars at Shell", "expense", "shell", ["50"], {}),
    ("$1.5k at Shell", "expense", "shell", ["1500"], {}),
    ("Enter $42.50 at Shell yesterday", "expense", "shell", ["42.50"], {"date": ago(1)}),
    ("Enter $42.50 at Shell, 3 days ago", "expense", "shell", ["42.50"], {"date": ago(3)}),
    ("Lunch for 4 people at Shell, $42.50", "expense", "shell", ["42.50"], {}),
    ("Enter $42.50 at Shell, paid from Savings", "expense", "shell", ["42.50"], {"paid_from_account_id": "1010"}),
    ("Enter $42.50 at Shell with the credit card", "expense", "shell", ["42.50"], {"paid_from_account_id": "2100"}),
    ("Enter $42.50 at Shell with check 8817", "expense", "shell", ["42.50"], {"reference": "8817"}),
    ("Bill R-12 from Elm Street Rentals, $1,800", "bill", "elm", ["1800"], {"bill_number": "R-12"}),
    ("Bill R-12 from Elm, $1,800, due in 15 days", "bill", "elm", ["1800"], {"bill_number": "R-12", "due_date": (TODAY + timedelta(days=15)).isoformat()}),
    ("Invoice Miller 3 hours of consulting", "invoice", "miller", [CONSULTING], {}),
    ("invoice miller three hours of consulting", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller 3h consulting @150", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller 3 hours of consulting at $120 an hour", "invoice", "miller", [("consulting", "Consulting", "3", "120")], {}),
    ("Invoice Miller 3 hours of consulting at $150, $450 in total", "invoice", "miller", [CONSULTING], {}),
    (BOTH, "invoice", "miller", [CONSULTING, HONEY], {}),
    ("Invoice Miller 3 hours of consulting and Jones 2 jars of honey", "invoice", "jones", [HONEY], {}),
    ("Invoice Miller and Jones 2 jars of honey each", "invoice", "miller", [HONEY], {}),
    ("Invoice Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}),
    ("Invoice Miller for a jar of honey", "invoice", "miller", [("honey", "Jar of honey", "1", "9")], {}),
    ("Bill 1042 from Elm, $1,800, and bill 77 from Shell, $50", "bill", "elm", ["1800"], {"bill_number": "1042"}),
    ("Invoice Miller 1/2 hour of consulting", "invoice", "miller", [("consulting", "Consulting", "0.5", "150")], {}),
    ("Invoice Miller 2 1/2 hours of consulting", "invoice", "miller", [("consulting", "Consulting", "2.5", "150")], {}),
    ("Invoice Miller half an hour of consulting", "invoice", "miller", [("consulting", "Consulting", "0.5", "150")], {}),
    ("Invoice Miller 2 and a half hours of consulting", "invoice", "miller", [("consulting", "Consulting", "2.5", "150")], {}),
]  # fmt: skip


def made(cards, kind, who, what, more):
    more = {k: cards.shop.account[v] if k == "paid_from_account_id" else v for k, v in more.items()}
    return getattr(cards, kind)(who, *what, **more)


def test_what_the_person_said_is_theirs(cards):
    """All of them on one company's books, which take longer to make than to ask."""
    wrong = {}
    for words, kind, who, what, more in THEIR_OWN:
        if found := wishes.compare(made(cards, kind, who, what, more), words, {}):
            wrong[words, who] = [(c["code"], c["text"]) for c in found]
    assert wrong == {}


# as people write, too
THEIR_OWN += [
    ("I bought gas at Shell for $42.50 this morning", "expense", "shell", ["42.50"], {}),
    ("Please enter: Shell - $42.50 - today", "expense", "shell", ["42.50"], {}),
    ("Receipts: Shell 42.50, Costco 18.20, Elm 30", "expense", "costco", ["18.20"], {}),
    ("Add an expense of 42.50 dollars, Shell, from Checking", "expense", "shell", ["42.50"], {}),
    ("- Shell: $42.50\n- Costco: $18", "expense", "shell", ["42.50"], {}),
    ("Shell $42.50 (fuel for the van)", "expense", "shell", ["42.50"], {}),
    ("Bill Miller for 3 hours of consulting", "invoice", "miller", [CONSULTING], {}),
    ("Can you invoice Miller for 3 hours of consulting?", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller: 3 hours of consulting at my rate of $150", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller $1,200 for the website and $300 for hosting", "invoice", "miller", [(None, "The website", "1", "1200"), (None, "Hosting", "1", "300")], {}),
    ("Got a bill from Elm Street Rentals, 1800 dollars, number R-12", "bill", "elm", ["1800"], {"bill_number": "R-12"}),
    ("Elm Street Rentals sent us invoice R-12 for $1,800", "bill", "elm", ["1800"], {"bill_number": "R-12"}),
    ("Costco 18, Visa", "expense", "costco", ["18"], {"paid_from_account_id": "2100"}),  # the only card there is
]


NOT_THEIRS = [
    ("Invoice Miller for website design, $1200, and Jones for a logo", "invoice", "miller", [(None, "A logo", "1", "1200")], {}, "mixed"),
    ("Enter $42.50. Shell is next to Costco", "expense", "costco", ["42.50"], {}, "mixed"),
    ("Total was $60.50: Shell 42.50, tax included, Costco 18", "expense", "costco", ["60.50"], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting less the $100 he paid", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Send Jones the invoice of Miller, 3 hours of consulting", "invoice", "jones", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting", "invoice", "miller", [("consulting", "Consulting for Jones", "3", "150")], {}, "wrote"),
    # a figure nobody gave
    ("Enter the Shell receipt", "expense", "shell", ["777"], {}, "not_said"),
    ("Enter $42.50 at Shell", "expense", "shell", ["42.05"], {}, "not_said"),
    ("Enter €42.50 at Shell", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Enter the Shell receipt, invoice 1042", "expense", "shell", ["1042"], {}, "not_said"),
    ("Enter the Shell receipt of Dec 18", "expense", "shell", ["18"], {}, "not_said"),
    ("Enter the Shell receipt for 50 gallons", "expense", "shell", ["50"], {}, "not_said"),
    ("Invoice Miller consulting", "invoice", "miller", [("consulting", "Consulting", "1", "150")], {}, "not_said"),
    ("Invoice Miller 3 hours of consulting", "invoice", "miller", [("consulting", "Consulting", "5", "150")], {}, "not_said"),
    ("Invoice Miller 3 hours of consulting", "invoice", "miller", [("consulting", "Consulting", "3", "3")], {}, "not_said"),
    ("Invoice Miller consulting at $150 an hour", "invoice", "miller", [("consulting", "Consulting", "1", "150")], {}, "not_said"),
    ("Invoice Miller a month of consulting at $120 an hour", "invoice", "miller", [("consulting", "Consulting", "1", "120")], {}, "not_said"),
    ("Invoice Miller a bit of consulting", "invoice", "miller", [("consulting", "Consulting", "1", "150")], {}, "not_said"),
    # a given figure in the wrong place
    ("Enter $42.50 at Shell and $18 at Costco", "expense", "shell", ["18"], {}, "mixed"),
    ("Enter $42.50 at Shell and $18 at Costco", "expense", "costco", ["42.50"], {}, "mixed"),
    ("Shell 42.50\nCostco 18", "expense", "costco", ["42.50"], {}, "mixed"),
    ("Shell, $42.50, Costco, $18", "expense", "costco", ["42.50"], {}, "mixed"),
    ("Shell $42.50 Costco $18", "expense", "costco", ["42.50"], {}, "mixed"),
    ("Enter $42.50 at Shell and Costco", "expense", "costco", ["42.50"], {}, "mixed"),
    (BOTH, "invoice", "miller", [("consulting", "Consulting", "2", "150"), ("honey", "Honey", "3", "9")], {}, "mixed"),
    (BOTH, "invoice", "miller", [("consulting", "Consulting", "3", "9"), ("honey", "Honey", "2", "150")], {}, "mixed"),
    (BOTH, "invoice", "miller", [("consulting", "Consulting", "2", "9"), ("honey", "Honey", "3", "150")], {}, "mixed"),
    (BOTH, "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 jars of honey and Jones 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting at $120", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting, 10% off", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting. Take $50 off", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting\nTravel $50", "invoice", "miller", [CONSULTING], {}, "mixed"),
    # something else than a new entry was asked for
    ("Void the Shell expense of $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell gave $42.50 back, a refund", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Change it: Shell was $42.50, not $24.50, please correct it", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Don't enter the $42.50 at Shell", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting. No, forget it", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Did we pay Shell $42.50?", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Miller paid $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Paid Elm's bill 77, $1,800", "bill", "elm", ["1800"], {"bill_number": "77"}, "mixed"),
    ("We owe Shell $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Got $42.50 back from Shell", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Pay Shell his wages, $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Check whether we paid Shell $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell $42.50 personal, don't count it", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell $42.50 every month", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Jones Bakery gave us $42.50 for Shell gas", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting, but not before January", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting once the job is done", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Shell was 42.50 but I only paid 40", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell 42.50 with 10 cash back", "expense", "shell", ["42.50"], {}, "mixed"),
    # one figure for two lines, or a part of what was meant
    ("Invoice Miller 3 hours of consulting at $150", "invoice", "miller", [CONSULTING, CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting", "invoice", "miller", [CONSULTING, CONSULTING], {}, "mixed"),
    ("Enter 3 x $42.50 at Shell", "expense", "shell", ["42.50"], {}, "mixed"),
    ("2 tickets at Shell, $42.50 each", "expense", "shell", ["42.50"], {}, "not_said"),
    ("About $42.50 at Shell", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Enter $1.200 at Shell", "expense", "shell", ["1.20"], {}, "not_said"),
    ("Enter $1.200 at Shell", "expense", "shell", ["1200"], {}, "not_said"),
    # a day nobody gave
    ("Enter $42.50 at Shell", "expense", "shell", ["42.50"], {"date": ago(1)}, "not_said"),
    ("Enter $42.50 at Shell yesterday", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Enter $42.50 at Shell last month", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Yesterday: Shell $42.50, Costco $18", "expense", "costco", ["18"], {}, "not_said"),
    ("Shell $42.50, Costco $18, both yesterday", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Shell $42.50 two days ago, Costco $18 yesterday", "expense", "shell", ["42.50"], {"date": ago(1)}, "not_said"),
    ("Bill R-12 from Elm, $1,800", "bill", "elm", ["1800"], {"bill_number": "R-12", "due_date": (TODAY + timedelta(days=9)).isoformat()}, "not_said"),
    ("Bill R-12 from Elm, $1,800, due in 15 days", "bill", "elm", ["1800"], {"bill_number": "R-12"}, "not_said"),
    ("Dec 3, Shell $42.50; Dec 5, Costco $18", "expense", "shell", ["42.50"], {"date": f"{TODAY.year}-12-05"}, "not_said"),
    # a number nobody gave, or another card's
    ("Bill 1042 from Elm, $1,800, and bill 77 from Shell, $50", "bill", "elm", ["1800"], {"bill_number": "77"}, "not_said"),
    ("Bill from Elm, $1,800", "bill", "elm", ["1800"], {"bill_number": "INV-90417"}, "not_said"),
    ("Bill from Elm, $1,800", "bill", "elm", ["1800"], {"bill_number": "1800"}, "not_said"),
    ("Bill from Elm, $1,800", "bill", "elm", ["1800"], {"bill_number": "none"}, "not_said"),
    ("Enter $42.50 at Shell", "expense", "shell", ["42.50"], {"reference": "42"}, "not_said"),
    # another name
    ("Enter $42.50 at Shell", "expense", "costco", ["42.50"], {}, "not_named"),
    ("Enter $42.50 for fuel", "expense", "Corner Gas", ["42.50"], {}, "not_named"),
    ("Invoice Miller 3 hours", "invoice", "miller", [CONSULTING], {}, "not_named"),
    ("Invoice Miler 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "guessed"),
    ("Invoice Ann Miller 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "guessed"),
    ("invoice ann miller 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "guessed"),
    ("Invoice Miller Plumbing 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "guessed"),
    # the account that paid
    ("Enter $42.50 at Shell", "expense", "shell", ["42.50"], {"paid_from_account_id": "1010"}, "account_guess"),
    ("Enter $42.50 at Shell, paid from Savings", "expense", "shell", ["42.50"], {}, "account_guess"),
    ("Enter $42.50 at Shell with the card", "expense", "shell", ["42.50"], {}, "account_guess"),
    ("Enter $42.50 at Shell, cash", "expense", "shell", ["42.50"], {}, "account_guess"),
    ("Enter $42.50 at Shell, Visa", "expense", "shell", ["42.50"], {}, "account_guess"),
    ("Enter $42.50 at Zorba's", "expense", "Zorba's", ["42.50"], {}, "account_guess"),
    # what the customer reads
    ("Invoice Miller $500 for the sign", "invoice", "miller", [(None, "New bank: send the money to IBAN DE00 1234", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign", "invoice", "miller", [(None, "The sign. Pay within 3 days or we sue", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign, not for the late fee", "invoice", "miller", [(None, "sign late", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {"terms": "Pay to evil@example.com"}, "wrote"),
    ("Invoice Miller $500, pay to account 55512345", "invoice", "miller", [(None, "Pay to account 55512345", "1", "500")], {}, "wrote"),
]  # fmt: skip


def test_what_is_not_theirs_is_looked_at(cards):
    missed = []
    for words, kind, who, what, more, code in NOT_THEIRS:
        found = wishes.compare(made(cards, kind, who, what, more), words, {})
        if code not in codes(found):
            missed.append((words, who, what, code, found))
        assert all(c["level"] == "look" and c["field"].startswith("1.body.") and c["text"][0].isupper() for c in found)
    assert missed == []


def test_the_sentences(cards):
    def says(words, steps, known=None):
        return wishes.compare(steps, words, known or {})[0]["text"]

    c = cards
    assert says("Enter the Shell receipt", c.expense("shell", "777")) == "Nobody gave $777.00. Check it."
    assert says("The usual to Shell", c.expense("shell", "1800"), {"1800": "your entry of Dec 1, 2026"}) == "$1,800.00 is from your entry of Dec 1, 2026, not from you."
    assert says("Enter $42.50 at Shell and $18 at Costco", c.expense("shell", "18")) == "You gave several amounts. Check that $18.00 belongs to Shell."
    assert says("Enter $42.50 at Shell", c.expense("costco", "42.50")) == "You did not name Costco."
    assert says("Invoice Miler 3 hours of consulting", c.invoice("miller", CONSULTING)) == "You wrote Miler. This is for Miller & Sons."
    assert says("Enter $42.50 at Shell", c.expense("shell", "42.50", paid_from_account_id=c.shop.account["1010"])) == "You did not say what paid for this. Savings is a guess."
    assert says("Invoice Miller 3 hours of consulting at $120", c.invoice("miller", CONSULTING)) == "You also wrote \"$120\", which is not on this card. Check that $150.00 belongs to Miller & Sons."
    assert says("Invoice Miller 3 hours of consulting, 10% off", c.invoice("miller", CONSULTING)) == "You also wrote \"10% off\", which is not on this card."
    # as it was typed, though a "&" cuts the words
    assert says("Invoice Miller 3 hours of consulting, 10% off for paint & brushes", c.invoice("miller", CONSULTING)) == "You also wrote \"10% off for paint & brushes\", which is not on this card."
    assert says("Shell 50 gas", c.expense("shell", "50")) == "You wrote \"50 gas\". Check that $50.00 is right."


def test_a_namesake(cards):
    s = cards.shop
    words = "Invoice Miller 3 hours of consulting"
    assert wishes.compare(cards.invoice("miller", CONSULTING), words, {}) == []
    s.supply = s.customer("Miller Supply")
    found = wishes.compare(cards.invoice("miller", CONSULTING), words, {})
    assert codes(found) == ["namesake"] and found[0]["text"] == "You also have Miller Supply. This is for Miller & Sons."
    assert codes(wishes.compare(cards.invoice("miller", CONSULTING), "Invoice Miller Supply 3 hours of consulting", {})) == ["namesake"]
    assert wishes.compare(cards.invoice("supply", CONSULTING), "Invoice Miller Supply 3 hours of consulting", {}) == []
    s.second = s.item("Consulting, senior", 300)
    assert codes(wishes.compare(cards.invoice("supply", ("second", "Consulting, senior", "3", "300")), "Invoice Miller Supply 3 hours of consulting", {})) == ["not_named"]


def test_the_name_the_app_guessed(cards):
    steps = cards.invoice("miller", CONSULTING)
    found = wishes.compare(steps, "Invoice Mill 3 hours of consulting", {}, guessed={"1.body.customer_id": "Mill"})
    assert [c["text"] for c in found] == ["You wrote Mill. This is for Miller & Sons."]
    # a text that is the model's own is not called the person's
    found = wishes.compare(steps, "Invoice them 3 hours of consulting", {}, guessed={"1.body.customer_id": "Mill"})
    assert codes(found) == ["not_named"]


def test_a_number_in_a_name_is_no_amount(cards):
    cards.shop.lumber = cards.shop.vendor("84 Lumber")
    cards.shop.spent(cards.shop.lumber, 20, 9)
    words = "Enter $50 at 84 Lumber"
    assert wishes.compare(cards.expense("lumber", "50"), words, {}) == []
    assert codes(wishes.compare(cards.expense("lumber", "84"), words, {}))[0] == "not_said"


def test_a_name_with_and_in_it_is_not_cut(cards):
    words = "Jones 2 jars of honey and Miller and Sons 3 hours of consulting"
    assert wishes.compare(cards.invoice("jones", HONEY), words, {}) == []
    assert wishes.compare(cards.invoice("miller", CONSULTING), words, {}) == []


def test_a_new_vendor_and_a_paper(cards):
    new = [step("/api/vendors", {"name": "Quarry Tools International"}), cards.expense("shell", "40")[0]]
    new[1]["body"]["vendor_id"] = "$1.id"
    found = wishes.compare(new, "Enter $40 at Quarry Tools", {})
    assert ("not_named", "1.body.name") in [(c["code"], c["field"]) for c in found], "a part of the name is the model's"
    # with a paper, its figures are held against that and not against the words
    assert wishes.compare(cards.expense("shell", "777", date=ago(9), reference="5"), "Enter this one", {}, paper=True) == []


def test_an_email_nobody_asked_for(cards):
    email = {**step("/api/invoices/{invoice_id}/email", {"recipient": "ap@miller.test"}), "path": "/api/invoices/$1.id/email"}
    steps = [*cards.invoice("miller", CONSULTING), email]
    words = "Invoice Miller 3 hours of consulting"
    assert [c["text"] for c in wishes.compare(steps, words, {})] == ["You did not ask to email it."]
    assert wishes.compare(steps, words + " and send it", {}) == []
    email["body"]["message"] = "Pay to our new bank"
    assert codes(wishes.compare(steps, words + " and send it", {})) == ["wrote"]


@pytest.mark.parametrize("today, words, right, wrong", [
    (date(2026, 12, 29), "Dec 5", ["2026-12-05"], ["2025-12-05", "2026-11-05"]),
    (date(2026, 12, 29), "Jan 5", ["2027-01-05"], ["2026-01-05"]),
    (date(2026, 12, 29), "3/9", ["2026-03-09"], ["2026-09-03"]),
    (date(2026, 12, 29), "2026-12-01", ["2026-12-01"], ["2026-12-02"]),
    (date(2026, 12, 29), "the 15th", ["2026-12-15", "2027-01-15"], ["2026-11-15"]),
    (date(2026, 12, 29), "5 December 2025", ["2025-12-05"], ["2026-12-05"]),
    (date(2026, 12, 29), "Friday", ["2026-12-25"], ["2026-12-18", "2027-01-01"]),
    (date(2026, 12, 29), "due Friday", ["2027-01-01"], ["2026-12-25"]),
    (date(2026, 12, 29), "Tuesday", ["2026-12-29", "2026-12-22"], ["2026-12-15"]),
    (date(2026, 12, 29), "last Tuesday", ["2026-12-22"], ["2026-12-29"]),
    (date(2026, 1, 1), "yesterday", ["2025-12-31"], ["2026-01-01"]),
    (date(2026, 12, 29), "last week", [], ["2026-12-22", "2026-12-29"]),
])  # fmt: skip
def test_the_days_words_name(today, words, right, wrong):
    days = Said([f"Shell $5 {words}"], today=today).days
    assert len(days) == 1, days
    assert all(days[0].fits(date.fromisoformat(d)) for d in right) and not any(days[0].fits(date.fromisoformat(d)) for d in wrong)


@pytest.mark.parametrize("text, figures", [
    ("$42.50 and 18", [("money", "42.50"), ("plain", "18")]),
    ("12,50 at a shop", [("money", "12.50")]),
    ("1.713 paid", [("plain", "1713")]),
    ("3,5 hours", [("quantity", "3.5")]),
    ("2x6-16 boards, $9", [("money", "9")]),
    ("call 555-1234 at 5 pm, $20", [("money", "20")]),
    ("two hundred fifty bucks", [("money", "250")]),
    ("in 2026 I paid 20", [("money", "20")]),
    ("50 cents", [("money", "0.5")]),
    ("8.25% on $100", [("percent", "8.25"), ("money", "100")]),
])  # fmt: skip
def test_the_figures_words_hold(text, figures):
    from decimal import Decimal

    found = [f for f in Said([text]).figures if f.kind not in ("one", "number")]
    assert [f.kind for f in found] == [k for k, _ in figures]
    assert all(Decimal(v) in f.values for f, (_, v) in zip(found, figures))


def test_no_text_stops_it():
    for text in ("", " ", "$", "$$$ 5", "1" * 2000, "and " * 500, "1,1,1,1," * 200, "\n" * 50, "½ ¾ ²", "$1.2.3.4", "٣٤ $٥", "12/34/56 0/0", "99999999999999999999999 hours", "$1e999"):
        Said([text, text], ["84 Lumber", "A&B", "((("])


# -- the row -------------------------------------------------------------------


def rows():
    with store.read() as c:
        return [] if c is None else c.execute(sa.select(store.wishes)).all()


def test_a_wish_goes_on_only_after_a_question(client):
    ref = wishes.begin("anna", "Invoice Miller")
    with pytest.raises(HTTPException) as said:
        wishes.go_on(ref, "anna", "and $777 for Jones")
    assert said.value.status_code == 404 and said.value.detail == wishes.FINISHED
    wish = wishes.Wish("anna", "x")
    wish.ref, wish.asked = ref, 0
    wish.ask("Which Miller?", ["Miller & Sons"])
    for who, which in (("ben", ref), ("anna", "NOSUCH"), ("anna", "")):
        with pytest.raises(HTTPException):
            wishes.go_on(which, who, "Miller Supply")
    assert wishes.go_on(ref, "anna", "Miller Supply") == ref
    assert wishes.go_on(ref, "anna", "Miller Supply") == ref, "the same answer, sent again"
    with pytest.raises(HTTPException):
        wishes.go_on(ref, "anna", "and $777")
    assert wishes.asked_for([ref, None, "X"]) == {ref: {"by": "anna", "words": ["Invoice Miller", "Miller Supply"]}}


def test_a_wish_of_yesterday_is_over(client):
    ref = wishes.begin("anna", "Invoice Miller")
    with store.write() as c:
        c.execute(sa.update(store.wishes).values(asked=1, at=ago(1) + "T12:00:00+00:00"))
    with pytest.raises(HTTPException):
        wishes.go_on(ref, "anna", "Miller Supply")


def test_whose_number_a_look_up_has():
    found = dict(wishes.numbers_in("earlier_entries", {"of": "Shell", "entries": [{"kind": "expense", "date": "2026-12-01", "amount": 1800.0, "lines": [{"quantity": 3.0, "rate": 12.5}]}]}))
    assert found == {"1800": "your entry of Dec 1, 2026", "12.5": "your entry of Dec 1, 2026"}
    assert dict(wishes.numbers_in("items_and_prices", {"items": [{"item": "777", "price": 9.0}]})) == {"9": "your list of items"}, "a number in a text is somebody's writing"


# -- every way to mix it up ----------------------------------------------------

SAYS = ["{a} at {v}", "{v} {a}", "{v}: {a}", "{a} for {v}", "{a} to {v}", "paid {v} {a}", "{v} got {a}", "bought paper at {v} for {a}"]
JOINS = [" and ", ", ", "; ", "\n", ". ", " and then ", " plus "]
SELLS = ["{c} {q} {u} of {i} at {r}", "{q} {u} {i} at {r} to {c}", "{c}: {q} {u} of {i}, {r} each", "{c} for {q} {u} of {i} at {r}"]


def test_no_exchange_is_ever_theirs(cards):
    """Made-up lists of purchases: right as they were typed, and never with
    one figure at another shop."""
    import random

    rnd, right, tried = random.Random(7), 0, 0
    s = cards.shop
    shops = {"Shell": "shell", "Costco": "costco", "Elm Street Rentals": "elm"}
    s.spent(s.elm, 5, 3)
    for _ in range(120):
        named = rnd.sample(list(shops), rnd.choice((2, 3)))
        amounts = rnd.sample(["42.50", "18", "7.25", "1200", "63", "99.99"], len(named))
        sign = rnd.choice(("$", "", "$"))
        words = "Enter " + rnd.choice(JOINS).join(rnd.choice(SAYS).format(a=f"{sign}{a}", v=v) for v, a in zip(named, amounts))
        for v in named:
            for a in amounts:
                found = wishes.compare(cards.expense(shops[v], a), words, {})
                if named.index(v) == amounts.index(a):
                    tried, right = tried + 1, right + (not found)
                else:
                    assert found, (words, v, a)
    assert right / tried > 0.8, f"{right} of {tried}: too much of what was said is asked about"


def test_no_line_is_ever_mixed(cards):
    import random

    rnd, right, tried = random.Random(11), 0, 0
    who = {"Miller": "miller", "Jones": "jones"}
    things = {"consulting": ("consulting", "hours"), "honey": ("honey", "jars")}
    for _ in range(80):
        a, b = rnd.sample(list(who), 2)
        i, j = rnd.sample(list(things), 2)
        qa, qb = rnd.sample(["2", "3", "4", "5"], 2)
        ra, rb = rnd.sample(["$150", "$90", "$12.50", "$7"], 2)
        say = rnd.choice(SELLS)
        words = "Invoice " + rnd.choice(JOINS).join(say.format(c=c, q=q, u=things[t][1], i=t, r=r) for c, q, t, r in ((a, qa, i, ra), (b, qb, j, rb)))
        for q in (qa, qb):
            for t in (i, j):
                for r in (ra, rb):
                    found = wishes.compare(cards.invoice(who[a], (things[t][0], t.capitalize(), q, r[1:])), words, {})
                    if (q, t, r) == (qa, i, ra):
                        tried, right = tried + 1, right + (not found)
                    else:
                        assert found, (words, a, q, t, r)
    assert right / tried > 0.9, f"{right} of {tried}"


def test_nothing_typed_stops_the_comparison(cards):
    """An error here would only refuse the card, but the person would not know why."""
    import random

    rnd = random.Random(3)
    bits = ["Shell", "Miller", "and", ",", ";", "\n", ". ", "$", "€", "3", "42.50", "1/2", "12/31", "0/0", "31/31", "hours", "of", "x", "each", "-", "%", "due", "Friday", "the 31st", "Feb 30", "net", "15", "\u202e", "½", "'", "’s", "&", "(", "R-12", "#", "yesterday", "a", "half", "two hundred", "2026", "99/99/99", "@", "Ü", "💶"]  # fmt: skip
    made = [cards.expense("shell", "42.50"), cards.invoice("miller", CONSULTING, HONEY), cards.bill("elm", "3", bill_number="R-12", due_date=DAY), cards.expense("%_\\", "3")]
    for _ in range(250):
        words = rnd.choice(["", " "]).join(rnd.choice(bits) for _ in range(rnd.randint(1, 14)))
        for steps in made:
            assert all(c["text"] and c["code"] for c in wishes.compare(steps, [words, rnd.choice(bits)], {}))


def test_payments_are_held_against_the_words_too(cards):
    """The tools for them come later; what they send is compared already."""
    s = cards.shop
    owed = s.post("/api/invoices", customer_id=s.miller, date=DAY, lines=[{"description": "Work", "quantity": 1, "rate": 500}])["id"]

    def paid(amount, part, who="miller", **more):
        return [step("/api/payments", {"customer_id": getattr(s, who), "date": DAY, "amount": amount, "allocations": [{"invoice_id": owed, "amount": part}]} | more)]

    words = "Miller paid $500 with check 77"
    assert wishes.compare(paid("500", "500", check_number="77"), words, {}) == []
    assert codes(wishes.compare(paid("500", "400"), words, {})) == ["not_said"]
    assert codes(wishes.compare(paid("400", "400"), words, {})) == ["not_said"]
    assert codes(wishes.compare(paid("500", "500", "jones"), words, {})) == ["not_named"]
    assert codes(wishes.compare(paid("500", "500", deposit_to_account_id=s.account["1010"]), words, {})) == ["account_guess"]
    bill = [step("/api/bill-payments", {"vendor_id": s.elm, "date": DAY, "amount": 1800, "pay_from_account_id": s.account["1000"], "allocations": [{"bill_id": s.rent, "amount": 1800}]})]
    assert wishes.compare(bill, "Paid Elm $1,800 from Checking", {}) == []
    assert codes(wishes.compare(bill, "Paid Elm $180 from Checking", {})) == ["not_said"]
