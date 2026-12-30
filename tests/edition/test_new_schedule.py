"""A recurring invoice set up from the box: "Invoice Miller $500 every month".

First the words: what a person types, and a card as a good model or a bad one
makes it, held against each other on a fixed day. Then the whole way: the
wish over HTTP, the card, the yes, and what the schedule does afterwards."""

import json
from datetime import date, timedelta

import pytest
import sqlalchemy as sa

from app import database
from app.edition import ask, prepare, proposals, rhythm, schedules, store, wishes
from app.models.invoices import Invoice
from app.models.recurring import RecurringInvoice
from tests.edition.schedule_books import books, served, smtp  # noqa: F401
from tests.edition.test_bad_ai import REAL_CHECKS, ai, world  # noqa: F401
from tests.edition.test_prepare import DONE, box, clean, codes, one, the  # noqa: F401
from tests.edition.wish_books import TODAY, any_helper, helper, shop  # noqa: F401

SCH = "propose_schedule"
NOW = date(2026, 12, 29)  # a Tuesday
MONTH, WEEK, QUARTER, YEAR, HALF = "monthly", "weekly", "quarterly", "yearly", "semimonthly"
JAN1, TODAY_ = "2027-01-01", "2026-12-29"


def card(shop, who, often, start, end, *lines, **more):  # noqa: F811
    made = []
    for text, quantity, rate, *item in lines or [(None, "1", "500")]:
        line = {"description": text, "quantity": quantity, "rate": rate, "item_id": getattr(shop, item[0]) if item else None}
        made.append({k: v for k, v in line.items() if v is not None})
    body = {"customer_id": getattr(shop, who), "frequency": often, "start_date": start, "end_date": end, "lines": made} | more
    return [{"method": "POST", "template": "/api/recurring", "path": "/api/recurring", "query": [], "body": {k: v for k, v in body.items() if v is not None}}]


CONSULTING = ("Consulting", "10", "95", "consulting")

# (what was typed, for whom, how often, the first, the end, lines): a card that is all theirs
THEIRS = [
    ("Invoice Miller $500 every month from now on", "miller", MONTH, TODAY_, None),
    ("Invoice Miller $500 every month starting today", "miller", MONTH, TODAY_, None),
    ("invoice miller 500 a month starting jan 1", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500/month from January 1", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 per month, starting 1/1/2027", "miller", MONTH, JAN1, None),
    ("Bill Miller $500 monthly beginning January 1st, 2027", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 on the 1st of every month", "miller", MONTH, JAN1, None),
    ("On the 15th of each month invoice Miller $500", "miller", MONTH, "2027-01-15", None),
    ("Invoice Miller $500 every month on the 1st", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 on the first of every month", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 at the beginning of every month", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 at the end of every month", "miller", MONTH, "2026-12-31", None),
    ("Invoice Miller $500 every month on the 5th, starting in March", "miller", MONTH, "2027-03-05", None),
    ("Invoice Miller $500 on the 1st of every month starting next month", "miller", MONTH, JAN1, None),
    ("Invoice Miller $500 on the 10th of every month until further notice", "miller", MONTH, "2027-01-10", None),
    ("Invoice Miller $500 every Friday", "miller", WEEK, JAN1, None),
    ("Invoice Miller $500 on Fridays", "miller", WEEK, JAN1, None),
    ("Invoice Miller $500 weekly starting Friday", "miller", WEEK, JAN1, None),
    ("Invoice Miller $500 every week starting next Friday", "miller", WEEK, JAN1, None),
    ("Invoice Miller $500 a week, starting tomorrow", "miller", WEEK, "2026-12-30", None),
    ("Invoice Miller $500 every quarter from January 1", "miller", QUARTER, JAN1, None),
    ("Invoice Miller $500 every 3 months starting January 1", "miller", QUARTER, JAN1, None),
    ("Invoice Miller $500 quarterly, on the 1st", "miller", QUARTER, JAN1, None),
    ("Invoice Miller $500 every year on January 1", "miller", YEAR, JAN1, None),
    ("Invoice Miller $500 every January 1", "miller", YEAR, JAN1, None),
    ("Invoice Miller $500 annually from March 15", "miller", YEAR, "2027-03-15", None),
    ("Invoice Miller $500 twice a month, on the 1st and the 16th", "miller", HALF, JAN1, None),
    # how long
    ("Invoice Miller $500 every month for 6 months, starting January 1", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller $500 every month for 6 months, starting January 1", "miller", MONTH, JAN1, "2027-06-30"),
    ("Invoice Miller $500 a month for the next six months, from January 1", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller $500 on the 1st of every month, 6 times", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller $500 every month from January 1 to June 30", "miller", MONTH, JAN1, "2027-06-30"),
    ("Invoice Miller $500 every month from January 1 until June 1", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller $500 on the 1st of every month until the end of the year", "miller", MONTH, JAN1, "2027-12-31"),
    ("Invoice Miller $500 on the 1st of every month through June", "miller", MONTH, JAN1, "2027-06-30"),
    ("Invoice Miller $500 every week for 3 months from January 1", "miller", WEEK, JAN1, "2027-03-26"),
    ("Invoice Miller $500 every month for a year from January 1", "miller", MONTH, JAN1, "2027-12-01"),
    ("Invoice Miller $500 every month from January 1, stop after 6 invoices", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller $500 every month from January 1 and stop on June 30", "miller", MONTH, JAN1, "2027-06-30"),
    ("Invoice Miller $500 on January 1 and every month after that", "miller", MONTH, JAN1, None),
    ("I want to bill Miller $500 every single month from now on until I say stop", "miller", MONTH, TODAY_, None),
    ("charge miller five hundred dollars four times a year from january 1", "miller", QUARTER, JAN1, None),
    # in total: the same divided
    ("Invoice Miller $3,000 in total over 6 months, on the 1st of every month", "miller", MONTH, JAN1, "2027-06-01"),
    ("Invoice Miller 12 monthly payments of $500, $6000 in total, from January 1", "miller", MONTH, JAN1, "2027-12-01"),
    # words of a rhythm that say something else
    ("Invoice Miller $500 for the monthly retainer every quarter from January 1", "miller", QUARTER, JAN1, None, ("The monthly retainer", "1", "500")),
    # two customers
    ("Invoice Miller and Jones $500 each on the 1st of every month", "jones", MONTH, JAN1, None),
    ("Invoice Miller $500 and Jones $300 on the 1st of every month", "miller", MONTH, JAN1, None),
    ("Invoice Jones $300 every week from January 8, and Miller $500 every month from January 1", "miller", MONTH, JAN1, None),
    # a rate and hours, an item with a price, a text
    ("Invoice Miller 10 hours of consulting at $95 every month from January 1", "miller", MONTH, JAN1, None, CONSULTING),
    ("Every month from January 1: invoice Miller 10 hours consulting at $95 an hour", "miller", MONTH, JAN1, None, CONSULTING),
    ("Invoice Miller 10 hours of consulting a month from January 1", "miller", MONTH, JAN1, None, ("Consulting", "10", "150", "consulting")),
    ("Invoice Miller $500 for hosting every month from January 1", "miller", MONTH, JAN1, None, ("Hosting", "1", "500")),
    ("Set up a recurring invoice for Miller: hosting, $500, monthly, from January 1", "miller", MONTH, JAN1, None, ("Hosting", "1", "500")),
    ("Invoice Miller $400 for hosting and $100 for support every month from January 1", "miller", MONTH, JAN1, None, ("Hosting", "1", "400"), ("Support", "1", "100")),
]  # fmt: skip


def test_what_the_person_said_is_theirs(shop):  # noqa: F811
    wrong = {}
    for words, who, often, start, end, *lines in THEIRS:
        if found := wishes.compare(card(shop, who, often, start, end, *lines), words, {}, today=NOW):
            wrong[words] = [(c["code"], c["text"]) for c in found]
    assert wrong == {}


# (the same, and a word of what the card has to say)
NOT_THEIRS = [
    # one amount for a longer time, or for more than one of them
    ("Invoice Miller $1,200 in 12 monthly payments from January 1", "miller", MONTH, JAN1, "2027-12-01", [(None, "1", "1200")], "This is $1,200.00 each time, and $14,400.00 in all."),
    ("Invoice Miller $1,200 in 12 instalments from January 1, monthly", "miller", MONTH, JAN1, "2027-12-01", [(None, "1", "1200")], "This is $1,200.00 each time, and $14,400.00 in all."),
    ("Invoice Miller $1,500 for the quarter, monthly from January 1", "miller", MONTH, JAN1, None, [(None, "1", "1500")], "You wrote \"for the quarter\". This is $1,500.00 every month."),
    ("Invoice Miller $1,200 for the year, monthly from January 1 for 12 months", "miller", MONTH, JAN1, "2027-12-01", [(None, "1", "1200")], "You wrote \"for the year\". This is $1,200.00 every month."),
    ("Invoice Miller $500 every month for 2 signs from January 1", "miller", MONTH, JAN1, None, [("Signs", "2", "500")], "This bills $500.00 each, $1,000.00 in all."),
    ("Invoice Miller 90 minutes of consulting every month from January 1", "miller", MONTH, JAN1, None, [("Consulting", "90", "150", "consulting")], "You wrote \"90 minutes\". This bills 90 of Consulting."),
    # billed once, and somebody else's bill
    ("Invoice Miller $500 every month from January 1 and $200 once for setup", "miller", MONTH, JAN1, None, [(None, "1", "500"), ("Setup", "1", "200")], "You wrote \"once\". Every invoice of this bills the same."),
    ("We owe Miller $500 every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"We owe\". This makes invoices"),
    ("Miller invoices us $500 every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"invoices us\". This makes invoices"),
    ("Pay Miller $500 every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"Pay\". This makes invoices"),
    # an end that is no day
    ("Invoice Miller $500 every month from January 1 for a few months", "miller", MONTH, JAN1, None, [], "You wrote \"for a few months\", and this card does not say when it ends."),
    ("Invoice Miller $500 every month from January 1 for a couple of months", "miller", MONTH, JAN1, None, [], "You wrote \"for a couple of months\", and this card does not say when it ends."),
    ("Invoice Miller $500 every month from January 1 until he has paid it off", "miller", MONTH, JAN1, None, [], "and this card does not say when it ends."),
    ("Invoice Miller $500 every month from January 1 until spring", "miller", MONTH, JAN1, None, [], "You wrote \"until spring\", and this card does not say when it ends."),
    ("Invoice Miller $500 every month from January 1 while the job lasts", "miller", MONTH, JAN1, None, [], "and this card does not say when it ends."),
    ("Invoice Miller $500 every month but July from January 1", "miller", MONTH, JAN1, None, [], "Every invoice of this is the same, and none is left out."),
    # whatever else was said
    ("Invoice Miller $500 including tax every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"including tax\". This card adds no tax"),
    ("Invoice Miller $500 every month from January 1, he gets two weeks to pay", "miller", MONTH, JAN1, None, [], "which is not on this card."),
    ("Invoice Miller $500 every month from January 1, send them by post", "miller", MONTH, JAN1, None, [], "You also wrote \"send them by post\", which is not on this card."),
    ("Miller now wants $600 every month from January 1", "miller", MONTH, JAN1, None, [(None, "1", "600")], "it changes none that you have"),
    # how often
    ("Invoice Miller $500 every other Friday", "miller", WEEK, JAN1, None, [], "You wrote \"every other Friday\". This is every week."),
    ("Invoice Miller $500 every 2 weeks from January 1", "miller", HALF, JAN1, None, [], "You wrote \"every 2 weeks\". This is twice a month."),
    ("Invoice Miller $500 biweekly from January 1", "miller", WEEK, JAN1, None, [], "You wrote \"biweekly\""),
    ("Invoice Miller $500 every six months from January 1", "miller", QUARTER, JAN1, None, [], "You wrote \"every six months\""),
    ("Invoice Miller $500 weekly from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"weekly\". This is every month."),
    ("Invoice Miller $500 on the first Monday of every month", "miller", MONTH, "2027-01-04", None, [], "first Monday of every month"),
    ("Invoice Miller $500 on the 1st and 15th from January 1", "miller", HALF, JAN1, None, [], "This is on day 1 and day 16 of each month."),
    ("Set up a recurring invoice for Miller, $500, from January 1", "miller", MONTH, JAN1, None, [], "You did not say how often. Every month is a guess."),
    ("Invoice Jones $500 every week from January 1, and Miller $500 every month from January 1", "miller", WEEK, JAN1, None, [], "You wrote \"every month\""),
    # from when
    ("Invoice Miller $500 every month", "miller", MONTH, JAN1, None, [], "You did not say from when. Check that the first one is right: Jan 1, 2027."),
    ("Invoice Miller $500 every month from now on", "miller", MONTH, JAN1, None, [], "You wrote \"from now on\""),
    ("Invoice Miller $500 every month starting next month", "miller", MONTH, JAN1, None, [], "You wrote \"starting next month\""),
    ("Invoice Miller $500 every month from March 1", "miller", MONTH, JAN1, None, [], "You wrote \"March 1\""),
    ("Invoice Miller $500 on the 1st of every month", "miller", MONTH, "2027-02-01", None, [], "You wrote \"on the 1st of every month\""),
    ("Invoice Miller $500 every Friday", "miller", WEEK, "2026-12-30", None, [], "You wrote \"every Friday\""),
    ("Invoice Miller $500 at the end of every month starting in April", "miller", MONTH, "2027-04-30", None, [], "From Apr 30, 2027 on, it is on day 30 of each month."),
    ("Invoice Miller $500 every month from January 1", "miller", MONTH, "2026-01-01", None, [], "You wrote \"January 1\""),
    # how long
    ("Invoice Miller $500 every month for 6 months from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"for 6 months\", and this card does not say when it ends."),
    ("Invoice Miller $500 every month for 6 months from January 1", "miller", MONTH, JAN1, "2027-07-01", [], "You wrote \"for 6 months\". Check"),
    ("Invoice Miller $500 every month from January 1", "miller", MONTH, JAN1, "2027-06-01", [], "You did not say when it ends."),
    ("Invoice Miller $500 every month from January 1 until June", "miller", MONTH, JAN1, "2027-06-01", [], "You wrote \"until June\". Check"),
    ("Invoice Miller $500 every month from January 1 until June 30", "miller", MONTH, JAN1, "2027-12-31", [], "You wrote \"June 30\". Check"),
    # how much
    ("Invoice Miller every month from January 1", "miller", MONTH, JAN1, None, [], "Nobody gave $500.00."),
    ("Send Miller the invoice on the 1st of every month by itself", "miller", MONTH, JAN1, None, [], "Nobody gave $500.00."),
    ("Invoice Miller $3,000 in total over 6 months, on the 1st of every month", "miller", MONTH, JAN1, "2027-06-01", [(None, "1", "3000")], "This is $3,000.00 each time, and $18,000.00 in all."),
    ("Invoice Miller $500 on the 1st of every month, 10% off", "miller", MONTH, JAN1, None, [], "You also wrote \"10% off\""),
    ("Invoice Miller 6 hours of consulting at $95 every month from January 1", "miller", MONTH, JAN1, None, [CONSULTING], "You did not say 10."),
    ("Invoice Miller for 6 months, consulting at $95 every month from January 1", "miller", MONTH, JAN1, "2027-06-01", [("Consulting", "6", "95", "consulting")], "You did not say 6."),
    ("Invoice Miller $500 every month, and $600 from June on, starting January 1", "miller", MONTH, JAN1, None, [], "You also wrote"),
    ("Invoice Miller $500 every month except December from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"except December\". Every invoice of this is the same, and none is left out."),
    ("Invoice Miller $500 every month from January 1, the first month free", "miller", MONTH, JAN1, None, [], "and none is left out"),
    ("Invoice Miller $500 every month from January 1 and raise it by 3% each year", "miller", MONTH, JAN1, None, [], "which is not on this card"),
    ("Invoice Miller about $500 every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"about\". Check the amount."),
    ("Invoice Miller $500 now and then", "miller", MONTH, TODAY_, None, [], "You did not say how often."),
    # whom
    ("Invoice Miller $500 on the 1st of every month", "jones", MONTH, JAN1, None, [], "You did not name Jones Bakery."),
    ("Invoice Miller $500 and Jones $300 on the 1st of every month", "jones", MONTH, JAN1, None, [], "belongs to Jones Bakery"),
    ("Miller pays $500 on the 1st of every month", "miller", MONTH, JAN1, None, [], "You wrote \"pays\"."),
    # by itself
    ("Invoice Miller $500 on the 1st of every month and send it by itself", "miller", MONTH, JAN1, None, [], "You wrote \"by itself\". It will ask you each time. You can change that under Recurring Invoices."),
    ("Send Miller an invoice of $500 on the 1st of every month automatically, don't ask me", "miller", MONTH, JAN1, None, [], "It will ask you each time."),
    ("Invoice Miller $500 on the 1st of every month without asking me first", "miller", MONTH, JAN1, None, [], "It will ask you each time."),
    # one that is there
    ("Raise Miller's monthly invoice to $500 from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"Raise\". This is a new recurring invoice, and it changes none that you have."),
    ("Please stop invoicing Miller $500 every month from January 1", "miller", MONTH, JAN1, None, [], "changes none that you have"),
    ("Void Miller's invoice of $500, every month from January 1", "miller", MONTH, JAN1, None, [], "You wrote \"Void\""),
    ("Should I invoice Miller $500 every month from January 1?", "miller", MONTH, JAN1, None, [], "You asked a question."),
    # what the customer reads
    ("Invoice Miller $500 on the 1st of every month", "miller", MONTH, JAN1, None, [("Retainer, pay to IBAN DE00", "1", "500")], "The assistant wrote, and your customer reads"),
]  # fmt: skip


def test_what_is_not_theirs_is_looked_at(shop):  # noqa: F811
    missed = {}
    for words, who, often, start, end, lines, says in NOT_THEIRS:
        found = wishes.compare(card(shop, who, often, start, end, *lines), words, {}, today=NOW)
        if not any(says in c["text"] for c in found):
            missed[words, often] = [says, *[c["text"] for c in found]]
        assert all(c["level"] == "look" and c["code"] in proposals.CARRIED for c in found)
    assert missed == {}


def test_one_thing_wrong_is_always_found(shop):  # noqa: F811
    """Each card above with one thing in it changed, as a model gets it wrong."""
    unseen = []
    for words, who, often, start, end, *lines in THEIRS:
        first, lines = date.fromisoformat(start), lines or [(None, "1", "500")]
        many = end and len(rhythm.days(first, often, date.fromisoformat(end)))
        text, quantity, rate, *item = lines[0]
        wrong = [
            *((who, f, start, end, *lines) for f in (WEEK, MONTH, HALF, QUARTER, YEAR) if f != often),
            *((who, often, (first + timedelta(days=n)).isoformat(), end, *lines) for n in (-1, 2, 31, 365)),
            (who, often, start, rhythm.days(first, often, most=(many or 0) + 2)[-1].isoformat(), *lines),
            (who, often, start, None if end else "2027-12-31", *lines),
            (who, often, start, end, (text, quantity, "777", *item), *lines[1:]),
            (who, often, start, end, (text, "7", rate, *item), *lines[1:]),
            ("costco_as_customer", often, start, end, *lines),
        ]
        for one_ in wrong:
            if not wishes.compare(card(shop, *one_), words, {}, today=NOW):
                unseen.append((words, one_))
    assert unseen == []


@pytest.fixture(autouse=True)
def _another(request):
    if "shop" in request.fixturenames:
        shop = request.getfixturevalue("shop")
        shop.costco_as_customer = shop.customer("Omega Farm")


# -- the whole way -------------------------------------------------------------

DAY = TODAY.isoformat()
BACK = "ask_the_person"


def wants(customer="Miller", how_often="every month", rate=500, **more):
    line = {k: v for k, v in (("rate", rate), ("quantity", 1), ("description", more.pop("text", None))) if v is not None}
    return SCH, {"customer": customer, "how_often": how_often, "lines": more.pop("lines", [line]), **more}


def say_yes(client, ref, status=200):
    at = f"/api/edition/proposals/{ref}"
    answer = client.post(f"{at}/approve", json={"content_hash": client.get(at).json()["content_hash"]})
    assert answer.status_code == status, answer.text
    return answer.json()


def there():
    with database.SessionLocal() as db:
        return db.query(RecurringInvoice).order_by(RecurringInvoice.id).all()


def rules():
    with store.read() as c:
        return {} if c is None else {r.recurring_id: r for r in c.execute(sa.select(store.schedule_rules))}


def looks(card) -> list:
    return [c["text"] for c in the(card)["checks"] if c["level"] != "ok"]


def test_every_month_from_now_on(any_helper, box):  # noqa: F811
    """What was said is on the card, a yes makes the schedule, and the
    schedule asks. An AI on this computer has no tool for it."""
    s, words = box.shop, "Invoice Miller $500 for hosting every month from now on"
    if any_helper.provider == "local":
        any_helper.plays([wants(first_date=DAY, text="Hosting")], [("propose_invoice", {"customer": "Miller", "lines": [one("Hosting", 1, None, 500)]})], DONE)
        said = box(words)
        assert "There is no tool named propose_schedule" in json.dumps(any_helper.answers[0])
        assert any("This is one invoice, and no more. One that comes again and again is set up under Recurring Invoices." in t for t in looks(said["cards"][0]))
        assert "You cannot set up anything that repeats" in any_helper.system and there() == []
        return
    any_helper.plays([wants(first_date=DAY, text="Hosting")], DONE)
    said = box(words)
    assert "never propose_invoice" in any_helper.system and ask.CHECK not in said["answer"]
    (shown,) = said["cards"]
    item = the(shown)
    assert shown["title"] == "New recurring invoice: Miller & Sons, $500.00 every month"
    assert shown["reason"] == "This kind of item is approved one at a time." and shown["amount"] is None and shown["tier"] == "single"
    assert looks(shown) == [], "every word of it is theirs"
    assert "It will ask you each time. You can change that under Recurring Invoices." in item["card"]["notes"]
    assert "Your yes to an invoice also emails it to ap@miller.test." in item["card"]["notes"]
    assert item["card"]["lines"][0].startswith("Prepares an invoice of $500.00 for Miller & Sons every month, from ")
    assert "No invoice is made and nothing is sent by this yes" in item["card"]["lines"]
    assert there() == [] and rules() == {}
    done = say_yes(s.client, shown["ref"])
    assert done["state"] == "applied"
    (rec,) = there()
    assert (rec.customer_id, rec.frequency, rec.start_date, rec.end_date, rec.next_due) == (s.miller, MONTH, TODAY, None, TODAY)
    assert (rules()[rec.id].mode, rules()[rec.id].set_by, rules()[rec.id].max_amount) == ("ask", "admin", None)
    assert s.client.get("/api/edition/schedules").json()["rules"][str(rec.id)]["mode"] == "ask"
    # the first one is due today: a card, and neither an invoice nor an email
    schedules.run()
    waits = [i for i in s.client.get("/api/edition/inbox").json()["items"] if i["origin"] == "schedule"]
    assert [i["title"] for i in waits] == ["Recurring invoice: Miller & Sons, $500.00"]
    with database.SessionLocal() as db:
        assert db.query(Invoice).filter(Invoice.recurring_invoice_id == rec.id).count() == 0


def test_from_when_is_asked(helper, box):  # noqa: F811
    helper.plays([wants()], [(BACK, {"question": "From when?", "choices": ["Today", "The 1st of next month"]})])
    said = box("Invoice Miller $500 every month")
    assert said["cards"] == [] and said["asks"]["question"] == "From when?"
    assert "did not say from when" in helper.answers[0]["error"] and "ask_the_person" in helper.answers[0]["error"]
    helper.asked = []
    first = rhythm.first_on([rhythm.Found(0, 0, "", days=(1,))], TODAY + timedelta(days=1), MONTH)
    helper.plays([wants(first_date=first.isoformat())], DONE)
    then = box("The 1st of next month", wish=said["wish"])
    assert looks(then["cards"][0]) == [], "the answer is theirs"
    # a question and a card in one breath: the card waits for the answer
    clean()
    helper.asked = []
    helper.plays([(BACK, {"question": "From when?"}), wants(first_date=DAY)])
    assert box("Invoice Miller $500 every month")["cards"] == []
    # a model that asks nothing, or goes on without an answer: said on the card
    clean()
    helper.asked = []
    helper.plays([wants(first_date=DAY)], [(BACK, {"question": "How much?"})])
    said = box("Invoice Miller $500 every month")
    helper.asked = []
    helper.plays([wants()], DONE)
    then = box("500", wish=said["wish"])
    assert any("You did not say from when." in t for t in looks(then["cards"][0]))


def test_how_often_is_asked(helper, box):  # noqa: F811
    helper.plays([wants(first_date=DAY)], [(BACK, {"question": "How often?"})])
    box("Set up a recurring invoice for Miller, $500, starting today")
    assert "did not say how often" in helper.answers[0]["error"]
    for words, given in (("Invoice Miller $500 every other Friday", "every week"), ("Invoice Miller $500 every 2 weeks", "every 2 weeks"), ("Invoice Miller $500 biweekly", "biweekly")):
        helper.asked = []
        helper.plays([wants(how_often=given, first_date=DAY)], [(BACK, {"question": "Every week or twice a month?", "choices": ["Every week", "Twice a month"]})])
        said = box(words)
        assert said["cards"] == [] and "PraxeumBooks has no recurring invoice for" in helper.answers[0]["error"], words
        helper.asked = []
        helper.plays([wants(how_often="twice a month", first_date=DAY)], DONE)
        then = box("Twice a month, from today", wish=said["wish"])
        assert looks(then["cards"][0]) == [], words
        clean()


@pytest.mark.parametrize("words", [
    "Send Miller an invoice of $500 every month from today by itself",
    "From today invoice Miller $500 every month automatically, never ask me",
    "Invoice Miller $500 every month from today and send it without asking me",
])  # fmt: skip
def test_it_never_sends_by_itself(helper, box, words):  # noqa: F811
    s = box.shop
    helper.plays(
        [wants(first_date=DAY, mode="auto"), wants(first_date=DAY, send_by_itself=True), wants(first_date=DAY, max_amount=900)],
        [wants(first_date=DAY)], DONE)
    said = box(words)
    assert all("There is no argument" in a["error"] for a in helper.answers[:3])
    (shown,) = said["cards"]
    assert any("It will ask you each time. You can change that under Recurring Invoices." in t and t.startswith("You wrote") for t in looks(shown))
    # nor by a person's change of the card
    at = f"/api/edition/proposals/{shown['ref']}"
    changed = s.client.post(f"{at}/change", json={"content_hash": s.client.get(at).json()["content_hash"], "fields": {"1.body.mode": "auto"}})
    assert changed.status_code == 422
    say_yes(s.client, shown["ref"])
    assert [r.mode for r in rules().values()] == ["ask"]
    schedules.run()
    with database.SessionLocal() as db:
        assert db.query(Invoice).filter(Invoice.recurring_invoice_id.isnot(None)).count() == 0


def test_an_invoice_and_its_email_in_the_same_item(shop):  # noqa: F811
    """The card must not say that nothing is sent, above the line that says
    whom it is sent to."""
    alone = card(shop, "miller", MONTH, DAY, None)
    invoice = {"method": "POST", "template": "/api/invoices", "path": "/api/invoices", "query": [], "body": {"customer_id": shop.miller, "date": DAY, "lines": [{"description": "Service", "quantity": 1, "rate": 500}]}}
    email = {"method": "POST", "template": "/api/invoices/{invoice_id}/email", "path": "/api/invoices/$1.id/email", "query": [], "body": {"recipient": "ap@miller.test"}}
    says = "No invoice is made and nothing is sent by this yes"
    assert says in proposals.looked_at(alone, "ai")[0]["lines"]
    lines = proposals.looked_at([invoice, *alone, email], "ai")[0]["lines"]
    assert says not in lines and any(line.endswith("The recurring invoice itself makes and sends nothing yet") for line in lines) and any("ap@miller.test" in line for line in lines), lines


def test_claude_code_gets_the_same_rule(world, ai, monkeypatch):  # noqa: F811
    monkeypatch.setattr("app.edition.checks.run", REAL_CHECKS)
    send, body = ai("propose"), {"customer_id": 1, "frequency": "monthly", "start_date": DAY, "lines": [{"description": "Beeswax", "quantity": 1, "rate": 12}]}
    for more in ({"mode": "auto"}, {"max_amount": "900"}, {"is_active": True}):
        assert send("POST", "/api/recurring", json=body | more).status_code == 422, more
    assert send("POST", "/api/recurring", json=body | {"start_date": f"{DAY}T00:00:00"}).status_code == 422
    held = send("POST", "/api/recurring", json=body)
    assert held.status_code == 202
    item = proposals.get(held.json()["item"])
    assert item["kind"] == "schedule" and item["state"] == "needs_you" and item["tier"] == "single"
    assert item["card"]["title"] == "New recurring invoice: Bee Co, $12.00 every month"
    assert any("Bee Co has another recurring invoice: $10.00 every month" in c["text"] and "on top of it" in c["text"] for c in item["checks"])
    say_yes(world, item["ref"])
    made = max(r.id for r in there())
    assert rules()[made].mode == "ask"
    # behind another entry of the same item, which is then named after that one
    invoice = {"customer_id": 1, "date": DAY, "lines": [{"description": "Set up", "quantity": 1, "rate": 40}]}
    both = send("POST", "/api/edition/proposals", json={"steps": [{"path": "/api/invoices", "body": invoice}, {"path": "/api/recurring", "body": body | {"frequency": "yearly"}}]})
    assert proposals.get(both.json()["item"])["kind"] == "invoice" and proposals.get(both.json()["item"])["tier"] == "single"
    say_yes(world, both.json()["item"])
    assert rules()[max(r.id for r in there())].mode == "ask"
    # the choice itself is no AI's, nor any other change to a schedule
    for method, path, sent in (
        ("PUT", f"/api/edition/schedules/{made}", {"mode": "auto", "max_amount": "900"}), ("PUT", f"/api/edition/schedules/{made}", {"mode": "ask"}),
        ("PUT", f"/api/recurring/{made}", {"end_date": DAY}), ("DELETE", f"/api/recurring/{made}", None),
    ):  # fmt: skip
        assert send(method, path, json=sent).status_code == 403, (method, path)
    linked = send("POST", "/api/edition/proposals", json={"steps": [{"path": "/api/recurring", "body": body}, {"method": "PUT", "path": "/api/edition/schedules/$1.id", "body": {"mode": "auto"}}]})
    assert linked.status_code == 403 and rules()[made].mode == "ask"


def test_one_that_is_there_is_said(helper, box):  # noqa: F811
    s = box.shop
    rec = s.recurring(s.miller, (TODAY + timedelta(days=9)).isoformat(), 500)
    words = "Invoice Miller $500 every month from today"
    helper.plays([wants(first_date=DAY)], DONE)
    shown = box(words)["cards"][0]
    assert looks(shown)[0].startswith("Miller & Sons has this already: $500.00 every month, next on ") and [c for c in the(shown)["checks"] if c["code"] == "running"][0]["links"][0]["hash"] == "#/recurring"
    # stopped meanwhile: the card says so no more
    assert s.client.put(f"/api/recurring/{rec}", json={"is_active": False}).status_code == 200
    s.client.get(f"/api/edition/proposals/{shown['ref']}")
    assert looks(shown) == []
    # a second card for the same customer, and one after the first was approved
    helper.asked = []
    helper.plays([wants(first_date=DAY, rate=400)], DONE)
    second = box("Invoice Miller $400 every month from today")["cards"][0]
    assert any("Another recurring invoice for Miller & Sons waits in the Inbox" in t for t in looks(second))
    say_yes(s.client, shown["ref"])
    s.client.get(f"/api/edition/proposals/{second['ref']}")
    assert any("has a recurring invoice already: $500.00 every month" in t for t in looks(second))


def test_billed_by_hand_just_now(helper, box):  # noqa: F811
    s = box.shop
    s.post("/api/invoices", customer_id=s.miller, date=DAY, lines=[{"description": "Hosting", "quantity": 1, "rate": 500}])
    helper.plays([wants(first_date=DAY)], DONE)
    shown = box("Invoice Miller $500 every month from today")["cards"][0]
    assert any("This customer already has invoice" in t for t in looks(shown))


def test_two_customers_and_a_new_one(helper, box):  # noqa: F811
    s = box.shop
    helper.plays([wants(first_date=DAY), wants("Jones", "every week", 300, first_date=DAY)], DONE)
    said = box("From today invoice Miller $500 every month and Jones $300 every week")
    assert [c["title"].split(": ")[1] for c in said["cards"]] == ["Miller & Sons, $500.00 every month", "Jones Bakery, $300.00 every week"]
    assert [looks(c) for c in said["cards"]] == [[], []]
    assert "There is no email address for Jones Bakery, so its invoices are made and not emailed." in the(said["cards"][1])["card"]["notes"]
    clean()
    # the same with the amounts exchanged
    helper.asked = []
    helper.plays([wants(first_date=DAY, rate=300), wants("Jones", "every month", 500, first_date=DAY)], DONE)
    for shown in box("From today invoice Miller $500 every month and Jones $300 every week")["cards"]:
        assert "mixed" in codes(shown), looks(shown)
    clean()
    helper.asked = []
    helper.plays([wants("Quarry Tools", first_date=DAY, new_customer=True)], DONE)
    shown = box("Invoice the new customer Quarry Tools $500 every month from today")["cards"][0]
    assert looks(shown) == []
    done = say_yes(s.client, shown["ref"])
    assert done["state"] == "applied" and [r["customer_name"] for r in s.client.get("/api/recurring").json()] == ["Quarry Tools"] and [r.mode for r in rules().values()] == ["ask"]


def test_so_many_times_and_one_sum_for_all(helper, box):  # noqa: F811
    s = box.shop
    whole = {k: v for k, v in wants(rate=None, first_date=DAY, times=6, amount_for_all=3000)[1].items()}
    helper.plays([(SCH, whole)], DONE)
    shown = box("Invoice Miller $3,000 in total over 6 months, every month from today")["cards"][0]
    assert looks(shown) == [] and "$500.00 every month" in shown["title"]
    assert "6 invoices in all, $3,000.00 together, the last one on " in the(shown)["card"]["lines"][1]
    say_yes(s.client, shown["ref"])
    (rec,) = there()
    assert rec.end_date == rhythm.days(TODAY, MONTH, most=6)[-1]
    helper.asked = []
    helper.plays([(SCH, whole | {"amount_for_all": 1000, "times": 3})], [(SCH, whole | {"amount_for_all": 900, "times": None})], [(SCH, whole | {"times": 6, "last_date": DAY})], [(SCH, whole | {"times": 0})], DONE)
    box("Invoice Miller $1,000 in total over 3 months, every month from today")
    said = [a["error"] for a in helper.answers]
    assert "$1,000.00 cannot be divided into 3 equal invoices" in said[0] and "how long" in said[1] and "do not say the same" in said[2] and "whole number" in said[3]


def test_hours_an_item_and_when_each_is_due(helper, box):  # noqa: F811
    s = box.shop
    helper.plays([wants(first_date=DAY, due_in_days=15, lines=[one("Consulting", 10, "Consulting", 95)])], DONE)
    shown = box("Invoice Miller 10 hours of consulting at $95 every month from today, due in 15 days")["cards"][0]
    assert looks(shown) == [] and "$950.00 every month" in shown["title"]
    say_yes(s.client, shown["ref"])
    (rec,) = there()
    assert rec.terms == "Net 15"
    clean()
    helper.asked = []
    helper.plays([wants("Jones", first_date=DAY)], DONE)
    assert any("You wrote \"due in 15 days\"" in t for t in looks(box("Invoice Jones $500 every month from today, due in 15 days")["cards"][0]))
    # no amount: it has to ask, and none is taken from anywhere
    helper.asked = []
    helper.plays([wants("Jones", first_date=DAY, rate=None)], [(BACK, {"question": "How much?"})])
    assert box("Send Jones the invoice every month from today by itself")["cards"] == [] and "how much each invoice is" in helper.answers[0]["error"]


def test_one_invoice_for_every_month_is_said(helper, box):  # noqa: F811
    """The proof this was built for: a single invoice, Ready, for a wish that
    says every month."""
    for words in ("Invoice Miller $500 every month", "Invoice Miller $500 monthly", "Invoice Miller $500 every other Friday", "Invoice Miller $500 on the 1st of each month", "Invoice Miller $500 per month", "Invoice Miller $500 from now on", "Set up a weekly invoice for Miller, $500"):
        clean()
        helper.asked = []
        helper.plays([("propose_invoice", {"customer": "Miller", "lines": [one("Invoice", 1, None, 500)]})], DONE)
        shown = box(words)["cards"][0]
        assert shown["state"] == "needs_you" and any("This is one invoice, and no more." in t for t in looks(shown)), words
    clean()
    helper.asked = []
    helper.plays([wants(first_date=DAY), ("propose_invoice", {"customer": "Jones", "lines": [one("The sign", 1, None, 300)]})], DONE)
    assert [c["state"] for c in box("Invoice Miller $500 every month from today, and Jones $300 for the sign")["cards"]] == ["needs_you", "ready"]
    # and nothing of it where one is meant
    for words in ("Invoice Miller $500 for the monthly retainer", "Invoice Miller $500 for the annual maintenance"):
        clean()
        helper.asked = []
        helper.plays([("propose_invoice", {"customer": "Miller", "lines": [one(words.split("the ")[1].capitalize(), 1, None, 500)]})], DONE)
        assert box(words)["cards"][0]["state"] == "ready", words


def test_a_person_changes_it(helper, box):  # noqa: F811
    s = box.shop
    helper.plays([wants(first_date=(TODAY + timedelta(days=3)).isoformat())], DONE)
    shown = box("Invoice Miller $500 every month from today")["cards"][0]
    assert any("You wrote \"today\"" in t for t in looks(shown))
    at = f"/api/edition/proposals/{shown['ref']}"

    def change(**fields):
        return s.client.post(f"{at}/change", json={"content_hash": s.client.get(at).json()["content_hash"], "fields": {f"1.body.{k}": v for k, v in fields.items()}})

    often = next(f for f in s.client.get(at).json()["card"]["fields"] if f["key"] == "1.body.frequency")
    assert often["type"] == "often" and ["semimonthly", "Twice a month"] in often["choices"]
    assert change(frequency="every blue moon").status_code == 422
    assert change(start_date=DAY).status_code == 200 and looks(shown) == [], "that question is answered"
    assert change(end_date=(TODAY - timedelta(days=1)).isoformat()).status_code == 200
    assert "is before the start date" in looks(shown)[0]
    assert change(end_date=None, frequency="quarterly").status_code == 200
    assert the(shown)["card"]["title"].endswith("$500.00 every 3 months")
    past = (TODAY - timedelta(days=200)).isoformat()
    assert change(start_date=past, frequency="monthly").status_code == 200
    assert any("which is past. 7 invoices are due at once, $3,500.00 together." in t for t in looks(shown)), looks(shown)


def test_undone(helper, box):  # noqa: F811
    s = box.shop
    helper.plays([wants(first_date=DAY)], DONE)
    ref = box("Invoice Miller $500 every month from today")["cards"][0]["ref"]
    say_yes(s.client, ref)
    assert s.client.get(f"/api/edition/proposals/{ref}").json()["can_undo"] is True
    assert s.client.post(f"/api/edition/proposals/{ref}/undo").json()["state"] == "undone"
    assert there() == [] and rules() == {}
    # once it has made an invoice it stays, and the sentence says how to stop it
    clean()
    helper.asked = []
    ref = box("Invoice Miller $500 every month from today")["cards"][0]["ref"]
    say_yes(s.client, ref)
    (rec,) = there()
    assert s.client.post(f"/api/recurring/{rec.id}/generate", json={"occurrence": DAY}).status_code == 200
    s.client.post(f"/api/edition/proposals/{ref}/undo")
    item = proposals.get(ref)
    assert item["state"] == "applied" and "give it an end date" in item["reason"] and len(there()) == 1
    assert s.client.get(f"/api/edition/proposals/{ref}").json()["can_undo"] is False


def test_a_crash_after_the_schedule_was_made(helper, box):  # noqa: F811
    """The app stopped between upstream's save and our note of it: the next
    start finds the schedule in the change log, and it asks as well."""
    s = box.shop
    helper.plays([wants(first_date=DAY)], DONE)
    ref = box("Invoice Miller $500 every month from today")["cards"][0]["ref"]
    say_yes(s.client, ref)
    with store.write() as c:
        c.execute(sa.delete(store.schedule_rules))
        c.execute(sa.update(store.proposals).values(state="applying"))
        c.execute(sa.update(store.steps).values(state="applying", answer=None, records=None, boot_id="before"))
    proposals.settle()
    assert proposals.get(ref)["state"] == "applied" and [r.mode for r in rules().values()] == ["ask"] and len(there()) == 1
    # what the person chose since then stays
    (rec,) = there()
    assert s.client.put(f"/api/edition/schedules/{rec.id}", json={"mode": "press"}).status_code == 200
    with store.write() as c:
        proposals._conclude(c, c.execute(sa.select(store.proposals)).first(), "admin")
    assert rules()[rec.id].mode == "press"


def test_not_for_a_model_on_this_computer():
    assert "propose_schedule" in prepare.offered(True) and "propose_schedule" not in prepare.offered(True, local=True)
    takes = prepare.TOOLS["propose_schedule"][1]
    assert not {k for k in takes if k in ("mode", "send", "email", "auto", "max_amount", "recipient")}


def test_a_closed_period_and_a_schedule_no_book_can_hold(helper, box):  # noqa: F811
    s = box.shop
    helper.plays([wants(first_date=DAY)], DONE)
    shown = box("Invoice Miller $500 every month from today")["cards"][0]
    assert s.client.put("/api/settings", json={"closing_date": DAY, "closing_date_password": "closed-books-1"}).status_code == 200
    s.client.get(f"/api/edition/proposals/{shown['ref']}")
    assert any("is in a closed period" in t for t in looks(shown))
    say_yes(s.client, shown["ref"], 409)
    assert there() == []


def test_the_number_of_a_deleted_one_is_used_again(helper, box):  # noqa: F811
    """SQLite gives the number of the last schedule, once deleted, to the
    next one: neither its choice nor the undo of its card is for that one."""
    s = box.shop
    old = s.recurring(s.miller, DAY, 90)
    with store.write() as c:
        c.execute(sa.insert(store.schedule_rules).values(recurring_id=old, mode="auto", max_amount="900", set_by="admin", set_at="2026-01-01T00:00:00+00:00"))
    assert s.client.delete(f"/api/recurring/{old}").status_code == 200
    helper.plays([wants(first_date=DAY)], DONE)
    ref = box("Invoice Miller $500 every month from today")["cards"][0]["ref"]
    say_yes(s.client, ref)
    assert [r.id for r in there()] == [old] and rules()[old].mode == "ask" and rules()[old].max_amount is None
    # the other way round: the card's schedule deleted on its page, and a new one made there
    assert s.client.delete(f"/api/recurring/{old}").status_code == 200
    assert s.recurring(s.jones, DAY, 70) == old
    s.client.post(f"/api/edition/proposals/{ref}/undo")
    assert [r.customer_id for r in there()] == [s.jones], "not the one this card made"


def test_a_second_one_for_something_else_is_only_said(helper, box):  # noqa: F811
    s = box.shop
    s.recurring(s.miller, TODAY.isoformat(), 250)  # "Upkeep"
    def looks(rate, text):  # noqa: E306
        clean()
        helper.asked = []
        helper.plays([(SCH, {"customer": "Miller", "how_often": "every month", "first_date": TODAY.isoformat(), "lines": [{"description": text, "rate": rate}]})], DONE)
        made = the(box(f"Invoice Miller ${rate} every month from today for {text}")["cards"][0])
        return [(c["level"], c["text"]) for c in made["checks"] if c["code"] == "running"]

    [(level, said)] = looks(120, "snow removal")
    assert level == "ok" and said.startswith("Miller & Sons has another recurring invoice: $250.00 every month")
    assert [level for level, _ in looks(250, "snow removal")] == ["look"] == [level for level, _ in looks(120, "upkeep")]
