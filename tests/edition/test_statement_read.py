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
