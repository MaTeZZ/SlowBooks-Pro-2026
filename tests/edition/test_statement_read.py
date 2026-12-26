"""Statements read from words with places, and what their own sums prove."""

import copy
import json
import random
import time
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from app.edition.reading import statement
from tests.edition import statement_pages as made


def _key(on, amount, words, check):
    return str(on), D(amount), "".join(words.split()), check or ""


def _said(account, truth, level):
    return [text for how, _, text in statement.prove(account, truth["last4"], truth["kind"] == "card") if how == level]


@pytest.mark.parametrize("ink", [False, True], ids=["the file's own text", "a scan"])
@pytest.mark.parametrize("layout", made.ALL, ids=lambda f: f.__name__)
def test_every_line_of_every_layout(layout, ink):
    """Dates over New Year, checks three abreast, wrapped lines over a page,
    two accounts in one file: each line once, and only then all sums agree."""
    for seed in range(6):
        pages, truths = layout(random.Random(f"{layout.__name__}{seed}"), ink)
        accounts = statement.read(pages)
        assert [a.last4 for a in accounts] == [t["last4"] for t in truths]
        for account, truth in zip(accounts, truths):
            settled = statement.settle(account, truth["kind"] == "card")
            read = sorted(_key(ln.date, ln.amount, ln.words, ln.check_no) for ln in statement.live(settled))
            if not truth.get("must_fail"):
                assert read == sorted(_key(*line) for line in truth["lines"])
            assert (str(account.start), str(account.end)) == (truth["start"], truth["end"])
            stops, looks = _said(account, truth, "stop"), _said(account, truth, "look")
            assert (stops and not looks if truth.get("must_fail") else not stops + looks), (seed, stops, looks)
            assert statement.Account.of(json.loads(json.dumps(account.plain()))) == account
            assert all(pages[ln.page - 1].height > ln.y > 0 for ln in account.lines)


def _digit(rng, value):
    text = list(f"{abs(value):.2f}")
    at = rng.choice([i for i, ch in enumerate(text) if ch.isdigit()])
    text[at] = rng.choice([d for d in "0123456789" if d != text[at]])
    return D("".join(text)) * (1 if value >= 0 else -1)


def test_a_wrong_reading_is_never_quiet():
    """One fault put into a right reading, many times: a line lost, read
    twice, or with a wrong digit is always said."""
    rng = random.Random(5)

    def wrong_digit(a, ln):
        ln.printed = ln.amount = _digit(rng, ln.printed)

    faults = [lambda a, ln: a.lines.remove(ln), lambda a, ln: a.lines.append(copy.copy(ln)), wrong_digit]
    tried = 0
    for layout in (f for f in made.ALL if f.__name__ not in ("nothing", "tampered")):
        pages, truths = layout(random.Random(layout.__name__))
        for right, truth in zip(statement.read(pages), truths):
            for fault in faults:
                for _ in range(8):
                    account = copy.deepcopy(right)
                    fault(account, rng.choice(statement.live(account)))
                    assert _said(account, truth, "stop"), (layout.__name__, faults.index(fault))
                    tried += 1
    assert tried > 200


def test_missing_lines_are_named_where_they_are():
    pages, (truth,) = made.signed(random.Random(1))
    pages[0].words = [w for w in pages[0].words if not 300 < w.y0 < 600]
    account = statement.read(pages)[0]
    first = next(ln for ln in account.lines if ln.y > 600)
    assert any(f"line {first.n} does not follow" in text and "a page" in text for text in _said(account, truth, "stop"))


def test_a_card_is_not_read_as_a_bank_account():
    """Every sign would be the other way round, and the sums would agree."""
    pages, (truth,) = made.card(random.Random(2))
    card = statement.read(pages)[0]
    assert card.card is True
    bought = next(ln for ln in statement.settle(card, True).lines if "KETTLE" in ln.words or "FUEL" in ln.words or "SUPPLY" in ln.words)
    assert bought.amount < 0
    codes = [(level, code) for level, code, _ in statement.prove(card, "5521", False)]
    assert ("stop", "kind") in codes
    assert ("stop", "account") in [(level, code) for level, code, _ in statement.prove(card, "4417", True)]


def test_no_balance_is_said_and_proves_nothing():
    pages, (truth,) = made.signed(random.Random(3))
    account = statement.read(pages)[0]
    account.opening = None
    said = {code: level for level, code, _ in statement.prove(account, "4417", False)}
    assert said["no_balances"] == "look" and "sum" not in said


def test_a_day_outside_the_statement_stops_it():
    """The sums do not see a day. A card may print a purchase of weeks before."""
    pages, _ = made.signed(random.Random(3))
    account = statement.read(pages)[0]
    account.lines[4].date = date(2026, 7, 20)
    said = [text for level, code, text in statement.prove(account, "4417", False) if (level, code) == ("stop", "dates")]
    assert said == ["1 line has no day within the statement's period. The first is line 5."]
    pages, _ = made.card(random.Random(3))
    account = statement.read(pages)[0]
    account.lines[4].date = date(2025, 11, 20)
    assert "dates" not in [code for _, code, _ in statement.prove(account, "5521", True)]


def _page(rows, **more):
    p = made.Page()
    for cells in rows:
        for x, text in cells:
            p.text(x, text)
        p.down()
    for k, v in more.items():
        setattr(p.pages[0], k, v)
    return p.pages


def test_what_the_file_itself_hides_or_cannot_say():
    rows = [[(50, "Account ending in 4417 06/01/2026 - 06/30/2026")], [(50, "Date"), (120, "Description"), (400, "Amount")], [(50, "06/02"), (120, "SHOP"), (400, "12.00")]]
    said = statement.read(_page(rows, unseen={"not visible": "99.00 paid"}))[0].said
    assert [s[1] for s in said] == ["hidden_text"]
    comma = [[(50, "Opening balance"), (400, "1.00")], *([(50, "06/02"), (120, "SHOP"), (400, f"{n}.234,56")] for n in range(1, 5))]
    with pytest.raises(statement.NotRead, match="1.234,56"):
        statement.read(_page(comma[1:]))
    blank = [*_page(rows), SimpleNamespace(n=2, width=600, height=800, words=[], unseen={}, source="scan")]
    assert statement.read(blank)[0].said == [["look", "pages", "Page 2 could not be read."]]


@pytest.mark.parametrize(
    "text, start, end",
    [
        ("Statement period September 1 - September 30, 2026", date(2026, 9, 1), date(2026, 9, 30)),
        ("December 12 through January 11, 2026", date(2025, 12, 12), date(2026, 1, 11)),
        ("Statement closing date 01/14/26", None, date(2026, 1, 14)),
        ("Pay by 09/30/2026", None, None),
    ],
)
def test_the_days_it_covers(text, start, end):
    assert statement._period(text) == (start, end)


def test_words_that_try_to_hold_it_up():
    """The words come from a stranger's file: however they are put, reading
    them takes a moment."""
    long = "X" * 5000 + "!"
    nasty = ["account " + "X-" * 2000 + "!", "deposits and " * 400 + "z", long, "9," * 2000, "Jan 1 " * 3000, "( " * 3000, "total " * 1000, "12/12 " * 3000]
    rows = [[(50, "Date"), (120, "Description"), (400, "Amount")], *([(50, text)] for text in nasty * 4)]
    began = time.perf_counter()
    statement.read(_page(rows))
    assert time.perf_counter() - began < 5
    with pytest.raises(statement.NotRead, match="too long"):
        statement.read([SimpleNamespace(n=n, width=1, height=1, words=[], unseen={}, source="text") for n in range(61)])


def test_a_day_that_a_scan_shows_badly():
    """No sum proves a day. One with a speck on it is its own; one that cannot
    be read, or does not fit between its neighbors, is asked about."""
    head = [[(50, "Account ending in 4417 06/01/2026 - 06/30/2026")], [(50, "Date"), (120, "Description"), (400, "Amount")]]
    rows = [[(50, on), (120, "SHOP"), (411, "12.00")] for on in ("06/02", "06/03.", "05/04", "06/05", "", "06l07", "0G/09")]
    lines = statement.read(_page([*head, *rows], source="scan"))[0].lines
    assert [ln.date and ln.date.isoformat()[5:] for ln in lines] == ["06-02", "06-03", "05-04", "06-05", "06-05", "06-05", "06-05"]
    assert [bool(ln.doubt) for ln in lines] == [False, False, True, False, True, True, True]
    lines = statement.read(_page([*head, *rows[:5], [(50, "06/3l"), (120, "SHOP"), (411, "12.00")]]))[0].lines
    assert [bool(ln.doubt) for ln in lines] == [False] * 6 and [ln.date is None for ln in lines] == [False] * 5 + [True]


def test_a_file_that_places_every_letter_alone():
    rows = [[(50, "Date"), (120, "Description"), (400, "Amount")], [(50, "06/ 02/ 2026"), (120, "SHOP"), (400, "12.00")]]
    assert [ln.date for ln in statement.read(_page(rows))[0].lines] == [date(2026, 6, 2)]


def test_where_a_lost_line_belongs():
    pages, (truth,) = made.signed(random.Random(4))
    account = statement.settle(statement.read(pages)[0], False)
    lost = account.lines.pop(20)
    assert statement.missing_before(account, lost.amount) == 22
    assert statement.missing_before(account, lost.amount + 1) is None


# -- papers that fooled it ------------------------------------------------------

HEAD = [(50, "Date"), (120, "Description"), (400, "Amount")]
CARD = [[(50, "Card ending in 5521")], [(50, "Statement period 08/15/2026 - 09/14/2026")], [(50, "Credit limit"), (400, "$12,000.00")]]
BANK = [[(50, "Business Checking"), (300, "Account number: XXXXXX4417")], [(50, "Statement period 09/01/2026 - 09/30/2026")]]


def _line(on, words, amount):
    return [(50, on), (120, words), (400, amount)]


def _between(opening, closing, *rows, top=CARD):
    return [*top, [(50, "Previous balance"), (400, opening)], [(50, "New balance"), (400, closing)], HEAD, *rows]


def _levels(account, last4, card):
    return {code: level for level, code, _ in statement.prove(account, last4, card)}


@pytest.mark.parametrize("heading", [True, False])
@pytest.mark.parametrize("known", [True, False])
def test_a_card_that_is_in_credit(heading, known):
    """"$100.00 CR" is owed to the holder. Taken for a debt, the sums agree
    only when every purchase is money in. Many cards also name a checking
    account, and then a person says which kind it is."""
    top = CARD if known else [*CARD, [(50, "Pay from your checking account")]]
    rows = [[(50, "PURCHASES")]] * heading + [_line("08/20", "HARBOR FUEL", "60.00")]
    (account,) = statement.read(_page(_between("$100.00 CR", "$40.00 CR", *rows, top=top)))
    assert account.card is (True if known else None)
    account = statement.Account.of(json.loads(json.dumps(account.plain())))
    settled = statement.settle(account, True)
    assert (settled.opening, settled.closing, settled.lines[0].amount) == (D("-100"), D("-40"), D("-60"))
    assert statement.settle(settled, True) == settled and _levels(account, "5521", True)["sum"] == "ok"


def test_a_line_never_goes_against_its_heading():
    """The sums would agree with the purchase as money in. Then they stop."""
    (account,) = statement.read(_page(_between("$100.00", "$40.00", [(50, "PURCHASES")], _line("08/20", "HARBOR FUEL", "60.00"))))
    assert statement.settle(account, True).lines[0].amount == D("-60") and _levels(account, "5521", True)["sum"] == "stop"
    # a heading nobody knows ends the one before it: that is no contradiction
    rows = [(50, "Payments and Credits")], _line("08/19", "PAYMENT", "-50.00"), [(50, "Transactions")], _line("08/20", "HARBOR FUEL", "60.00")
    (account,) = statement.read(_page(_between("$100.00", "$110.00", *rows)))
    assert [ln.amount for ln in statement.settle(account, True).lines] == [D("50"), D("-60")] and _levels(account, "5521", True)["sum"] == "ok"
    # a bank that prints money out with a minus has money in under these too
    rows = [(50, "Withdrawals")], _line("09/04", "RENT", "-100.00"), [(50, "Fees")], _line("09/05", "FEE GIVEN BACK", "35.00"), [(50, "Interest")], _line("09/30", "INTEREST PAID", "1.00")
    (account,) = statement.read(_page(_between("$1,000.00", "$936.00", *rows, top=BANK)))
    assert _levels(account, "4417", False)["sum"] == "ok"


@pytest.mark.parametrize("one_row", [True, False])
def test_an_overdrawn_account(one_row):
    ends = [[(50, "Beginning balance"), (200, "$200.00 DR"), (300, "Ending balance"), (400, "$150.00 DR")]] if one_row else [[(50, "Beginning balance"), (400, "$200.00 DR")], [(50, "Ending balance"), (400, "$150.00 DR")]]
    rows = [*BANK, *ends, [(50, "Deposits")], HEAD, _line("09/03", "MOBILE DEPOSIT", "50.00"), [(50, "Daily balance")], [(50, "09/03"), (400, "150.00 DR")]]
    (account,) = statement.read(_page(rows))
    assert (account.opening, account.closing, account.daily) == (D("-200"), D("-150"), [[date(2026, 9, 3), D("-150")]])
    assert {_levels(account, "4417", False)[code] for code in ("sum", "daily")} == {"ok"}


def test_a_second_list_that_comes_to_nothing():
    """A month's fees and refunds once more: the sums cannot see it. Two
    coffees of one day are two."""
    fees = _line("09/10", "OVERDRAFT FEE", "-35.00"), _line("09/12", "OVERDRAFT FEE REFUND", "35.00")
    coffees = [_line("09/14", "COFFEE", "-4.50")] * 2
    rows = _line("09/02", "HARBOR FUEL", "-50.00"), *fees, *coffees, _line("09/15", "PARKING", "-5.00")
    (account,) = statement.read(_page(_between("$1,000.00", "$936.00", *rows, [(50, "Fees and refunds this period")], HEAD, *fees, top=BANK)))
    assert _levels(account, "4417", False)["sum"] == "ok"
    assert [bool(ln.doubt) for ln in account.lines] == [False] * 6 + [True] * 2 and "twice" in account.lines[6].doubt


def test_a_line_without_a_day_under_its_own_heading():
    """Interest of the closing day, not of the last purchase in the year
    before. One of nothing does not stop the statement."""
    top = [CARD[0], [(50, "Statement period 12/15/2025 - 01/14/2026")], CARD[2]]
    interest = [[(50, "INTEREST CHARGED")], [(120, "Interest charge on purchases"), (408, "12.34")], [(120, "Interest charge on cash"), (418, "0.00")]]
    (account,) = statement.read(_page(_between("$100.00", "$172.34", [(50, "PURCHASES")], _line("12/20", "HARBOR FUEL", "60.00"), *interest, top=top)))
    assert [(str(ln.date), bool(ln.doubt)) for ln in account.lines] == [("2025-12-20", False), ("2026-01-14", True), ("2026-01-14", True)]
    assert "No day is printed" in account.lines[1].doubt and "stop" not in _levels(account, "5521", True).values()


@pytest.mark.parametrize(
    "text, start, end",
    [
        ("Points earned 01/01/2026 to 12/31/2026\nStatement period 08/15/2026 - 09/14/2026", date(2026, 8, 15), date(2026, 9, 14)),
        ("0% on purchases from 01/15/2026 to 01/14/2027\nStatement closing date 01/14/2026", None, date(2026, 1, 14)),
        ("No interest from 01/15/2026 to 03/14/2026\nClosing date 01/14/2026\n12/15/2025 - 01/14/2026", date(2025, 12, 15), date(2026, 1, 14)),
        ("Next statement closing date 10/14/2026\n08/15/2026 - 09/14/2026", date(2026, 8, 15), date(2026, 9, 14)),
    ],
)
def test_other_days_on_the_page_are_not_the_statements(text, start, end):
    assert statement._period(text) == (start, end)
