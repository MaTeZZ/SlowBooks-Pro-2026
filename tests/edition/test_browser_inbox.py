"""The Inbox in a real browser, over the contract's answers (inbox_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.inbox_fake import Inbox, item, step  # noqa: E402
from tests.test_browser_ui import API, _open  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold, browser_fixture  # noqa: E402,F401

LINK = '#sidebar .nav-link[data-page="inbox"]'
FOCUS = "() => document.activeElement.closest('[data-ref]')?.dataset.ref || document.activeElement.tagName"
SETTLE = "() => new Promise(done => setTimeout(done, 50))"


@pytest.fixture(name="open_inbox")
def open_inbox_fixture(browser):
    pages = []

    def start(inbox, at="#/inbox", width=1280, height=900, ready=".ed-tabs", role=None):
        page = _open(browser, width, height, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.route("**/api/edition/**", inbox.handle)
        if role:
            page.evaluate("role => App.setRole(role)", role)
        page.evaluate("EditionInbox.count()")
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


def _look(page, ref):
    page.evaluate("ref => App.navigate('#/inbox/' + ref)", ref)
    page.wait_for_selector(f'#ed-item[data-ref="{ref}"]')
    page.evaluate(SETTLE)
    return page.locator("#ed-item")


def _card(page, ref):
    return page.locator(f'.ed-card[data-ref="{ref}"]')


def _gone(page, ref):
    page.wait_for_selector(f'.ed-card[data-ref="{ref}"]', state="detached")
    page.evaluate(SETTLE)


# -- the menu entry --------------------------------------------------------------


def test_the_menu_entries_are_above_dashboard_and_say_how_many_wait(open_inbox):
    page = open_inbox(Inbox())
    pages = page.eval_on_selector_all("#sidebar .nav-link[data-page]", "all => all.map(a => a.dataset.page)")
    assert pages[:3] == ["inbox", "documents", "dashboard"]
    assert page.get_attribute(LINK, "aria-label") == "Inbox, 6 waiting"
    assert page.get_attribute(".ed-count", "data-n") == "6"
    assert "6" not in page.text_content(LINK), "the number is drawn, never text"


def test_the_number_goes_when_nothing_waits(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    inbox.items = []
    page.evaluate("EditionInbox.count()")
    assert page.is_hidden(".ed-count")
    assert page.get_attribute(LINK, "aria-label") is None


def test_a_role_the_server_refuses_has_no_entry(open_inbox):
    inbox = Inbox()
    inbox.role_refused = True
    page = open_inbox(inbox)
    assert page.is_hidden(LINK)
    assert page.is_hidden('#sidebar .nav-link[data-page="documents"]')


def test_a_change_made_elsewhere_is_said_and_moves_nothing(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    assert page.is_hidden("#ed-news")
    inbox.items.append(item("NEWON2", "Expense: Ferry, $9.00", "9.00", []))
    page.evaluate("EditionInbox.count()")
    page.wait_for_selector("#ed-news:not([hidden])")
    assert _card(page, "NEWON2").count() == 0
    page.click("#ed-news button")
    page.wait_for_selector('[data-ref="NEWON2"]')


# -- the list --------------------------------------------------------------------


def test_two_groups_and_each_card_says_why(open_inbox):
    page = open_inbox(Inbox())
    groups = page.locator(".ed-group")
    assert groups.locator("h3").all_text_contents() == ["Ready (3)", "Needs you (3)"]
    assert groups.nth(0).locator(".ed-card").count() == 3
    card = _card(page, "NOBIL5").inner_text()
    assert "The due date is before the bill's date." in card
    assert "Repairs up $1,240.00" in card
    # an item that needs a look has no yes in the list
    assert _card(page, "NOBIL5").get_by_role("button").count() == 0
    assert _card(page, "SHELL2").get_by_role("button", name="Yes to Expense: Shell, $42.50").count() == 1


def test_what_an_ai_wrote_is_text(open_inbox):
    bad = '<img src=x onerror="window.hit=1">'
    page = open_inbox(Inbox([item("BADXX2", bad, "1.00", [bad], note=bad, reason=bad, state="needs_you", card={"rows": [{"label": bad, "value": bad}]},
                                  checks=[{"level": "look", "text": bad, "links": [{"text": "bad", "hash": "javascript:hit=1"}]}])]))
    assert bad in _card(page, "BADXX2").inner_text()
    dialog = _look(page, "BADXX2")
    assert dialog.locator("a").count() == 0, "a link that is not a page of the app is not made"
    assert page.evaluate("[window.hit, document.querySelectorAll('.ed-tabs ~ * img, #modal-body img').length]") == [None, 0]


def test_an_empty_inbox_explains_itself(open_inbox):
    page = open_inbox(Inbox([]))
    said = " ".join(page.inner_text(".empty-state").split())
    assert said == (
        "Nothing is waiting for you. What you drop here, what Claude Code prepares, and the recurring invoices "
        "you want to be asked about, wait here until you say yes."
    )
    # its link opens Settings at the AI assistant
    page.evaluate("SettingsPage.render = async () => ''")
    page.click(".empty-state a >> nth=0")
    page.wait_for_function("() => location.hash === '#/settings'")
    assert page.evaluate("sessionStorage.getItem('settings_focus')") == "settings-claude-code"


class WithMore(Inbox):
    """What another part adds to the list (routes.MORE)."""
    more = {}

    def _answer(self, method, path, query, body):
        status, said, *rest = super()._answer(method, path, query, body)
        if path == "/inbox":
            said["more"] = self.more if query["group"] == "open" else {}
        if path == "/count":
            said["waiting"] += sum(m["n"] for m in self.more.values())
        return status, said, *rest


def test_what_another_part_adds_is_drawn_and_counted(open_inbox):
    inbox = WithMore([])
    page = open_inbox(inbox)
    page.evaluate("""() => {
        EditionInbox.MORE.late = v => `<p class="ed-late">${escapeHtml(v.text)}</p>`;
        EditionInbox.MORE.broken = v => v.not.there;
    }""")

    def show(**more):
        inbox.more = more
        page.evaluate("App.navigate('#/inbox')")
        page.evaluate("EditionInbox.count()")
        page.evaluate(SETTLE)
        assert page.is_hidden("#ed-news"), "the page and the menu count alike"
        return page.locator(".ed-late").all_inner_texts(), page.locator(".empty-state").count(), page.get_attribute("#ed-open", "data-waiting")

    assert show() == ([], 1, "0")
    assert show(late={"n": 0, "text": "November is over."}) == (["November is over."], 1, "0")
    assert show(late={"n": 1, "text": "5 customers are late."}) == (["5 customers are late."], 0, "1")
    # one that cannot be drawn, and one this page does not know, take nothing with them
    assert show(late={"n": 1, "text": "Late."}, broken={"n": 1}, unknown={"n": 2}) == (["Late."], 0, "4")
    inbox.items = [item("SHELL2", "Expense: Shell, $42.50", "42.50", [])]
    assert show(late={"n": 1, "text": "Late."}) == (["Late."], 0, "2") and _card(page, "SHELL2").count() == 1


# -- yes to several --------------------------------------------------------------


def test_yes_to_all_sends_what_was_shown(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    assert page.text_content("#ed-sum") == "1 of 3 chosen, $450.00 in all.", "the two an AI made from typed words wait for a tick"
    page.check("#ed-all")
    assert page.text_content("#ed-sum") == "3 of 3 chosen, $810.70 in all."
    assert page.text_content("#ed-yes") == "Yes to all 3"
    page.uncheck('[data-ref="DEPOT3"] .ed-pick')
    assert page.text_content("#ed-sum") == "2 of 3 chosen, $492.50 in all."
    assert page.text_content("#ed-yes") == "Yes to these 2"
    assert page.evaluate("document.getElementById('ed-all').indeterminate")
    page.click("#ed-yes")
    _gone(page, "SHELL2")
    [(method, path, body)] = inbox.calls
    assert (method, path) == ("POST", "/proposals/approve-batch")
    assert [i["ref"] for i in body["items"]] == ["SHELL2", "ANDER4"]
    assert all(len(i["content_hash"]) == 64 for i in body["items"])
    assert body["shown_total"] == "492.5000"
    assert "Done: 2 items, $492.50" in page.inner_text("#toast-container")
    assert not page.is_checked('[data-ref="DEPOT3"] .ed-pick'), "the tick taken off stays off"


def test_one_yes_stays_within_the_limits(open_inbox):
    many = [item(f"M{n:05}", f"Expense {n}", "300.10", [], origin="bank") for n in range(30)]
    inbox = Inbox(many)
    page = open_inbox(inbox)
    # 25 at most, and the total to the cent
    assert page.text_content("#ed-sum") == "25 of 30 chosen, $7,502.50 in all."
    page.check("#ed-all")
    assert "at most 25" in page.text_content("#ed-sum")
    assert page.is_disabled("#ed-yes")
    # and the amount an administrator set
    inbox.settings["batch_total"] = "1000"
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_function("() => document.getElementById('ed-sum').textContent.startsWith('3 of 30')")
    page.check(".ed-pick:not(:checked) >> nth=0")
    assert "at most $1,000.00" in page.text_content("#ed-sum")
    assert page.is_disabled("#ed-yes")


def test_what_an_ai_prepared_without_a_paper_waits_for_a_tick(open_inbox):
    """Typed words can be read in more than one way, and what comes from another
    window was never here: no check can say it is what was meant."""
    own = item("CLAUD2", "Expense: Quarry, $90.00", "90.00", [], wish=None)
    paper = item("PAPER3", "Expense: Shell, $42.50", "42.50", [], wish=None, document="DOC234")
    asked = item("ASKED4", "Expense: Costco, $18.00", "18.00", [])
    inbox = Inbox([own, paper, asked])
    page = open_inbox(inbox)

    def ticked():
        return page.eval_on_selector_all(".ed-pick:checked", "all => all.map(b => b.closest('[data-ref]').dataset.ref)")

    assert ticked() == ["PAPER3"] and page.text_content("#ed-yes") == "Yes to this one"
    assert "What an AI prepared without a paper is not ticked for you: look at it first." in page.inner_text(".ed-group .ed-lead")
    page.check('[data-ref="CLAUD2"] .ed-pick')
    page.click('[data-ref="PAPER3"] >> text=Yes')
    _gone(page, "PAPER3")
    assert ticked() == ["CLAUD2"], "what the person ticked, and unticked, stays when the list is drawn again"
    page.uncheck('[data-ref="CLAUD2"] .ed-pick')
    assert page.text_content("#ed-yes") == "Yes to these" and page.is_disabled("#ed-yes")
    page.check("#ed-all")
    page.click("#ed-yes")
    _gone(page, "CLAUD2")
    assert [i["ref"] for i in inbox.calls[-1][2]["items"]] == ["CLAUD2", "ASKED4"]


def test_no_word_about_it_where_nothing_waits_for_a_tick(open_inbox):
    page = open_inbox(Inbox([item("PAPER3", "Expense: Shell, $42.50", "42.50", [], wish=None, document="DOC234")]))
    assert page.is_checked(".ed-pick") and "not ticked for you" not in page.inner_text("#ed-open")


def test_a_batch_that_stops_says_why_and_shows_what_is_left(open_inbox):
    inbox = Inbox()

    def approve(it, _body):
        if it["ref"] == "DEPOT3":
            return inbox._decided(it, "failed", "Harbor Paper Co. was made inactive.")
        return inbox._decided(it, "applied")

    inbox.approve = approve
    page = open_inbox(inbox)
    page.check("#ed-all")
    page.click("#ed-yes")
    _gone(page, "SHELL2")
    assert "2 of 3 done. Harbor Paper Co. was made inactive." in page.inner_text("#toast-container")
    assert "Harbor Paper Co. was made inactive." in _card(page, "DEPOT3").inner_text()


# -- one yes, by keyboard -----------------------------------------------------------


def test_a_yes_in_the_list_moves_the_keyboard_to_the_next_card(open_inbox):
    page = open_inbox(Inbox())
    _card(page, "SHELL2").get_by_role("button").focus()
    page.keyboard.press("Enter")
    _gone(page, "SHELL2")
    assert page.evaluate(FOCUS) == "DEPOT3"


def test_the_last_yes_moves_the_keyboard_to_the_heading(open_inbox):
    page = open_inbox(Inbox([item("ONLYO2", "Expense: Ferry, $9.00", "9.00", [])]))
    _card(page, "ONLYO2").get_by_role("button").click()
    _gone(page, "ONLYO2")
    assert page.evaluate(FOCUS) == "H2"


def test_a_yes_the_app_refuses_says_so_and_the_card_moves(open_inbox):
    inbox = Inbox()
    inbox.approve = lambda it, _b: inbox._decided(it, "failed", "The period is closed.")
    page = open_inbox(inbox)
    _card(page, "SHELL2").get_by_role("button").click()
    page.wait_for_selector('.ed-card--look[data-ref="SHELL2"]')
    assert "The period is closed." in page.inner_text(".toast-error")
    page.evaluate(SETTLE)
    assert page.evaluate(FOCUS) == "SHELL2"


def test_undo_is_offered_only_for_what_can_be_taken_back(open_inbox):
    inbox = Inbox([item("MAILX2", "Email invoice 2013", None, [], kind="invoice_email"),
                   item("VOIDX3", "Void expense: Shell, $51.10", "51.10", [], kind="void"),
                   item("SENTX4", "Mark invoice 2014 as sent", None, [], kind="invoice_mark_sent"),
                   item("SHELL5", "Expense: Shell, $9.00", "9.00", [])])
    page = open_inbox(inbox)
    _card(page, "MAILX2").get_by_role("button").click()
    _gone(page, "MAILX2")
    _look(page, "VOIDX3").get_by_role("button", name="Yes").click()
    _gone(page, "VOIDX3")
    toasts = page.locator("#toast-container")
    assert "Done: Email invoice 2013" in toasts.inner_text() and "Done: Void expense" in toasts.inner_text()
    assert toasts.get_by_role("button").count() == 0
    # of several, the ones that can be are
    on_question(page, lambda d: d.accept())
    page.check("#ed-all")
    page.click("#ed-yes")
    _gone(page, "SHELL5")
    toasts.get_by_role("button", name="Undo").click()
    page.wait_for_function("() => document.getElementById('toast-container').textContent.includes('Undone')")
    assert [c[1] for c in inbox.calls if c[1].endswith("/undo")] == ["/proposals/SHELL5/undo"]


def test_undo_in_the_message_does_not_touch_a_form_opened_since(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    on_question(page, lambda d: d.accept())
    _card(page, "SHELL2").get_by_role("button").click()
    _gone(page, "SHELL2")
    page.evaluate("App.navigate('#/vendors').then(() => openModal('New', '<form><input id=\"mine\" value=\"typed\"></form>'))")
    page.wait_for_selector("#mine")
    page.click("#toast-container button")
    page.wait_for_function("() => document.getElementById('toast-container').textContent.includes('Undone')")
    assert inbox.find("SHELL2")["state"] == "undone"
    assert page.is_visible("#mine")


# -- one item's dialog ----------------------------------------------------------


def test_the_dialog_holds_everything(open_inbox):
    page = open_inbox(Inbox())
    dialog = _look(page, "SHELL2")
    said = dialog.inner_text()
    for part in ("Ready. Every check passed.", "Fuel up $42.50", "You have used Shell before.", "Paid from", "Van 2",
                 "Prepared by AI assistant (Claude Code)", "Receipt from Tuesday, van 2."):
        assert part in said, part
    assert dialog.locator(".ed-check--ok .ed-mark").first.get_attribute("aria-label") == "Passed"
    assert dialog.locator('a[href="#/vendors/7"]').count() == 1
    assert dialog.get_by_role("button").all_inner_texts() == ["Close", "Not this", "Change", "Yes"]
    dialog.locator("summary", has_text="History").click()
    assert "Prepared by AI assistant (Claude Code)" in dialog.locator("details").last.inner_text()
    # the first stop is not the yes: Enter held down on a card's link must not approve
    assert page.evaluate("document.activeElement.type") != "submit"
    page.keyboard.press("Escape")
    assert page.evaluate("location.hash") == "#/inbox"


def test_yes_in_the_dialog_closes_it_and_goes_on(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    page.click('[data-ref="DEPOT3"] .ed-title')
    page.wait_for_selector("#ed-item")
    page.click("#ed-item [type=submit]")
    _gone(page, "DEPOT3")
    assert page.is_hidden("#modal-overlay")
    assert page.evaluate(FOCUS) == "ANDER4"
    assert inbox.calls == [("POST", "/proposals/DEPOT3/approve", {"content_hash": inbox.find("DEPOT3")["content_hash"], "password": None})]


def test_not_this(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    _look(page, "NOBIL5").get_by_role("button", name="Not this").click()
    _gone(page, "NOBIL5")
    assert inbox.find("NOBIL5")["state"] == "rejected"
    assert page.evaluate(FOCUS) == "PAYME6"


def test_not_this_says_that_a_schedule_waits_and_offers_to_skip(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    on_question(page, lambda d: d.accept())
    _look(page, "ANDER4").get_by_role("button", name="Not this").click()
    _gone(page, "ANDER4")
    toasts = page.locator("#toast-container")
    assert "Nothing was entered. The schedule waits at Dec 31, 2026 until this one is skipped." in toasts.inner_text()
    toasts.get_by_role("button", name="Skip it").click()
    page.wait_for_function("() => document.getElementById('toast-container').textContent.includes('Skipped: Dec 31, 2026')")
    assert inbox.calls[-1] == ("POST", "/schedules/3/skip", {"occurrence": "2026-12-31"})


@pytest.mark.parametrize("code, level, said", [("later", "ok", " Nothing was entered."), ("not_next", "stop", ""), ("ended", "stop", " Nothing was entered.")])
def test_a_card_the_schedule_does_not_stand_at_offers_no_skip(open_inbox, code, level, said):
    inbox = Inbox()
    inbox.find("ANDER4")["checks"] = [{"level": level, "code": code, "text": "Another one."}]
    page = open_inbox(inbox)
    dialog = _look(page, "ANDER4")
    assert dialog.get_by_role("button", name="Skip this one").count() == 0
    dialog.get_by_role("button", name="Not this").click()
    _gone(page, "ANDER4")
    toasts = page.locator("#toast-container")
    assert f"Not this: Invoice: Anders Cafe, $450.00.{said}" in toasts.inner_text()
    assert "schedule" not in toasts.inner_text() and toasts.get_by_role("button", name="Skip it").count() == 0
    assert ("Nothing was entered" in toasts.inner_text()) == bool(said)


def test_what_must_be_changed_cannot_be_approved_and_change_puts_it_right(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    dialog = _look(page, "NOBIL5")
    assert page.is_disabled("#ed-item [type=submit]")
    dialog.get_by_role("button", name="Change").click()
    page.wait_for_selector("#ed-change")
    assert page.get_attribute("#ed-field-1", "aria-describedby") == "ed-field-1-why"
    assert page.text_content("#ed-field-1-why") == "The due date is before the bill's date."
    page.get_by_label("Bill number").fill("Z-77")
    page.fill("#ed-field-1", "2027-01-15")
    page.click("#ed-change [type=submit]")
    page.wait_for_selector("#ed-item")
    assert inbox.calls[0][1:] == ("/proposals/NOBIL5/change", {
        "content_hash": "nobil5".ljust(64, "0"), "fields": {"2.body.bill_number": "Z-77", "2.body.due_date": "2027-01-15"}})
    assert "Ready. Every check passed." in page.inner_text("#ed-item")
    assert page.is_enabled("#ed-item [type=submit]")


def test_change_sends_only_what_changed_and_an_account_by_its_id(open_inbox, monkeypatch):
    monkeypatch.setitem(API, "/api/accounts", API["/api/accounts"] + [{"id": 5, "name": "Visa", "account_number": "2100"}])
    inbox = Inbox()
    page = open_inbox(inbox)
    _look(page, "SHELL2").get_by_role("button", name="Change").click()
    page.wait_for_selector("#ed-change")
    page.evaluate("document.getElementById('ed-field-2').value = '5'")
    page.fill("#ed-field-3", "")
    page.click("#ed-change [type=submit]")
    page.wait_for_selector("#ed-item")
    assert inbox.calls[0][2]["fields"] == {"1.body.pay_from": 5, "1.body.memo": None}


def test_change_names_accounts_as_they_are_written(open_inbox, monkeypatch):
    monkeypatch.setitem(API, "/api/accounts", API["/api/accounts"] + [{"id": 5, "name": "Owner's Equity & Draws", "account_number": "3000"}])
    page = open_inbox(Inbox())
    _look(page, "SHELL2").get_by_role("button", name="Change").click()
    page.wait_for_selector("#ed-change")
    assert "3000 - Owner's Equity & Draws" in page.locator("#ed-field-2 option").all_text_contents()


@pytest.mark.parametrize("sent, shown, choose, fields", [
    (None, "Your usual setting", "No", {"1.body.is_taxable": False}),
    (None, "Your usual setting", None, None),
    (True, "Yes", "No", {"1.body.is_taxable": False}),
    ("0", "No", None, None),
])
def test_a_yes_or_no_that_was_not_sent_is_not_shown_as_no(open_inbox, sent, shown, choose, fields):
    field = {"key": "1.body.is_taxable", "label": "Taxable", "type": "yesno", "value": sent, "required": False}
    inbox = Inbox([item("ITEMX2", "New item: Oil change", None, [], state="needs_you", kind="item", card={"fields": [field]})])
    page = open_inbox(inbox)
    _look(page, "ITEMX2").get_by_role("button", name="Change").click()
    page.wait_for_selector("#ed-change")
    taxable = page.get_by_label("Taxable")
    assert taxable.locator("option:checked").inner_text() == shown
    if choose:
        taxable.select_option(label=choose)
    page.click("#ed-change [type=submit]")
    page.wait_for_selector("#ed-item")
    assert [c[2]["fields"] for c in inbox.calls] == ([fields] if fields else [])


def test_how_often_is_chosen_and_the_done_card_leads_to_the_page(open_inbox):
    """A new recurring invoice: how often is one of a list, and what it made
    is no invoice."""
    field = {"key": "1.body.frequency", "label": "How often", "type": "often", "value": "monthly", "required": True, "choices": [["weekly", "Every week"], ["monthly", "Every month"], ["yearly", "Every year"]]}
    title = "New recurring invoice: Miller, $500.00 every month"
    waits = item("SCHED2", title, None, [], state="needs_you", kind="schedule", tier="single", card={"fields": [field]}, steps=[step(1, "/api/recurring")])
    done = item("SCHED3", title, None, [], state="applied", kind="schedule", steps=[step(1, "/api/recurring", state="applied", records=[["recurring_invoices", 7]])])
    inbox = Inbox([waits, done])
    page = open_inbox(inbox)
    _look(page, "SCHED2").get_by_role("button", name="Change").click()
    page.wait_for_selector("#ed-change")
    often = page.get_by_label("How often")
    assert often.locator("option:checked").inner_text() == "Every month" and often.locator("option").all_inner_texts() == ["Every week", "Every month", "Every year"]
    often.select_option(label="Every year")
    page.click("#ed-change [type=submit]")
    page.wait_for_selector("#ed-item")
    assert inbox.calls[0][2]["fields"] == {"1.body.frequency": "yearly"}
    page.keyboard.press("Escape")
    page.evaluate("App.navigate('#/inbox/SCHED3')")
    page.wait_for_selector(".ed-links")
    assert page.locator(".ed-links a").evaluate_all("all => all.map(a => [a.getAttribute('href'), a.textContent])") == [["#/recurring", "Open the recurring invoices"]]


def test_the_password_is_asked_when_the_server_wants_it(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    _look(page, "PAYME6")
    assert page.is_hidden("#ed-password")
    page.click("#ed-item [type=submit]")
    page.wait_for_selector("#ed-password:not([hidden])")
    assert page.evaluate("document.activeElement.id") == "ed-password-field"
    assert page.text_content("#ed-error") == ""
    page.keyboard.type("wrong")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.getElementById('ed-error').textContent === 'That is not your password.'")
    page.keyboard.type("right-pass")
    page.keyboard.press("Enter")
    _gone(page, "PAYME6")
    assert inbox.find("PAYME6")["state"] == "applied"


@pytest.mark.parametrize("button, went, state", [("It went through", True, "applied"), ("It did not", False, "failed")])
def test_an_unclear_item_asks_what_happened(open_inbox, button, went, state):
    inbox = Inbox()
    page = open_inbox(inbox)
    dialog = _look(page, "UNCLR7")
    assert dialog.locator('a[href="#/expenses"]').inner_text() == "Look for the expense"
    assert page.locator("#ed-item [type=submit]").count() == 0, "no yes to something that may be in the books"
    dialog.get_by_role("button", name=button).click()
    page.wait_for_function("() => !document.querySelector('#ed-item')?.innerText.includes('does not know yet') || document.getElementById('modal-overlay').classList.contains('hidden')")
    assert inbox.calls == [("POST", "/proposals/UNCLR7/resolve", {"went_through": went})]
    assert inbox.find("UNCLR7")["state"] == state
    if state == "failed":
        page.wait_for_selector('#ed-item [type=submit]:text("Try again")')


def test_an_unclear_email_is_not_looked_for_in_the_books(open_inbox):
    page = open_inbox(Inbox([item("MAILU2", "Email invoice 2006", None, [], state="unclear", kind="invoice_email",
                                  reason="PraxeumBooks does not know whether this email went out.", steps=[step(1, "/api/invoices/6/email", "unclear")])]))
    said = _look(page, "MAILU2").inner_text()
    assert "Find out whether the customer has the email, then say what you found." in said
    assert "your books" not in said and "Look for" not in said


def test_what_was_partly_taken_back_is_not_sent_again(open_inbox):
    half = item("HALFX2", "Expense: Beta, $20.00", "20.00", [], state="failed", can_undo=True, reason="Not all of it could be undone. The period is closed.",
                steps=[step(1, "/api/expenses", "applied"), step(2, "/api/expenses", "undone"), step(3, "/api/expenses", "failed")])
    page = open_inbox(Inbox([half, {**half, "ref": "STUCK3", "wish": "STUCK3", "can_undo": False}]))
    assert _look(page, "HALFX2").get_by_role("button").all_inner_texts() == ["Close", "Undo what was done", "Not this"]
    assert _look(page, "STUCK3").get_by_role("button").all_inner_texts() == ["Close", "Not this"]


def test_what_is_left_of_an_item_can_be_changed(open_inbox):
    """The invoice is made, and its email was refused for a wrong address."""
    to = {"key": "2.body.recipient", "label": "Email: to", "type": "text", "value": "old@acme.example", "required": False}
    half = item("HALFX3", "Email invoice 1001 to Acme", None, [], state="failed", can_undo=True, reason="Done as far as step 1 of 2. The email was not sent.",
                steps=[step(1, "/api/recurring/1/generate", "applied"), step(2, "/api/invoices/$1.invoice_ids.0/email", "failed")])
    half["card"]["fields"] = [to]
    page = open_inbox(Inbox([half]))
    dialog = _look(page, "HALFX3")
    assert dialog.get_by_role("button").all_inner_texts() == ["Close", "Undo what was done", "Not this", "Change", "Try again"]


def test_an_item_that_changed_meanwhile_is_shown_again(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    _look(page, "SHELL2")
    inbox.find("SHELL2")["content_hash"] = "9" * 64
    page.click("#ed-item [type=submit]")
    page.wait_for_selector(".toast-error")
    assert "This item changed after it was shown to you." in page.inner_text(".toast-error")
    page.wait_for_selector("#ed-item")
    page.click("#ed-item [type=submit]")
    _gone(page, "SHELL2")


def test_a_schedules_invoice_can_be_skipped(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.accept()))
    _look(page, "ANDER4").get_by_role("button", name="Skip this one").click()
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert "Skip the invoice of Dec 31, 2026?" in asked[0]
    assert ("POST", "/schedules/3/skip", {"occurrence": "2026-12-31"}) in inbox.calls


def test_an_email_that_did_not_go_out_has_no_invoice_to_skip(open_inbox):
    page = open_inbox(Inbox([item("UNSNT2", "Email invoice 2014 to Metro Cab Co.", None, [], origin="schedule", kind="invoice_email", state="needs_you",
                                  subject="recurring:3:2026-12-25", steps=[step(1, "/api/invoices/14/email"), step(2, "/api/invoices/14/send")])]))
    dialog = _look(page, "UNSNT2")
    assert dialog.get_by_role("button").all_inner_texts() == ["Close", "Not this", "Yes"]
    dialog.get_by_role("button", name="Not this").click()
    _gone(page, "UNSNT2")
    assert "schedule" not in page.inner_text("#toast-container")


def test_what_a_schedule_has_to_say_is_in_the_open(open_inbox):
    note = "Email is not set up yet. The invoice is made, but not emailed."
    kept = {"origin": "schedule", "kind": "recurring", "subject": "recurring:3:2026-12-31"}
    inbox = Inbox([item("NOMAL2", "Invoice: Anders Cafe, $450.00", "450.00", [], state="needs_you", reason="Look.", note=note, **kept),
                   item("TAKEN3", "Invoice: Tide House, $90.00", "90.00", [], state="rejected", reason="It was made on the Recurring Invoices page.",
                        decided_at="2026-12-24T19:00:00+00:00", **kept)])
    page = open_inbox(inbox)
    assert note in _card(page, "NOMAL2").inner_text()
    dialog = _look(page, "NOMAL2")
    assert dialog.locator(".note--caution", has_text=note).count() == 1 and "It wrote" not in dialog.inner_text()
    said = _look(page, "TAKEN3").inner_text()
    assert "It was made on the Recurring Invoices page. Decided by PraxeumBooks" in said


# -- done ------------------------------------------------------------------------


def test_done_can_be_undone(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox, "#/inbox?show=done")
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.accept()))
    assert page.locator(".ed-card").count() == 2
    assert _card(page, "NOTTH9").get_by_role("button").count() == 0
    _card(page, "DONEA8").get_by_role("button", name="Undo Expense: Astoria Hardware, $84.20").click()
    page.wait_for_selector('[data-ref="DONEA8"] .badge:text("Undone")')
    assert asked == ["Undo Expense: Astoria Hardware, $84.20? The entries are voided and stay on record."]
    assert page.evaluate("location.hash") == "#/inbox?show=done"


def test_an_undone_item_says_what_stays(open_inbox):
    page = open_inbox(Inbox([item("GONEV2", "Expense: Riverbend, $92.30", "92.30", [], state="undone", decided_by="ana", reason="Riverbend is used by other entries, so it stays.")]))
    assert "Undone. Riverbend is used by other entries, so it stays. Decided by ana" in _look(page, "GONEV2").inner_text()


def test_an_undo_says_that_an_email_cannot_be_called_back(open_inbox):
    done = item("MAILE2", "Invoice: Anders Cafe, $450.00", "450.00", [], state="applied", decided_by="ana", kind="recurring",
                steps=[step(1, "/api/recurring/3/generate", "applied", [["invoices", 9]]), step(2, "/api/invoices/$1.id/email", "applied")])
    inbox = Inbox([done])
    page = open_inbox(inbox, "#/inbox?show=done")
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.dismiss()))
    page.click(".ed-title")
    page.wait_for_selector("#ed-item")
    assert page.locator('#ed-item a[href="#/invoices/9"]').inner_text() == "Open the invoice"
    page.locator("#ed-item").get_by_role("button", name="Undo").click()
    page.wait_for_function("() => window.__openQuestions === 0 && !document.querySelector('.choice-overlay')")
    page.evaluate(SETTLE)
    assert asked[0].endswith("The email that went out cannot be called back.")
    assert inbox.calls == [], "asked, answered no: nothing sent"
    assert page.is_visible("#ed-item")


# -- pause, limits, roles ------------------------------------------------------------


def test_pause_all_automation(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    switch = page.get_by_role("switch", name="Pause all automation")
    assert page.is_hidden("#ed-paused")
    switch.check()
    page.wait_for_selector("#ed-paused:not([hidden])")
    assert inbox.calls == [("PUT", "/settings", {"paused": True})]
    page.evaluate("App.navigate('#/inbox?show=done')")
    page.wait_for_selector('a[aria-current]:text("Done")')
    assert switch.is_checked()


def test_an_administrator_sets_the_limits(open_inbox):
    inbox = Inbox()
    page = open_inbox(inbox)
    page.get_by_role("button", name="Limits").click()
    page.wait_for_selector("#ed-limits")
    most = page.get_by_label("One yes covers at most")
    most.fill("")
    page.click("#ed-limits [type=submit]")
    assert "One yes covers at most is required." in page.inner_text("#ed-limits")
    most.fill("500")
    page.click("#ed-limits [type=submit]")
    page.wait_for_function("() => document.getElementById('ed-sum')?.textContent.startsWith('1 of 3')")
    page.check("#ed-all")
    assert "One yes covers at most $500.00." in page.text_content("#ed-sum")
    assert inbox.calls == [("PUT", "/settings", {"batch_total": "500", "password_from": None})]


def test_who_does_what(open_inbox):
    page = open_inbox(Inbox(), role="bookkeeper")
    assert _card(page, "SHELL2").get_by_role("button").is_visible()
    assert page.get_by_role("button", name="Limits").count() == 0
    assert page.get_by_role("switch").is_visible()
    page = open_inbox(Inbox(), role="readonly")
    assert page.locator(".ed-title").count() == 6
    assert "You can look at the Inbox." in page.inner_text("#page-content")
    assert page.locator("#page-content").get_by_role("button").count() == 0
    assert page.is_disabled(".ed-pick >> nth=0")
    page.click(".ed-title >> nth=0")
    page.wait_for_selector("#ed-item")
    page.evaluate(SETTLE)
    shown = page.locator("#ed-item").get_by_role("button")
    assert [shown.nth(n).inner_text() for n in range(shown.count()) if shown.nth(n).is_visible()] == ["Close"]


# -- how it looks ------------------------------------------------------------------

SPILLS = """() => {
    const out = [];
    const width = document.documentElement.clientWidth;
    for (const el of document.querySelectorAll('.ed-tools *, .ed-tabs *, .ed-group *, .ed-item *, .ed-modes *')) {
        const r = el.getBoundingClientRect();
        if (r.width && (r.right > width + 0.5 || r.left < -0.5)) out.push(`${el.className || el.tagName}: ${r.left}-${r.right}`);
    }
    return out;
}"""


@pytest.mark.parametrize("width, size", [(390, 100), (1280, 150)])
def test_everything_is_in_reach_on_a_phone_and_with_large_text(open_inbox, width, size):
    page = open_inbox(Inbox(), width=width, height=844)
    page.evaluate("size => PraxeumBooksTextSize.apply(size)", size)
    page.evaluate(SETTLE)
    if size == 100:
        assert page.evaluate(SPILLS) == []
    else:  # zoomed, a rectangle is in the page's own pixels
        assert page.evaluate("() => { const c = document.getElementById('content'); return c.scrollWidth - c.clientWidth; }") <= 0
    for ref in ("SHELL2", "NOBIL5", "UNCLR7"):
        _look(page, ref)
        assert page.evaluate("() => { const m = document.getElementById('modal-body'); return m.scrollWidth - m.clientWidth; }") <= 0
        for button in page.locator("#ed-item .form-actions button").all():
            button.scroll_into_view_if_needed()
            assert button.is_visible()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_its_words_can_be_read_in_both_themes(open_inbox, theme):
    page = open_inbox(Inbox())
    _theme(page, theme)
    swept = {(theme, "list"): page.evaluate(PAGE_SWEEP)}
    for ref in ("SHELL2", "NOBIL5", "PAYME6", "UNCLR7", "DONEA8"):
        _look(page, ref)
        swept[theme, ref] = page.evaluate(PAGE_SWEEP)
    assert any("You have used Shell before" in it["text"] for it in swept[theme, "SHELL2"])
    assert below_threshold(swept) == []


def test_the_companys_own_words(open_inbox, monkeypatch):
    monkeypatch.setitem(API, "/api/settings", API["/api/settings"] | {"company_type": "nonprofit"})
    page = open_inbox(Inbox([]))
    assert "recurring pledges" in page.inner_text(".empty-state")
