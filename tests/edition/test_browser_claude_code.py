"""Settings, Connections, AI assistant (Claude Code), in a real browser."""

import json
import os
import re

import pytest

pytest.importorskip("playwright.sync_api")

from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401  (the fixture)


def test_connect_shows_the_command_once_and_disconnect_revokes(browser):
    page = _open(browser, 1280, 900, "#/")
    tokens, made = [], []

    def answer(route):
        request = route.request
        if request.method == "POST":
            made.append(json.loads(request.post_data))
            tokens.append(
                {**made[-1], "id": len(made), "is_active": True, "token_hint": "sbp_x"}
            )
            body = {**tokens[-1], "token": "sbp_secret"}
        elif request.method == "PUT":
            tokens[-1]["is_active"] = json.loads(request.post_data)["is_active"]
            body = tokens[-1]
        else:
            body = tokens
        route.fulfill(
            status=200, content_type="application/json", body=json.dumps(body)
        )

    page.route("**/api/tokens**", answer)
    try:
        page.on("dialog", lambda d: d.accept())
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_selector("#settings-claude-code", state="attached")
        page.wait_for_function(
            "() => !document.getElementById('settings-claude-code').hidden"
        )
        # upstream's relay is nowhere on the page, and AI Insights is
        shown = page.inner_html("#page-content")
        for gone in ("settings-switchboard", "switchboard-relay", "sbplive"):
            assert gone not in shown, gone
        assert 'id="settings-ai"' in shown
        page.evaluate("EditionAI.connect()")
        page.wait_for_function(
            "() => !document.getElementById('claude-code-reveal').hidden"
        )
        command = page.text_content("#claude-code-command")
        assert re.fullmatch(
            r"claude mcp add --scope user --transport http praxeumbooks "
            r'http://\S+/api/mcp --header "Authorization: Bearer sbp_\S+"',
            command,
        ), command
        page.wait_for_function(
            "() => document.getElementById('claude-code-state')"
            ".textContent.includes('is connected')"
        )
        if os.environ.get("CLAUDE_CODE_SHOT"):
            page.evaluate("SettingsPage.openGroup('connections')")
            page.evaluate(
                "document.getElementById('settings-claude-code').scrollIntoView()"
            )
            page.screenshot(path=os.environ["CLAUDE_CODE_SHOT"])
        assert made == [{"label": "AI assistant (Claude Code)", "role": "readonly"}]
        page.evaluate(
            "() => document.querySelector('#claude-code-state button.btn-secondary').click()"
        )
        page.wait_for_function(
            "() => !document.getElementById('claude-code-state')"
            ".textContent.includes('is connected')"
        )
        assert page.evaluate("document.getElementById('claude-code-reveal').hidden")
    finally:
        page.close()
