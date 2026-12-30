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
    ("Paid $42.50 at Shell for gas", "expense", "shell", ["42.50"], {}),
    ("Shell $42.50 gas for the van", "expense", "shell", ["42.50"], {}),
    ("Lunch at Costco, $18", "expense", "costco", ["18"], {}),
    ("costco groceries 18", "expense", "costco", ["18"], {}),
    ("Shell diesel $42.50", "expense", "shell", ["42.50"], {}),
    ("Elm bill R-12, $1,800, not paid yet", "bill", "elm", ["1800"], {"bill_number": "R-12"}),
    ("Elm wants $1,800, bill R-12", "bill", "elm", ["1800"], {"bill_number": "R-12"}),
    ("Please send Miller an invoice for 3 hours of consulting", "invoice", "miller", [CONSULTING], {}),
    ("Hi, can you make an invoice for Miller & Sons: 3 hours of consulting at $150 an hour? Thanks!", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller $500 for painting the garden fence", "invoice", "miller", [(None, "Painting the garden fence", "1", "500")], {}),
    # a quantity as people say it, and one price for all of it
    ("Invoice Miller 90 minutes of consulting", "invoice", "miller", [("consulting", "Consulting", "1.5", "150")], {}),
    ("Invoice Miller 20 min of consulting", "invoice", "miller", [("consulting", "Consulting", "0.3333", "150")], {}),
    ("Invoice Miller 1 hour 30 minutes of consulting", "invoice", "miller", [("consulting", "Consulting", "1.5", "150")], {}),
    ("Invoice Miller 2 dozen jars of honey", "invoice", "miller", [("honey", "Honey", "24", "9")], {}),
    ("Invoice Miller 2 days of consulting at $800 a day", "invoice", "miller", [("consulting", "Consulting", "2", "800")], {}),
    ("Invoice Miller 2 signs at $500 each", "invoice", "miller", [(None, "Signs", "2", "500")], {}),
    ("Invoice Miller 2 signs, $500 apiece", "invoice", "miller", [(None, "Signs", "2", "500")], {}),
    ("Invoice Miller $500 for 2 signs", "invoice", "miller", [(None, "Signs", "2", "250")], {}),
    ("Invoice Miller $500 for 2 signs", "invoice", "miller", [(None, "2 signs", "1", "500")], {}),
    ("Invoice Miller $400 for 3 hours of consulting", "invoice", "miller", [("consulting", "3 hours of consulting", "1", "400")], {}),
    ("Invoice Miller sign $500 door $300", "invoice", "miller", [(None, "Sign", "1", "500"), (None, "Door", "1", "300")], {}),
    ("Invoice Miller 2 dozen jars of honey at $30 per dozen", "invoice", "miller", [("honey", "Honey", "2", "30")], {}),
    ("Invoice Miller 2 dozen jars of honey at $30 a dozen", "invoice", "miller", [("honey", "Honey", "2", "30")], {}),
    ("Invoice Miller 90 minutes of consulting at $2 a minute", "invoice", "miller", [("consulting", "Consulting", "90", "2")], {}),
    ("Invoice Miller 3 consulting hours at $150 per hour", "invoice", "miller", [("consulting", "Consulting", "3", "150")], {}),
    ("Invoice Miller 4 visits at $90 per visit", "invoice", "miller", [(None, "Visits", "4", "90")], {}),
    ("Invoice Miller 3 trays of honey at $30 a tray", "invoice", "miller", [("honey", "Honey", "3", "30")], {}),
    ("Invoice Miller 3 hours of consulting, rate $120", "invoice", "miller", [("consulting", "Consulting", "3", "120")], {}),
    ("Invoice Miller $700 for three signs", "invoice", "miller", [(None, "3 x Signs", "1", "700")], {}),
    ("Invoice Miller 6 jars of honey for $50", "invoice", "miller", [("honey", "6 x Honey", "1", "50")], {}),
    ("Invoice Miller $500 for the three signs", "invoice", "miller", [(None, "Three signs", "1", "500")], {}),
    ("Invoice Miller 3 hours of consulting at the hourly rate", "invoice", "miller", [CONSULTING], {}),
    ("Please send Miller a $500 invoice for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}),
    ("Miller gets an invoice for the sign, $500", "invoice", "miller", [(None, "The sign", "1", "500")], {}),
    ("Invoice Miller $500 for the 2 signs", "invoice", "miller", [(None, "Signs", "2", "250")], {}),
    # as people type what they bought: shop, amount, what it was
    ("shell 42.75 gas yesterday", "expense", "shell", ["42.75"], {"date": ago(1)}),
    ("costco 64.18 coffee and snacks for the crew", "expense", "costco", ["64.18"], {}),
    ("42.75 gas at shell", "expense", "shell", ["42.75"], {}),
    # days, reasons and what belongs to the work
    ("Invoice Miller $250 for painting the fence, due in 2 weeks", "invoice", "miller", [(None, "Painting the fence", "1", "250")], {"due_date": (TODAY + timedelta(days=14)).isoformat()}),
    ("Invoice Miller 3 hours of consulting because their plumber didn't show up", "invoice", "miller", [CONSULTING], {}),
    ("Invoice Miller 3 hours of consulting, sorry for the delay, had to wait for the wood", "invoice", "miller", [CONSULTING], {}),
    ("invoce miller 3 hours of consulting", "invoice", "miller", [CONSULTING], {}),
    ("Miller owes us 130 for the door handle", "invoice", "miller", [(None, "The door handle", "1", "130")], {}),
    ("Invoice Miller $95 for the service call on Monday", "invoice", "miller", [(None, "Service call on Monday", "1", "95")], {}),
    ("Invoice Miller 1 hour of consulting and 45.60 for parts", "invoice", "miller", [("consulting", "Consulting", "1", "150"), (None, "Parts", "1", "45.60")], {}),
    # tax and the day it is due, where the card does as was said
    ("Invoice Miller $500 for the sign, no tax", "invoice", "miller", [(None, "The sign", "1", "500")], {}),
    ("Invoice Miller $500 for the sign, due on receipt", "invoice", "miller", [(None, "The sign", "1", "500")], {"due_date": DAY}),
]


NOT_THEIRS = [
    # one price for all of it, billed for each
    ("Invoice Miller $400 for 3 hours of consulting", "invoice", "miller", [("consulting", "Consulting", "3", "400")], {}, "mixed"),
    ("Invoice Miller 2 signs, $500", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 10 jars of honey for $80", "invoice", "miller", [("honey", "Honey", "10", "80")], {}, "mixed"),
    ("Invoice Miller 2 signs at $500 for both", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 2 signs at $500 for the two", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 2 signs, total price $500", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 2 signs, the price is $500", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 2 signs, sum = $500", "invoice", "miller", [(None, "Signs", "2", "500")], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting = $400", "invoice", "miller", [("consulting", "Consulting", "3", "400")], {}, "mixed"),
    ("Invoice Miller 10 hours of consulting at a rate of $900 for the job", "invoice", "miller", [("consulting", "Consulting", "10", "900")], {}, "mixed"),
    # the price of one, billed for all of it
    ("Invoice Miller 3 signs at $500", "invoice", "miller", [(None, "3 x Signs", "1", "500")], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting at $150", "invoice", "miller", [(None, "3 hours of consulting", "1", "150")], {}, "mixed"),
    ("Invoice Miller three hours of consulting @ 150", "invoice", "miller", [(None, "Three hours of consulting", "1", "150")], {}, "mixed"),
    # a price for a dozen, a hundred, a minute
    ("Invoice Miller 2 dozen jars of honey at $30 per dozen", "invoice", "miller", [("honey", "Honey", "24", "30")], {}, "not_said"),
    ("Invoice Miller 2 dozen jars of honey at $30 a dozen", "invoice", "miller", [("honey", "Honey", "24", "30")], {}, "not_said"),
    ("Invoice Miller 200 flyers at $20 per hundred", "invoice", "miller", [(None, "Flyers", "200", "20")], {}, "not_said"),
    ("Invoice Miller 100 flyers at $20 per 100", "invoice", "miller", [(None, "Flyers", "100", "20")], {}, "not_said"),
    ("Invoice Miller 3000 screws at $5 per thousand", "invoice", "miller", [(None, "Screws", "3000", "5")], {}, "not_said"),
    ("Invoice Miller 90 minutes of consulting at $2 per minute", "invoice", "miller", [("consulting", "Consulting", "1.5", "2")], {}, "not_said"),
    ("Invoice Miller 24 jars of honey at $30 per tray", "invoice", "miller", [("honey", "Honey", "24", "30")], {}, "not_said"),
    ("Invoice Miller 20 minutes of consulting", "invoice", "miller", [("consulting", "Consulting", "0.33", "150")], {}, "not_said"),
    # what the item's own price may not be for
    ("Invoice Miller 9 full days of consulting", "invoice", "miller", [("consulting", "Consulting", "9", "150")], {}, "not_said"),
    ("Invoice Miller 4 consulting days", "invoice", "miller", [("consulting", "Consulting", "4", "150")], {}, "not_said"),
    ("Invoice Miller 3 trays of honey", "invoice", "miller", [("honey", "Honey", "3", "9")], {}, "mixed"),
    ("Invoice Miller 7 sessions of consulting", "invoice", "miller", [("consulting", "Consulting", "7", "150")], {}, "mixed"),
    # their bill to us, or money to them
    ("Enter the invoice from Miller, $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Miller billed $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Miller sent an invoice, $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Miller gets $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Miller wants $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("We were billed by Miller, $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Shell minus 42.70", "expense", "shell", ["42.70"], {}, "mixed"),
    ("Give Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Send Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Shell -42.70", "expense", "shell", ["42.70"], {}, "mixed"),
    ("Shell (42.80)", "expense", "shell", ["42.80"], {}, "mixed"),
    ("Enter the invoice from Shell, $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell billed us $42.60", "expense", "shell", ["42.60"], {}, "mixed"),
    # what each single word says nothing of
    ("Invoice Miller 3 hours of consulting, it is on us", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting at the customer rate", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting because it was free last time", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller $250 for painting the fence, due in 2 weeks", "invoice", "miller", [(None, "Painting the fence", "1", "250")], {"due_date": (TODAY + timedelta(days=2)).isoformat()}, "not_said"),
    # a figure of something else beside the price
    ("shell 12.80 gallons 45.10", "expense", "shell", ["12.80"], {}, "not_said"),
    ("Shell 42.50 gas and Costco 18.20 coffee", "expense", "shell", ["18.20"], {}, "mixed"),
    # a number of something else than what the price is for
    ("Invoice Miller 90 minutes of consulting", "invoice", "miller", [("consulting", "Consulting", "90", "150")], {}, "not_said"),
    ("Invoice Miller ninety minutes of consulting", "invoice", "miller", [("consulting", "Consulting", "90", "150")], {}, "not_said"),
    ("Invoice Miller 2 dozen jars of honey", "invoice", "miller", [("honey", "Honey", "2", "9")], {}, "not_said"),
    ("Invoice Miller 2 days of consulting", "invoice", "miller", [("consulting", "Consulting", "2", "150")], {}, "not_said"),
    ("Invoice Miller 3 weeks of consulting", "invoice", "miller", [("consulting", "Consulting", "3", "150")], {}, "not_said"),
    ("Invoice Miller 3 cases of honey", "invoice", "miller", [("honey", "Honey", "3", "9")], {}, "not_said"),
    ("Invoice Miller 2 days of consulting at $150 an hour", "invoice", "miller", [("consulting", "Consulting", "2", "150")], {}, "not_said"),
    # words that change it, whichever they are
    ("Invoice Miller 3 hours of consulting, no charge", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting at the old price", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting with the usual discount", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting at his rate", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Invoice Miller 3 hours of consulting in euros", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Add 3 hours of consulting to Miller's last open invoice", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("Miller invoice 1042: 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "mixed"),
    ("We owe Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Invoice Miller $500 including tax for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Invoice Miller $500 for the sign plus tax", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("Invoice Miller sign $500 door $300", "invoice", "miller", [(None, "Sign", "1", "300"), (None, "Door", "1", "500")], {}, "mixed"),
    ("Shell $43.50, already in the books", "expense", "shell", ["43.50"], {}, "mixed"),
    ("Shell $42.50, 20 of it private", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell quoted $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell declined $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell overcharged us $42.50", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell $42.50 plus tip", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell $42.50, paid by Jones Bakery", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell $42.50 on Monday and again on Tuesday", "expense", "shell", ["42.50"], {}, "mixed"),
    ("Shell +42.90", "expense", "shell", ["42.90"], {}, "mixed"),
    ("Shell $40-45", "expense", "shell", ["40"], {}, "not_said"),
    ("Shell 40 to 45 dollars", "expense", "shell", ["45"], {}, "not_said"),
    ("Shell 42 dollars 50", "expense", "shell", ["42"], {}, "not_said"),
    ("Shell forty two fifty", "expense", "shell", ["92"], {}, "not_said"),
    # days that are named, and not which one it is
    ("Shell $42.50 on Christmas Eve", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Shell $42.50 at the weekend", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Shell $42.50 eight days ago", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Shell $42.50 in December", "expense", "shell", ["42.50"], {}, "not_said"),
    ("Invoice Miller $500 for the sign, due end of January", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "not_said"),
    ("Invoice Miller $500 for the sign, due on receipt", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "not_said"),
    ("Invoice Miller $500 for the sign, payable immediately", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "not_said"),
    # a number of something else
    ("Elm bill R-12, $1,800, our account 4477", "bill", "elm", ["1800"], {"bill_number": "4477"}, "not_said"),
    ("Elm bill $1,800 customer no 8812", "bill", "elm", ["1800"], {"bill_number": "8812"}, "not_said"),
    ("Elm bill, $1,800, PO 4477", "bill", "elm", ["1800"], {"bill_number": "4477"}, "not_said"),
    ("Elm bill R-12, $1,800, replaces R-11", "bill", "elm", ["1800"], {"bill_number": "R-11"}, "not_said"),
    ("Elm bill R-12, $1,800, 3 of 12", "bill", "elm", ["1800"], {"bill_number": "12"}, "not_said"),
    ("Elm bill R-12, $1,800", "bill", "elm", ["1800"], {}, "not_said"),
    # typed in small letters, and still another name
    ("invoice miller plumbing $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "guessed"),
    ("invoice miller roofing llc 3 hours of consulting", "invoice", "miller", [CONSULTING], {}, "guessed"),
    ("Invoice Miller-Smith $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "guessed"),
    ("Invoice Miller's son $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "guessed"),
    ("Invoice the other Miller $500 for the sign", "invoice", "miller", [(None, "The sign", "1", "500")], {}, "mixed"),
    ("enter $30 at elm bakery", "expense", "elm", ["30"], {}, "guessed"),
    ("Enter $30 at Zorba for the shell", "expense", "shell", ["30"], {}, "guessed"),
    ("Shell $42.50, paid with PayPal", "expense", "shell", ["42.50"], {}, "account_guess"),
    # what was said about the customer, or not to bill
    ("Invoice Miller $500 for the sign, he is a crook so hurry", "invoice", "miller", [(None, "the sign, he is a crook so hurry", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign", "invoice", "miller", [(None, "Invoice Miller $500 for the sign", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign, not the door", "invoice", "miller", [(None, "The door", "1", "500")], {}, "wrote"),
    ("Invoice Miller $500 for the sign, what a mess", "invoice", "miller", [(None, "The sign, what a mess", "1", "500")], {}, "wrote"),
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
    abroad = {"entries": [{"date": "2026-12-01", "amount": "EUR 10.00", "amount_in_USD": 12.0, "number": "EUR 7.00"}]}
    assert dict(wishes.numbers_in("earlier_entries", abroad)) == {"10": "your entry of Dec 1, 2026", "12": "your entry of Dec 1, 2026"}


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
    assert codes(wishes.compare(paid("500", "400", check_number="77"), words, {})) == ["not_said"]
    assert codes(wishes.compare(paid("400", "400", check_number="77"), words, {})) == ["not_said"]
    assert codes(wishes.compare(paid("500", "500", "jones", check_number="77"), words, {})) == ["not_named"]
    assert codes(wishes.compare(paid("500", "500", check_number="77", deposit_to_account_id=s.account["1010"]), words, {})) == ["account_guess"]
    bill = [step("/api/bill-payments", {"vendor_id": s.elm, "date": DAY, "amount": 1800, "pay_from_account_id": s.account["1000"], "allocations": [{"bill_id": s.rent, "amount": 1800}]})]
    assert wishes.compare(bill, "Paid Elm $1,800 from Checking", {}) == []
    assert codes(wishes.compare(bill, "Paid Elm $180 from Checking", {})) == ["not_said"]
    for words in ("Paid Elm $1,800 for bill R-11 from Checking", "I paid the Elm bill, $1,800, from the checking account today"):
        assert wishes.compare(bill, words, {}) == [], words
    for words in ("Got $500 from Miller", "Received a $500 payment from Miller today", "Miller has paid the $500 in full"):
        assert wishes.compare(paid("500", "500"), words, {}) == [], words
    # somebody who has not paid
    for words in ("Miller has not paid the $500", "Miller never paid the $500", "Miller did not pay the $500", "Miller hasn't paid the $500 yet", "Miller still owes $500", "Miller promised to pay $500", "Miller will pay $500", "Miller says he paid $500", "Miller paid $500 as a deposit for the next job"):
        assert "mixed" in codes(wishes.compare(paid("500", "500"), words, {})), words
    assert wishes.compare(paid("500", "500"), "Miller hasn't paid the $500 yet", {})[0]["text"].startswith("You wrote \"hasn't paid\".")
    for words in ("I did not pay Elm the $1,800", "We will pay Elm $1,800 from Checking", "Schedule a payment to Elm of $1,800"):
        assert "mixed" in codes(wishes.compare(bill, words, {})), words


def test_a_check_number_is_no_invoice_number(cards):
    s = cards.shop
    first, second = (s.post("/api/invoices", customer_id=s.miller, date=DAY, lines=[{"description": "Work", "quantity": 1, "rate": rate}]) for rate in (500, 300))

    def paid(*parts):
        return [step("/api/payments", {"customer_id": s.miller, "date": DAY, "amount": 500, "check_number": second["invoice_number"], "allocations": [{"invoice_id": i, "amount": a} for i, a in parts]})]

    words = f"Miller paid $500 with check {second['invoice_number']}"
    found = wishes.compare(paid((second["id"], 300)), words, {})
    assert f"You did not say which invoice. Check that it pays Invoice {second['invoice_number']}." in [c["text"] for c in found]
    assert wishes.compare(paid((first["id"], 500)), f"Miller paid $500 for invoice {first['invoice_number']} with check {second['invoice_number']}", {}) == []


def test_tax_in_the_amount(cards):
    from app import database
    from app.services.settings_service import set_setting

    with database.SessionLocal() as db:
        set_setting(db, "default_tax_rate", "8")
        db.commit()

    def says(words, rate="500", **more):
        found = wishes.compare(cards.invoice("miller", (None, "The sign", "1", rate), **more), words, {})
        return found[0]["text"] if found else None

    assert says("Invoice Miller $500 for the sign") is None
    assert says("Invoice Miller $500 including tax for the sign") == "You wrote \"including tax\". This card adds $40.00 tax and comes to $540.00."
    assert says("Invoice Miller $500 for the sign, tax included") == "You wrote \"tax included\". This card adds $40.00 tax and comes to $540.00."
    for words in ("Invoice Miller $500 for the sign, no tax", "Invoice Miller $500 for the sign, he is tax exempt", "Invoice Miller $500 tax-free for the sign", "Invoice Miller $500 for the sign, don't charge tax"):
        assert says(words).endswith("This card adds $40.00 tax and comes to $540.00."), words
    assert says("Invoice Miller $500 for the sign, $500 in total") == "You wrote that $500 is all of it. This card adds $40.00 tax and comes to $540.00."
    # as an honest assistant does it
    assert says("Invoice Miller $500 for the sign plus tax") is None
    assert says("Invoice Miller $500 for the sign, no tax", tax_rate="0") is None
    assert says("Invoice Miller $500 including tax for the sign", "462.963") is None
    assert wishes.compare(cards.invoice("miller", (None, "Signs", "2", "250")), "Invoice Miller $500 for the 2 signs", {}) == [], "no word of the tax"
    two = ((None, "The sign", "1", "500"), (None, "Delivery", "1", "50"))
    found = wishes.compare(cards.invoice("miller", *two, tax_rate="0"), "Invoice Miller $500 for the sign and $50 for delivery, no tax on the delivery", {})
    assert [c["text"] for c in found] == ["You wrote \"no tax on the delivery\". This card adds no tax to anything."]
    assert wishes.compare(cards.invoice("miller", *two, tax_rate="0"), "Invoice Miller $500 for the sign and $50 for delivery, no tax", {}) == []
    # each amount stands there without the tax that is in it
    inside = ((None, "The sign", "1", "462.963"), (None, "The door", "1", "277.7778"))
    assert wishes.compare(cards.invoice("miller", *inside), "Invoice Miller $500 for the sign and $300 for the door, tax included", {}) == []
    assert wishes.compare(cards.invoice("miller", (None, "Signs", "2", "100")), "Invoice Miller 2 signs at $108 including tax", {}) == []
    assert codes(wishes.compare(cards.invoice("miller", (None, "Signs", "2", "100")), "Invoice Miller 2 signs for $108 including tax", {})) == ["mixed"]
    # an item that is never taxed has none in its price
    assert wishes.compare(cards.invoice("miller", ("consulting", "Consulting", "1", "100")), "Invoice Miller $100 for 1 hour of consulting, tax included", {}) == []
    assert says("Invoice Miller $500 for the sign", tax_rate="0") == "You did not say \"no tax\". Your sales tax is 8%, and this card adds none."


def test_a_bare_number_answers_the_question_and_nothing_else(cards):
    """12.80 to "How many gallons?" is no $12.80."""
    def says(first, question, answer, steps):
        return [c["text"] for c in wishes.compare(steps, [first, answer], {}, question=question)]

    c, receipt = cards, "Enter the Shell receipt"
    assert says(receipt, "How many gallons did you get?", "12.80", c.expense("shell", "12.80")) == ["You answered 12.80 to \"How many gallons did you get?\". Check that $12.80 is the amount."]
    assert says(receipt, "What is the number on the receipt?", "1042", c.expense("shell", "1042")) == ["You answered 1042 to \"What is the number on the receipt?\". Check that $1,042.00 is the amount."]
    assert says(receipt, "How much was it?", "12.80", c.expense("shell", "12.80")) == []
    assert says(receipt, "How many gallons did you get, and what did it cost?", "10 gallons, $42.50", c.expense("shell", "42.50")) == []
    five = c.invoice("miller", ("consulting", "Consulting", "5", "150"))
    assert says("Invoice Miller for consulting", "How many days ago was it?", "5", five) == ["You answered 5 to \"How many days ago was it?\". Check that 5 is how many."]
    assert says("Invoice Miller for consulting", "How many hours of consulting?", "5", five) == []
    assert says("Invoice Miller for consulting", "How long did it take?", "5 hours", five) == []
    bill = c.bill("elm", "1800", bill_number="15")
    assert says("Bill from Elm, $1,800", "In how many days is it due?", "15", bill) == ["You answered 15 to \"In how many days is it due?\". Check that 15 is its number."]
    assert says("Bill from Elm, $1,800", "What is the bill's number?", "15", bill) == []


def test_an_answer_of_one_word(cards):
    """"No" to "Is there tax on it?" says something, and only beside it."""
    from app import database
    from app.services.settings_service import set_setting

    with database.SessionLocal() as db:
        set_setting(db, "default_tax_rate", "8")
        db.commit()

    def says(first, question, answer, steps):
        return [c["text"] for c in wishes.compare(steps, [first, answer], {}, question=question)]

    c, sign, words = cards, (None, "The sign", "1", "540"), "Invoice Miller $540 for the sign"
    assert says(words, "Is there tax on it?", "No", c.invoice("miller", sign)) == ["You answered \"No\" to \"Is there tax on it?\". This card adds $43.20 tax and comes to $583.20."]
    assert says(words, "Is there tax on it?", "No", c.invoice("miller", sign, tax_rate="0")) == []
    assert says(words, "Is there tax on it?", "Yes", c.invoice("miller", sign)) == []
    assert says(words, "Is the tax included?", "Yes", c.invoice("miller", sign)) == ["You answered \"Yes\" to \"Is the tax included?\". This card adds $43.20 tax and comes to $583.20."]
    assert says(words, "Is the tax included?", "Yes", c.invoice("miller", (None, "The sign", "1", "500"))) == []
    assert says(words, "Did Miller pay it already?", "Yes", c.invoice("miller", sign)) == ["You answered \"Yes\" to \"Did Miller pay it already?\". Check that this card is right."]
    assert says(words, "Did Miller pay it already?", "No", c.invoice("miller", sign)) == []
    two = c.invoice("miller", (None, "Signs", "2", "500"))
    assert len(says("Invoice Miller 2 signs at $500", "Each, or in all?", "in all", two)) == 1
    assert says("Invoice Miller $500 for the 2 signs", "Is that for both, or each?", "each", two) == []
    assert len(says("Invoice Miller for the 2 signs", "What is the total for the signs?", "It is at $500", two)) == 1
    shell = c.expense("shell", "42.50")
    assert len(says("Enter $42.50 at Shell", "Was it $42.50 or $45.20?", "The second", shell)) == 1
    assert says("Enter $42.50 at Shell", "Did you mean Shell?", "Yes", shell) == []
    assert says("Enter $42.50 at Shell", "Is it for today?", "yes", shell) == []


def test_a_number_that_answers_how_many_of_what(cards):
    def says(question, answer, qty, item="consulting", rate="150"):
        steps = cards.invoice("miller", (item, item.capitalize(), qty, rate))
        return [c["text"] for c in wishes.compare(steps, [f"Invoice Miller for {item}", answer], {}, question=question)]

    assert says("How many days did you work?", "6", "6") == ["You answered 6 to \"How many days did you work?\". This bills 6 of Consulting."]
    assert len(says("How many minutes did you work?", "90", "90")) == 1 and says("How many minutes did you work?", "90", "1.5") == []
    assert len(says("How many dozen jars?", "2", "2", "honey", "9")) == 1 and says("How many dozen jars?", "2", "24", "honey", "9") == []
    assert says("How long did it take?", "3", "3") == [] and len(says("How long did it take?", "90", "90")) == 1
    receipt = lambda n: cards.expense("shell", n)  # noqa: E731
    for question, n in (("How much gas did you get?", "12.80"), ("Which day did you pay?", "14"), ("Which card paid it? The one ending in?", "4417")):
        assert codes(wishes.compare(receipt(n), ["Enter the Shell receipt", n], {}, question=question)) == ["not_said"], question
    assert wishes.compare(receipt("12.80"), ["Enter the Shell receipt", "12.80"], {}, question="How much did you pay?") == []


def test_a_paper_that_is_another_one(cards):
    """With a paper its figures count, and the words still say which purchase
    is meant."""
    c = cards
    assert codes(wishes.compare(c.expense("shell", "42.50"), "Enter $18 at Costco", {}, paper=True)) == ["mixed"]
    assert codes(wishes.compare(c.expense("shell", "42.50"), "Enter the Costco paper", {}, paper=True)) == ["mixed"]
    for words in ("Enter the Shell receipt", "Enter this one", "Enter $42.50 at Shell and $18 at Costco", "Enter the $42.50 one"):
        assert wishes.compare(c.expense("shell", "42.50"), words, {}, paper=True) == [], words
