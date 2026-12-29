"""Settings, Connections, AI assistant (Claude Code), in a real browser."""

import json
import re

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401  (the fixture)

LABEL = "AI assistant (Claude Code)"


def _settings(browser, tokens, may, made):
    """Settings over /api/tokens and /api/edition/connections kept in `tokens`
    and `may`; every write is noted in `made`."""
    page = _open(browser, 1280, 900, "#/")

    def answer(route):
        request, body = route.request, None
        path = request.url.split("/api")[1]
        sent = json.loads(request.post_data) if request.post_data else None
        if request.method != "GET":
            made.append((request.method, path, sent))
        if path.startswith("/edition/connections"):
            if sent:
                may[path.rsplit("/", 1)[1]] = sent["scope"]
            body = may
        elif request.method == "POST":
            tokens.append({**sent, "id": len(tokens) + 1, "is_active": True, "token_hint": "sbp_x"})
            may[str(len(tokens))] = "read"
            body = {**tokens[-1], "token": "sbp_secret"}
        elif request.method == "PUT":
            tokens[int(path.rsplit("/", 1)[1]) - 1]["is_active"] = sent["is_active"]
            may.pop(path.rsplit("/", 1)[1])
            body = {}
        else:
            body = tokens
        route.fulfill(json=body)

    page.route("**/api/tokens**", answer)
    page.route("**/api/edition/connections**", answer)
    on_question(page, lambda d: d.accept())
    page.evaluate("location.hash = '#/settings'")
    page.wait_for_selector("#settings-claude-code", state="attached")
    _open_group(page)
    page.wait_for_function("() => !document.getElementById('settings-claude-code').hidden")
    return page


def _says(page, words):
    page.wait_for_function(
        "words => document.getElementById('claude-code-state').innerText.replace(/\\s+/g, ' ').includes(words)",
        arg=words,
    )


def _open_group(page):
    # its place is under the choice "My Claude plan"
    page.evaluate("SettingsPage.showSetting('settings-claude-code')")


def test_connect_shows_the_command_once_and_disconnect_revokes(browser):
    tokens, may, made = [], {}, []
    page = _settings(browser, tokens, may, made)
    try:
        # upstream's relay is nowhere on the page, and AI Insights is
        shown = page.inner_html("#page-content")
        for gone in ("settings-switchboard", "switchboard-relay", "sbplive"):
            assert gone not in shown, gone
        assert 'id="settings-ai"' in shown
        assert "posts at once" not in shown
        assert "Claude never changes your books by itself" in shown
        _open_group(page)
        page.get_by_role("button", name="Connect Claude Code").click()
        page.wait_for_function(
            "() => !document.getElementById('claude-code-reveal').hidden"
        )
        command = page.text_content("#claude-code-command")
        assert re.fullmatch(
            r"claude mcp add --scope user --transport http praxeumbooks "
            r'http://\S+/api/mcp --header "Authorization: Bearer sbp_\S+"',
            command,
        ), command
        # the first time, the name may be another company's
        assert page.is_hidden("#claude-code-again")
        _says(page, "is connected: it only reads")
        assert made == [("POST", "/tokens", {"label": LABEL, "role": "readonly"})]
        page.get_by_role("button", name=f"Disconnect {LABEL}").click()
        page.wait_for_function(
            "() => !document.getElementById('claude-code-state')"
            ".textContent.includes('is connected')"
        )
        assert page.evaluate("document.getElementById('claude-code-reveal').hidden")
        # Claude Code still has the name: it refuses the command until it is removed
        page.get_by_role("button", name="Connect Claude Code").click()
        page.wait_for_selector("#claude-code-again")
        assert "claude mcp remove --scope user praxeumbooks" in page.inner_text("#claude-code-again")
    finally:
        page.close()


def test_preparing_work_is_a_choice_and_never_a_role_that_writes(browser):
    tokens, may, made = [], {}, []
    page = _settings(browser, tokens, may, made)
    try:
        _open_group(page)
        choices = page.locator("#claude-code-may option").all_inner_texts()
        assert choices == ["only read", "read and prepare work for my Inbox"]
        page.get_by_label("Claude may").select_option("propose")
        page.get_by_role("button", name="Connect Claude Code").click()
        _says(page, "is connected: it reads and prepares work for your Inbox")
        assert made == [
            ("POST", "/tokens", {"label": LABEL, "role": "readonly"}),
            ("PUT", "/edition/connections/1", {"scope": "propose"}),
        ]
    finally:
        page.close()


def test_each_connection_says_what_the_server_lets_it_do_and_can_be_switched(browser):
    """The list is the server's: an older token of the bookkeeper role prepares
    work now, and an ordinary token is no AI connection."""
    token = {"is_active": True, "token_hint": "x", "last_used_at": None}
    tokens = [
        {**token, "id": 1, "label": LABEL, "role": "bookkeeper"},
        {**token, "id": 2, "label": "AI assistant in the office", "role": "readonly"},
        {**token, "id": 3, "label": "Web shop", "role": "bookkeeper"},
    ]
    may, made = {"1": "propose", "2": "read"}, []
    page = _settings(browser, tokens, may, made)
    try:
        _open_group(page)
        _says(page, f"{LABEL} is connected: it reads and prepares work for your Inbox")
        _says(page, "AI assistant in the office is connected: it only reads")
        assert "Web shop" not in page.inner_text("#claude-code-state")
        page.get_by_role("button", name=f"Let it only read: {LABEL}").click()
        _says(page, f"{LABEL} is connected: it only reads")
        page.get_by_role("button", name="Let it prepare work: AI assistant in the office").click()
        _says(page, "AI assistant in the office is connected: it reads and prepares")
        assert made == [
            ("PUT", "/edition/connections/1", {"scope": "read"}),
            ("PUT", "/edition/connections/2", {"scope": "propose"}),
        ]
    finally:
        page.close()
