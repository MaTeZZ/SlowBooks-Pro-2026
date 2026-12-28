"""Every date, limit and address of the Tax season page has its document, and
the due dates are what the law's own rule gives."""

from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.edition.tax import facts

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("key", facts.FACTS)
def test_a_fact_has_a_document_and_a_place_in_it(key):
    fact = facts.FACTS[key]
    assert fact.where.strip() and fact.says.strip()
    source = facts.SOURCES[fact.source]
    assert source.name and source.edition and source.url.startswith("https://")
    assert not source.look_there, "what could not be read is no fact"


def test_the_sources_are_the_governments_or_the_law_itself():
    for source in facts.SOURCES.values():
        assert source.url.split("/")[2] in ("www.irs.gov", "www.ssa.gov", "www.law.cornell.edu"), source.url
    # irs-pdf has the 2027 forms already
    assert "irs-prior/fw2--2026" in facts.SOURCES["fw2"].url and "irs-prior/fw3--2026" in facts.SOURCES["fw3"].url


def test_every_button_leads_somewhere():
    for form in facts.LINKS:
        assert facts.links(form) and all(x["url"].startswith("https://") and x["text"] for x in facts.links(form))


HOLIDAYS = {date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15)}


def next_business_day(day: date) -> date:
    while day.weekday() > 4 or day in HOLIDAYS:
        day += timedelta(days=1)
    return day


def test_the_due_dates_a_second_way():
    """26 USC 7503: a day on a weekend or a holiday moves to the next one."""
    end_of_january = next_business_day(date(2027, 1, 31))
    for key in ("nec", "misc.copies", "w2", "941", "940", "944", "945", "futa", "suta"):
        assert facts.of(f"due.{key}") == end_of_january == date(2027, 2, 1), key
    assert facts.of("due.misc.paper") == next_business_day(date(2027, 2, 28))
    assert facts.of("due.misc.online") == next_business_day(date(2027, 3, 31))
    assert facts.of("due.all_paid") == next_business_day(date(2027, 2, 10))
    assert facts.of("deposit.monthly") == next_business_day(date(2027, 1, 15))


def test_the_semiweekly_table_a_second_way():
    """Wednesday to Friday: by the next Wednesday. Saturday to Tuesday: by the
    next Friday, and a holiday in between gives a day more."""
    table = facts.of("deposit.semiweekly")
    for n in range(19, 32):
        paid = date(2026, 12, n)
        (due,) = [day for (first, last), day in table.items() if first <= paid <= last]
        target = 2 if paid.weekday() in (2, 3, 4) else 4
        day = paid + timedelta(days=1)
        while day.weekday() != target or (day - paid).days < 2:
            day += timedelta(days=1)
        expected = day if day not in HOLIDAYS else next_business_day(day)
        if paid.day in (19, 20, 21, 22):  # Christmas Day is on the Friday
            expected = date(2026, 12, 28)
        if paid.day in (30, 31):  # the week of a holiday: three business days at least
            expected = date(2027, 1, 6)
        assert due == expected, paid


def test_our_advice_is_before_the_day_it_is_for():
    assert all(facts.CHECKED < day < facts.of("due.nec") and day.weekday() < 5 for day in facts.ADVICE.values())


def test_the_limits():
    assert {k: facts.limit(k) for k in ("nec:1a", "misc:1", "misc:2", "misc:3", "misc:6", "misc:10")} == {
        "nec:1a": D(2000), "misc:1": D(2000), "misc:2": D(10), "misc:3": D(2000), "misc:6": D(2000), "misc:10": D(600),
    }  # fmt: skip


def test_every_state_has_one_address_for_form_1096():
    states = [s for some in facts.of("1096.where").values() for s in some.split()]
    assert len(states) == len(set(states)) == 51
    assert next(a for a, s in facts.of("1096.where").items() if "MI" in s.split()).endswith("Ogden, UT 84201")


def test_the_page_in_docs_is_made_from_the_facts():
    assert (ROOT / "docs/edition/tax-sources.md").read_text(encoding="utf-8") == facts.as_page(), "python -m app.edition.tax.facts > docs/edition/tax-sources.md"
