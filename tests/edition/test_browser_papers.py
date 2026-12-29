"""Papers in a real browser: taking them in at the top of the Inbox, an entry
beside its paper, one paper by itself, and the Documents page (documents_fake)."""

import re

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.ai_fake import AI  # noqa: E402
from tests.edition.inbox_fake import item  # noqa: E402
from tests.edition.documents_fake import RECEIPT, Papers, bill_item, bill_paper, field, paper, receipt_item, receipt_paper  # noqa: E402
from tests.edition.test_browser_inbox import FOCUS, SETTLE, _card, _gone, browser_fixture, open_inbox_fixture  # noqa: E402,F401
from tests.test_browser_ui import API  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold  # noqa: E402

DROP = """([names, over, kind]) => {
    const dt = new DataTransfer();
    for (const n of names) dt.items.add(new File(['%PDF-1.4 made up'], n, { type: 'application/pdf' }));
    const e = new DragEvent(kind, { dataTransfer: dt, bubbles: true, cancelable: true });
    (over ? document.querySelector(over) : document.body).dispatchEvent(e);
    return e.defaultPrevented;
}"""
PASTE = """([type, name, text, into]) => {
    const dt = new DataTransfer();
    if (name) dt.items.add(new File(['x'], name, { type }));
    if (text) dt.setData('text/plain', text);
    const e = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
    (into ? document.querySelector(into) : document.body).dispatchEvent(e);
    return e.defaultPrevented;
}"""


def _quick(page):
    page.evaluate("EditionDrop.EVERY = 40")
    return page


def _files(*names, size=20):
    return [{"name": n, "mimeType": "application/pdf", "buffer": b"%PDF-1.4".ljust(size, b".")} for n in names]


def _says(page, text, where="#ed-drop"):
    page.wait_for_function("([where, text]) => document.querySelector(where).innerText.includes(text)", arg=[where, text])


def _look(page, ref, form="#ed-item", at="#/inbox/"):
    page.evaluate("at => App.navigate(at)", at + ref)
    page.wait_for_selector(f'{form}[data-ref="{ref}"]')
    page.evaluate(SETTLE)
    return page.locator(form)


# somebody has looked at what is shown
SEEN = "() => { EditionInbox._shownAt = 0; }"


# -- taking papers in ---------------------------------------------------------------


def test_files_are_taken_one_request_each_and_their_cards_come_by_themselves(open_inbox):
    inbox = Papers(items=[], papers=[])
    page = _quick(open_inbox(inbox))
    page.set_input_files("#ed-files", _files("a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf"))
    page.wait_for_function("() => document.querySelectorAll('#ed-open .ed-card').length === 5")
    assert sorted(inbox.took) == ["a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf"]
    _says(page, "All 5 papers are read. Look below at what each one needs.")
    assert page.locator(".ed-group h3").all_inner_texts() == ["Ready (5)"]
    assert page.text_content("#ed-yes") == "Yes to all 5"


def test_the_line_says_how_far_the_reading_is(open_inbox):
    waiting = [paper(f"W{n:05}", f"{n}.jpg", "reading" if n == 0 else "waiting", _looks=2) for n in range(3)]
    inbox = Papers(items=[], papers=waiting)
    page = open_inbox(inbox)
    assert "Reading 1 of 3. You can go on working." in page.inner_text("#ed-drop")
    assert page.get_attribute("#ed-drop progress", "max") == "3"
    inbox.read(waiting[0])
    waiting[1]["state"] = "reading"
    page.evaluate("EditionDrop._look()")
    _says(page, "Reading 2 of 3.")
    # said to a screen reader at the end, not at every step
    assert page.text_content("#ed-drop-heard") == ""
    for p in waiting[1:]:
        inbox.read(p)
    page.evaluate("EditionDrop._look()")
    page.wait_for_function("() => document.getElementById('ed-drop-heard').textContent === 'All papers are read.'")


def test_papers_that_only_wait_are_not_called_read(open_inbox):
    inbox = Papers(items=[], papers=[paper("W00001", "a.jpg", "waiting", _looks=9), paper("W00002", "b.jpg", "waiting", _looks=9)])
    inbox.settings["paused"] = True
    page = open_inbox(inbox)
    inbox._look = lambda: None
    for p in inbox.papers:
        p["state"] = "waiting"
    page.evaluate("App.navigate('#/inbox')")
    _says(page, "2 papers wait to be read. Automation is paused.")


def test_a_drop_anywhere_on_the_page_is_taken(open_inbox):
    inbox = Papers(items=[], papers=[])
    page = _quick(open_inbox(inbox))
    assert page.evaluate(DROP, [["a.pdf"], None, "dragover"])
    assert "ed-drop--over" in page.get_attribute("#ed-drop", "class")
    assert page.evaluate(DROP, [["a.pdf"], ".ed-tabs", "drop"])
    assert "ed-drop--over" not in page.get_attribute("#ed-drop", "class")
    page.wait_for_selector("#ed-open .ed-card")
    assert inbox.took == ["a.pdf"]


def test_a_drop_on_an_open_form_is_stopped_and_not_taken(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    _look(page, "SHELL2")
    assert page.evaluate(DROP, [["a.pdf"], "#modal", "drop"]), "the window must not open the file in place of the app"
    assert inbox.took == []


def test_other_pages_leave_a_drop_alone(open_inbox):
    page = open_inbox(Papers(), "#/documents", ready="#ed-find")
    assert not page.evaluate(DROP, [["a.pdf"], None, "drop"])


def test_a_copied_picture_can_be_pasted(open_inbox):
    inbox = Papers(items=[], papers=[])
    page = _quick(open_inbox(inbox))
    # cells copied from a sheet carry their text, and are not a paper
    assert not page.evaluate(PASTE, ["image/png", "image.png", "42.50", None])
    assert not page.evaluate(PASTE, ["", "", "words", None])
    assert page.evaluate(PASTE, ["image/png", "image.png", "", None])
    page.wait_for_selector("#ed-open .ed-card")
    assert inbox.took == ["Pasted picture.png"]


def test_what_is_not_taken_says_why(open_inbox):
    inbox = Papers(items=[], papers=[receipt_paper(shown="entered", item={"ref": "SHELL2", "state": "applied"}, entry={"kind": "expense", "id": 12, "hash": "#/expenses/12"})])
    inbox.refuse_file["photo.pdf"] = (400, "This is an iPhone HEIC picture. Share it as JPEG.")
    page = _quick(open_inbox(inbox))
    page.evaluate("EditionDrop.MOST = 1000")
    page.set_input_files("#ed-files", [*_files("photo.pdf", "shell-receipt.jpg"), *_files("big.pdf", size=1001)])
    _says(page, "big.pdf: This file is larger than 25 MB.")
    _says(page, "photo.pdf: This is an iPhone HEIC picture. Share it as JPEG.")
    _says(page, "shell-receipt.jpg: This paper is in your books already.")
    assert "big.pdf" not in inbox.took, "not sent at all"
    page.click('#ed-drop a:text("Look at it")')
    page.wait_for_selector("#ed-doc")
    assert "It is in your books." in page.inner_text("#ed-doc")
    assert page.locator('#ed-doc a[href="#/expenses/12"]').inner_text() == "Open the entry"
    page.keyboard.press("Escape")
    page.click("#ed-drop-now button")
    assert page.locator("#ed-drop-now li").count() == 0


def test_a_program_that_is_gone_is_said_once(open_inbox):
    inbox = Papers(items=[], papers=[])
    page = open_inbox(inbox)
    page.route("**/api/edition/documents", lambda route: route.abort())
    page.set_input_files("#ed-files", _files(*[f"{n}.pdf" for n in range(12)]))
    _says(page, "PraxeumBooks stopped answering.")
    page.evaluate(SETTLE)
    said = page.inner_text("#ed-drop")
    assert "Start it again and drop the files again. None is taken twice." in said
    assert page.locator("#ed-drop-now li").count() <= 3
    assert "Taking in" not in said


def test_a_sign_in_that_ended_is_said_once_and_asked_for(open_inbox):
    inbox = Papers(items=[], papers=[])
    page = open_inbox(inbox)
    # each file's request is answered as api.js's own would be
    page.evaluate("() => { window.asked = 0; window.PraxeumBooksAuth.promptAuth = async () => { window.asked += 1; return true; }; }")
    inbox.refuse_file = {f"{n}.pdf": (401, "Not authenticated") for n in "abcdef"}
    page.set_input_files("#ed-files", _files(*inbox.refuse_file))
    page.wait_for_selector(".ed-drop__said")
    page.wait_for_function("() => !EditionDrop._sending")
    assert page.locator(".ed-drop__said li").count() == 1 and len(inbox.took) <= 3
    assert "Sign in again, then drop the files again. None is taken twice." in page.inner_text(".ed-drop__said")
    assert "Not authenticated" not in page.inner_text("#ed-drop") and page.evaluate("window.asked") >= 1
    # signing in draws the page anew, and it is still said there
    page.evaluate("() => { EditionDrop._said = []; return App.navigate('#/inbox'); }")
    page.evaluate(SETTLE)
    assert "Sign in again, then drop the files again." in page.inner_text(".ed-drop__said")


def test_the_list_does_not_move_under_the_pointer(open_inbox):
    inbox = Papers(items=[receipt_item()], papers=[receipt_paper(), paper("W00001", "next.jpg", "reading", _looks=1)])
    page = open_inbox(inbox)
    page.hover("#ed-yes")
    _quick(page).evaluate("EditionDrop._look()")
    page.wait_for_selector("#ed-news:not([hidden])")
    assert page.locator("#ed-open .ed-card").count() == 1
    page.mouse.move(5, 5)
    page.click("#ed-news button")
    page.wait_for_function("() => document.querySelectorAll('#ed-open .ed-card').length === 2")


def test_an_empty_list_is_drawn_anew_under_the_pointer(open_inbox):
    """It has no button to move, and went on saying "Nothing is waiting for you" beside "All papers are read"."""
    page = open_inbox(Papers(items=[], papers=[paper("W00001", "next.jpg", "waiting", _looks=1)]))
    page.hover("#ed-open .empty-state")
    _quick(page).evaluate("EditionDrop._look()")
    page.wait_for_selector("#ed-open .ed-card", timeout=5000)
    assert page.is_hidden("#ed-news")


def test_a_tick_taken_off_stays_off_when_papers_arrive(open_inbox):
    inbox = Papers(items=[receipt_item()], papers=[receipt_paper(), paper("W00001", "next.jpg", "waiting", _looks=1)])
    page = open_inbox(inbox)
    page.uncheck('[data-ref="SHELL2"] .ed-pick')
    page.evaluate("document.activeElement.blur()")
    page.mouse.move(5, 5)
    _quick(page).evaluate("EditionDrop._look()")
    page.wait_for_function("() => document.querySelectorAll('#ed-open .ed-card').length === 2")
    assert not page.is_checked('[data-ref="SHELL2"] .ed-pick')
    assert page.is_checked('[data-ref="I00001"] .ed-pick')


@pytest.mark.parametrize("ai, said", [
    (dict(), "They are not sent to anyone."),
    (dict(provider="anthropic", model="claude-sonnet-5-6"), "They are not sent to anyone."),
    (dict(assistant="Claude Code"), "reads the pages itself. Claude Code can look at receipts and bills here, and what it looks at goes to Anthropic."),
    (dict(assistant="Cursor"), "reads the pages itself. Cursor can look at receipts and bills here, and what it looks at goes to the company that makes it."),
    (dict(provider="local", model="qwen3:14b", pages=True, assistant="Claude Code"), "Stays on this computer Claude Code can look"),
    (dict(provider="anthropic", model="claude-sonnet-5-6", pages=True), "One it cannot read goes to your AI. Sent to Anthropic Claude"),
    (dict(provider="local", model="qwen3:14b", pages=True), "One it cannot read goes to your AI. Stays on this computer"),
    (dict(provider="anthropic", model="claude-sonnet-5-6", pages=True, off=True), "They are not sent to anyone."),
])
def test_one_line_says_where_pages_are_read(open_inbox, ai, said):
    page = open_inbox(Papers(items=[], papers=[]))
    # the server has not said: nothing is promised
    assert "sent to anyone" not in page.inner_text("#ed-drop")
    AI(**ai).on(page)
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_function("() => EditionAIState.now")
    page.evaluate(SETTLE)
    now = " ".join(page.inner_text("#ed-drop").split())
    assert said in now and (said == "They are not sent to anyone." or "sent to anyone" not in now)


def test_who_may_only_look_has_no_place_to_drop(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox, role="accountant")
    assert page.locator("#ed-drop").count() == 0
    page.evaluate(DROP, [["a.pdf"], None, "drop"])
    assert inbox.took == []


# -- an entry beside its paper ---------------------------------------------------------


MARK = """() => {
    const img = document.querySelector('.ed-paper__page img').getBoundingClientRect();
    const m = document.querySelector('.ed-paper__mark');
    if (m.hidden) return null;
    const r = m.getBoundingClientRect();
    return [(r.left - img.left) / img.width, (r.top - img.top) / img.height, (r.right - img.left) / img.width, (r.bottom - img.top) / img.height];
}"""


def _covers(mark, box, width, height, turned=0):
    x0, y0, x1, y1 = box[0] / width, box[1] / height, box[2] / width, box[3] / height
    if turned == 1:  # a quarter to the right: the top is on the right now
        x0, y0, x1, y1 = 1 - y1, x0, 1 - y0, x1
    slack = 0.02
    assert mark[0] <= x0 + slack and mark[1] <= y0 + slack and mark[2] >= x1 - slack and mark[3] >= y1 - slack, (mark, box)
    assert (mark[2] - mark[0]) <= (x1 - x0) + 2 * slack and (mark[3] - mark[1]) <= (y1 - y0) + 2 * slack, (mark, box)


def test_a_field_shows_its_place_on_the_paper(open_inbox):
    page = open_inbox(Papers())
    dialog = _look(page, "SHELL2")
    total = field(RECEIPT, "42.50")["box"]
    page.focus("#ed-field-3")
    _covers(page.evaluate(MARK), total, 420, 640)
    page.click('.ed-paper button:text-is("Larger")')
    page.click('.ed-paper button:text-is("Larger")')
    _covers(page.evaluate(MARK), total, 420, 640)
    # what is marked is in sight in the paper's own box
    assert page.evaluate("""() => { const v = document.querySelector('#ed-paper-view').getBoundingClientRect(), m = document.querySelector('.ed-paper__mark').getBoundingClientRect();
        return m.top >= v.top && m.bottom <= v.bottom; }""")
    page.click('button:text-is("Turn")')
    _covers(page.evaluate(MARK), total, 420, 640, turned=1)
    # a field the paper does not have marks nothing
    dialog.locator("summary", has_text="More to fill in").click()
    page.focus("#ed-field-6")
    assert page.evaluate(MARK) is None
    assert "On the paper: 42.50" in dialog.inner_text()
    assert "ed-field-3-paper" in page.get_attribute("#ed-field-3", "aria-describedby")


def test_a_place_on_another_page_turns_to_it(open_inbox):
    long = bill_paper()
    long["facts"]["total"] = {**long["facts"]["total"], "page": 2}
    page = open_inbox(Papers(items=[bill_item()], papers=[long]))
    _look(page, "HARBR3")
    assert page.text_content("#ed-paper-n") == "Page 1 of 2"
    page.focus("#ed-field-4")  # found wrong: the paper's total is what it is held against
    assert page.text_content("#ed-paper-n") == "Page 2 of 2"
    assert page.get_attribute(".ed-paper__page img", "src").endswith("/PHARBR/pages/2?width=1400")
    assert page.get_attribute(".ed-paper__page img", "alt") == "Page 2 of 2 of harbor-paper-10482.pdf"
    page.click('[aria-label="Page before"]')
    page.click('[aria-label="Page before"]')
    assert page.text_content("#ed-paper-n") == "Page 1 of 2"


def test_a_changed_field_is_saved_first_and_then_asked_about(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    _look(page, "HARBR3")
    main = page.locator("#ed-item [type=submit]")
    assert main.is_disabled()
    page.click('button:text-is("Turn")')
    page.fill("#ed-field-4", "318.20")
    assert main.inner_text() == "Save the change" and main.is_enabled()
    page.fill("#ed-field-4", "381.2")
    assert main.is_disabled(), "the same amount written otherwise is no change"
    page.fill("#ed-field-4", "318.20")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelector('#ed-item').innerText.includes('Ready. Every check passed.')")
    assert inbox.calls == [("POST", "/proposals/HARBR3/change", {"content_hash": "harbr3".ljust(64, "0"), "fields": {"1.body.lines.0.amount": "318.20"}})]
    assert main.inner_text() == "Yes and next" and page.evaluate("document.activeElement.type") == "submit"
    assert "rotate(90deg)" in page.get_attribute(".ed-paper__page", "style"), "the paper stays as it was"
    page.evaluate(SEEN)
    page.keyboard.press("Enter")
    page.wait_for_selector('#ed-item[data-ref="STATE4"]')
    assert inbox.calls[1][1:] == ("/proposals/HARBR3/approve", {"content_hash": "c" * 64, "password": None})


def test_what_was_wrong_with_a_field_goes_when_it_is_changed(open_inbox):
    page = open_inbox(Papers())
    _look(page, "HARBR3")
    assert page.is_visible("#ed-field-4-why")
    page.fill("#ed-field-4", "318.20")
    assert page.is_hidden("#ed-field-4-why")
    page.fill("#ed-field-4", "381.20")
    assert page.is_visible("#ed-field-4-why")


def test_a_change_the_app_refuses_stays_in_the_field(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    _look(page, "HARBR3")
    inbox.find("HARBR3")["content_hash"] = "9" * 64
    page.fill("#ed-field-4", "318.20")
    page.click("#ed-item [type=submit]")
    page.wait_for_function("() => document.getElementById('ed-error').textContent.includes('changed after it was shown')")
    assert page.input_value("#ed-field-4") == "318.20"


def test_yes_and_next_goes_through_the_papers(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    page.click('[data-ref="SHELL2"] .ed-title')
    page.wait_for_selector("#ed-item")
    page.evaluate(SETTLE)
    assert page.locator("#ed-item").get_by_role("button").all_inner_texts()[-4:] == ["Close", "Decide later", "Not this", "Yes and next"]
    page.evaluate(SEEN)
    page.click("#ed-item [type=submit]")
    page.wait_for_selector('#ed-item[data-ref="HARBR3"]')
    page.evaluate(SETTLE)
    assert page.evaluate("location.hash") == "#/inbox/HARBR3"
    assert "Done: Expense: Shell, $42.50." in page.inner_text("#ed-last")
    assert page.locator("#toast-container .toast").count() == 0, "a message in the corner lies over the buttons"
    assert page.evaluate("document.querySelector('.ed-beside').contains(document.activeElement)")
    page.keyboard.press("Escape")
    _gone(page, "SHELL2")
    assert page.evaluate("location.hash") == "#/inbox"
    assert page.evaluate(FOCUS) == "HARBR3"


def test_the_one_before_can_be_undone_from_the_next(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    on_question(page, lambda d: d.accept())
    _look(page, "SHELL2")
    page.evaluate(SEEN)
    page.click("#ed-item [type=submit]")
    page.wait_for_selector('#ed-item[data-ref="HARBR3"]')
    page.click("#ed-last button")
    page.wait_for_function("() => document.getElementById('ed-last').textContent === 'Undone.'")
    assert inbox.find("SHELL2")["state"] == "undone"
    assert page.is_visible('#ed-item[data-ref="HARBR3"]'), "the paper being looked at stays"


def test_a_double_click_does_not_say_yes_to_the_next_paper(open_inbox):
    second = receipt_item("SHELL5", "PSHEL5", title="Expense: Shell, $42.51")
    inbox = Papers(items=[receipt_item(), second, receipt_item("SHELL6", "PSHEL6")], papers=[receipt_paper(), receipt_paper("PSHEL5"), receipt_paper("PSHEL6")])
    page = open_inbox(inbox)
    _look(page, "SHELL2")
    page.evaluate(SEEN)
    page.click("#ed-item [type=submit]")
    page.wait_for_selector('#ed-item[data-ref="SHELL5"]')
    page.click("#ed-item [type=submit]")
    page.evaluate(SETTLE)
    assert [i["state"] for i in inbox.items] == ["applied", "ready", "ready"]


def test_decide_later_changes_nothing_and_the_last_one_closes(open_inbox):
    inbox = Papers(items=[receipt_item(), bill_item()])
    page = open_inbox(inbox)
    _look(page, "SHELL2").get_by_role("button", name="Decide later").click()
    page.wait_for_selector('#ed-item[data-ref="HARBR3"]')
    assert page.get_by_role("button", name="Decide later").count() == 0
    assert page.locator("#ed-item [type=submit]").inner_text() == "Yes"
    assert inbox.calls == []


def test_decide_later_keeps_what_was_typed(open_inbox):
    inbox = Papers(items=[receipt_item(), bill_item()])
    page = open_inbox(inbox)
    _look(page, "SHELL2")
    page.fill("#ed-field-1", "Shell on Main Street")
    page.click('#ed-item button:text-is("Decide later")')
    page.wait_for_selector('#ed-item[data-ref="HARBR3"]')
    [(_, path, body)] = inbox.calls
    assert path == "/proposals/SHELL2/change" and body["fields"] == {"1.body.payee": "Shell on Main Street"}
    # refused: it stays, and says why
    _look(page, "SHELL2")
    inbox.find("SHELL2")["content_hash"] = "9" * 64
    page.fill("#ed-field-0", "2020-01-02")
    page.click('#ed-item button:text-is("Decide later")')
    page.wait_for_function("() => document.getElementById('ed-error').textContent.includes('changed after it was shown')")
    assert page.input_value("#ed-field-0") == "2020-01-02"


@pytest.mark.parametrize("size", [(1366, 768), (390, 844)])
def test_why_it_cannot_be_kept_is_seen(open_inbox, size):
    """Its last line lay behind the buttons, and on a phone far below them."""
    it = receipt_item()
    for f in it["card"]["fields"]:
        if f["type"] == "account":
            f["value"] = None
    inbox = Papers(items=[it, bill_item()])
    answer = inbox._answer
    inbox._answer = lambda method, path, *a: (422, {"detail": "Paid from account is required."}) if path.endswith("/change") else answer(method, path, *a)
    page = open_inbox(inbox)
    page.set_viewport_size({"width": size[0], "height": size[1]})
    _look(page, "SHELL2")
    page.select_option("#ed-field-2", "1", force=True)
    page.click('#ed-item button:text-is("Decide later")')
    page.wait_for_function("() => document.getElementById('ed-error').textContent.startsWith('Not saved yet: Paid from account is required.')")
    page.evaluate(SETTLE)
    assert page.evaluate("""() => { const r = document.getElementById('ed-error').getBoundingClientRect();
        return [r.top + 3, r.bottom - 3].every(y => (document.elementFromPoint(r.left + 5, y) || {}).id === 'ed-error'); }""")
    assert page.input_value("#ed-field-2") == "1" and page.locator('#ed-item[data-ref="SHELL2"]').count() == 1


def test_a_vendor_who_is_not_in_the_list_is_written(open_inbox):
    it = bill_item(checks=[{"level": "stop", "code": "missing", "text": "PraxeumBooks could not read who it is from. Look at the paper and fill it in.", "field": "1.body.vendor_id"}])
    it["card"]["fields"] = [{"key": "1.body.vendor_id", "label": "Vendor", "type": "vendor", "value": None, "required": True}, *it["card"]["fields"],
                            {"key": "paper.new_vendor", "label": "Or a new vendor: name", "type": "text", "value": None, "required": False}]
    inbox = Papers(items=[it])
    page = open_inbox(inbox)
    dialog = _look(page, "HARBR3")
    assert [w.lower() for w in dialog.locator(".form-group label").all_inner_texts()[:2]] == ["vendor *", "or a new vendor: name"]
    page.locator("#ed-item input[type=date]").first.fill("2026-12-20")
    page.click("#ed-item [type=submit]")
    assert inbox.calls == [], "one of the two is asked for"
    dialog.get_by_label("Or a new vendor: name").fill("Corbel Print Works")
    page.evaluate(SETTLE)
    page.click("#ed-item [type=submit]")
    page.wait_for_function("() => document.querySelector('#toast-container').innerText.includes('Changed.')")
    assert inbox.calls[0][2]["fields"] == {"1.body.date": "2026-12-20", "paper.new_vendor": "Corbel Print Works"}


def test_an_entry_without_a_paper_is_as_before(open_inbox):
    inbox = Papers(items=[item("PLAIN2", "Expense: Ferry, $9.00", "9.00", ["Travel up $9.00"]), receipt_item()])
    page = open_inbox(inbox)
    dialog = _look(page, "PLAIN2")
    assert page.locator(".ed-paper").count() == 0
    assert dialog.get_by_role("button").all_inner_texts() == ["Close", "Not this", "Yes"]


def test_a_paper_that_cannot_be_loaded_does_not_stop_the_entry(open_inbox):
    inbox = Papers(items=[receipt_item()], papers=[])
    page = open_inbox(inbox)
    said = _look(page, "SHELL2").inner_text()
    assert "The paper cannot be shown here. There is no such paper in this company." in said
    assert "Change" in said and page.locator(".ed-paper").count() == 0


def test_what_a_paper_says_is_text(open_inbox):
    bad = '<img src=x onerror="window.hit=1">'
    p = receipt_paper(name=bad, why=bad, vendor=bad, shown="entered", entry={"kind": bad, "id": 1, "hash": "javascript:window.hit=1"})
    p["facts"] = {"vendor": {"printed": bad, "value": bad, "sure": False, "page": 1, "box": None}}
    q = paper("PBADNM", bad, "stuck", why=bad)
    page = open_inbox(Papers(items=[receipt_item(title=bad)], papers=[p, q]))
    assert bad in _card(page, "PBADNM").inner_text()
    _look(page, "SHELL2")
    _look(page, "PSHELL", "#ed-doc", "#/documents/")
    assert page.locator('#ed-doc a[href^="javascript"]').count() == 0
    page.keyboard.press("Escape")
    page.wait_for_selector("#ed-found")
    assert page.evaluate("[window.hit, document.querySelectorAll('#page-content img[src=x], #modal-body img[src=x]').length]") == [None, 0]


# -- one paper by itself ---------------------------------------------------------------


def test_a_locked_file_opens_with_its_password(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    _card(page, "PLOCKD").get_by_role("link", name="Look at january-bill.pdf").click()
    page.wait_for_selector("#ed-doc")
    said = page.inner_text("#ed-doc-password-help")
    assert "remembers it only until it is closed" in said and "words of the paper are kept" in said and "used once" not in said
    assert page.evaluate("document.activeElement.type") != "submit"
    page.fill("#ed-doc-password", "wrong")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.getElementById('ed-error').textContent.includes(\"not this file's password\")")
    page.fill("#ed-doc-password", "letmein")
    page.click("#ed-doc [type=submit]")
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert inbox.calls[-1] == ("POST", "/documents/PLOCKD/password", {"password": "letmein"})
    assert page.evaluate("location.hash") == "#/inbox"


def test_a_locked_file_is_opened_again_after_a_restart(open_inbox):
    inbox = Papers(papers=[bill_paper(_locked=True), receipt_paper()])
    page = open_inbox(inbox)
    _look(page, "HARBR3")
    page.wait_for_selector("#ed-paper-password")
    assert "PraxeumBooks forgets its password when it is closed." in page.inner_text("#ed-paper-view")
    page.fill("#ed-paper-password", "wrong")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.getElementById('ed-paper-view').innerText.includes('That password does not open this PDF.')")
    page.fill("#ed-paper-password", "letmein")
    page.click('#ed-paper-view button:text-is("Show the page")')
    page.wait_for_function("() => { const i = document.querySelector('#ed-paper-view img'); return i && i.naturalWidth > 0; }")
    assert [c[1:] for c in inbox.calls] == [("/documents/PHARBR/password", {"password": w}) for w in ("wrong", "letmein")]
    assert page.is_visible("#ed-item"), "the entry beside it is as it was"


def test_who_may_only_look_can_make_the_paper_larger(open_inbox):
    page = open_inbox(Papers(), role="readonly")
    _look(page, "PSHELL", "#ed-doc", "#/documents/")
    wide = "document.querySelector('.ed-paper__sheet').getBoundingClientRect().width"
    was = page.evaluate(wide)
    page.click('.ed-paper button:text-is("Larger")')
    assert page.evaluate(wide) > was * 1.4
    page.evaluate("App.navigate('#/documents')")
    page.wait_for_selector("#ed-found")
    assert page.locator("#ed-export").count() == 0, "the year's file is for who decides on papers"


@pytest.mark.parametrize("lines, said", [
    ({"entered": 3, "waiting": 15}, "On your bank page: 3 lines entered, 15 wait for a category."),
    ({"entered": 1, "waiting": 1}, "On your bank page: 1 line entered, 1 waits for a category."),
])
def test_a_statement_on_the_bank_page_is_not_called_entered(open_inbox, lines, said):
    inbox = Papers(papers=[paper("PSTATE", "tideland-september.pdf", kind="statement", vendor="Tideland Bank", date="2026-09-30", shown="on_bank_page", item={"ref": "STATE4", "state": "applied"}, lines=lines)])
    page = open_inbox(inbox, "#/documents", ready="#ed-find")
    row = page.inner_text("#ed-found")
    assert "ON YOUR BANK PAGE" in row.upper() and said in row and "up to Sep 30, 2026" in row and "No date" not in row
    dialog = _look(page, "PSTATE", "#ed-doc", "#/documents/")
    assert said in dialog.inner_text() and "in your books" not in dialog.inner_text()
    assert dialog.get_by_role("link", name="Open the bank page").get_attribute("href") == "#/banking"
    assert dialog.get_by_role("link", name="Look at its lines").get_attribute("href") == "#/inbox/STATE4"


def test_a_paper_nobody_could_place_is_entered_by_hand(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    _look(page, "PQUOTE", "#ed-doc", "#/documents/")
    page.click("#ed-doc [type=submit]")
    assert inbox.calls == [], "the browser asks what it is first"
    page.check('#ed-doc [value="bill"]')
    page.click("#ed-doc [type=submit]")
    page.wait_for_selector('#ed-item[data-ref="IQUOTE"]')
    assert inbox.calls == [("POST", "/documents/PQUOTE/enter", {"kind": "bill"})]
    assert page.evaluate("location.hash") == "#/inbox/IQUOTE"


def test_a_paper_that_cannot_be_entered_says_why(open_inbox):
    inbox = Papers()
    inbox.no_entry = "There are no lines of a statement on these pages."
    page = open_inbox(inbox)
    _look(page, "PQUOTE", "#ed-doc", "#/documents/")
    page.check('#ed-doc [value="statement"]')
    page.click("#ed-doc [type=submit]")
    page.wait_for_function("() => document.getElementById('ed-error').textContent === 'There are no lines of a statement on these pages.'")


@pytest.mark.parametrize("shown, said", [("undone", "Its entry was undone."), ("not_entered", 'You said "Not this" to its entry.')])
def test_a_paper_whose_entry_is_gone_can_be_prepared_again(open_inbox, shown, said):
    inbox = Papers(items=[], papers=[receipt_paper(shown=shown, item={"ref": "SHELL2", "state": "x"})])
    page = open_inbox(inbox)
    dialog = _look(page, "PSHELL", "#ed-doc", "#/documents/")
    assert said in dialog.inner_text()
    dialog.get_by_role("button", name="Prepare it again").click()
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert inbox.calls == [("POST", "/documents/PSHELL/again", {})]


def test_what_only_a_person_can_say_is_asked_in_the_open(open_inbox):
    ask = [{"key": "paper.vendor_id", "label": "Or a vendor you have already", "type": "vendor", "value": None, "required": False},
           {"key": "paper.called", "label": "I called them, and these payment details are right", "type": "yesno", "value": False, "required": False}]
    it = bill_item(checks=[{"level": "stop", "code": "pay_details", "text": "The payment details differ from the last bill. Call the vendor on the number you already have.", "field": "paper.called"}])
    it["card"]["fields"] += ask
    inbox = Papers(items=[it])
    page = open_inbox(inbox)
    dialog = _look(page, "HARBR3")
    labels = dialog.locator(".form-group label").all_inner_texts()
    assert [w.lower() for w in labels[:2]] == ["bill number", "or a vendor you have already"]
    called = dialog.get_by_label("I called them, and these payment details are right")
    assert called.is_visible() and page.is_disabled("#ed-item [type=submit]")
    called.select_option("true")
    page.click("#ed-item [type=submit]")
    page.wait_for_function("() => document.querySelector('#ed-item').innerText.includes('Ready.')")
    assert inbox.calls[0][2]["fields"] == {"paper.called": True}


def test_a_paper_with_nothing_to_enter_is_kept(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    page.click('[data-ref="PQUOTE"] .ed-title')
    page.wait_for_selector("#ed-doc")
    page.click('button:text-is("Nothing to enter")')
    _gone(page, "PQUOTE")
    assert "quote-roof.jpg is kept under Documents. Nothing was entered." in page.inner_text("#toast-container")
    page.evaluate("App.navigate('#/documents?state=aside')")
    page.wait_for_selector('#ed-found [data-ref="PQUOTE"] .badge:text("Nothing to enter")')
    assert page.locator("#ed-found > li").count() == 1


def test_deleting_a_paper_asks_and_is_the_administrators(open_inbox):
    inbox = Papers()
    page = open_inbox(inbox)
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.accept()))
    _look(page, "PQUOTE", "#ed-doc", "#/documents/")
    page.evaluate("App.setRole('bookkeeper')")
    page.evaluate(SETTLE)
    assert page.is_hidden('#ed-doc button:text-is("Delete")') and page.is_visible('#ed-doc button:text-is("Read it again")')
    page.evaluate("App.setRole('admin')")
    _look(page, "PQUOTE", "#ed-doc", "#/documents/")
    page.click('#ed-doc button:text-is("Delete")')
    page.wait_for_selector("#modal-overlay.hidden", state="attached")
    assert asked == ["Delete quote-roof.jpg for good? It cannot be brought back."]
    assert inbox.paper("PQUOTE") is None


def test_a_paper_that_waits_for_a_yes_leads_to_its_entry(open_inbox):
    page = open_inbox(Papers())
    dialog = _look(page, "PSHELL", "#ed-doc", "#/documents/")
    assert "It waits in your Inbox for your yes." in dialog.inner_text()
    assert dialog.get_by_role("button", name="Nothing to enter").count() == 0
    dialog.get_by_role("button", name="Show on the paper: Total").click()
    _covers(page.evaluate(MARK), field(RECEIPT, "42.50")["box"], 420, 640)
    dialog.get_by_role("link", name="Look at the entry").click()
    page.wait_for_selector('#ed-item[data-ref="SHELL2"]')


# -- the Documents page ------------------------------------------------------------------


def test_papers_are_found_and_the_address_keeps_the_search(open_inbox):
    page = open_inbox(Papers(), "#/documents", ready="#ed-find")
    assert page.locator("#ed-found > li").count() == 5
    page.fill("#ed-find-q", "toner")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelectorAll('#ed-found > li').length === 1")
    assert page.evaluate("location.hash") == "#/documents?q=toner"
    assert page.input_value("#ed-find-q") == "toner"
    assert "Harbor Paper Co., $318.20" in page.inner_text("#ed-found")
    page.fill("#ed-find-q", "elephant")
    page.click('#ed-find [type="submit"]')
    page.wait_for_selector(".empty-state")
    assert "Nothing was found." in page.inner_text(".empty-state")
    page.click('a:text-is("Show all")')
    page.wait_for_selector("#ed-found")


def test_an_amount_is_looked_for_as_a_person_writes_it(open_inbox):
    page = open_inbox(Papers(), "#/documents", ready="#ed-find")
    page.fill("#ed-find-low", "about 40")
    page.click('#ed-find [type="submit"]')
    assert "Write the amount as a number" in page.inner_text("#toast-container") and page.evaluate("location.hash") == "#/documents"
    page.fill("#ed-find-low", "$1,040.50")
    page.click('#ed-find [type="submit"]')
    page.wait_for_function("() => location.hash === '#/documents?low=1040.50'")


def test_older_papers_come_under_the_ones_shown(open_inbox):
    page = open_inbox(Papers(items=[], papers=[paper(f"P{n:05}", f"{n}.jpg") for n in range(130)]), "#/documents", ready="#ed-find")
    assert page.locator("#ed-found > li").count() == 100
    page.click("#ed-more button")
    page.wait_for_function("() => document.querySelectorAll('#ed-found > li').length === 130")
    assert page.evaluate(FOCUS) == "P00100"
    assert page.locator("#ed-more button").count() == 0


def test_a_paper_without_a_date_says_which_year_it_counts_for(open_inbox):
    page = open_inbox(Papers(papers=[receipt_paper(), receipt_paper("PNODAY", date=None), paper("PWAITS", "a.jpg", "waiting", _looks=9)]), "#/documents", ready="#ed-find")
    rows = page.locator("#ed-found > li").all_inner_texts()
    assert ["No date was read, so it counts as 2026." in r for r in rows] == [False, True, False]


def test_a_year_can_be_saved(open_inbox):
    page = open_inbox(Papers(), "#/documents", ready="#ed-find")
    page.evaluate("""() => { const s = document.getElementById('ed-export-year'); s.innerHTML = '<option>2026</option><option>2025</option>'; EditionDocuments.mount(); }""")
    page.wait_for_selector("#ed-export:not([hidden])")
    assert page.get_attribute("#ed-export", "href") == "/api/edition/documents/export?year=2026"
    assert page.inner_text("#ed-export") == "Save 2026"
    page.select_option("#ed-export-year", "2025")
    page.wait_for_selector("#ed-export", state="hidden")
    assert page.inner_text("#ed-export-none") == "There are no papers of 2025."


# -- Settings: the folder, and an AI that reads pages -------------------------------------


def _settings(page, section):
    page.evaluate("id => SettingsPage.showSetting(id)", section)
    page.evaluate(SETTLE)
    return page.locator(f"#{section}")


@pytest.fixture(name="open_settings")
def open_settings_fixture(open_inbox, monkeypatch):
    monkeypatch.setitem(API, "/api/settings/unreadable-secrets", {"keys": []})

    def start(inbox, ai=None, **more):
        page = open_inbox(inbox, "#/documents", ready="#ed-find", **more)
        (ai or AI()).on(page)
        page.evaluate("App.navigate('#/settings')")
        page.wait_for_selector("#settings-edition-ai", state="attached")
        page.wait_for_function("() => !document.getElementById('ed-ai-now').textContent.startsWith('Checking')")
        page.evaluate(SETTLE)
        return page

    return start


def test_a_folder_is_chosen_and_stopped(open_settings):
    inbox = Papers()
    page = open_settings(inbox)
    section = _settings(page, "settings-edition-folder")
    assert "Off. No folder is looked at." in section.inner_text()
    offered = inbox.folder["offered"]
    assert page.input_value("#ed-folder-path") == offered
    page.click("#ed-folder-use")
    _says(page, "PraxeumBooks takes in what is saved in " + offered, "#ed-folder")
    section.get_by_role("button", name="Stop").click()
    _says(page, "Off. No folder is looked at.", "#ed-folder")
    assert inbox.calls == [("PUT", "/folder", {"on": True, "folder": offered}), ("PUT", "/folder", {"on": False})]


def test_a_folder_says_what_is_wrong_with_it(open_settings):
    inbox = Papers()
    inbox.folder.update(folder="D:\\Scans <b>", on=True, only_in_cloud=3, problems=[{"name": "", "why": "This folder cannot be opened."}, {"name": "scan<1>.pdf", "why": "It is larger than 25 MB."}])
    page = open_settings(inbox)
    said = _settings(page, "settings-edition-folder").inner_text()
    assert "D:\\Scans <b>" in said and "This folder cannot be opened." in said and "scan<1>.pdf: It is larger than 25 MB." in said
    assert "3 files are only in the cloud." in said and "Always keep on this device" in said


def test_a_backup_over_1_gb_can_be_restored_from_a_file(open_settings):
    from app.edition import documents

    page = open_settings(Papers(), AI())
    assert page.evaluate("SettingsPage.RESTORE_FILE_MAX") == documents.BACKUP_MOST
    sent = []
    page.route("**/api/backups/restore/upload**", lambda route: (sent.append(route.request.url), route.fulfill(status=422, json={"detail": "not a backup"})))
    choose = "size => { const f = new File(['x'], 'harbor.sqlite'); Object.defineProperty(f, 'size', { value: size }); return SettingsPage.restoreFromFile({ files: [f], value: 'x' }); }"
    page.evaluate(choose, 1.2 * 1024**3)
    assert len(sent) == 1
    page.evaluate(choose, documents.BACKUP_MOST + 1)
    assert len(sent) == 1 and "This file is larger than 20 GB" in page.inner_text("#toast-container")


def test_a_server_offers_no_folder(open_settings):
    inbox = Papers()
    inbox.folder["available"] = False
    page = open_settings(inbox)
    assert _settings(page, "settings-edition-ai").is_visible()
    assert page.is_hidden("#settings-edition-folder")


@pytest.mark.parametrize("ai, may, said", [
    ({}, False, "connect a pay-per-use key or an AI on this computer first. Your Claude plan is not used for this."),
    (dict(provider="anthropic", model="claude-sonnet-5-6"), True, "a photo without readable words goes with everything that is on it. A page costs about 2 cents. It counts toward the limit below. For a vendor it has not seen before"),
    (dict(provider="local", model="qwen3:14b"), True, "with the vendor's name and the names of your categories and nothing else."),
])
def test_an_ai_reads_pages_only_when_it_was_let(open_settings, ai, may, said):
    ai = AI(**ai)
    page = open_settings(Papers(), ai)
    _settings(page, "settings-edition-ai")
    box = page.locator("#ed-ai-pages")
    assert not box.is_checked() and box.is_enabled() == may
    assert said in page.inner_text("#ed-ai-pages-help")
    if may:
        box.check()
        page.evaluate(SETTLE)
        assert ("PUT", "/edition/ai", {"pages": True}) in ai.calls and box.is_checked()


def test_claude_code_sees_uncovered_photos_only_when_it_was_let(open_settings):
    ai = AI()
    page = open_settings(Papers(), ai)
    _settings(page, "settings-edition-ai")
    assert page.is_hidden("#ed-ai-photos"), "nobody asks for it before Claude Code is connected"
    page.evaluate("() => { EditionAI.live = true; EditionAIPage.draw(); }")
    assert not page.is_checked("#ed-ai-photos")
    page.check("#ed-ai-photos")
    page.evaluate(SETTLE)
    assert ("PUT", "/edition/ai", {"assistant_photos": True}) in ai.calls


def test_a_bookkeeper_does_not_let_an_ai_read_pages(open_settings):
    page = open_settings(Papers(), AI(provider="anthropic", model="claude-sonnet-5-6"), role="bookkeeper")
    _settings(page, "settings-edition-ai")
    assert page.is_disabled("#ed-ai-pages") or page.is_hidden("#ed-ai-pages")


# -- how it looks and how fast it is ----------------------------------------------------------


PLACES = [("#/inbox", ".ed-tabs"), ("#/inbox/HARBR3", "#ed-item"), ("#/inbox/STATE4", "#ed-item"), ("#/documents/PQUOTE", "#ed-doc"), ("#/documents/PLOCKD", "#ed-doc"), ("#/documents", "#ed-find")]
SIDEWAYS = """() => [...document.querySelectorAll('#content, #modal, #modal-body, .ed-drop, .ed-item')].filter(el => el.offsetParent && el.scrollWidth > el.clientWidth + 1).map(el => el.id || el.className)"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_every_text_can_be_read(open_inbox, theme):
    page = open_inbox(Papers())
    _theme(page, theme)
    swept = {}
    for at, ready in PLACES:
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        if at.endswith("STATE4"):
            page.click('[data-line="4"] .ed-line')
            page.evaluate(SETTLE)
        swept[theme, at] = page.evaluate(PAGE_SWEEP)
    assert any("SQ *TIDE COFFEE" in it["text"] for it in swept[theme, "#/inbox/STATE4"])
    assert below_threshold(swept) == []


@pytest.mark.parametrize("width, size", [(390, "100"), (390, "150"), (1280, "150")])
def test_nothing_sticks_out_on_a_phone_or_in_large_text(open_inbox, width, size):
    page = open_inbox(Papers(), width=width, height=844)
    page.evaluate("size => { document.documentElement.dataset.textSize = size; }", size)
    for at, ready in PLACES:
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        assert page.evaluate(SIDEWAYS) == [], at


def test_on_a_phone_the_paper_is_above_and_can_be_folded_away(open_inbox):
    page = open_inbox(Papers(), width=390, height=844)
    _look(page, "SHELL2")
    top = "s => document.querySelector(s).getBoundingClientRect().top"
    assert page.evaluate(top, ".ed-paper") < page.evaluate(top, "#ed-item")
    fold = page.locator(".ed-paper__fold")
    assert fold.get_attribute("aria-expanded") == "true"
    fold.click()
    assert page.is_hidden("#ed-paper-view") and fold.inner_text() == "Show the paper" and fold.get_attribute("aria-expanded") == "false"


def test_every_field_and_button_has_a_name(open_inbox):
    page = open_inbox(Papers())
    for at, ready in PLACES:
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        root = "#page-content" if at in ("#/inbox", "#/documents") else "#modal-body"
        for role in ("button", "textbox", "combobox", "checkbox", "spinbutton", "radio", "link", "img"):
            assert page.locator(root).get_by_role(role, name=re.compile(r"^\s*$")).count() == 0, (at, role)


def test_two_hundred_papers_stay_quick(open_inbox):
    refs = [f"R{n:05}" for n in range(200)]
    inbox = Papers(items=[receipt_item(r, "P" + r[1:]) for r in refs], papers=[receipt_paper("P" + r[1:]) for r in refs])
    page = open_inbox(inbox)
    assert page.locator(".ed-card").count() == 200
    # drawing the list again, and going on to the next: the page's own work
    took = page.evaluate("""async () => { const t = performance.now(); for (let n = 0; n < 5; n += 1) { EditionInbox._drawList(await API.get('/edition/inbox?group=open')); document.body.offsetHeight; } return (performance.now() - t) / 5; }""")
    assert took < 400, took
    _look(page, "R00000")
    page.evaluate(SEEN)
    page.click("#ed-item [type=submit]")
    page.wait_for_selector('#ed-item[data-ref="R00001"]')
    assert len([c for c in inbox.calls if c[1].endswith("approve")]) == 1


def test_a_category_is_an_account_as_it_is_written(open_inbox, monkeypatch):
    monkeypatch.setitem(API, "/api/accounts", API["/api/accounts"] + [{"id": 5, "name": "Fuel", "account_number": "6200"}])
    inbox = Papers()
    page = open_inbox(inbox)
    _look(page, "SHELL2")
    page.evaluate("() => { const s = document.getElementById('ed-field-2'); s.value = '5'; s.dispatchEvent(new Event('change', { bubbles: true })); }")
    page.click("#ed-item [type=submit]")
    page.wait_for_function("() => document.getElementById('toast-container').textContent.includes('Changed.')")
    assert inbox.calls[0][2]["fields"] == {"1.body.expense_account_id": 5}


# -- the dialog, moved and resized by the person (upstream's dialog_frame.js) ------

PLACES = """() => { const r = s => { const b = document.querySelector(s).getBoundingClientRect(); return { left: b.left, right: b.right, top: b.top, bottom: b.bottom, width: b.width, height: b.height }; };
    return { modal: r('#modal'), paper: r('.ed-paper'), view: r('#ed-paper-view'), entry: r('#ed-item'), fold: document.querySelector('.ed-paper__fold').checkVisibility() }; }"""


def _drag(page, start, by):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move(start[0] + by[0] / 2, start[1] + by[1] / 2)
    page.mouse.move(start[0] + by[0], start[1] + by[1])
    page.mouse.up()
    page.evaluate(SETTLE)


def test_a_paper_and_its_entry_follow_the_dialogs_size(open_inbox):
    page = open_inbox(Papers(), width=1400, height=900)
    _look(page, "SHELL2")
    usual = page.evaluate(PLACES)
    assert usual["paper"]["right"] <= usual["entry"]["left"] and not usual["fold"]
    # as large as the window: still side by side, and both wider
    page.click("#modal-fill-btn")
    page.evaluate(SETTLE)
    filled = page.evaluate(PLACES)
    assert filled["paper"]["right"] <= filled["entry"]["left"] and filled["view"]["width"] > usual["view"]["width"]
    assert filled["view"]["bottom"] <= 900, "the whole page of the paper is in the window"
    page.click("#modal-fill-btn")
    # narrow: the paper above the entry, as in a narrow window
    m = page.evaluate(PLACES)["modal"]
    _drag(page, (m["right"] + 4, m["top"] + m["height"] / 2), (-(m["width"] - 520), 0))
    narrow = page.evaluate(PLACES)
    assert narrow["modal"]["width"] < 540 and narrow["fold"]
    assert narrow["paper"]["bottom"] <= narrow["entry"]["top"] and narrow["entry"]["right"] <= narrow["modal"]["right"]
    page.click(".ed-paper__fold")
    assert page.is_hidden("#ed-paper-view")
    page.click(".ed-paper__fold")
    # low and wide: the paper keeps within the dialog's height
    m = page.evaluate(PLACES)["modal"]
    _drag(page, (m["right"] + 4, m["top"] + m["height"] / 2), (480, 0))
    m = page.evaluate(PLACES)["modal"]
    _drag(page, (m["left"] + m["width"] / 2, m["bottom"] + 4), (0, -(m["height"] - 440)))
    low = page.evaluate(PLACES)
    assert not low["fold"] and low["view"]["height"] < low["modal"]["height"], low
    assert low["view"]["bottom"] <= low["modal"]["bottom"]
    # and what was typed is still there after all that
    assert page.input_value('#ed-item input[type="date"]')
