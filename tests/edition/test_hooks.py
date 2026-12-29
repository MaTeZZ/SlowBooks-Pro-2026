"""The edition's hooks in upstream's files. An update that loses one stops here
(release check 3): each is proven by what the running app does, not by a line."""

from pathlib import Path

from starlette.middleware.gzip import GZipMiddleware

from app.edition.layer import EditionLayer
from app.main import _role_allows, app
from tests import test_no_native_dialogs as native


def test_h1_the_layer_is_the_innermost_one():
    layers = [m.cls for m in app.user_middleware]
    assert layers[-1] is EditionLayer, "inside the sign-in gate and inside gzip"
    assert layers[-2] is GZipMiddleware


def test_h3_the_ai_door_opens_for_every_role():
    for role in ("readonly", "bookkeeper", "accountant"):
        assert _role_allows(role, "POST", "/api/mcp")
    assert not _role_allows("readonly", "POST", "/api/vendors")


def test_h4_the_page_loads_the_editions_scripts():
    """After app.js, whose routes they add to, and before bootstrap.js, which starts the app.
    What they do there: tests/edition/test_browser_*.py."""
    page = (Path(__file__).resolve().parents[2] / "index.html").read_text(encoding="utf-8")
    at = [page.index(f'src="/static/{name}"') for name in ("js/app.js", "edition/edition.js", "edition/schedules.js", "edition/inbox.js", "js/bootstrap.js")]
    assert at == sorted(at)
    assert 'href="/static/edition/edition.css"' in page
    # each part after the ones whose objects it adds to
    at = [page.index(f'src="/static/edition/{name}.js"') for name in ("inbox", "documents", "reminders", "statements", "tax", "month")]
    assert at == sorted(at) and at[-1] < page.index('src="/static/js/bootstrap.js"')


def test_our_scripts_ask_in_the_apps_own_box(monkeypatch):
    """As upstream's do since 2.34.0: the browser's own dialogs are headed
    with an address in the desktop app, and one asked without `await` goes
    ahead whatever the answer."""
    ours = sorted((native.ROOT / "app/static/edition").glob("*.js"))
    assert ours
    monkeypatch.setattr(native, "JS_FILES", [*native.JS_FILES, *ours])
    native.test_no_native_dialog_in_the_apps_scripts_or_pages()
    native.test_every_question_is_waited_for()
