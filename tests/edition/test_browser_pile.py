"""In a real browser: a file that holds several papers is taken apart, and what
lies in the watched folder and could not be taken in is told in the Inbox."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.documents_fake import BILL, Papers, bill_paper, paper, receipt_paper, waits  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE, browser_fixture, open_inbox_fixture  # noqa: E402,F401
from tests.edition.test_browser_papers import _look  # noqa: E402

BUTTON = '.ed-paper__bar button[onclick^="EditionPaper.split"]'


class Several(Papers):
    """Every page becomes a paper of its own."""

    def _documents(self, method, parts, query, body):
        if method == "POST" and parts[1:] == ["split"]:
            p = self.paper(parts[0])
            p.update(state="aside", shown="aside", code="apart", why="This file holds 2 papers. Each of them is a paper of its own here.", item=None)
            self.items = [i for i in self.items if i["document"] != p["ref"]]
            self.papers += [paper(f"HALF{n}", f"harbor ({n} of 2).pdf", "waiting", words=(BILL,), _looks=0) for n in (1, 2)]
            self.split = parts[0]
            return 200, {k: v for k, v in p.items() if not k.startswith("_")}
        return super()._documents(method, parts, query, body)


def test_a_file_of_several_papers_is_taken_apart(open_inbox):
    inbox = Several()
    page = open_inbox(inbox)
    page.evaluate("EditionDrop.EVERY = 40")
    _look(page, "HARBR3")
    button = page.locator(BUTTON)
    assert button.inner_text() == "Each page is its own paper"
    asked = []
    on_question(page, lambda q: (asked.append(q.message), q.accept() if len(asked) > 1 else q.dismiss()))
    button.click()
    page.wait_for_function("() => !window.__openQuestions")
    page.evaluate(SETTLE)
    assert "Make 2 papers of this file, one of each page?" in asked[0] and not hasattr(inbox, "split")
    button.click()
    page.wait_for_selector("#ed-open [data-ref='IALF2']")
    assert inbox.split == "PHARBR" and page.locator('#ed-open [data-ref="HARBR3"]').count() == 0
    _look(page, "PHARBR", "#ed-doc", "#/documents/")
    assert "This file holds 2 papers." in page.inner_text("#ed-doc")


@pytest.mark.parametrize("more, label", [({}, None), ({"several": True}, "These are two papers"), ({"several": True, "kind": "statement"}, None)])
def test_where_the_button_is(open_inbox, more, label):
    page = open_inbox(Several(papers=[receipt_paper(**more), bill_paper(item=waits("HARBR3"))]))
    _look(page, "SHELL2")
    assert page.locator(BUTTON).all_inner_texts() == ([label] if label else [])


def test_what_lies_in_the_folder_is_told_in_the_inbox(open_inbox):
    inbox = Papers()
    inbox.folder.update(on=True, problems=[{"name": "<b>letter.docx", "why": "This is a text document."}])
    page = open_inbox(inbox)
    page.wait_for_function("() => document.querySelector('#ed-drop-left').innerText")
    assert page.inner_text("#ed-drop-left").split("\n")[0] == "One file in your folder was not taken in."
    assert "<b>letter.docx: This is a text document." in page.inner_text("#ed-drop-left")
    inbox.folder.update(on=False)
    page.evaluate("App.navigate('#/customers')")
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_selector("#ed-drop-left", state="attached")
    page.evaluate(SETTLE)
    assert page.inner_text("#ed-drop-left") == ""
