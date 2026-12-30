"""In a real browser: the card Claude Code completed, the way back from it, a
photo it may not see, money back, a new vendor's category, and a bank's own
file dropped on the Inbox."""

import json

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.ai_fake import AI  # noqa: E402
from tests.edition.documents_fake import Papers, _card_field, paper, receipt_item, receipt_paper, waits  # noqa: E402
from tests.edition.inbox_fake import OK, step  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE, browser_fixture, open_inbox_fixture  # noqa: E402,F401
from tests.edition.test_browser_papers import SIDEWAYS, _files, _look, _says  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold  # noqa: E402

WHO = "AI assistant (Claude Code)"
FILLED = {"level": "look", "code": "filled_in", "text": "Claude Code filled in what PraxeumBooks could not tell: the category. Compare it with the paper."}


class Completed(Papers):
    """The app's own card was replaced by one of Claude Code's."""

    def __init__(self):
        old = receipt_item("OWNCA2", "PSHELL", state="replaced", reason="Claude Code filled in this card, and its own card took the place of this one. It is in your Inbox.",
                           history=[{"at": "2026-12-24T17:42:00+00:00", "event": "proposed", "actor": "PraxeumBooks", "data": {}}, {"at": "2026-12-24T17:43:00+00:00", "event": "replaced", "actor": WHO, "data": {"by": "SHELL2"}}])
        new = receipt_item(state="needs_you", tier="single", reason="The AI chose the category Fuel. None of your own entries or rules says so yet.", checks=[{**OK, "text": "Fine."}, FILLED])
        new.update(origin="ai", proposer=WHO)
        super().__init__(items=[old, new], papers=[receipt_paper()])

    def _answer(self, method, path, query, body):
        said = super()._answer(method, path, query, body)
        if path == "/inbox":
            said[1]["items"] = [i for i in said[1]["items"] if i["state"] != "replaced"]
        if path.endswith("/reject"):
            old = self.find("OWNCA2")
            old.update(state="needs_you", reason="Choose a category.")
            self.paper("PSHELL")["item"] = waits("OWNCA2")
            return 200, {"ref": "SHELL2", "state": "rejected", "back": "OWNCA2"}
        return said


def _with_claude(open_inbox, inbox, role="admin", assistant="Claude Code"):
    ai = AI(assistant=assistant)

    def handle(route):
        return ai.handle(route) if route.request.url.endswith("/api/edition/ai") else Papers.handle(inbox, route)

    inbox.handle = handle
    return open_inbox(inbox, role=role)


def test_a_card_claude_code_completed_and_the_way_back(open_inbox):
    page = open_inbox(Completed())
    assert page.locator("#ed-open .ed-card").count() == 1 and page.locator("#ed-open .ed-pick").count() == 0
    form = _look(page, "SHELL2")
    assert FILLED["text"] in form.inner_text() and "Prepared by AI assistant (Claude Code)" in form.inner_text()
    form.get_by_role("button", name="Not this").click()
    page.wait_for_selector('#ed-open [data-ref="OWNCA2"]')
    assert page.locator('#ed-open [data-ref="SHELL2"]').count() == 0
    assert "The card PraxeumBooks made of this paper is back." in page.inner_text("#toast-container")


def test_the_card_that_was_replaced_leads_to_the_new_one(open_inbox):
    page = open_inbox(Completed())
    form = _look(page, "OWNCA2")
    said = form.inner_text()
    assert "Claude Code filled in this card" in said and form.locator(".ed-actions button").all_inner_texts() == ["Close"]
    form.locator("summary", has_text="History").click()
    assert "Filled in by AI assistant (Claude Code), on a card that took the place of this one" in form.inner_text()
    form.get_by_role("link", name="Look at the new card").click()
    page.wait_for_selector('#ed-item[data-ref="SHELL2"]')


@pytest.mark.parametrize("role", ["admin", "bookkeeper"])
def test_a_photo_the_assistant_may_not_see(open_inbox, role):
    line = "Claude Code may not look at this one: PraxeumBooks found no words it can read on the page, so it cannot cover bank and tax numbers there."
    inbox = Papers(items=[receipt_item(state="needs_you", reason="Choose a category.", not_shown=True)], papers=[receipt_paper(not_shown=True), paper("PDARK2", "IMG_1.jpg", not_shown=True), paper("PQUOTE", "quote.jpg", not_shown=False)])
    page = _with_claude(open_inbox, inbox, role)
    says = {c.get_attribute("data-ref"): c.inner_text() for c in page.locator("#ed-open .ed-card").all()}
    assert line in says["PDARK2"] and line in says["SHELL2"] and "may not look" not in says["PQUOTE"]
    links = page.locator("#ed-open a", has_text="Allow such pages in Settings").count()
    assert links == (2 if role == "admin" else 0)
    assert line in _look(page, "SHELL2").inner_text() and line in _look(page, "PDARK2", "#ed-doc", "#/documents/").inner_text()
    nobody = _with_claude(open_inbox, inbox, role, assistant="")
    assert nobody.locator("#ed-open .ed-card").count() == 3 and "may not look" not in nobody.inner_text("#ed-open")


NEW = {"rows": [], "steps": [{"position": 1, "title": "New vendor: Print Co."}, {"position": 2, "title": "Expense"}],
       "fields": [_card_field("1.body.name", "New vendor: name", "text", "Print Co."), _card_field("1.body.default_expense_account_id", "New vendor: usual category", "account", None, False),
                  _card_field("2.body.date", "Expense: date", "date", "2026-12-22"), _card_field("2.body.expense_account_id", "Expense: category", "account", None), _card_field("2.body.amount", "Expense: amount", "money", "42.50")]}  # fmt: skip


def test_the_usual_category_is_shown_for_the_first_entry_too(open_inbox):
    inbox = Papers(items=[receipt_item(title="Expense: Print Co., $42.50", state="needs_you", reason="Choose a category.", card=NEW, steps=[step(1, "/api/vendors"), step(2, "/api/expenses")], checks=[
        {"level": "stop", "code": "needs", "text": "Choose a category.", "field": "2.body.expense_account_id"}])], papers=[receipt_paper()])
    page = open_inbox(inbox)
    form = _look(page, "SHELL2")
    more = form.locator(".ed-more-fields summary")
    if more.count():
        more.click()
    keys = [f["key"] for f in NEW["fields"]]
    usual, own = (f"#ed-field-{keys.index(k)}" for k in ("1.body.default_expense_account_id", "2.body.expense_account_id"))
    choose = lambda at, n: page.evaluate("([at, n]) => { const s = document.querySelector(at); s.value = s.options[n].value; s.dispatchEvent(new Event('change', { bubbles: true })); }", [at, n])  # noqa: E731
    choose(usual, 1)
    first = page.input_value(usual)
    assert first and page.input_value(own) == first and form.locator('[type="submit"]').inner_text() == "Save the change"
    assert page.evaluate("at => document.querySelector(at).closest('form').checkValidity()", own), "nothing is asked for a second time"
    choose(usual, 0)
    assert page.input_value(own) == "", "it follows as long as nobody chose there"
    choose(own, 1)
    choose(usual, 0)
    assert page.input_value(own) == first


def test_money_back_is_a_kind_a_person_can_say(open_inbox):
    page = open_inbox(Papers())
    form = _look(page, "PQUOTE", "#ed-doc", "#/documents/")
    assert [t.strip() for t in form.locator(".ed-mode").all_inner_texts()] == ["Receipt", "Bill", "Vendor credit", "Money back", "Statement"]
    inbox = Papers(items=[], papers=[paper("PSAID2", "slip.jpg", kind="credit", item={"ref": "X", "state": "rejected"})])
    form = _look(open_inbox(inbox), "PSAID2", "#ed-doc", "#/documents/")
    assert form.locator(".ed-mode").count() == 5, "after a Not this it can be said what it is instead"


@pytest.mark.parametrize("answer", [True, False])
def test_a_file_from_the_bank_is_asked_about_and_goes_to_the_bank_page(open_inbox, answer):
    inbox = Papers(items=[], papers=[])
    inbox.refuse_file["december.ofx"] = 200, {"bank_file": {"id": 3, "account_id": 7, "name": "Checking", "last4": "4417", "lines": 23}}
    page, sent, asked = open_inbox(inbox), [], []
    page.route("**/api/bank-import/import/**", lambda r: (sent.append(r.request.url), r.fulfill(status=200, content_type="application/json", body=json.dumps({"imported": 21, "skipped": 2, "matched": 1, "total": 23}))))
    on_question(page, lambda q: (asked.append(q.message), q.accept() if answer else q.dismiss()))
    page.set_input_files("#ed-files", _files("december.ofx"))
    _says(page, "went to the bank page" if answer else "Nothing was taken from this file.")
    assert asked[0].startswith("december.ofx is a file from your bank with 23 lines of Checking, ending 4417. Put them on the bank page of that account?")
    assert [u.rsplit("/", 1)[1] for u in sent] == (["3"] if answer else [])
    # found without dragging, and heard as what it is
    assert ".ofx" in page.get_attribute("#ed-files", "accept") and "or your bank's OFX, QFX or QBO file" in page.inner_text("#ed-drop")
    heard = page.text_content("#ed-drop-heard")
    assert ("21 lines went to the bank page" in heard and "not taken as usual" not in heard) if answer else "1 not taken as usual, see the list." in heard
    if answer:
        _says(page, "21 lines went to the bank page of Checking, ending 4417. 2 were there already. 1 belongs to an entry in your books.")
        assert page.get_attribute("#ed-drop-now a", "href") == "#/banking/7"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 390])
def test_the_new_lines_can_be_read_everywhere(open_inbox, scheme, width):
    inbox = Completed()
    inbox.papers.append(paper("PDARK2", "IMG_1.jpg", not_shown=True))
    page = _with_claude(open_inbox, inbox)
    page.set_viewport_size({"width": width, "height": 900})
    _theme(page, scheme)
    swept = {}
    for name, go in {"list": lambda: page.evaluate("App.navigate('#/inbox')"), "new": lambda: _look(page, "SHELL2"), "old": lambda: _look(page, "OWNCA2"), "photo": lambda: _look(page, "PDARK2", "#ed-doc", "#/documents/")}.items():
        go()
        page.evaluate(SETTLE)
        swept[scheme, name] = page.evaluate(PAGE_SWEEP)
        assert page.evaluate(SIDEWAYS) == [], name
    assert below_threshold(swept) == []


assert AI
