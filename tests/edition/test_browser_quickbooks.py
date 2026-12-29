"""Interoperability: what a person sees before Import when the QuickBooks
lists' balances and a report bring the same money. The page is the real one,
and so are the server's answers (made in the test's own books)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question, questions_answered  # noqa: E402
from tests.edition.test_quickbooks import LISTS, lists, opening, report, send, void  # noqa: E402
from tests.qb_ledger_files import post  # noqa: E402
from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401  (the fixture)

BEFORE, AFTER = "This would count the same money twice.", "The same money is in your books twice now."


@pytest.fixture(name="start")
def start_fixture(browser, client, db_session, seed_accounts):
    pages = []

    def start(data=None, answers=None, width=1280):
        page = _open(browser, width, 900, "#/iif")
        pages.append(page)
        page.errors, page.sent, page.file = [], [], data
        page.on("pageerror", lambda e: page.errors.append(str(e)))

        def reports(route):
            dry = route.request.url.endswith("dry_run=1")
            page.sent.append("dry" if dry else "import")
            route.fulfill(json=send(client, page.file, dry=True) if dry else post(client, page.file, answers).json())

        def iif(route):
            to = route.request.url.rsplit("/", 1)[-1]
            page.sent.append(to)
            route.fulfill(json=lists(client, to=to))

        page.route("**/api/csv/import/qb-report*", reports)
        page.route("**/api/iif/*", iif)
        page.wait_for_selector("#qbcsv-file-input", state="attached")
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


def _dry_run(page):
    page.set_input_files("#qbcsv-file-input", files=[{"name": "2024.csv", "mimeType": "text/csv", "buffer": b"x"}])
    page.click("#qbcsv-dry-run-btn")
    page.wait_for_selector("#qbcsv-import-result .iif-results")


def _top(page, box):
    """What stands first in the box, and how often the sentence is in it."""
    return page.evaluate("""box => { const b = document.querySelector(box); return [b.firstElementChild.className, b.textContent.split('the same money').length + b.textContent.split('The same money').length - 2]; }""", box)


@pytest.mark.parametrize("width", [1280, 390])
def test_said_above_the_result_and_asked_at_import(start, client, db_session, width):
    lists(client)
    page = start(report(), width=width)
    _dry_run(page)
    said = page.locator("#qbcsv-import-result .ed-twice")
    assert said.inner_text().startswith(BEFORE) and "press Void" in said.inner_text()
    assert _top(page, "#qbcsv-import-result") == ["ed-twice", 1]
    box = said.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width, "read without moving the page sideways"
    # No is the way out: nothing is sent, and Import can be pressed again
    on_question(page, lambda q: q.dismiss())
    page.click("#qbcsv-import-btn")
    questions_answered(page)
    assert page.sent == ["dry"] and page.is_enabled("#qbcsv-import-btn")
    asked = []
    on_question(page, lambda q: (asked.append(q.message), q.accept()))
    page.click("#qbcsv-import-btn")
    page.wait_for_function("words => document.querySelector('.ed-twice')?.textContent.startsWith(words)", arg=AFTER)
    assert page.sent == ["dry", "import"] and "this money would count twice" in asked[0]
    # put right, the next report is not asked about
    void(client, opening(db_session))
    page.file = report(2025)
    _dry_run(page)
    assert said.count() == 0
    page.click("#qbcsv-import-btn")
    page.wait_for_function("document.querySelector('#qbcsv-result-title')?.textContent === 'Results'")
    assert len(asked) == 1 and page.sent[2:] == ["dry", "import"]


def test_said_above_the_problems_and_asked_at_their_import(start, client):
    """The list can be long, and its Import stands under it."""
    lists(client)
    page = start(report(owner="Someone New"), {"accounts": {"Someone New": "equity"}})
    _dry_run(page)
    assert _top(page, "#qbcsv-import-result") == ["ed-twice", 1]
    on_question(page, lambda q: q.dismiss())
    page.click("#qbr-import")
    questions_answered(page)
    assert page.sent == ["dry"] and page.is_enabled("#qbr-import")
    on_question(page, lambda q: q.accept())
    page.click("#qbr-import")
    page.wait_for_function("words => document.querySelector('.ed-twice')?.textContent.startsWith(words)", arg=AFTER)


def test_the_lists_after_the_report(start, client):
    lists(client, LISTS.replace("100.00", "0"))
    post(client, report())
    page = start()
    page.set_input_files("#iif-file-input", files=[{"name": "lists.iif", "mimeType": "text/plain", "buffer": b"x"}])
    page.click("text=Validate")
    page.wait_for_selector("#iif-validation-result .ed-twice")
    assert _top(page, "#iif-validation-result") == ["ed-twice", 1]
    on_question(page, lambda q: q.dismiss())
    page.click("#iif-import-btn")
    questions_answered(page)
    assert page.sent == ["validate"]
    on_question(page, lambda q: q.accept())
    page.click("#iif-import-btn")
    page.wait_for_selector("#iif-import-result .ed-twice")
    assert page.locator(".ed-twice").count() == 1 and page.inner_text(".ed-twice").startswith(AFTER)
