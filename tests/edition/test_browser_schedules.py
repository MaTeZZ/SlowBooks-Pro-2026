"""The choice of a recurring invoice, on both lists of schedules, over the
contract's answers (inbox_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question, questions_answered  # noqa: E402
from tests.edition.inbox_fake import Inbox  # noqa: E402
from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401  (the fixture)

RECURRING = [
    {"id": n, "customer_id": 1, "customer_name": name, "frequency": "monthly", "next_due": due, "end_date": None,
     "is_active": True, "invoices_created": 4, "lines": []}
    for n, name, due in ((3, "Anders Cafe", "2026-12-31"), (4, "Tide House", "2027-01-15"))
]
ROW = {"frequency_label": "Monthly", "status": "active", "is_due": False, "last_entered_on": None, "end_date": None,
       "occurrences": None, "entered_count": 0, "party": None}
MEMORIZED = [
    {**ROW, "kind": "invoice", "id": 3, "name": "Anders Cafe", "next_date": "2026-12-31", "mode": "generate", "amount": "450.00"},
    {**ROW, "kind": "invoice", "id": 4, "name": "Tide House", "next_date": "2027-01-15", "mode": "generate", "amount": "1200.00"},
    # a bill of the same number: the two kinds count apart
    {**ROW, "kind": "bill", "id": 3, "name": "Rent", "next_date": "2027-01-01", "mode": "auto", "amount": "2100.00"},
]
AUTO = {"mode": "auto", "max_amount": "1200.00", "ends_on": "2027-06-30", "recipient": "ap@tide.test", "cc": None}


@pytest.fixture(name="open_page")
def open_page_fixture(browser):
    pages = []

    def start(at, fake, role=None, ready="[data-list-view] tbody tr"):
        page = _open(browser, 1280, 900, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.route("**/api/edition/**", fake.handle)
        page.route("**/api/recurring", lambda r: r.fulfill(json=RECURRING))
        page.route("**/api/recurring/3", lambda r: r.fulfill(json=RECURRING[0]))
        page.route("**/api/recurring/4", lambda r: r.fulfill(json=RECURRING[1]))
        page.route("**/api/memorized", lambda r: r.fulfill(json=MEMORIZED))
        page.route("**/api/customers/1", lambda r: r.fulfill(json={"id": 1, "name": "Anders Cafe", "email": "books@anders.test"}))
        if role:
            page.evaluate("role => App.setRole(role)", role)
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


def _schedule(page, n):
    return page.locator(f'button[data-schedule="{n}"]')


def _dialog(page, n):
    _schedule(page, n).click()
    page.wait_for_selector("#ed-schedule")
    return page.locator("#ed-schedule")


@pytest.mark.parametrize("at", ["#/recurring", "#/memorized"])
def test_each_schedule_shows_its_choice(open_page, at):
    fake = Inbox()
    fake.rules = {"4": {**AUTO, "sends_cc": "boss@tide.test", "suspended": "The customer's email address changed."}}
    page = open_page(at, fake)
    assert _schedule(page, 3).inner_text() == "Only when I press"
    assert _schedule(page, 4).inner_text() == "Create and send without asking"
    assert "Change this for Tide House" in _schedule(page, 4).get_attribute("aria-label")
    assert "Stopped: it asks you for now" in page.locator("tr", has=_schedule(page, 4)).inner_text()
    # still there when the list draws its rows again
    page.click("th button >> nth=0")
    assert _schedule(page, 3).is_visible()
    if at == "#/memorized":
        assert _schedule(page, 3).count() == 1, "the memorized bill of the same number keeps its own mode"
        assert "Auto-enter" in page.locator('tr[data-kind="bill"]').inner_text()
        assert "follows that choice instead" in page.text_content("#page-content .hint-pop-body")


def test_prepare_and_ask_me(open_page):
    fake = Inbox()
    page = open_page("#/recurring", fake)
    dialog = _dialog(page, 3)
    assert "Next on Dec 31, 2026, $450.00." in dialog.inner_text()
    assert page.is_hidden("#ed-auto")
    dialog.get_by_label("Prepare and ask me").check()
    dialog.get_by_role("button", name="Save").click()
    page.wait_for_function("() => document.querySelector('button[data-schedule=\"3\"]').innerText === 'Prepare and ask me'")
    assert fake.calls == [("PUT", "/schedules/3", {"mode": "ask", "recipient": None, "cc": None})]
    page.wait_for_function("() => document.activeElement.dataset.schedule === '3'")


def test_the_typed_addresses_are_shown_and_kept_when_it_asks_first(open_page):
    fake = Inbox()
    fake.rules = {"4": {**AUTO, "recipient": "accounts@tide.test", "cc": "", "sends_cc": "", "own_to": "ap@tide.test", "own_cc": "boss@tide.test"}}
    page = open_page("#/recurring", fake)
    dialog = _dialog(page, 4)
    dialog.get_by_label("Prepare and ask me").check()
    assert page.is_hidden("#ed-auto") and page.input_value("#ed-auto-to") == "accounts@tide.test"
    assert "Not the customer's own address, which is ap@tide.test." in dialog.inner_text() and "Nobody gets a copy." in dialog.inner_text()
    dialog.get_by_label("Only when I press").check()
    assert page.is_hidden("#ed-where")
    dialog.get_by_label("Prepare and ask me").check()
    dialog.get_by_role("button", name="Save").click()
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert fake.calls == [("PUT", "/schedules/4", {"mode": "ask", "recipient": "accounts@tide.test", "cc": ""})]
    fake.rules["4"].update(sends_cc="", own_to="ap@tide.test", own_cc="boss@tide.test")
    page.evaluate("() => App.navigate(location.hash)")
    page.wait_for_function("() => EditionSchedules._rule(4).own_to === 'ap@tide.test'")
    _dialog(page, 4)
    page.fill("#ed-auto-to", "")  # emptied: the customer's own again
    assert page.inner_text("#ed-own-to").startswith("The customer's own address.")
    page.click("#ed-schedule [type=submit]")
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert fake.calls[-1][2]["recipient"] is None


def test_without_asking_needs_a_maximum_an_end_an_address_and_the_password(open_page):
    fake = Inbox()
    page = open_page("#/memorized", fake)
    dialog = _dialog(page, 3)
    dialog.get_by_label("Create and send without asking").check()
    assert page.input_value("#ed-auto-to") == "books@anders.test"
    assert page.input_value("#ed-auto-max") == "450.00"
    assert page.input_value("#ed-auto-until") > "2026-12-31"
    save = dialog.get_by_role("button", name="Save")
    for needed in ("to", "max", "until", "password"):
        assert page.evaluate("n => document.getElementById(`ed-auto-${n}`).required", needed), needed
    save.click()
    assert fake.calls == [], "nothing is sent without the password"
    page.fill("#ed-auto-until", "2027-06-30")
    page.fill("#ed-auto-password", "wrong")
    save.click()
    page.wait_for_function("() => document.getElementById('ed-error').textContent === 'That is not your password.'")
    page.fill("#ed-auto-password", "right-pass")
    save.click()
    page.wait_for_function("() => document.querySelector('button[data-schedule=\"3\"]').innerText.startsWith('Create and send')")
    assert fake.calls[-1] == ("PUT", "/schedules/3", {
        "mode": "auto", "max_amount": "450.00", "ends_on": "2027-06-30", "recipient": None, "cc": None, "password": "right-pass"})


def test_the_addresses_are_the_customers_own_until_others_are_typed(open_page):
    fake = Inbox()
    fake.rules = {"4": {**AUTO, "recipient": None, "sends_to": "ap@tide.test", "sends_cc": "boss@tide.test, cfo@tide.test",
                        "own_to": "ap@tide.test", "own_cc": "boss@tide.test, cfo@tide.test"}}
    page = open_page("#/recurring", fake)

    def saved():
        page.fill("#ed-auto-password", "right-pass")
        page.click("#ed-schedule [type=submit]")
        page.wait_for_selector("#modal-overlay.hidden", state="attached")
        body = fake.calls[-1][2]
        return body["recipient"], body["cc"]

    def put(to, cc):
        fake.rules["4"].update(sends_to="ap@tide.test", sends_cc="boss@tide.test, cfo@tide.test", own_to="ap@tide.test", own_cc="boss@tide.test, cfo@tide.test")
        fake.rules["4"].update(recipient=None, cc=None)
        page.evaluate("() => App.navigate(location.hash)")
        page.wait_for_function("() => EditionSchedules._rule(4).own_to === 'ap@tide.test'")
        _dialog(page, 4)
        assert page.inner_text("#ed-own-to").startswith("The customer's own address.")
        assert page.inner_text("#ed-own-cc").startswith("The customer's contacts who get invoices.")
        page.fill("#ed-auto-to", to)
        page.fill("#ed-auto-cc", cc)

    put("ap@tide.test", "CFO@tide.test; boss@tide.test")
    assert saved() == (None, None), "left as they were"
    put("other@tide.test", "")
    assert page.inner_text("#ed-own-to") == "Not the customer's own address, which is ap@tide.test."
    assert page.inner_text("#ed-own-cc") == "Nobody gets a copy. The customer's contacts who get invoices are boss@tide.test, cfo@tide.test."
    assert saved() == ("other@tide.test", ""), "emptied is nobody"
    put("boss@tide.test", "cfo@tide.test")
    assert saved() == ("boss@tide.test", None), "a contact who gets the invoice itself gets no copy"
    put("ap@tide.test", "x@tide.test")
    assert "Not the customer's contacts who get invoices, who are boss@tide.test" in page.inner_text("#ed-own-cc")
    assert saved() == (None, "x@tide.test")


def test_what_the_server_says_is_shown(open_page):
    fake = Inbox()
    fake.rules = {"3": {"mode": "ask", "suspended": "PraxeumBooks does nothing by itself on this server.", "off": True},
                  "4": {**AUTO, "suspended": None, "note": "The mail server refused a copy to: gone@tide.test."}}
    page = open_page("#/recurring", fake)
    assert "Stopped: nothing happens by itself now" in page.locator("tr", has=_schedule(page, 3)).inner_text()
    assert "refused a copy to: gone@tide.test" in page.locator("tr", has=_schedule(page, 4)).inner_text()
    dialog = _dialog(page, 3)
    assert "PraxeumBooks does nothing by itself on this server." in dialog.inner_text() and "asks you for now" not in dialog.inner_text()


def test_a_stopped_schedule_says_why_and_keeps_its_limits(open_page):
    fake = Inbox()
    fake.rules = {"4": {**AUTO, "sends_cc": "boss@tide.test", "suspended": "The customer's email address changed."}}
    page = open_page("#/recurring", fake)
    dialog = _dialog(page, 4)
    assert "The customer's email address changed." in dialog.inner_text()
    assert [page.input_value(f"#ed-auto-{n}") for n in ("to", "cc", "max", "until", "password")] == ["ap@tide.test", "boss@tide.test", "1200.00", "2027-06-30", ""]


def test_skip_this_one(open_page):
    fake = Inbox()
    page = open_page("#/recurring", fake)
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.accept() if len(asked) > 1 else d.dismiss()))
    skip = _dialog(page, 3).get_by_role("button", name="Skip this one")
    skip.click()
    questions_answered(page)
    assert fake.calls == []
    skip.click()
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert fake.calls == [("POST", "/schedules/3/skip", {"occurrence": "2026-12-31"})]
    assert "goes on to its next date" in asked[0]


def test_a_role_that_only_looks_reads_the_choice(open_page):
    fake = Inbox()
    fake.rules = {"3": {"mode": "ask"}}
    page = open_page("#/recurring", fake, role="readonly")
    assert page.locator("[data-schedule]").count() == 0
    assert "Prepare and ask me" in page.inner_text('tr[data-id="3"]')


@pytest.mark.parametrize("at, words", [("#/recurring", "Anders Cafe"), ("#/memorized", "Generated")])
def test_the_lists_stay_upstreams_when_the_server_does_not_say(open_page, at, words):
    fake = Inbox()
    fake.handle = lambda route: route.fulfill(status=404, json={"detail": "Not Found"})
    page = open_page(at, fake)
    assert page.locator("[data-schedule]").count() == 0
    assert words in page.inner_text("#page-content")
