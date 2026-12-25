"""Contact support in a real browser: the top bar button and the About link
open the Beeon.net page, also for a read-only sign-in, and nothing about the
books is asked for or sent (the opener is also tested in
tests/js/support_page.test.cjs)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401  (the fixture)

RECORD = """() => {
    window.__opened = [];
    window.open = (url) => { window.__opened.push(url); return null; };
}"""


@pytest.mark.parametrize("role", ["admin", "readonly"])
def test_contact_support_opens_the_beeon_page(browser, role):
    page = _open(browser, 1280, 900, "#/")
    try:
        asked = []
        page.on("request", lambda r: asked.append(r.url) if "/support/" in r.url else 0)
        page.evaluate("(role) => App.setRole(role)", role)
        page.evaluate(RECORD)
        page.click("#support-btn")
        page.evaluate("document.getElementById('splash-support-link').click()")
        assert page.evaluate("window.__opened") == ["https://beeon.net/craft/"] * 2
        assert asked == []
    finally:
        page.close()
