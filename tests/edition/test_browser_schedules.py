"""The choice of a recurring invoice, on both lists of schedules, over the
contract's answers (inbox_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question, questions_answered  # noqa: E402
from tests.edition.inbox_fake import Inbox  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE, WithMore, open_inbox_fixture  # noqa: E402,F401  (the fixture)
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
    assert "At most 50 invoices a day go out by themselves, all schedules together. The others wait in your Inbox." in dialog.inner_text()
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


# -- what the Inbox says of them -----------------------------------------------

DUE = {"n": 1, "count": 7, "rows": [
    {"kind": "invoice", "id": 3, "name": "Helm & <b>Co</b>", "amount": "100.00", "date": "2026-06-09", "why": None},
    {"kind": "bill", "id": 3, "name": "Rent", "amount": "1800.00", "date": "2026-06-10", "why": "The books are closed through June 30."},
    *({"kind": "bill", "id": n, "name": f"Bill {n}", "amount": "5.00", "date": "2026-06-11", "why": None} for n in range(4, 9)),
]}  # fmt: skip
WENT = {"n": 0, "count": 3, "amount": "4500.00", "rows": [
    {"id": n, "number": str(1000 + n), "customer": who, "amount": "1500.00", "at": "2026-12-28T09:00:00+00:00", "to": f"ap{n}@acme.test"} for n, who in ((1, "Quarry"), (2, "<i>Oxford</i>"), (3, "Helm"))
]}  # fmt: skip


def test_what_is_due_and_what_went_out_stand_in_the_inbox(open_inbox):  # noqa: F811
    inbox = WithMore([])
    inbox.more = {"due": DUE, "went_out": WENT}
    page = open_inbox(inbox, width=390, height=800)
    card = page.locator("[data-due]")
    assert card.locator(".ed-title").inner_text() == (
        "Due and waiting for you: Helm & <b>Co</b>, $100.00 (Jun 9, 2026); Rent, $1,800.00 (Jun 10, 2026); Bill 4, $5.00 (Jun 11, 2026); Bill 5, $5.00 (Jun 11, 2026); Bill 6, $5.00 (Jun 11, 2026); and 2 more")
    assert "Rent could not be entered: The books are closed through June 30." in card.inner_text()
    assert page.get_attribute("#ed-open", "data-waiting") == "1", "what went out counts for nothing"
    assert "Nothing is waiting" not in page.inner_text("#ed-open")
    assert page.inner_text("#ed-went-out").startswith("Went out by themselves this week: 3 invoices, $4,500.00.")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="Show them").click()
    page.wait_for_selector("#modal .ed-title")
    assert page.locator("#modal .ed-title").all_inner_texts()[1] == "Invoice 1002: <i>Oxford</i>, $1,500.00"
    assert page.get_attribute("#modal .ed-title", "href") == "#/invoices/1" and "Emailed to ap1@acme.test" in page.inner_text("#modal")
    page.keyboard.press("Escape")
    inbox.more = {"went_out": {**WENT, "count": 1, "amount": "1500.00", "rows": WENT["rows"][:1]}}
    page.evaluate("() => App.navigate(location.hash)")
    page.wait_for_function("() => document.querySelector('#ed-went-out').textContent.includes('Went out by itself this week: 1 invoice,')")
    assert "Nothing is waiting for you." in page.inner_text("#ed-open")


def test_the_rent_that_is_there_already(open_inbox):  # noqa: F811
    """One press says it is the same one, and the line is gone."""
    class Books(WithMore):  # noqa: E306
        def _answer(self, method, path, query, body):
            if path == "/schedules/memorized/9/same":
                assert (method, body) == ("POST", {"occurrence": "2026-11-01"})
                self.more = {}
                return 200, {"next_date": "2026-12-01"}
            return super()._answer(method, path, query, body)

    inbox, why = Books([]), 'Oakview Realty has bill INV-11 for $2,000.00, dated Oct 15, 2026, already. If that is the same one, press "It is the same one" in your Inbox, and the next one goes on. If you want both, press Enter now.'
    inbox.more = {"due": {"n": 1, "count": 1, "rows": [{"kind": "bill", "id": 9, "name": "Rent", "amount": "2000.00", "date": "2026-11-01", "why": why, "same": True}]}}
    page = open_inbox(inbox, width=390, height=800)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("button", name="It is the same one").click()
    page.wait_for_function("() => document.body.innerText.includes('Your books have the one of Nov 1, 2026 already?')")
    page.keyboard.press("Enter")
    page.wait_for_selector("[data-due]", state="detached")
    assert "The next one is Dec 1, 2026" in page.inner_text("body")


def test_a_reason_is_said_once(open_inbox):  # noqa: F811
    from tests.edition.inbox_fake import item

    why = "Your sales tax rate is 9.5% now. This schedule still bills 8%."
    page = open_inbox(Inbox([
        item("TAXAA2", "Recurring invoice: Miller, $108.00", "108.00", [], origin="schedule", state="needs_you", tier="single", reason=why, note=why),
        item("TAXBB3", "Recurring invoice: Swift, $108.00", "108.00", [], origin="schedule", state="needs_you", tier="single", reason="Look at this.", note=why),
    ]))  # fmt: skip
    assert [page.inner_text(f'[data-ref="{ref}"]').count(why) for ref in ("TAXAA2", "TAXBB3")] == [1, 1]
    page.evaluate("() => App.navigate('#/inbox/TAXAA2')")
    page.wait_for_selector("#ed-item")
    assert page.inner_text("#ed-item").count(why) == 1


# -- typed on the invoice form as well -----------------------------------------


def test_the_invoice_form_asks_before_it_bills_what_a_schedule_bills(open_page):
    fake, posted, asked = Inbox(), [], []
    page = open_page("#/recurring", fake)

    def saved(route):
        if route.request.method != "POST":
            return route.fallback()
        posted.append(route.request.post_data_json)
        return route.fulfill(status=201, json={"id": 9, "invoice_number": "1009"})

    page.route("**/api/invoices", saved)
    on_question(page, lambda q: (asked.append(q.message), q.dismiss() if len(asked) == 1 else q.accept()))
    page.evaluate("() => InvoicesPage.showForm()")
    page.wait_for_selector("#invoice-form")
    page.evaluate("""() => {
        const form = document.getElementById('invoice-form');
        form.customer_id.innerHTML = '<option value="1" selected>Miller</option>';
        InvoicesPage._customers = [{ id: 1, name: 'Miller' }];
        const row = document.querySelector('#inv-lines tr');
        row.querySelector('.line-qty').value = '1';
        row.querySelector('.line-rate').value = '500';
        form.tax_rate.value = '0';
        InvoicesPage.recalc();
    }""")
    page.route("**/api/edition/schedules/same**", fake.handle)
    fake.same = "Miller has a recurring invoice of $500.00, next on Jan 31, 2027. Do you want both?"
    send = "() => document.getElementById('invoice-form').requestSubmit()"
    page.evaluate(send)
    for _ in range(200):  # the server is asked first
        if asked:
            break
        page.wait_for_timeout(50)
    questions_answered(page)
    assert asked == [fake.same + " Press OK to make this one too."] and posted == [], "Cancel goes back to the form"
    assert fake.asked_about == [{"customer_id": "1", "amount": "500.00"}]
    page.evaluate(send)
    page.wait_for_function("() => !document.getElementById('invoice-form') || document.querySelector('#modal-overlay.hidden')")
    assert len(posted) == 1 and len(asked) == 2
    # a server that does not answer, and an invoice that is only changed, are not held up
    assert page.evaluate("async () => InvoicesPage.creditLimitOk({ id: 1, name: 'Miller' }, 500, 9)") is True and len(asked) == 2
    page.route("**/api/edition/schedules/same**", lambda r: r.fulfill(status=500, json={"detail": "no"}))
    assert page.evaluate("async () => InvoicesPage.creditLimitOk({ id: 1, name: 'Miller' }, 500, null)") is True and len(asked) == 2


def test_duplicate_asks_before_it_bills_what_a_schedule_bills(open_page):
    """The quickest way to bill last month's customer again."""
    fake, copied, asked = Inbox(), [], []
    page = open_page("#/recurring", fake)
    page.route("**/api/invoices/7", lambda r: r.fulfill(json={"id": 7, "customer_id": 1, "invoice_number": "1001", "total": "500.00", "is_sales_receipt": False}))
    page.route("**/api/invoices/8", lambda r: r.fulfill(json={"id": 8, "customer_id": 1, "invoice_number": "S-1", "total": "500.00", "is_sales_receipt": True}))
    page.route("**/api/invoices/*/duplicate", lambda r: (copied.append(r.request.url), r.fulfill(json={"id": 9, "invoice_number": "1002", "is_sales_receipt": False})))
    fake.same = "Miller has a recurring invoice of $500.00, next on Jan 31, 2027. Do you want both?"
    on_question(page, lambda q: (asked.append(q.message), q.dismiss() if len(asked) == 1 else q.accept()))
    page.evaluate("async () => { await InvoicesPage.duplicate(7); }")
    questions_answered(page)
    assert asked == [fake.same + " Press OK to make this one too."] and copied == []
    page.evaluate("async () => { await InvoicesPage.duplicate(7); }")
    questions_answered(page)
    assert len(asked) == 2 and len(copied) == 1
    page.evaluate("async () => { await InvoicesPage.duplicate(8); }")
    assert len(asked) == 2 and len(copied) == 2, "a receipt is no bill"


def test_a_second_schedule_of_the_customer_is_said_when_it_gets_a_choice(open_page):
    fake, asked = Inbox(), []
    page = open_page("#/recurring", fake)
    fake.same = "Anders Cafe has a recurring invoice of $450.00, next on Jan 31, 2027. Do you want both?"
    on_question(page, lambda q: (asked.append(q.message), q.dismiss() if len(asked) == 1 else q.accept()))
    dialog = _dialog(page, 3)
    dialog.get_by_label("Prepare and ask me").check()
    dialog.get_by_role("button", name="Save").click()
    questions_answered(page)
    page.wait_for_timeout(200)
    assert asked == [fake.same + " Press OK to have both go on. Each makes invoices of its own."] and fake.calls == []
    assert fake.asked_about == [{"customer_id": "1", "amount": "450.00", "besides": "3"}]
    dialog.get_by_role("button", name="Save").click()
    page.wait_for_function("() => document.querySelector('button[data-schedule=\"3\"]').innerText === 'Prepare and ask me'")
    assert len(asked) == 2 and [c[:2] for c in fake.calls] == [("PUT", "/schedules/3")]
