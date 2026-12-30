"""Payment reminders in a real browser, over the contract's answers
(reminders_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.edition.inbox_fake import Inbox  # noqa: E402
from tests.edition.reminders_fake import Both, Reminders, letter, money  # noqa: E402
from tests.edition.test_browser_inbox import LINK, SETTLE, open_inbox_fixture  # noqa: E402,F401
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold, browser_fixture  # noqa: E402,F401

SEND = "#ed-letters-send"
BOX = '.ed-letter[data-invoice="{}"] '


@pytest.fixture
def look(open_inbox):
    def start(reminders=None, items=(), **more):
        reminders = reminders or Reminders()
        page = open_inbox(Both(Inbox(list(items)), reminders), at="#/payment-reminders", ready="#ed-letters", **more)
        return page, reminders

    return start


def _said(page):
    page.wait_for_selector("#ed-letters-said:not([hidden])")
    return page.text_content("#ed-letters-said")


def _sent(reminders):
    return [[x["invoice_id"] for x in body["letters"]] for method, path, body in reminders.calls if path == "send"]


def test_the_card_in_the_inbox(open_inbox):
    reminders = Reminders()
    page = open_inbox(Both(Inbox([]), reminders))
    card = page.locator("[data-late]")
    assert "3 customers are late: $4,050.00" in card.text_content() and "A reminder for each is written and waits for you." in card.text_content()
    assert "Nothing is waiting for you" not in page.text_content("#ed-open")
    assert page.get_attribute(LINK, "aria-label") == "Inbox, 1 waiting"
    card.get_by_text("Not now").click()
    page.wait_for_selector("[data-late]", state="detached")
    assert "again on Jan 5, 2027" in page.text_content("#toast-container")
    assert reminders.calls == [("POST", "not-now", None)]


def test_one_customer_is_said_as_one(open_inbox):
    page = open_inbox(Both(Inbox([]), Reminders([letter(1, "Miller", "10.00", 5)])))
    assert "1 customer is late: $10.00" in page.text_content("[data-late]") and "A reminder is written" in page.text_content("[data-late]")


@pytest.mark.parametrize("n, said", [(1, "They may have paid already: look first."), (3, "2 of them may have paid already. Those are not ticked.")])
def test_the_card_says_whose_money_may_be_here(open_inbox, n, said):
    reminders = Reminders([letter(i, f"C{i}", "10.00", 5) for i in range(n)])
    theirs = reminders.card()
    theirs["reminders"]["maybe_paid"] = min(n, 2)
    reminders.card = lambda: theirs
    assert said in open_inbox(Both(Inbox([]), reminders)).text_content("[data-late]")


def test_look_opens_the_letters_and_closing_goes_back(open_inbox):
    page = open_inbox(Both(Inbox([]), Reminders()))
    page.click("[data-late] .btn-primary")
    page.wait_for_selector("#ed-letters")
    assert page.evaluate("location.hash") == "#/payment-reminders"
    text = page.text_content("#ed-letters")
    for part in ("40 days late. 2nd reminder", "copy to office@miller.test", "Quarry <b>Tools</b>", "Invoice 1003 of Flat 1", "Did they get this invoice?"):
        assert part in text, part
    assert page.locator("#ed-letters b").count() == 0, "a name is text"
    page.keyboard.press("Escape")
    page.wait_for_selector("#ed-letters", state="hidden")
    assert page.evaluate("location.hash") == "#/inbox"


def test_only_the_ticked_ones_go_and_what_came_of_it_is_said(look):
    page, reminders = look()
    assert page.text_content(SEND) == "Send 2 reminders"
    assert page.eval_on_selector_all("[data-tick]", "all => all.map(b => b.checked)") == [True, True, False]
    page.check(BOX.format(3) + "[data-tick]")
    assert page.text_content(SEND) == "Send 3 reminders"
    page.uncheck(BOX.format(1) + "[data-tick]")
    reminders.outcome[3] = ("not_sent", "It was paid meanwhile.")
    page.click(SEND)
    assert _said(page) == "Sent: 1. Elm House: It was paid meanwhile."
    assert _sent(reminders) == [[2, 3]]
    assert page.eval_on_selector_all(".ed-letter", "all => all.map(l => l.dataset.invoice)") == ["1"]
    assert page.evaluate("document.activeElement.id") == "ed-letters-said"


def test_the_list_behind_follows_what_was_sent(look):
    """Closed, the Inbox says what is still waiting."""
    page, reminders = look()
    page.uncheck(BOX.format(1) + "[data-tick]")
    page.click(SEND)
    _said(page)
    page.locator("#ed-letters .ed-actions").get_by_text("Close").click()
    page.wait_for_selector("text=2 customers are late: $3,250.00")
    page.click("[data-late] .btn-primary")
    page.wait_for_selector(SEND)
    for n in (1, 3):
        page.check(BOX.format(n) + "[data-tick]")
    page.click(SEND)
    page.wait_for_selector("text=Nobody needs a reminder now.")
    assert _said(page) == "Sent: 2."
    page.keyboard.press("Escape")
    page.wait_for_selector("[data-late]", state="detached")
    assert "Nothing is waiting for you" in page.text_content("#ed-open") and page.get_attribute(LINK, "aria-label") is None


def test_nothing_ticked_sends_nothing(look):
    page, _ = look()
    for n in (1, 2):
        page.uncheck(BOX.format(n) + "[data-tick]")
    assert page.is_disabled(SEND) and page.text_content(SEND) == "Tick the ones to send"


def test_enter_in_the_subject_sends_nothing(look):
    page, reminders = look()
    page.focus("#ed-letter-s1")
    for key in ("Enter", "Control+Enter", "Control+s"):
        page.keyboard.press(key)
    page.evaluate(SETTLE)
    assert _sent(reminders) == []


def test_more_than_one_press_may_take(look):
    page, _ = look(Reminders([letter(n, f"C{n}", "10.00", 5) for n in range(1, 5)], most=3))
    assert page.text_content(SEND) == "Send 3 reminders", "no more are ticked than one press takes"
    page.check(BOX.format(4) + "[data-tick]")
    assert page.is_disabled(SEND) and "at most 3" in page.text_content("#ed-letters-many")


def test_a_typed_text_is_saved_and_that_is_what_goes(look):
    page, reminders = look()
    page.fill("#ed-letter-b2", "My words")
    page.focus("#ed-letter-s2")
    page.wait_for_selector(BOX.format(2) + "[data-how] button")
    assert "Your own words." in page.text_content(BOX.format(2))
    page.fill("#ed-letter-s2", "Mine")
    page.click(SEND)  # typed, and pressed at once
    assert _said(page) == "Sent: 2."
    puts = [body for method, path, body in reminders.calls if path == "2"]
    assert [(b["subject"], b["body"]) for b in puts][-1] == ("Mine", "My words")
    assert _sent(reminders) == [[1, 2]]


def test_what_is_typed_outlives_closing(look):
    page, reminders = look()
    page.fill("#ed-letter-b1", "Half a senten")
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelector('#modal-overlay').classList.contains('hidden')")
    page.evaluate(SETTLE)
    assert [body["body"] for _, path, body in reminders.calls if path == "1"] == ["Half a senten"]


def test_a_text_that_was_not_saved_sends_nothing(look):
    page, reminders = look()
    reminders.refuses["PUT", "1"] = (409, {"detail": "It changed after it was shown to you. Look at it again."})
    page.fill("#ed-letter-b1", "My words")
    page.click(SEND)
    page.wait_for_function("() => document.querySelector('[data-invoice=\"1\"] [data-fault]').textContent")
    assert "Not saved: It changed" in page.text_content(BOX.format(1)) and page.input_value("#ed-letter-b1") == "My words"
    page.wait_for_selector("#toast-container .toast")
    assert _sent(reminders) == []


def test_back_to_the_plain_text(look):
    page, reminders = look()
    was = page.input_value("#ed-letter-b1")
    page.fill("#ed-letter-b1", "My words")
    page.focus("#ed-letter-s1")
    page.click(BOX.format(1) + "[data-how] button")
    page.wait_for_function("was => document.querySelector('#ed-letter-b1').value === was", arg=was)
    assert reminders.calls[-1] == ("PUT", "1", {"plain": True})


def test_leaving_one_out_and_taking_that_back(look):
    page, reminders = look()
    page.click(BOX.format(1) + "summary")
    page.locator(BOX.format(1)).get_by_text("There is a dispute").click()
    assert _said(page) == 'Miller & Sons is left out. You can take that back below, under "No letter".'
    assert page.locator(".ed-letter").count() == 2
    page.click(BOX.format(2) + "summary")
    page.fill("#ed-leave-d2", "2027-02-01")
    page.locator(BOX.format(2)).get_by_text("Ask again then").click()
    page.wait_for_function("() => document.querySelectorAll('.ed-letter').length === 1")
    assert "until Feb 1, 2027" in _said(page)
    assert [(p, b) for m, p, b in reminders.calls] == [("1/hold", {"kind": "dispute"}), ("2/hold", {"kind": "later", "until": "2027-02-01"})]
    page.click("#ed-left summary")
    page.click('#ed-left [data-invoice="11"] button')
    page.wait_for_selector('#ed-left [data-invoice="11"]', state="detached")
    assert page.locator("#ed-left[open]").count() == 1, "it stays open"


def test_how_often_and_not_any_more(look):
    page, reminders = look()
    page.click("#ed-often summary")
    page.fill("#ed-gap", "14")
    page.click(".ed-often button")
    assert _said(page) == "Saved." and reminders.state["gap"] == 14
    page.click("text=Do not prepare reminders any more")
    page.wait_for_selector("text=Write them again")
    assert "You turned off" in page.text_content("#ed-letters") and page.locator(SEND).count() == 0
    page.click("text=Write them again")
    page.wait_for_selector(SEND)


def test_why_there_are_none(look):
    page, _ = look(Reminders(off={"code": "email", "text": "Email is not set up yet."}))
    assert "Email is not set up yet." in page.text_content("#ed-letters") and page.get_attribute("#ed-letters a", "href") == "#/settings"
    page, _ = look(Reminders([], []))
    assert "Nobody needs a reminder now." in page.text_content("#ed-letters") and page.locator(SEND).count() == 0


def test_the_kinder_text_is_shown_first(look):
    page, reminders = look(Reminders(kinder=True, where_text="Sent to Anthropic"))
    assert "Sent to Anthropic" in page.text_content("#ed-letters")
    page.click("text=Write them more kindly")
    page.wait_for_selector(".ed-kinder")
    assert "This is just a kind note." in page.text_content(".ed-kinder") and "Friendly" in page.input_value("#ed-letter-s1")
    page.click("text=Keep mine")
    assert page.locator(".ed-kinder").count() == 0 and [p for m, p, _ in reminders.calls] == ["kinder"]
    page.click("text=Write them more kindly")
    page.click("text=Use this text")
    assert _said(page) == "3 letters have the kinder text now."
    assert reminders.calls[-1][2] == {"rule_id": 2, "subject": "A small note about {{ invoice_number }}", "body": "Hello {{ customer_name }}"}


def test_without_an_ai_the_button_is_not_there(look):
    page, _ = look()
    assert page.locator("text=Write them more kindly").count() == 0


def test_the_line_on_the_collections_page(open_inbox):
    for reminders, words in (
        (Reminders(), "for your yes. \"Send due reminders\" here sends the firmest text at once."),
        (Reminders(off={"code": "auto", "text": "x"}), "Reminders go out by themselves, without asking. Settings has the switch."),
        (Reminders(off={"code": "ours", "text": "x"}), "Change that"),
        (Reminders([]), None),
        (Reminders(off={"code": "email", "text": "x"}), None),
    ):
        page = open_inbox(Both(Inbox([]), reminders))
        page.route("**/api/collections/invoices**", lambda route: route.fulfill(json={"items": [], "totals": {"count": 0, "balance_due": 0, "overdue_count": 0, "overdue_balance": 0}}))
        page.evaluate("App.navigate('#/collections')")
        page.wait_for_selector("#coll-totals strong")
        found = page.locator("#ed-collections")
        assert (words in found.text_content()) if words else found.count() == 0, words


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_it_can_be_read_in_both_themes(look, open_inbox, theme):
    page, reminders = look(Reminders(kinder=True, where_text="Sent to Anthropic"))
    _theme(page, theme)
    page.click("text=Write them more kindly")
    page.wait_for_selector(".ed-kinder")
    page.evaluate("document.querySelectorAll('#ed-letters details').forEach(d => { d.open = true; })")
    swept = {(theme, "letters"): page.evaluate(PAGE_SWEEP)}
    page = open_inbox(Both(Inbox([]), Reminders()))
    _theme(page, theme)
    swept[theme, "card"] = page.evaluate(PAGE_SWEEP)
    assert any("customers are late" in it["text"] for it in swept[theme, "card"])
    assert below_threshold(swept) == []


def test_a_phone_has_all_of_it(look):
    page, _ = look(Reminders(kinder=True, where_text="Sent to Anthropic"), width=390, height=800)
    page.evaluate("document.querySelectorAll('#ed-letters details').forEach(d => { d.open = true; })")
    assert page.evaluate("() => { const b = document.querySelector('#modal-body'); return b.scrollWidth <= b.clientWidth + 1; }")
    box = page.locator(SEND).bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390 and box["y"] + box["height"] <= 800, "in reach without scrolling"
    for part in ("s1", "b1", "d1"):
        name = f"#ed-le{'ave' if part == 'd1' else 'tter'}-{part}"
        assert page.locator(name).bounding_box()["width"] <= 390


def test_every_control_has_a_name_and_the_keyboard_reaches_it(look):
    page, _ = look(Reminders(kinder=True))
    page.evaluate("document.querySelectorAll('#ed-letters details').forEach(d => { d.open = true; })")
    nameless = page.evaluate("""() => [...document.querySelectorAll('#ed-letters input, #ed-letters textarea, #ed-letters button')]
        .filter(e => !(e.getAttribute('aria-label') || (e.labels && e.labels.length) || e.textContent.trim())).length""")
    assert nameless == 0
    assert page.evaluate("document.activeElement.matches('.ed-letter [data-tick]')"), "it opens on the first letter"
    page.keyboard.press("Space")
    assert page.text_content(SEND) == "Send 1 reminder"


def test_who_only_looks_is_told_so(open_inbox):
    reminders = Reminders()
    reminders.refuses["GET", ""] = (403, {"detail": "Your role does not approve entries."})
    page = open_inbox(Both(Inbox([]), reminders), role="readonly")
    page.evaluate("App.navigate('#/payment-reminders')")
    page.wait_for_selector("#toast-container .toast")
    assert "does not approve" in page.text_content("#toast-container") and page.locator("#ed-letters").count() == 0


# -- money from customers --------------------------------------------------------


def test_one_press_makes_the_payment_and_opens_it(open_inbox):
    """Nothing is entered: the card opens, and the yes is there."""
    reminders = Reminders([], [], money=money())
    page = open_inbox(Both(Inbox([]), reminders))
    offer = page.locator("[data-money]")
    text = " ".join(offer.text_content().split())
    assert "A payment from Quarry <b>Tools</b>: $1,250.00" in text and "$1,250.00 came into Checking on Dec 22, 2026. Invoice 1001 to Quarry <b>Tools</b> is open for just this amount." in text
    assert "The bank wrote: ACH CREDIT QUARRY <i>TOOLS</i> 0099" in text and page.locator("[data-money] b, [data-money] i").count() == 0
    asks = page.locator("[data-ask]")
    assert asks.count() == 2 and "Whose payment is this? $500.00" in asks.first.text_content() and asks.locator("button").count() == 0
    assert asks.first.locator("a").get_attribute("href") == "#/banking/7" and "3 more like these on your bank page." in page.text_content("#ed-open")
    assert "Nothing is waiting for you" not in page.text_content("#ed-open") and page.get_attribute(LINK, "aria-label") == "Inbox, 2 waiting"
    offer.get_by_text("Prepare it").click()
    page.wait_for_selector("#ed-item")
    assert page.evaluate("location.hash") == "#/inbox/PAY234" and reminders.calls == [("POST", "money/41", None)]
    said = " ".join(page.text_content("#ed-item").split())
    assert "Made from a line of your bank" in said and "The bank wrote: ACH CREDIT QUARRY <i>TOOLS</i> 0099" in said
    page.keyboard.press("Escape")
    page.wait_for_selector("[data-money]", state="detached")
    assert page.locator('#ed-open [data-ref="PAY234"]').count() == 1


def test_a_line_that_is_gone_says_so(open_inbox):
    reminders = Reminders([], [], money=money())
    reminders.refuses["POST", "money"] = (409, {"detail": "This line of your bank is not waiting any more."})
    page = open_inbox(Both(Inbox([]), reminders))
    page.click("[data-money] button")
    page.wait_for_selector("text=not waiting any more")
    assert page.evaluate("location.hash") == "#/inbox" and page.locator("#ed-item").count() == 0


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_money_from_customers_can_be_read(open_inbox, theme):
    page = open_inbox(Both(Inbox([]), Reminders([], [], money=money())), width=390, height=800)
    _theme(page, theme)
    assert below_threshold({(theme, "money"): page.evaluate(PAGE_SWEEP)}) == []
    assert page.evaluate("document.documentElement.scrollWidth <= 390")


def test_why_a_letter_is_not_ticked_leads_to_the_money(look):
    asked = letter(1, "Miller", "1250.00", 40, picked=False, why="$1,250.00 came into Checking on Dec 22, 2026. Is this their payment?", looks=[{"hash": "#/banking/7", "text": "Open your bank page"}])
    page, _ = look(Reminders([asked]))
    assert page.is_disabled(SEND) and "Is this their payment? Open your bank page" in page.text_content(".ed-letter .ed-why")
    assert page.get_attribute(".ed-letter .ed-why a", "href") == "#/banking/7"
