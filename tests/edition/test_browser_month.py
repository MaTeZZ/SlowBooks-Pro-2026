"""Month end in a real browser: over the answers of month_fake, and once over
the real app."""

import re
from datetime import datetime

import pytest

pytest.importorskip("playwright.sync_api")

from app.edition import month as m  # noqa: E402
from tests.edition.inbox_fake import Inbox  # noqa: E402
from tests.edition.month_books import TODAY, Shop  # noqa: E402
from tests.edition.month_fake import Month  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE  # noqa: E402
from tests.test_browser_ui import ORIGIN, _open, new_page  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _served_by, _theme, below_threshold, browser_fixture  # noqa: E402,F401

LINK = '#sidebar .nav-link[data-page="month-end"]'
FOCUS = "() => document.activeElement.getAttribute('aria-label') || document.activeElement.textContent.trim()"
NOON = datetime(2026, 12, 9, 12)


@pytest.fixture(name="show")
def show_fixture(browser):
    pages = []

    def start(month=None, at="#/month-end", width=1280, role=None, inbox=None, ready="#mo-check a", theme=None):
        page = _open(browser, width, 900, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.clock.set_fixed_time(NOON)
        page.route("**/api/edition/**", (inbox or Inbox([])).handle)
        page.route("**/api/edition/month/**", (month or Month()).handle)
        if role:
            page.evaluate("role => App.setRole(role)", role)
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


def press(page, name, within="#mo"):
    page.locator(within).get_by_role("button", name=re.compile(f"^{re.escape(name)}")).first.click()
    page.evaluate(SETTLE)


def words(page, where):
    return " ".join(page.locator(where).inner_text().split())


# -- the page ------------------------------------------------------------------


def test_the_entry_is_after_reports_and_opens_on_the_last_month_that_is_over(show):
    page = show()
    assert page.evaluate(f"() => document.querySelector('{LINK}').closest('li').previousElementSibling.querySelector('[data-page]').dataset.page") == "reports"
    assert "active" in page.get_attribute(LINK, "class")
    assert page.evaluate("FastRack.byId('edition_month').target") == "#/month-end"
    assert page.input_value("#mo-month") == "2026-11"
    for day, month in (("2026-01-31", "2025-12"), ("2026-12-01", "2026-11"), ("2026-03-31", "2026-02")):
        assert page.evaluate("d => EditionMonth.last(new Date(d + 'T12:00:00'))", day) == month
    page.select_option("#mo-month", "2026-12")
    page.wait_for_function("() => location.hash === '#/month-end?month=2026-12'")


def test_four_quiet_blocks(show):
    page = show()
    assert words(page, "#mo-look").startswith("November 2026 Print You earned $12,300.00 and spent $9,850.00. $2,450.00 is left, $550.00 more than in October. Customers owed you $5,400.00. Counted by")
    assert page.get_attribute("#mo-look p a", "href") == "#/reports/profit-loss?start_date=2026-11-01&end_date=2026-11-30"
    assert page.locator("#mo-left > .ed-cards").first.locator("li").count() == 3
    assert page.get_attribute('[data-key="bank:3"] a', "href") == "#/banking/3"
    assert "You owed the state $412.00 on November 30." in words(page, "#mo-left .mo-info")
    # what was skipped is said, and nobody reads that everything agrees
    assert words(page, "#mo-check") == "No difference was found. 11 of 21 checks cannot look back to November 30: they were made for today. Books Check"
    assert page.get_attribute("#mo-check a", "href") == "#/reports/books-check?as_of_date=2026-11-30"
    assert "Nothing to Elm <b>Street</b> this month." in words(page, "#mo-odd")  # a payee's name is text
    assert page.locator("#mo-odd > .ed-cards").nth(1).locator("li").count() == 5 and "Show 2 more" in words(page, "#mo-odd")
    assert "3 things are left. Why do you sign off anyway?" in words(page, "#mo-sign").replace("3 THINGS ARE LEFT. WHY DO YOU SIGN OFF ANYWAY?", "3 things are left. Why do you sign off anyway?")
    press(page, "Go: Receipts")
    assert page.evaluate(FOCUS) == "Without a receipt"


def test_books_that_do_not_agree_and_a_check_that_could_not_be_made(show):
    month = Month()
    month.check = {"ok": False, "differences": 1, "not_checked": 0, "sentence": "1 check found a difference: Bills (November 30)."}
    assert words(show(month), "#mo-check") == "Your books do not agree with themselves. 1 check found a difference: Bills (November 30). Books Check"
    month.refuses["books-check"] = (500, "It took too long.")
    month.refuses["papers"] = (500, "No papers today.")
    page = show(month, ready="#mo-h-papers")
    page.wait_for_function("() => document.querySelector('#mo-check').textContent.includes('could not')")
    assert words(page, "#mo-check") == "We could not look whether the books agree with themselves. It took too long."
    assert "No papers today." in words(page, "#mo-odd") and "Shell: $420.00." in words(page, "#mo-odd")


def test_nothing_left(show):
    month = Month()
    month.items = [i for i in month.items if i["state"] != "left"]
    month.rows, month.papers = [], []
    page = show(month)
    assert "Nothing is left to do for November." in words(page, "#mo-left")
    assert "We saw nothing unusual." in words(page, "#mo-odd") and "Every payment and bill has one." in words(page, "#mo-odd")
    press(page, "Sign off November")  # no word is asked for
    assert month.calls == [("sign", {"seen": "s" * 64, "note": None})]
    month.items = []
    assert "We found nothing to do for November." in words(show(month), "#mo-left")


# -- saying that it is fine ----------------------------------------------------


def test_fine_as_it_is_and_not_after_all(show):
    month = Month()
    page = show(month)
    press(page, "Fine as it is: Bills to pay")
    assert page.evaluate("() => document.activeElement.id") == "mo-note" and not page.is_visible("#mo-within")
    press(page, "Cancel")
    assert page.evaluate(FOCUS) == "Fine as it is: Bills to pay" and month.calls == []
    press(page, "Fine as it is: Bills to pay")
    page.fill("#mo-note", "They sent a new <i>one</i>")
    page.keyboard.press("Enter")
    page.wait_for_selector('#mo-left details [data-key="bills_due"]', state="attached")
    assert month.calls == [("marks", {"item": "bills_due", "state": "fine", "note": "They sent a new <i>one</i>", "always": False, "seen": "310.00"})]
    page.click("#mo-left details summary")
    assert "Fine as it is, said anna, Dec 9: “They sent a new <i>one</i>”" in words(page, "#mo-left details[open]")
    press(page, "Not fine after all: Bills to pay")
    assert month.calls[-1] == ("marks", {"item": "bills_due", "state": None, "always": False})


def test_a_bank_whose_statements_end_within_the_month(show):
    month = Month()
    page = show(month)
    press(page, "Fine as it is: Checking")
    page.check("#mo-within")
    press(page, "Fine as it is", ".mo-why")
    assert month.calls == [("marks", {"item": "bank:3", "state": "fine", "note": None, "always": True})]
    page.click("#mo-left details summary")
    press(page, "Not enough any more: Checking")
    assert month.calls[-1] == ("marks", {"item": "bank:3", "state": None, "always": True})


def test_one_press_and_the_way_back(show):
    month = Month()
    page = show(month)
    press(page, "This is right: Shell", "#mo-odd")
    assert month.calls == [("marks", {"item": "amount:expense:12", "state": "fine", "seen": "420.00"})]
    assert page.locator('[data-key="amount:expense:12"]').count() == 0
    assert "That is over" in page.evaluate(FOCUS) or "This is right" in page.evaluate(FOCUS)  # the keyboard is at the row beside it
    page.locator("#toast-container").get_by_role("button", name="Undo").click()
    page.wait_for_selector('[data-key="amount:expense:12"]')
    assert month.calls[-1] == ("marks", {"item": "amount:expense:12", "state": None})
    press(page, "That is over", "#mo-odd")
    assert month.calls[-1] == ("marks", {"item": "gone:" + "a" * 16, "state": "gone", "always": True, "note": "Elm <b>Street</b>"})
    press(page, "Never for this payee: Shell", "#mo-odd")
    assert month.calls[-1] == ("marks", {"item": "payee:" + "b" * 16, "state": "none", "always": True, "note": "Shell"})
    assert page.locator('#mo-odd [data-key^="expense:"]').count() == 3
    page.click("#mo-odd summary >> text=No receipt needed for")
    press(page, "Ask again: Shell", "#mo-odd")
    assert month.calls[-1] == ("marks", {"item": "payee:" + "b" * 16, "state": None, "always": True})


def test_the_amount_receipts_are_asked_from(show):
    month = Month()
    page = show(month)
    press(page, "Change", "#mo-from")
    page.fill("#mo-limit", "")
    press(page, "Save", "#mo-from")
    assert month.calls == []
    page.fill("#mo-limit", "20")
    press(page, "Save", "#mo-from")
    assert month.calls == [("settings", {"receipt_from": "20"})]
    page.wait_for_function("() => document.querySelector('#mo-from').textContent.includes('$20.00')")


# -- the sign-off --------------------------------------------------------------


def test_signing_off(show):
    month = Month()
    page = show(month)
    press(page, "Sign off November")
    assert month.calls == []  # something is left: the browser asks for the reason
    page.fill("#mo-sign-note", "The bank is late")
    press(page, "Sign off November")
    page.wait_for_selector("#mo-sign .tx-ok")
    assert month.calls == [("sign", {"seen": "s" * 64, "note": "The bank is late"})]
    said = words(page, "#mo-sign")
    assert "Signed off by anna on Dec 9." in said and "anna wrote: “The bank is late”" in said and "Left open then: Checking, Bills to pay, Receipts." in said
    links = page.eval_on_selector_all("#mo-sign a", "els => els.map(a => a.getAttribute('href'))")
    assert links == ["#/reports/accountants-package?start_date=2026-11-01&end_date=2026-11-30", "#/settings"]
    page.click("#mo-sign >> text=Go")
    assert page.evaluate("() => sessionStorage.getItem('settings_focus')") in ("settings-closing-date", None)


def test_something_changed_since_the_page_was_opened(show):
    month = Month()
    page = show(month)
    page.fill("#mo-sign-note", "The bank is late")
    month.refuses["sign"] = (409, "Something has changed since you opened this page. Look at it again, then sign off.")
    month.signoff["seen"] = "t" * 64
    press(page, "Sign off November")
    page.wait_for_selector("#toast-container .toast-error")
    assert "Something has changed" in words(page, "#toast-container") and page.input_value("#mo-sign-note") == "The bank is late"
    month.refuses.clear()
    press(page, "Sign off November")
    assert month.calls[-1] == ("sign", {"seen": "t" * 64, "note": "The bank is late"})


def changed_month():
    month = Month()
    month.signoff |= {"state": "changed", "by": "anna", "at": "2026-12-09T12:00:00+00:00", "sentence": "Signed off by anna on Dec 9. Not valid any more: Rent was $1,800.00 and is $2,000.00. ben changed an expense of Nov 14 on Dec 12.",
                      "changed": {"accounts": [{"name": "Rent", "before": "1800.00", "now": "2000.00"}, {"name": "Payroll", "before": None, "now": None}],
                                  "entries": [{"when": "2026-12-12", "who": "ben", "text": "ben changed an expense of Nov 14 on Dec 12.", "hash": "#/expenses/7"}, {"when": None, "who": "ben", "text": "ben changed payroll.", "hash": None}], "sentence": ""}}  # fmt: skip
    return month


def test_a_sign_off_that_is_not_valid_any_more(show):
    """Said at the top as well, and never in the words of a valid one."""
    page = show(changed_month())
    assert words(page, "#mo-top") == "November changed after it was signed off. See what changed"
    assert page.locator("#mo-sign .tx-ok").count() == 0 and "Not valid any more: Rent was $1,800.00 and is $2,000.00." in words(page, "#mo-sign")
    assert "Give your accountant" not in words(page, "#mo-sign")
    press(page, "See what changed", "#mo-top")
    assert "Rent: $1,800.00, now $2,000.00 Payroll changed" in words(page, "#mo-changed")
    assert page.get_attribute("#mo-changed a", "href") == "#/expenses/7"
    page.fill("#mo-sign-note", "Seen")
    press(page, "Sign off again")
    page.wait_for_selector("#mo-sign .tx-ok")
    assert words(page, "#mo-top") == ""


def test_who_only_reads_and_a_month_that_still_runs(show):
    for role in ("readonly", "accountant"):
        month = Month()
        month.signoff["may"] = False
        page = show(month, role=role)
        assert "An administrator or a bookkeeper signs off a month." in words(page, "#mo-sign")
        buttons = [b for b in page.eval_on_selector_all("#mo button", "els => els.filter(b => b.offsetParent).map(b => b.textContent.trim())")]
        assert set(buttons) == {"Print", "Go"}, role
        assert page.is_visible(LINK)
    month = Month()
    month.over = month.signoff["may"] = False
    assert "November is not over yet. You can sign it off when it is." in words(show(month), "#mo-sign")
    month = Month()
    page = show(month, role="bookkeeper")
    page.fill("#mo-sign-note", "x")
    press(page, "Sign off November")
    page.wait_for_selector("#mo-sign .tx-ok")
    assert "Lock the month" not in words(page, "#mo-sign")  # the closing date is an administrator's


# -- the Inbox -----------------------------------------------------------------


class WithMore(Inbox):
    more = {"n": 0, "text": "November is over. See what is left.", "lines": [{"month": "2026-11", "text": "November is over. See what is left.", "changed": False}]}

    def handle(self, route):
        if "/edition/inbox" in route.request.url:
            return route.fulfill(json={"items": [], "documents": [], "reminders": [], "more": {"month": self.more}, "paused": False, "batch_most": 25, "batch_total": "0", "next": None})
        return super().handle(route)


def test_the_line_in_the_inbox_and_not_for_me(show):
    month, inbox = Month(), WithMore([])
    page = show(month, at="#/inbox", inbox=inbox, ready="#ed-h-month")
    assert "November is over. See what is left." in words(page, "#ed-open") and page.get_attribute("#ed-open", "data-waiting") == "0"
    assert page.get_attribute("[data-month] a", "href") == "#/month-end?month=2026-11"
    press(page, "Not for me", "#ed-open")
    assert month.calls == [("settings", {"line": False})]
    page.evaluate("() => App.navigate('#/month-end')")
    page.wait_for_selector("#mo-line button")
    press(page, "Remind me again")
    page.wait_for_function("() => !document.querySelector('#mo-line button')")
    assert month.calls[-1] == ("settings", {"line": True})


def test_a_changed_month_cannot_be_waved_away(show):
    inbox = WithMore([])
    inbox.more = {"n": 1, "text": "x", "lines": [{"month": "2026-10", "text": "October changed after it was signed off.", "changed": True}]}
    page = show(at="#/inbox", inbox=inbox, ready="#ed-h-month")
    assert words(page, "[data-month]") == "October changed after it was signed off. Open" and page.get_attribute("#ed-open", "data-waiting") == "1"


# -- how it looks --------------------------------------------------------------


def test_on_paper_the_first_block_alone_on_half_a_page(show):
    page = show()
    page.emulate_media(media="print")
    seen = "() => [...document.querySelectorAll('#app *')].filter(e => e.offsetParent && e.children.length === 0 && e.textContent.trim() && !e.closest('#mo-look')).map(e => e.textContent.trim())"
    assert page.evaluate(seen) == []
    assert page.is_visible("#mo-look p") and not page.is_visible("#mo-look button")
    assert page.evaluate("() => document.querySelector('#mo-look').getBoundingClientRect().height") < 500
    page.evaluate("() => document.documentElement.setAttribute('data-theme', 'dark')")
    colors = "() => { const s = getComputedStyle(document.querySelector('#mo-look p')); return [s.color, getComputedStyle(document.querySelector('#mo-look')).backgroundColor]; }"
    assert page.evaluate(colors) == ["rgb(0, 0, 0)", "rgb(255, 255, 255)"]
    page.emulate_media(media="screen")
    page.evaluate("() => App.navigate('#/reports')")
    page.wait_for_selector("#page-content h2 >> text=Report")
    assert not page.evaluate("() => document.body.classList.contains('prints-month')")  # other pages print as they did


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_contrast_of_every_block(show, theme):
    month = changed_month()
    month.items[1].update(state="fine", by="anna", at="2026-12-09T12:00:00+00:00", note="x")
    month.never = [{"key": "payee:" + "c" * 16, "name": "Zeta"}]
    page = show(month)
    _theme(page, theme)
    page.evaluate("() => document.querySelectorAll('#mo details').forEach(d => { d.open = true; })")
    press(page, "Fine as it is: Checking")
    page.evaluate(SETTLE)
    assert below_threshold({(theme, "month end"): page.evaluate(PAGE_SWEEP)}) == []


@pytest.mark.parametrize("zoom", ["1", "1.5"])
def test_nothing_is_off_the_edge_of_a_phone(show, zoom):
    page = show(changed_month(), width=390)
    page.evaluate("z => { document.documentElement.style.setProperty('--ui-scale', z); }", zoom)
    page.evaluate("() => document.querySelectorAll('#mo details').forEach(d => { d.open = true; })")
    off = "() => { const w = document.querySelector('#content').clientWidth; return [...document.querySelectorAll('#mo a, #mo button, #mo select, #mo input, #mo textarea')].filter(e => e.offsetParent && e.getBoundingClientRect().right > document.querySelector('#content').getBoundingClientRect().left + w + 1).map(e => e.outerHTML.slice(0, 80)); }"
    assert page.evaluate(off) == []


# -- the real app --------------------------------------------------------------


def test_a_month_from_the_page_to_the_sign_off_and_its_end(client, seed_accounts, db_session, monkeypatch, browser):
    monkeypatch.setattr(m, "today", lambda: TODAY)
    shop = Shop(client, db_session).start("2026-10-01")
    shop.expense("Shell", "2026-11-09", 100, shop.fuel)
    page, errors = new_page(browser, viewport={"width": 1280, "height": 900}), []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", _served_by(client, [], {}))
    page.clock.set_fixed_time(NOON)
    page.goto(f"{ORIGIN}/#/month-end")
    page.wait_for_selector("#mo-check a", timeout=60000)
    if page.is_visible("#splash-dismiss"):
        page.click("#splash-dismiss")
    assert "You earned $0.00 and spent $100.00. That is $100.00 more than you earned." in words(page, "#mo-look")
    press(page, "None needed: Shell", "#mo-odd")
    page.wait_for_function("() => document.querySelector('#mo-odd').textContent.includes('Every payment and bill has one')")
    press(page, "Fine as it is: Checking")
    press(page, "Fine as it is", ".mo-why")
    page.wait_for_function("() => document.querySelector('#mo-left').textContent.includes('Nothing is left to do for November.')")
    press(page, "Sign off November")
    page.wait_for_selector("#mo-sign .tx-ok")
    assert shop.signed()["state"] == "signed"
    shop.expense("Shell", "2026-11-19", 20, shop.fuel)
    page.evaluate("() => App.navigate('#/inbox')")
    page.wait_for_selector("#ed-h-month")
    page.click("[data-month] .btn-primary")
    page.wait_for_selector("#mo-top p")
    assert "Fuel was $100.00 and is $120.00." in words(page, "#mo-sign")
    assert errors == []
    page.close()
