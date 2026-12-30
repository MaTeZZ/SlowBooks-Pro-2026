"""Everything that can wait in the Inbox, on one page in a real browser: cards
of a wish and of Claude Code, a date of Tax season, late customers and a month
that changed. What the server says together is in test_together.py."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.inbox_fake import item, step  # noqa: E402
from tests.edition.reminders_fake import Both, Reminders  # noqa: E402
from tests.edition.test_browser_inbox import FOCUS, LINK, SETTLE, WithMore, _card, _gone, _look, open_inbox_fixture  # noqa: E402,F401
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold, browser_fixture  # noqa: E402,F401

SAID = "November changed after it was signed off."
MONTH = {"n": 1, "text": SAID, "lines": [{"month": "2026-11", "text": SAID, "changed": True}]}
WISH = {"wish": "WSH234", "asked_for": {"by": "ana", "words": ["Enter $42.50 at Shell and invoice Miller 3 hours"]}, "proposer": "Assistant, for ana"}


class All(WithMore):
    def _answer(self, method, path, query, body):
        status, said, *rest = super()._answer(method, path, query, body)
        due = [{"item": "941:2026:4", "title": "Form 941 for October to December", "date": "2027-02-01", "late": False}]
        if path == "/inbox" and query["group"] == "open":
            said["reminders"] = due
        if path == "/count":
            said["waiting"] += len(due)
        return status, said, *rest


class Everything(Both):
    def _with_the_card(self, route, path):
        path = path.removeprefix("/api/edition")
        self.inbox.more = {**self.reminders.card(), "month": MONTH}
        status, said, *_ = self.inbox._answer("GET", path, {"group": "done" if "group=done" in route.request.url else "open"}, None)
        route.fulfill(status=status, json=said)


@pytest.fixture
def full(open_inbox):
    def start(**more):
        inbox = All([
            item("WISHA2", "Expense: Shell, $42.50", "42.50", ["Fuel up $42.50"], **WISH),
            item("WISHC4", "Invoice: Miller & Sons, $450.00", "450.00", ["Miller & Sons owes you $450.00 more"], kind="invoice", steps=[step(1, "/api/invoices")], **WISH),
            item("CLAUD5", "Expense: Zeta, $9.00", "9.00", [], wish=None),
            item("WISHB3", "Expense: Costco, $18.00", "18.00", [], state="needs_you", reason="Nobody gave $18.00. Check it.", **WISH),
        ])  # fmt: skip
        page = open_inbox(Everything(inbox, Reminders()), **more)
        page.inbox = inbox
        return page

    return start


def test_all_of_it_stands_there_and_is_counted_once(full):
    page = full()
    assert page.locator("#ed-open h3").all_text_contents() == ["Ready (3)", "Needs you (1)", "Tax season", "Late customers", "Month end"]
    assert "3 customers are late" in page.text_content("[data-late]") and SAID in page.text_content("#ed-open")
    assert page.get_attribute(LINK, "aria-label") == "Inbox, 7 waiting" and page.get_attribute("#ed-open", "data-waiting") == "7"
    assert page.is_hidden("#ed-news"), "the page and the menu count alike"
    assert page.text_content("#ed-sum") == "Tick the ones you want to say yes to.", "what an AI prepared without a paper waits for a tick"


def test_a_yes_draws_the_list_again_beside_a_tax_date(full):
    """The link of a tax date has no ref: looking for the item that took this
    one's place stopped there, and the keyboard was lost."""
    page = full()
    on_question(page, lambda q: q.accept())
    _card(page, "WISHA2").get_by_role("button", name="Yes to").focus()
    page.keyboard.press("Enter")
    _gone(page, "WISHA2")
    assert page.evaluate(FOCUS) == "WISHC4" and page.get_attribute(LINK, "aria-label") == "Inbox, 6 waiting"
    # and a dialog that closes over a list that is old by now
    _look(page, "WISHB3")
    page.inbox.items = [i for i in page.inbox.items if i["ref"] != "WISHC4"]
    page.evaluate("EditionInbox._stale = true")
    page.keyboard.press("Escape")
    _gone(page, "WISHC4")
    assert page.evaluate(FOCUS) == "WISHB3"


def test_paused_is_said_for_all_of_it(full):
    page = full()
    page.check("#ed-pause")
    page.wait_for_selector("#ed-paused:not([hidden])")
    assert page.text_content("#ed-paused") == (
        "Automation is paused: no recurring invoice and no payment reminder is prepared or sent by itself, and no assistant can add anything. "
        "What is here already can still be decided."
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_on_a_phone_and_in_both_themes(full, theme):
    page = full(width=390)
    _theme(page, theme)
    page.evaluate(SETTLE)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert below_threshold({(theme, 'inbox'): page.evaluate(PAGE_SWEEP)}) == []
