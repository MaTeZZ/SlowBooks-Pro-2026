"""AI in Settings, on Analytics and the Inbox's question box, in a real
browser over the contract's answers (ai_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.ai_fake import AI  # noqa: E402
from tests.edition.inbox_fake import Inbox, item, step  # noqa: E402
from tests.test_browser_ui import API, _open  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold, browser_fixture  # noqa: E402,F401

SETTLE = "() => new Promise(done => setTimeout(done, 80))"
AI_PUT = "/edition/ai"
TOKEN = {"id": 1, "label": "AI assistant (Claude Code)", "role": "readonly", "is_active": True, "token_hint": "x", "last_used_at": None}
SHOWN = "() => [...document.querySelectorAll('.ed-ai-part')].filter(p => !p.hidden).map(p => p.dataset.choice)"


@pytest.fixture(name="open_page")
def open_page_fixture(browser, monkeypatch):
    monkeypatch.setitem(API, "/api/settings/unreadable-secrets", {"keys": []})
    monkeypatch.setitem(API, "/api/analytics/dashboard", {"period": {"name": "month", "start": "2026-12-01", "end": "2026-12-24"}, "totals": {}})
    pages = []

    def start(ai, at, ready, role=None, tokens=(), width=1280, height=900, inbox=None):
        page = _open(browser, width, height, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        on_question(page, lambda d: d.accept())
        page.inbox = inbox = inbox or Inbox()
        inbox.connections = {str(t["id"]): "read" for t in tokens}
        page.route("**/api/edition/**", inbox.handle)
        page.route("**/api/tokens", lambda route: route.fulfill(json=list(tokens)))
        ai.on(page)
        if role:
            page.evaluate("role => App.setRole(role)", role)
        page.evaluate("at => App.navigate(at)", at)
        page.wait_for_selector(ready, state="attached")
        page.evaluate(SETTLE)
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


@pytest.fixture(name="settings")
def settings_fixture(open_page):
    def start(ai, choice=None, **more):
        page = open_page(ai, "#/settings", "#settings-edition-ai", **more)
        page.evaluate("SettingsPage.showSetting('settings-edition-ai')")
        page.wait_for_function("() => !document.getElementById('ed-ai-now').textContent.startsWith('Checking')")
        if choice:
            _choose(page, choice)
        return page

    return start


def _choose(page, choice):
    page.check(f'[name="ed-ai-choice"][value="{choice}"]')
    page.evaluate(SETTLE)


def _chosen(page):
    return page.evaluate("() => document.querySelector('[name=\"ed-ai-choice\"]:checked')?.value")


def _text(page, selector):
    return " ".join(page.inner_text(selector).split())


# -- the page: which AI ----------------------------------------------------------


def test_each_choice_says_what_it_means_costs_and_where_the_words_go(settings):
    page = settings(AI())
    assert _chosen(page) is None and page.evaluate(SHOWN) == []
    assert _text(page, "#ed-ai-now") == "AI Insights and questions have no AI yet."
    said = _text(page, "#settings-edition-ai .ed-modes >> nth=0")
    for words in ("sent to Anthropic", "paid Claude plan", "You pay the company you choose", "sent to that company",
                  "No cost per use", "stays on your computer or network", "Nothing is sent"):
        assert words in said, words
    # it is the first of Connections
    first = page.evaluate("() => document.querySelector('.settings-section[data-group=\"connections\"]').id")
    assert first == "settings-edition-ai"


@pytest.mark.parametrize("choice, holds", [("claude", "#claude-code-may"), ("key", "#ai-settings-key"), ("local", "#ed-ai-url")])
def test_only_what_the_choice_needs_is_shown(settings, choice, holds):
    ai = AI()
    page = settings(ai, choice)
    assert page.evaluate(SHOWN) == [choice]
    assert page.is_visible(holds)
    assert [c for c in ai.calls if c[0] == "PUT"] == [], "looking at a choice changes nothing"


def test_the_key_form_is_upstreams_own_and_there_once(settings):
    ai = AI()
    page = settings(ai, "key")
    assert page.locator("#ai-config-container").count() == page.locator("#settings-ai").count() == 1
    # the AI on this computer is a choice of its own, and takes no key
    assert page.locator("#ai-settings-provider option").all_inner_texts() == ["Anthropic Claude", "OpenAI"]
    assert page.get_attribute("#ai-settings-key", "placeholder") == "Paste the key here"
    page.select_option("#ai-settings-provider", "openai")
    assert page.get_attribute("#ai-settings-key", "placeholder") == "Paste the key here"
    assert page.get_attribute("#ed-ai-getkey a", "href") == "https://keys.example.test/"
    page.fill("#ai-settings-key", "sk-test")
    page.select_option("#ai-settings-model-select", "__custom__")
    page.fill("#ai-settings-model-custom", "gpt-x")
    page.click("#ai-settings-save")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('use OpenAI, gpt-x')")
    assert _text(page, "#ed-ai-now .ed-where") == "Sent to OpenAI"
    assert _chosen(page) == "key"


def test_an_ai_on_this_computer_leaves_the_kept_key_in_its_form(settings):
    page = settings(AI("local", "qwen3:14b"))
    assert _chosen(page) == "local"
    assert "Stays on this computer" in _text(page, "#ed-ai-now")
    _choose(page, "key")
    assert page.input_value("#ai-settings-provider") == "openai"
    assert page.is_visible("#ai-settings-key-saved")


def test_no_ai_is_the_switch_and_looking_elsewhere_does_not_turn_it_on(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai, "none")
    assert ai.calls == [("PUT", AI_PUT, {"off": True})]
    assert page.is_checked("#ed-ai-off")
    assert _text(page, "#ed-ai-now").startswith("All AI is off. Nothing from your books goes to an AI.")
    _choose(page, "key")
    assert ai.off and "All AI is off" in _text(page, "#ed-ai-now")
    page.click("text=Turn AI on again")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('Sent to OpenAI')")
    assert ai.calls[-1] == ("PUT", AI_PUT, {"off": False})
    assert _chosen(page) == "key"
    assert page.evaluate("document.activeElement.id") == "ed-ai-off", "the button that had the focus is gone"


@pytest.mark.parametrize("provider", ["openai", "local"])
def test_an_ai_in_use_can_be_stopped_and_claude_stays_the_choice(settings, provider):
    ai = AI(provider, "some-model")
    ai.config |= {"endpoint_url": "https://gateway.example.test/v1"}
    page = settings(ai, tokens=[TOKEN])
    page.click("text=Stop using this AI")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('have no AI yet')")
    # upstream empties what is left out; the key is not named, so it is kept
    assert ai.calls == [("PUT", "/analytics/ai-config", {"provider": "", "model": "", "cloudflare_account_id": "", "worker_url": "",
                                                        "endpoint_url": "https://gateway.example.test/v1"})]  # fmt: skip
    assert _chosen(page) == "claude" and page.evaluate("document.activeElement.value") == "claude"
    assert page.locator("text=Stop using this AI").count() == 0
    # the kept key is found again, with its own company
    _choose(page, "key")
    assert page.input_value("#ai-settings-provider") == "openai" and page.is_visible("#ai-settings-key-saved")
    page.evaluate("App.refresh()")
    page.wait_for_function("() => document.querySelector('[name=\"ed-ai-choice\"]:checked')?.value === 'claude'")


def test_a_removed_key_leaves_its_form_open_for_the_next(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai)
    page.click("#ai-settings-key-remove")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText === 'AI Insights and questions have no AI yet.'")
    assert page.is_visible("#ai-settings-key") and _chosen(page) == "key"


def test_books_from_a_backup_say_why_ai_is_off(settings):
    ai = AI("openai", "gpt-x", off=True, restored=True, books="client")
    page = settings(ai)
    said = _text(page, "#ed-ai-now")
    assert said.startswith("These books were restored from a backup, so AI is off. Nothing from your books goes to an AI until an administrator turns it on again.")
    assert "Note the client's yes again too. This month's cost is counted from what the backup had." in said
    page.click("text=Turn AI on again")
    page.wait_for_function("() => !document.getElementById('ed-ai-now').innerText.includes('backup')")


def test_a_switch_that_did_not_work_does_not_look_off(settings):
    ai = AI("openai", "gpt-x", refuse={"PUT /edition/ai": (503, "The books are busy. Try again.")})
    page = settings(ai)
    page.click("#ed-ai-off")
    page.wait_for_selector(".toast:has-text('The books are busy. Try again.')")
    page.evaluate(SETTLE)
    assert not page.is_checked("#ed-ai-off") and _chosen(page) == "key"
    assert "Sent to OpenAI" in _text(page, "#ed-ai-now")


def test_settings_that_cannot_be_read_are_said_and_the_forms_stay(settings):
    page = settings(AI(refuse={"GET /edition/ai": (500, "x")}), "key")
    assert _text(page, "#ed-ai-now") == "PraxeumBooks could not read the AI settings. Reload the page to try again."
    assert page.is_visible("#ai-settings-key")


def test_a_settings_page_upstream_has_changed_still_opens(open_page):
    page = open_page(AI(), "#/", "#page-content")
    page.evaluate("""() => { const real = DocumentFragment.prototype.querySelector;
        DocumentFragment.prototype.querySelector = function (s) { return s === '#settings-ai' ? null : real.call(this, s); }; }""")
    page.evaluate("App.navigate('#/settings')")
    page.wait_for_selector("#settings-form", state="attached")
    assert page.locator("#ai-config-container").count() == 1


def test_nothing_here_is_part_of_save_settings(settings):
    page = settings(AI(books="client"), "local")
    page.fill("#ed-ai-url", "http://192.168.1.20:11434")
    page.fill("#ed-ai-who", "Ana Ruiz")
    page.fill("#ed-ai-limit", "40")
    assert page.evaluate("SettingsPage.isDirty()") is False
    assert page.evaluate("!!document.querySelector('#settings-edition-ai').closest('form')") is False
    assert [k for k in page.evaluate("Object.keys(SettingsPage._formData())") if k.startswith("ed-")] == []


@pytest.mark.parametrize("target, choice, heading", [
    ("settings-ai", "key", "settings-h-ai-insights"),
    ("settings-claude-code", "claude", "settings-h-claude-code"),
    ("settings-edition-ai", "local", "settings-h-edition-ai"),
])  # fmt: skip
def test_a_link_to_a_part_opens_its_choice_and_stays_on_it(open_page, target, choice, heading):
    page = open_page(AI("local", "qwen3:14b"), "#/", "#page-content")
    page.evaluate("t => { sessionStorage.setItem('settings_focus', t); location.hash = '#/settings'; }", target)
    page.wait_for_function("h => document.activeElement && document.activeElement.id === h", arg=heading)
    page.wait_for_timeout(400)
    assert page.evaluate(SHOWN) == [choice]
    top = page.evaluate("h => document.getElementById(h).getBoundingClientRect().top", heading)
    assert 0 < top < 300, "what loads late above it did not push it away"


# -- whose books, the cost, the switch -------------------------------------------


def test_a_clients_books_need_the_clients_yes(settings):
    ai = AI("openai", "gpt-x", books="")
    page = settings(ai)
    assert page.locator('[name="ed-ai-books"]:checked').count() == 0
    page.check('[name="ed-ai-books"][value="client"]')
    page.wait_for_selector("#ed-ai-client:not([hidden])")
    assert "stays off until you note the client's yes" in _text(page, "#ed-ai-consent")
    page.click("#ed-ai-agreed")
    assert page.evaluate("document.activeElement.id") == "ed-ai-who", "a name is asked for first"
    page.fill("#ed-ai-who", "Ana Ruiz")
    page.fill("#ed-ai-when", "2026-12-20")
    page.press("#ed-ai-who", "Enter")
    page.wait_for_function("() => document.getElementById('ed-ai-consent').textContent === 'Noted: Ana Ruiz said yes on Dec 20, 2026.'")
    page.click("#ed-ai-back")
    page.wait_for_function("() => document.getElementById('ed-ai-consent').textContent.includes('stays off until')")
    assert [c[2] for c in ai.calls] == [{"books": "client"}, {"consent": {"who": "Ana Ruiz", "date": "2026-12-20"}}, {"consent": None}]


def test_the_month_is_told_and_its_limit_set(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai)
    # not how many requests: one question sends several, and nobody asked "14 times"
    assert _text(page, "#ed-ai-month") == "This month: about $1.24 of $25.00. The AI company's own bill is what counts."
    page.fill("#ed-ai-limit", "40.50")
    page.press("#ed-ai-limit", "Enter")
    page.wait_for_function("() => document.getElementById('ed-ai-month').textContent.includes('of $40.50')")
    assert ai.calls == [("PUT", AI_PUT, {"month_limit": "40.50"})]
    page.fill("#ed-ai-limit", "")
    page.press("#ed-ai-limit", "Tab")
    page.wait_for_selector(".toast:has-text('The limit was not changed.')")
    assert len(ai.calls) == 1, "an empty box is asked about, not sent"
    assert page.input_value("#ed-ai-limit") == "40.50"


def test_save_settings_saves_a_new_limit_too(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai)
    page.fill("#ed-ai-limit", "5")
    page.click("#settings-savebar button[type=submit]")
    page.wait_for_function("() => document.getElementById('ed-ai-month').textContent.includes('of $5.00')")
    assert ai.calls == [("PUT", AI_PUT, {"month_limit": "5"})]
    ai.refuse["PUT /edition/ai"] = (503, "The books are busy. Try again.")
    page.fill("#ed-ai-limit", "3")
    page.press("#ed-ai-limit", "Tab")
    page.wait_for_function("() => document.getElementById('ed-ai-limit').value === '5.00'")


def test_what_is_typed_and_not_saved_yet_stays_when_the_page_is_drawn_again(settings):
    page = settings(AI("local", "qwen3:14b", books="client"))
    page.fill("#ed-ai-url", "http://192.168.1.20:11434")
    page.fill("#ed-ai-who", "Ana Ruiz")
    page.fill("#ed-ai-limit", "5")
    page.press("#ed-ai-limit", "Tab")
    page.wait_for_function("() => document.getElementById('ed-ai-month').textContent.includes('of $5.00')")
    assert [page.input_value(box) for box in ("#ed-ai-url", "#ed-ai-who")] == ["http://192.168.1.20:11434", "Ana Ruiz"]


def test_a_bookkeeper_may_only_turn_it_off(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai, role="bookkeeper")
    assert _text(page, "#settings-edition-ai [data-admin-note] >> nth=0") == "AI settings are changed by an administrator."
    for locked in ('[name="ed-ai-choice"] >> nth=0', '[name="ed-ai-books"] >> nth=0', "#ed-ai-limit"):
        assert page.is_disabled(locked), locked
    page.check("#ed-ai-off")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('All AI is off')")
    assert ai.calls == [("PUT", AI_PUT, {"off": True})]
    assert page.is_disabled("#ed-ai-off")
    assert "An administrator can turn it on again." in _text(page, "#settings-edition-ai")
    assert page.locator("text=Turn AI on again").is_hidden()


# -- Claude Code -----------------------------------------------------------------


def test_four_lines_each_a_tick_or_what_to_do(settings):
    page = settings(AI(), "claude")
    lines = page.locator("#ed-cc-lines li")
    assert [lines.nth(n).locator(".ed-mark").get_attribute("aria-label") for n in range(lines.count())] == ["Done", "Done", "Not known", "To do"]
    assert lines.nth(2).locator("code").inner_text() == "claude"
    assert lines.nth(2).get_by_role("button", name="Copy the start line").count() == 1
    assert page.is_visible("#claude-code-may")


def test_they_are_checked_again_when_the_person_comes_back(settings):
    ai = AI()
    page = settings(ai, "claude")
    page.evaluate("() => { const b = document.querySelector('#ed-cc-lines button'); b.focus(); b.dataset.same = '1'; }")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.evaluate(SETTLE)
    assert page.evaluate("document.activeElement.dataset.same") == "1", "nothing changed: nothing was drawn"
    ai.code["lines"][2] = {"key": "signed_in", "ok": True, "text": "Claude Code says you are signed in."}
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_function("() => document.getElementById('ed-cc-lines').innerText.includes('says you are signed in')")
    assert page.evaluate("document.activeElement.id") == "ed-cc-lines"


def _line_4(page, words):
    page.wait_for_function("w => document.querySelector('#ed-cc-lines li:last-child').innerText.includes(w)", arg=words)


def test_the_fourth_line_follows_the_connection(settings):
    tokens, ai = [], AI()
    page = settings(ai, "claude", tokens=tokens)
    _line_4(page, "is not connected to these books yet")
    page.select_option("#claude-code-may", "propose")
    page.route("**/api/edition/connections", lambda route: route.fulfill(json={str(t["id"]): "read" for t in tokens}))
    tokens.append(TOKEN)
    ai.code["lines"][3] = {"key": "connected", "ok": True, "text": "Connected to these books. Last used today."}
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    _line_4(page, "Last used today")
    page.wait_for_selector("text=is connected: it only reads, not used yet")
    assert page.input_value("#claude-code-may") == "propose", "a choice not pressed yet is not lost"
    page.route("**/api/tokens/1", lambda route: (tokens.clear(), route.fulfill(json={})))
    ai.code["lines"][3] = {"key": "connected", "ok": False, "text": "Claude Code is not connected to these books yet. Press Connect."}
    page.click("text=Disconnect")
    _line_4(page, "is not connected to these books yet")


def test_lines_asked_for_twice_are_the_newest(settings):
    ai = AI()
    page = settings(ai, "claude")
    page.evaluate("""() => { const ask = API.revalidate; window.waiting = [];
        API.revalidate = async (path, ...a) => { const r = await ask.call(API, path, ...a);
            if (path.endsWith('/claude-code')) await new Promise(go => window.waiting.push(go));
            return r; };
        EditionAIPage.check(); }""")
    page.wait_for_function("() => window.waiting.length === 1")
    ai.code["lines"][3] = {"key": "connected", "ok": True, "text": "Connected to these books. Never used."}
    page.evaluate("() => { EditionAIPage.check(); window.waiting[0](); }")
    page.wait_for_function("() => window.waiting.length === 2")
    page.evaluate("() => window.waiting[1]()")
    _line_4(page, "Connected to these books")


def test_turning_ai_on_again_asks_the_lines_again(settings):
    ai = AI(off=True)
    ai.code["lines"][3] = {"key": "connected", "ok": None, "text": "Connected, but AI is turned off here."}
    page = settings(ai, "claude", tokens=[TOKEN])
    _line_4(page, "but AI is turned off here")
    ai.code["lines"][3] = {"key": "connected", "ok": True, "text": "Connected to these books. Last used today."}
    page.click("#ed-ai-now >> text=Turn AI on again")
    _line_4(page, "Last used today")


def test_the_connect_line_starts_claude_the_way_it_starts_here(settings):
    ai = AI()
    ai.code["call"] = "~/.local/bin/claude"
    page = settings(ai, "claude")
    assert page.evaluate("EditionAI.command('http://localhost:3001', 'sbp_x', '')").startswith("~/.local/bin/claude mcp add --scope user")


def test_what_the_lines_warn_of_and_a_link_that_is_no_page(settings):
    ai = AI()
    ai.code["warn"] = ["Claude Code will bill your API key, not your plan."]
    ai.code["lines"][0] = {"key": "installed", "ok": False, "text": "<b>Not</b> found", "do": {"label": "How to install it", "command": None, "link": "https://code.example.test/"}}
    ai.code["lines"][1] = {"key": "current", "ok": None, "text": "x", "do": {"label": "bad", "command": None, "link": "javascript:alert(1)"}}
    page = settings(ai, "claude")
    assert "will bill your API key" in _text(page, "#ed-cc-more")
    assert "<b>Not</b> found" in _text(page, "#ed-cc-lines")
    links = page.locator("#ed-cc-lines a")
    assert links.count() == 1 and links.inner_text() == "How to install it"


def test_a_check_that_fails_is_said_and_connecting_still_works(settings):
    ai = AI(refuse={"GET /edition/ai/claude-code": (500, "x")})
    page = settings(ai, "claude")
    assert _text(page, "#ed-cc-lines") == "PraxeumBooks could not check Claude Code. Connecting it below still works."
    assert page.is_visible("text=Connect Claude Code")


def test_a_live_connection_is_said_with_where_its_words_go(settings):
    page = settings(AI(), tokens=[TOKEN])
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('Claude Code is connected')")
    assert _text(page, "#ed-ai-now .ed-where") == "Sent to Anthropic"
    assert _chosen(page) == "claude"


def test_a_connection_a_client_has_not_agreed_to_is_not_called_working(settings):
    page = settings(AI(books="client"), tokens=[TOKEN])
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes(\"waits for the client's yes\")")
    assert page.locator("#ed-ai-now .ed-where").count() == 0


# -- AI on this computer or network ----------------------------------------------


def test_find_it_try_it_use_it(settings):
    ai = AI("openai", "gpt-x")
    ai.config |= {"endpoint_url": "https://gateway.example.test/v1"}
    page = settings(ai, "local")
    assert page.is_disabled("#ed-ai-try") and page.is_disabled("#ed-ai-use")
    # said before the press, also to who hears the page
    assert page.get_attribute("#ed-ai-try", "aria-describedby") == "ed-ai-long"
    assert _text(page, "#ed-ai-long") == '"Try it" can take several minutes on a computer without a graphics card.' and page.is_visible("#ed-ai-long")
    page.click("text=Find it")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    assert page.evaluate("document.activeElement.id") == "ed-ai-model"
    groups = page.eval_on_selector_all("#ed-ai-model optgroup", "all => all.map(g => [g.label, ...[...g.children].map(o => o.textContent)])")
    assert groups == [["Ollama 0.12.3", "qwen3:14b", "qwen3:32b"], ["LM Studio", "gemma-3-12b"]]
    page.select_option("#ed-ai-model", label="gemma-3-12b")
    page.click("#ed-ai-try")
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent === 'Good for AI Insights. Too small for questions.'")
    page.evaluate(SETTLE)
    page.click("#ed-ai-use")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('Stays on this computer')")
    assert ai.calls == [
        ("POST", "/edition/ai/local/test", {"url": "http://127.0.0.1:1234", "model": "gemma-3-12b", "scope": "computer"}),
        ("PUT", AI_PUT, {"local_url": "http://127.0.0.1:1234", "local_scope": "computer"}),
        # what the key form holds goes with it: upstream empties what is left out
        ("PUT", "/analytics/ai-config", {"provider": "local", "model": "gemma-3-12b", "cloudflare_account_id": "", "worker_url": "",
                                         "endpoint_url": "https://gateway.example.test/v1"}),
    ]  # fmt: skip


def test_nothing_found_says_what_to_do_and_an_error_is_a_sentence(settings):
    ai = AI(found=[])
    page = settings(ai, "local")
    page.click("text=Find it")
    page.wait_for_selector("#ed-ai-said:not([hidden])")
    assert _text(page, "#ed-ai-said").startswith("Nothing was found. Start your AI program")
    ai.refuse["GET /edition/ai/local/find"] = (422, "It is not allowed on this server yet.")
    page.click("text=Find it")
    page.wait_for_selector(".toast:has-text('It is not allowed on this server yet.')")
    assert page.is_enabled("text=Find it")


def test_an_address_in_the_network(settings):
    ai = AI("local", "qwen3:14b", test=(502, "The AI program did not answer."))
    page = settings(ai)
    page.fill("#ed-ai-url", "http://192.168.1.20:11434")
    page.press("#ed-ai-url", "Enter")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    assert ai.calls == [("POST", "/edition/ai/local/look", {"url": "http://192.168.1.20:11434", "scope": "network"})]
    assert ai.local["url"] == "" and "Stays on this computer" in _text(page, "#ed-ai-now"), "a look changes nothing"
    page.click("#ed-ai-try")  # its one model is chosen already
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent === 'The AI program did not answer.'")
    assert ai.calls[-1][2] == {"url": "http://192.168.1.20:11434", "model": "gemma3:27b", "scope": "network"}
    page.click("#ed-ai-use")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('Stays on your network')")
    assert ai.local["url"] == "http://192.168.1.20:11434"


def test_an_address_where_nothing_answers_leaves_the_ai_in_use(settings):
    ai = AI("local", "qwen3:14b", look=(502, "The AI program did not answer. Start it on its computer."))
    page = settings(ai)
    page.fill("#ed-ai-url", "http://192.168.77.8:11434")
    page.click("#ed-ai-look")
    page.wait_for_selector(".toast:has-text('The AI program did not answer.')")
    assert ai.local["url"] == "" and [c for c in ai.calls if c[0] == "PUT"] == []
    assert page.input_value("#ed-ai-url") == "http://192.168.77.8:11434"


def test_an_ai_chosen_while_all_is_off_is_kept_and_not_called_in_use(settings):
    ai = AI(off=True)
    page = settings(ai, "local")
    page.click("text=Find it")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    page.select_option("#ed-ai-model", label="qwen3:14b")
    page.click("#ed-ai-use")
    page.wait_for_selector(".toast")
    assert page.locator(".toast").all_inner_texts() == ['Saved. AI is still off: press "Turn AI on again".']
    page.evaluate(SETTLE)
    assert _chosen(page) == "local" and page.is_visible("#ed-ai-use"), "the person stays where they are"
    page.click("#ed-ai-now >> text=Turn AI on again")
    page.wait_for_function("() => document.getElementById('ed-ai-now').innerText.includes('Stays on this computer')")


def test_on_a_server_it_is_allowed_first(settings):
    ai = AI()
    ai.local |= {"server": True, "allowed": False}
    page = settings(ai, "local")
    assert page.is_hidden("text=Find it")
    page.click("text=Allow it")
    page.wait_for_selector("#ed-ai-steps:not([hidden])")
    assert ai.calls == [("PUT", AI_PUT, {"local_on_server": True})]
    assert "It looks on the server" in _text(page, "#ed-ai-steps")


# -- Analytics -------------------------------------------------------------------


def _run_insights(page):
    page.click("#analytics-ai-run")
    page.wait_for_function("() => document.querySelector('.ai-insights-card').innerText.includes('Fuel is up')")


def test_insights_and_analyses_say_where_the_words_go(open_page):
    ai = AI("openai", "gpt-x")
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    assert page.locator(".ai-insights-title .ed-where, .ai-actions-title .ed-where").all_inner_texts() == ["Sent to OpenAI"] * 2
    _run_insights(page)
    assert page.locator(".ai-insights-card .ed-where").all_inner_texts() == ["Sent to OpenAI"]
    # an answer keeps where it was made when the next one goes elsewhere
    ai.config |= {"provider": "local", "model": "qwen3:14b"}
    page.evaluate("App.refresh()")
    page.wait_for_function("() => document.querySelector('.ai-insights-title .ed-where')?.textContent === 'Stays on this computer'")
    assert page.inner_text(".ai-insights-meta .ed-where") == "Sent to OpenAI"


def test_an_analysis_names_the_ai_that_made_it(open_page):
    ai = AI("local", "qwen3:14b")
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    page.select_option("#ai-actions-select", "cash")
    page.click(".ai-actions-form button")
    page.wait_for_selector(".ai-actions-meta")
    assert _text(page, ".ai-actions-meta").upper() == "CASH THIS MONTH · AI ON THIS COMPUTER OR NETWORK · QWEN3:14B"
    ai.config |= {"provider": "openai", "model": "gpt-x", "has_api_key": True}
    page.evaluate("App.refresh()")
    page.wait_for_function("() => document.querySelector('.ai-actions-title .ed-where')?.textContent === 'Sent to OpenAI'")
    assert "ON THIS COMPUTER OR NETWORK" in _text(page, ".ai-actions-meta").upper()


@pytest.mark.parametrize("press", ["#analytics-ai-run", ".ai-actions-form button"])
def test_an_ai_changed_elsewhere_is_said_before_anything_is_sent(open_page, press):
    ai = AI("local", "qwen3:14b")
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    page.select_option("#ai-actions-select", "cash")
    ai.config |= {"provider": "openai", "model": "gpt-x", "has_api_key": True}
    page.click(press)
    page.wait_for_selector(".toast:has-text('The AI in use has changed. Sent to OpenAI from now on.')")
    assert ai.calls == []
    assert page.locator(".ai-insights-title .ed-where, .ai-actions-title .ed-where").all_inner_texts() == ["Sent to OpenAI"] * 2
    assert page.input_value("#ai-actions-select") == "cash"
    page.click(press)
    page.wait_for_selector(".ai-insights-meta, .ai-actions-meta")
    assert len(ai.calls) == 1 and page.locator(".ed-where").all_inner_texts() == ["Sent to OpenAI"] * 2


def test_an_answer_says_where_the_server_made_it(open_page):
    ai = AI("local", "qwen3:14b", made="Sent to OpenAI")  # changed between the look and the press
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    _run_insights(page)
    page.wait_for_selector(".ai-insights-meta .ed-where")
    assert page.inner_text(".ai-insights-meta .ed-where") == "Sent to OpenAI"


def test_ai_that_went_off_elsewhere_is_not_asked(open_page):
    ai = AI("openai", "gpt-x")
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    ai.off = True
    page.click("#analytics-ai-run")
    page.wait_for_selector(".ai-insights-card .ed-ai-quiet")
    assert ai.calls == [] and page.is_disabled("#analytics-ai-run")


def test_all_ai_off_is_one_quiet_line_on_each(open_page):
    page = open_page(AI("openai", "gpt-x", off=True), "#/analytics", ".ai-actions-card")
    assert page.is_disabled("#analytics-ai-run") and page.is_disabled("#ai-actions-select")
    assert page.is_disabled(".ai-actions-form button")
    assert page.locator(".ed-ai-quiet").all_inner_texts() == ["All AI is turned off. AI settings"] * 2
    assert page.locator(".ed-where").count() == 0
    page.click(".ed-ai-quiet a >> nth=0")
    page.wait_for_function("() => document.activeElement.id === 'settings-h-edition-ai'")


def test_an_answer_already_there_stays_when_ai_goes_off(open_page):
    ai = AI("openai", "gpt-x")
    page = open_page(ai, "#/analytics", ".ai-actions-card")
    _run_insights(page)
    ai.off = True
    page.evaluate("App.refresh()")
    page.wait_for_selector(".ai-insights-card .ed-ai-quiet")
    assert "Fuel is up" in page.inner_text(".ai-insights-card")


def test_without_the_servers_word_analytics_is_as_upstream_made_it(open_page):
    page = open_page(AI(refuse={"GET /edition/ai": (500, "x")}), "#/analytics", ".ai-actions-card")
    assert page.locator(".ed-where, .ed-ai-quiet").count() == 0
    assert page.is_enabled("#analytics-ai-run")


# -- the question box ------------------------------------------------------------


def _ask(page, question):
    page.fill("#ed-question", question)
    page.press("#ed-question", "Enter")
    page.wait_for_function("() => !document.querySelector('#ed-ask button').disabled")


def test_a_question_and_its_answer(open_page):
    ai = AI("openai", "gpt-x")
    page = open_page(ai, "#/inbox", "#ed-ask")
    assert _text(page, "#ed-ask .ed-where") == "Sent to OpenAI"
    assert page.get_by_label("Tell the assistant, or ask").count() == 1
    _ask(page, "What did we spend on fuel?")
    assert _text(page, ".ed-answer") == (
        "What did we spend on fuel? You spent $412.10 on fuel. "
        "Looked at: expenses by category, November 2026. As of Dec 24, 2026. Sent to OpenAI"
    )
    assert page.input_value("#ed-question") == ""
    _ask(page, "And on paper?")
    assert page.locator(".ed-answer h3").all_inner_texts() == ["And on paper?", "What did we spend on fuel?"]
    assert [c[2] for c in ai.calls] == [
        {"question": "What did we spend on fuel?", "history": []},
        {"question": "And on paper?", "history": [{"q": "What did we spend on fuel?", "a": "You spent **$412.10** on fuel."}]},
    ]
    page.click("text=Clear the answers")
    assert page.locator(".ed-answer").count() == 0
    _ask(page, "Again?")
    assert ai.calls[-1][2]["history"] == []


def test_a_question_waits_when_the_ai_was_changed_elsewhere(open_page):
    ai = AI("local", "qwen3:14b")
    page = open_page(ai, "#/inbox", "#ed-ask")
    ai.config |= {"provider": "openai", "model": "gpt-x", "has_api_key": True}
    _ask(page, "Who owes us?")
    page.wait_for_selector(".toast:has-text('Nothing was sent yet')")
    assert ai.calls == [] and _text(page, "#ed-ask .ed-where") == "Sent to OpenAI"
    assert page.input_value("#ed-question") == "Who owes us?" and page.evaluate("document.activeElement.id") == "ed-question"
    page.press("#ed-question", "Enter")
    page.wait_for_selector(".ed-answer .ed-where")
    ai.off = True
    page.fill("#ed-question", "And now?")
    page.press("#ed-question", "Enter")
    page.wait_for_selector(".ed-ai-quiet")
    assert len(ai.calls) == 1 and page.locator(".ed-answer").count() == 1


def test_a_question_is_not_sent_while_the_server_cannot_say_where_it_goes(open_page):
    ai = AI("openai", "gpt-x")
    page = open_page(ai, "#/inbox", "#ed-ask")
    ai.refuse["GET /edition/ai"] = (500, "x")
    _ask(page, "Who owes us?")
    page.wait_for_selector(".toast:has-text('could not check which AI is in use')")
    assert ai.calls == [] and _text(page, "#ed-ask .ed-where") == "Sent to OpenAI"


def test_an_answer_is_text_whatever_the_ai_writes(open_page):
    bad = '## Fuel\n<img src=x onerror="window.hit=1"> **<b>x</b>**\n- [pay here](https://evil.example.test)\n- two\n![p](https://evil.example.test/p.png)'
    ai = AI("openai", "gpt-x", answer=lambda body: (200, {"answer": bad, "used": [{"tool": "t", "words": bad}], "where_text": "Sent to OpenAI", "as_of": "2026-12-24"}))
    page = open_page(ai, "#/inbox", "#ed-ask")
    _ask(page, "<i>q</i>")
    assert page.evaluate("[window.hit, document.querySelectorAll('.ed-answer :is(a, img, i, b)').length]") == [None, 0]
    assert page.locator(".ed-answer li").all_inner_texts() == ["[pay here](https://evil.example.test)", "two"]
    assert page.locator(".ed-answer p > strong").all_inner_texts() == ["Fuel", "<b>x</b>"]


def test_a_refusal_is_said_and_the_question_is_kept(open_page):
    ai = AI("openai", "gpt-x", answer=lambda body: (502, {"detail": "OpenAI took too long to answer. Try again."}))
    page = open_page(ai, "#/inbox", "#ed-ask")
    _ask(page, "How much?")
    assert "OpenAI took too long to answer. Try again." in _text(page, ".ed-answer")
    assert page.input_value("#ed-question") == "How much?"
    ai.answer = lambda body: (429, {"error": "x"})
    _ask(page, "How much?")
    assert "Wait a minute, then ask again." in _text(page, ".ed-answer >> nth=0")
    assert ai.calls[-1][2]["history"] == [], "what failed is no part of the talk"


def test_a_question_half_written_and_the_answers_live_through_a_redraw(open_page):
    page = open_page(AI("openai", "gpt-x"), "#/inbox", "#ed-ask")
    _ask(page, "One?")
    page.fill("#ed-question", "half a quest")
    page.click('[data-ref="SHELL2"] >> text=Yes')
    page.wait_for_selector('[data-ref="SHELL2"]', state="detached")
    assert page.input_value("#ed-question") == "half a quest"
    assert page.locator(".ed-answer").count() == 1


def test_an_answer_that_comes_after_the_page_was_left_is_there_later(open_page):
    page = open_page(AI("local", "qwen3:14b"), "#/inbox", "#ed-ask")
    page.evaluate("""() => { const post = API.post; window.letGo = null;
        API.post = async (...a) => { await new Promise(r => { window.letGo = r; }); return post.apply(API, a); }; }""")
    page.fill("#ed-question", "Slow?")
    page.press("#ed-question", "Enter")
    page.wait_for_function("() => !!window.letGo")
    assert "This can take a few minutes." in _text(page, "#ed-answers")
    assert page.is_disabled("#ed-ask button")
    page.evaluate("App.navigate('#/')")
    page.wait_for_selector("#ed-ask", state="detached")
    page.evaluate("window.letGo()")
    page.wait_for_function("() => !EditionAsk._asking")
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_selector(".ed-answer")
    assert "$412.10" in _text(page, ".ed-answer") and page.is_enabled("#ed-ask button")


@pytest.mark.parametrize("ai, role, line", [
    ({"off": True}, None, "All AI is turned off. AI settings"),
    ({"off": True}, "bookkeeper", "All AI is turned off."),
    ({"off": True, "restored": True}, "bookkeeper", "These books were restored from a backup, so AI is off."),
    ({}, None, "No AI is connected yet. AI settings"),
    ({}, "bookkeeper", None),  # nothing to say to who cannot connect one
    ({"provider": "openai", "model": "gpt-x", "books": "client"}, "bookkeeper", "These are a client's books. Note the client's yes first."),
])  # fmt: skip
def test_with_no_ai_ready_the_box_gives_way_to_one_line(open_page, ai, role, line):
    page = open_page(AI(**ai), "#/inbox", ".ed-tabs", role=role)
    assert page.locator("#ed-ask").count() == 0
    assert page.locator(".ed-ai-quiet").all_inner_texts() == ([line] if line else [])


def test_who_chose_claude_code_is_not_asked_for_another_ai(open_page):
    page = open_page(AI(), "#/inbox", ".ed-tabs", tokens=[TOKEN])
    assert page.locator(".ed-ai-quiet, #ed-ask").count() == 0


def test_who_may_ask(open_page):
    for role, boxes in (("accountant", 1), ("readonly", 0)):
        page = open_page(AI("openai", "gpt-x"), "#/inbox", ".ed-tabs", role=role)
        assert page.locator("#ed-ask").count() == boxes, role
        if boxes:
            _ask(page, "Asked by an accountant?")
            assert page.locator(".ed-answer").count() == 1


# -- a wish, and its cards --------------------------------------------------------

WISH = "Enter $42.50 at Shell, $18 at Costco and invoice Miller 3 hours"


def _wished(inbox, *cards, asks=None, stopped=None, answer="Prepared.", wish="WSH234", left=None):
    """What the server says of a wish, and its cards in the Inbox."""

    def said(body):
        made = []
        for ref, title, more in cards:
            words = [body["question"]] if "wish" not in body else [WISH, body["question"]]
            one = item(ref, title, "42.50", [], wish=wish, asked_for={"by": "ana", "words": words}, proposer="Assistant, for ana", **more)
            inbox.items.insert(len(made), one)  # above what was there: the newest come first
            made.append({k: one[k] for k in ("ref", "title", "amount", "state", "reason", "tier")})
        return 200, {"answer": answer, "used": [], "where_text": "Sent to OpenAI", "as_of": "2026-12-24", "wish": wish if made or asks else None,
                     "cards": made, "asks": asks, "stopped": stopped, "left": left}  # fmt: skip

    return said


LOOK = {"state": "needs_you", "reason": "Nobody gave $18.00. Check it.", "checks": [{"level": "look", "code": "not_said", "text": "Nobody gave $18.00. Check it."}]}
THREE = [("WISHA2", "Expense: Shell, $42.50", {}), ("WISHB3", "Expense: Costco, $18.00", LOOK), ("WISHC4", "Invoice: Miller & Sons, $450.00", {"kind": "invoice", "steps": [step(1, "/api/invoices")]})]


@pytest.fixture(name="wishing")
def wishing_fixture(open_page):
    """The Inbox with an AI that may prepare; page.ai is it."""

    def start(*cards, items=(), role=None, width=1280, ai=None, **ends):
        inbox = Inbox(list(items))
        ai = ai or AI("openai", "gpt-x")
        ai.answer = _wished(inbox, *cards, **ends)
        page = open_page(ai, "#/inbox", ".ed-tabs", inbox=inbox, role=role, width=width)
        page.ai = ai
        return page

    return start


def _cards(page):
    return [" ".join(t.split()) for t in page.locator(".ed-prepared li").all_inner_texts()]


def test_a_wish_is_answered_with_its_cards(wishing):
    page = wishing(*THREE)
    assert page.get_attribute("#ed-question", "placeholder") == "Invoice Miller 3 hours of consulting"
    assert page.inner_text('#ed-ask button[type="submit"]') == "Go"
    _ask(page, WISH)
    assert page.ai.calls == [("POST", "/edition/ask", {"question": WISH, "history": []})]
    page.wait_for_selector('.ed-card[data-ref="WISHC4"]')
    assert page.inner_text(".ed-prepared h4") == "Prepared, not entered yet: 3 cards"
    assert _cards(page) == ["Expense: Shell, $42.50 Ready", "Expense: Costco, $18.00 Needs you: Nobody gave $18.00. Check it.", "Invoice: Miller & Sons, $450.00 Ready"]
    assert page.get_attribute(".ed-count", "data-n") == "3", "the menu's number is as new"
    card = _text(page, '.ed-card[data-ref="WISHA2"] .ed-meta')
    assert card.startswith(f'Dated Dec 22, 2026. Asked for by ana: "{WISH}", Dec 24, 2026,') and "Prepared by" not in card
    assert not page.is_checked('[data-ref="WISHA2"] .ed-pick'), "words can be read in two ways: the person looks at the total first"


def test_look_at_them_and_yes_and_next_stay_inside_the_wish(wishing):
    others = [item("OTHER2", "Expense: City Parking, $9.00", "9.00", [], document="DOC234", wish=None), item("LATER9", "Expense: Zeta, $9.00", "9.00", [])]
    page = wishing(*THREE, items=others)
    _ask(page, WISH)
    page.wait_for_selector('.ed-card[data-ref="WISHC4"]')
    page.click("text=Look at them")
    page.wait_for_selector('#ed-item[data-ref="WISHA2"]')
    assert f'Asked for by ana: "{WISH}"' in page.inner_text("#ed-item")
    seen = []
    for ref in ("WISHA2", "WISHC4", "WISHB3"):
        page.wait_for_selector(f'#ed-item[data-ref="{ref}"]')
        seen.append(page.inner_text("#ed-item [type=submit]"))
        # the second press of a double click falls on the next card, which nobody has seen
        page.evaluate("() => { const f = document.getElementById('ed-item'); if (EditionInbox._wentOn) f.requestSubmit(); }")
        page.wait_for_timeout(750)
        page.click("#ed-item [type=submit]")
    assert seen == ["Yes and next", "Yes and next", "Yes"]
    page.wait_for_function("() => document.querySelector('.ed-prepared h4').textContent === 'Prepared: 3 cards. You decided all of them.'")
    assert _cards(page) == [f"{title} Decided" for _, title, _ in THREE] and page.locator("text=Look at them").count() == 0
    assert [p for m, p, _ in page.inbox.calls if p.endswith("/approve")] == [f"/proposals/{ref}/approve" for ref in ("WISHA2", "WISHC4", "WISHB3")]


def test_what_the_page_says_of_the_cards_follows_the_inbox(wishing):
    page = wishing(*THREE)
    _ask(page, WISH)
    page.click('.ed-card[data-ref="WISHA2"] >> text=Yes')
    page.wait_for_function("() => document.querySelector('.ed-prepared h4').textContent === 'Prepared, not entered yet: 2 of 3 cards'")
    assert _cards(page)[0] == "Expense: Shell, $42.50 Decided"
    # decided somewhere else, and the list drawn again
    page.inbox._decided(page.inbox.find("WISHB3"), "rejected")
    page.evaluate("App.navigate('#/')")
    page.wait_for_selector("#ed-answers", state="detached")
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_selector(".ed-prepared")
    assert page.inner_text(".ed-prepared h4") == "Prepared, not entered yet: 1 of 3 cards"


def test_the_cards_are_the_inboxs_whatever_the_ai_says_of_them(wishing):
    bad = '<img src=x onerror="window.hit=1">'
    page = wishing(("WISHA2", bad, {"state": "needs_you", "reason": bad}), answer=f"I entered and paid 7 cards: {bad}", stopped=bad)
    _ask(page, bad)
    page.wait_for_selector('.ed-card[data-ref="WISHA2"]')
    assert page.inner_text(".ed-prepared h4") == "Prepared, not entered yet: 1 card" and page.is_visible("text=Look at it")
    assert _cards(page) == [f"{bad} Needs you: {bad}"]
    assert page.evaluate("[window.hit, document.querySelectorAll('.ed-answer img, .ed-card img').length]") == [None, 0]


def test_one_that_stopped_early_says_so_above_its_cards(wishing):
    page = wishing(THREE[0], answer="", stopped="The AI stopped before it was finished. What it prepared is below.")
    _ask(page, WISH)
    said = _text(page, ".ed-answer")
    assert "The AI stopped before it was finished. What it prepared is below. Prepared, not entered yet: 1 card" in said and "gave no answer" not in said


def test_what_was_not_prepared_stands_under_the_cards(wishing):
    """The AI says that it did both."""
    page = wishing(THREE[0], answer="I prepared both.", left='Not prepared: "<b>$18 at Costco</b>".')
    _ask(page, WISH)
    said = _text(page, ".ed-answer")
    assert said.index("I prepared both.") < said.index("1 card") < said.index('Not prepared: "<b>$18 at Costco</b>".')
    page.ai.answer = _wished(page.inbox, answer="Prepared.", left="Nothing was prepared.")
    _ask(page, "Invoice Ash Garden $1200 for the year, one each month")
    assert "Prepared. Nothing was prepared." in " ".join(page.locator(".ed-answer").first.inner_text().split())


def test_a_question_asked_back_is_answered_with_a_press(wishing):
    back = {"question": "Which Miller?", "choices": ["Miller & Sons", "<b>Miller</b> Supply"]}
    page = wishing(asks=back, answer="")
    _ask(page, WISH)
    assert _text(page, ".ed-back") == "Which Miller?" and "gave no answer" not in _text(page, ".ed-answer")
    assert page.evaluate("document.activeElement.id") == "ed-other"
    buttons = page.get_by_role("group", name="Which Miller?").get_by_role("button")
    assert buttons.all_inner_texts() == back["choices"]
    page.ai.answer = _wished(page.inbox, THREE[2])
    buttons.nth(1).click()
    page.wait_for_selector(".ed-prepared")
    assert page.ai.calls[-1][2] == {"question": "<b>Miller</b> Supply", "wish": "WSH234", "history": [{"q": WISH, "a": "Which Miller?"}]}
    assert page.locator(".ed-choices, #ed-other").count() == 0, "it is asked and answered once"
    page.wait_for_selector('.ed-card[data-ref="WISHC4"]')
    assert f'"{WISH}", then "<b>Miller</b> Supply"' in page.inner_text('.ed-card[data-ref="WISHC4"]')


def test_a_new_wish_is_no_answer_to_the_last_one(wishing):
    page = wishing(asks={"question": "How much was it?", "choices": []}, answer="Shell is clear.")
    _ask(page, "Enter the Shell receipt")
    assert page.get_by_label("Your answer").count() == 1 and page.locator(".ed-choices").count() == 0
    page.fill("#ed-other", "42.")
    _ask(page, "Who owes us?")
    assert "wish" not in page.ai.calls[-1][2] and page.locator("#ed-other").count() == 1, "one box, for the newest question"
    page.evaluate("EditionAsk._said.forEach((r, n) => { if (!n) r.asks = null; }); EditionAsk._draw()")
    assert page.input_value("#ed-other") == "42.", "what was typed is there still"
    page.ai.answer = lambda body: (404, {"detail": "That request is finished. Type it again as a new one."})
    page.fill("#ed-other", "42.50")
    page.press("#ed-other", "Enter")
    page.wait_for_selector("text=That request is finished.")
    assert page.ai.calls[-1][2]["wish"] == "WSH234" and page.locator("#ed-other").count() == 0


def test_an_answer_that_did_not_go_through_can_be_sent_again(wishing):
    page = wishing(asks={"question": "How much was it?", "choices": ["$42.50"]}, answer="")
    _ask(page, "Enter the Shell receipt")
    page.ai.answer = lambda body: (502, {"detail": "OpenAI took too long to answer. Try again in a few minutes."})
    page.fill("#ed-other", "$42.50")
    page.press("#ed-other", "Enter")
    page.wait_for_selector("text=took too long")
    assert page.input_value("#ed-other") == "$42.50" and page.evaluate("document.activeElement.id") == "ed-other"


def test_the_list_is_not_drawn_under_a_dialog(wishing):
    page = wishing(*THREE, items=[item("SHELL2", "Expense: Ferry, $9.00", "9.00", [])])
    page.evaluate("""() => { const post = API.post; window.letGo = null;
        API.post = async (...a) => { if (a[0] === '/edition/ask') await new Promise(r => { window.letGo = r; }); return post.apply(API, a); }; }""")
    page.fill("#ed-question", WISH)
    page.press("#ed-question", "Enter")
    page.wait_for_function("() => !!window.letGo")
    assert "Working on it" in page.inner_text("#ed-answers")
    page.click('.ed-card[data-ref="SHELL2"] >> text=Look')
    page.wait_for_selector("#ed-item")
    page.evaluate("window.letGo()")
    page.wait_for_function("() => !EditionAsk._asking")
    page.evaluate(SETTLE)
    assert page.locator(".ed-card").count() == 1 and page.is_visible("#ed-item")
    page.keyboard.press("Escape")
    page.wait_for_selector('.ed-card[data-ref="WISHA2"]')


def test_several_lines_stay_several_lines(wishing):
    page = wishing(THREE[0])
    page.click("#ed-question")
    low = page.locator("#ed-question").bounding_box()["height"]
    page.keyboard.type("Shell 42.50")
    page.keyboard.press("Shift+Enter")
    page.keyboard.type("Costco 18")
    assert page.locator("#ed-question").bounding_box()["height"] > low + 10
    page.keyboard.press("Enter")
    page.wait_for_selector(".ed-prepared")
    assert page.ai.calls[-1][2]["question"] == "Shell 42.50\nCostco 18"
    assert abs(page.locator("#ed-question").bounding_box()["height"] - low) < 2, "and the box is small again"


def test_where_nothing_can_be_prepared_it_is_the_box_for_questions(wishing):
    cannot = "This AI answers questions, but it has not shown that it can prepare entries. An administrator can try it under Settings, Connections, AI."

    def box(page):
        return page.inner_text('#ed-ask button[type="submit"]'), page.locator(".ed-ask__why").all_inner_texts()

    page = wishing(ai=AI("local", "qwen3:14b"))
    assert page.get_by_label("Ask about your books").count() == 1 and box(page) == ("Ask", [f"{cannot} AI settings"])
    page = wishing(ai=AI("local", "qwen3:14b"), role="bookkeeper")
    assert box(page) == ("Ask", [cannot])
    page = wishing(role="accountant")
    assert box(page) == ("Ask", []), "the page has a line for a role already"
    page = wishing(ai=AI("local", "qwen3:14b", prepares=True))
    assert box(page) == ("Go", [])


def test_a_pause_turns_it_into_the_box_for_questions(wishing):
    page = wishing()
    page.fill("#ed-question", "half a wish")
    page.click("#ed-pause")
    page.wait_for_selector("#ed-paused:not([hidden])")
    assert page.inner_text('#ed-ask button[type="submit"]') == "Ask" and page.input_value("#ed-question") == "half a wish"
    page.click("#ed-pause")
    page.wait_for_function("() => document.querySelector('#ed-ask button').textContent === 'Go'")


def test_a_schedules_card_of_a_wish_says_who_asked(open_page):
    one = item("SCHED2", "Recurring invoice: Omega, $80.00", "80.00", [], origin="schedule", proposer="ana", wish="WSH234", asked_for={"by": "ana", "words": ["x" * 300]})
    page = open_page(AI(), "#/inbox", ".ed-card", inbox=Inbox([one]))
    assert f'Asked for by ana: "{"x" * 120}…"' in page.inner_text(".ed-card .ed-meta")
    page.click(".ed-card >> text=Look")
    page.wait_for_selector("#ed-item")
    assert "x" * 300 in page.inner_text("#ed-item"), "all of it where there is room"


# -- the key of an AI on this computer or network ------------------------------------

STUDIO, OLLAMA = "http://127.0.0.1:1234", "http://127.0.0.1:11434"


def _key_line(page):
    page.wait_for_selector("#ed-ai-key-said:not([hidden])")
    return page.inner_text("#ed-ai-key-said")


def _sent(ai, path):
    return [body.get("local_api_key") for m, p, body in ai.calls if p == path]


def test_a_program_that_wants_a_key_asks_for_it_where_it_is_typed(settings):
    ai = AI(locked={STUDIO: "k-1"})
    page = settings(ai, "local")
    assert page.get_by_label("Key (only if your AI asks for one)").get_attribute("type") == "password"
    page.click("text=Find it")
    assert _key_line(page) == "LM Studio: This AI wants a key. Type it here."
    assert page.evaluate("document.activeElement.id") == "ed-ai-key"
    assert page.locator("#ed-ai-model option").all_inner_texts() == ["Choose a model...", "qwen3:14b", "qwen3:32b"], "the other one is offered meanwhile"
    page.fill("#ed-ai-key", "wrong")
    page.press("#ed-ai-key", "Enter")
    page.wait_for_function("() => document.getElementById('ed-ai-key-said').textContent.includes('did not accept')")
    page.fill("#ed-ai-key", "k-1")
    page.press("#ed-ai-key", "Enter")
    page.wait_for_function("() => [...document.querySelectorAll('#ed-ai-model option')].some(o => o.textContent === 'gemma-3-12b')")
    assert page.is_hidden("#ed-ai-key-said")
    # the other program never gets it, though it is tried with the key still in its box
    page.select_option("#ed-ai-model", label="qwen3:14b")
    page.click("#ed-ai-try")
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent.startsWith('Good for')")
    page.evaluate(SETTLE)
    page.select_option("#ed-ai-model", label="gemma-3-12b")
    page.click("#ed-ai-try")
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent.startsWith('Good for')")
    page.evaluate(SETTLE)
    assert {(b["url"], b.get("local_api_key")) for m, p, b in ai.calls if p.endswith("/test")} == {(OLLAMA, None), (STUDIO, "k-1")}
    page.click("#ed-ai-use")
    page.wait_for_selector("#ed-ai-key-saved:not([hidden])")
    assert _text(page, "#ed-ai-key-saved") == "A key is saved. Change Remove" and page.is_hidden("#ed-ai-key-row")
    assert "k-1" not in page.content() and page.input_value("#ed-ai-key") == ""


def test_a_typed_address_that_wants_a_key(settings):
    at = "http://192.168.1.20:11434"
    ai = AI(locked={at: "k-2"})
    page = settings(ai, "local")
    page.fill("#ed-ai-url", at)
    assert page.inner_text("#ed-ai-http") == "Your data travels unencrypted in your network. Use https if your AI offers it."
    page.fill("#ed-ai-key", "k-2")
    assert page.inner_text("#ed-ai-http").startswith("The key and your data travel unencrypted")
    page.click("#ed-ai-look")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    assert _sent(ai, "/edition/ai/local/look") == [None, "k-2"], "first without: only a program that asks gets it"
    page.click("#ed-ai-use")
    page.wait_for_selector("#ed-ai-key-saved:not([hidden])")
    assert ai.local["key"] == "k-2"
    page.fill("#ed-ai-url", "https://ai-pc.local")
    assert "unencrypted" in page.inner_text("#ed-ai-http"), "the one chosen above is meant, until another is looked at"


@pytest.mark.parametrize("url", ["http://localhost:1234", "127.0.0.1:1234", "https://192.168.1.20"])
def test_no_word_about_the_network_where_there_is_none_or_https(url, settings):
    page = settings(AI(), "local")
    page.fill("#ed-ai-url", url)
    assert page.is_hidden("#ed-ai-http")


def test_two_programs_that_want_a_key(settings):
    ai = AI(locked={STUDIO: "a", OLLAMA: "b"})
    page = settings(ai, "local")
    page.fill("#ed-ai-key", "a")
    page.click("text=Find it")
    assert _key_line(page).startswith("Ollama and LM Studio want a key. Write the address of the one you use")
    assert ai.calls == [], "it is one of theirs, and a person says whose"


def test_changing_and_removing_the_saved_key(settings):
    ai = AI("local", "gemma-3-12b", prepares=True)
    ai.local |= {"url": STUDIO, "key": "old"}
    page = settings(ai)
    page.wait_for_selector("#ed-ai-key-saved:not([hidden])")
    page.click("#ed-ai-key-change")
    assert page.evaluate("document.activeElement.id") == "ed-ai-key" and page.is_hidden("#ed-ai-key-save")
    page.click("text=Keep the saved one")
    assert page.is_visible("#ed-ai-key-saved") and ai.calls == []
    page.click("#ed-ai-key-change")
    page.fill("#ed-ai-key", "new")
    assert page.inner_text("#ed-ai-key-save") == "Save the key for 127.0.0.1:1234"
    page.press("#ed-ai-key", "Enter")
    page.wait_for_selector(".toast:has-text('Key saved')")
    assert ai.calls == [("PUT", AI_PUT, {"local_api_key": "new"})] and page.is_visible("#ed-ai-key-saved")
    page.click("#ed-ai-key-saved >> text=Remove")
    page.wait_for_selector(".toast:has-text('Key removed')")
    assert ai.calls[-1] == ("PUT", AI_PUT, {"local_api_key": None}) and page.is_visible("#ed-ai-key-row")


def test_another_address_forgets_the_key_and_the_page_says_so_first(settings):
    ai = AI("local", "gemma-3-12b", prepares=True)
    ai.local |= {"url": STUDIO, "key": "old"}
    page = settings(ai)
    page.click("text=Find it")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    page.select_option("#ed-ai-model", label="gemma-3-12b")
    assert page.is_hidden("#ed-ai-http")
    page.select_option("#ed-ai-model", label="qwen3:14b")
    assert page.inner_text("#ed-ai-http") == f"The saved key belongs to {STUDIO}. It is forgotten when you use this AI."
    page.click("#ed-ai-use")
    page.wait_for_function("() => document.getElementById('ed-ai-key-saved').hidden")
    assert ai.calls[0] == ("PUT", AI_PUT, {"local_url": OLLAMA, "local_scope": "computer"})


def test_a_saved_key_that_does_not_fit_any_more(settings):
    ai = AI("local", "gemma-3-12b", locked={STUDIO: "newer"}, prepares=True)
    ai.local |= {"url": STUDIO, "key": "old"}
    page = settings(ai)
    page.click("text=Find it")
    assert _key_line(page) == "LM Studio: This AI did not accept the key." and page.is_visible("#ed-ai-key")


def test_a_bookkeeper_sees_no_key_and_changes_none(settings):
    page = settings(AI("local", "gemma-3-12b"), role="bookkeeper")
    assert page.is_disabled("#ed-ai-key")


def test_the_ai_in_use_is_tried_where_it_is_named(settings):
    ai = AI("local", "gemma-3-12b", test=(200, {"insights": True, "ask": True, "prepare": True, "sentence": "Good for all."}))
    ai.local["url"] = STUDIO
    page = settings(ai)
    assert "It has not shown yet that it can prepare entries, so it only answers questions. Trying it can take several minutes on a computer without a graphics card." in _text(page, "#ed-ai-now")
    page.click("text=Try it now")
    page.wait_for_function("() => !document.getElementById('ed-ai-now').textContent.includes('has not shown')")
    assert page.inner_text("#ed-ai-said") == "Good for all."
    assert ai.calls == [("POST", "/edition/ai/local/test", {"url": STUDIO, "model": "gemma-3-12b", "scope": "computer"})]


# -- how it looks ----------------------------------------------------------------

SPILLS = """() => { const width = document.documentElement.clientWidth;
    return [...document.querySelectorAll('#settings-edition-ai *, .ed-ask *, #ed-answers *, .ed-card *')].filter(el => {
        const r = el.getBoundingClientRect(); return r.width && !el.closest('.hint-pop') && (r.right > width + 0.5 || r.left < -0.5);
    }).map(el => el.id || el.className || el.tagName); }"""


@pytest.mark.parametrize("width, size", [(390, 100), (1280, 150)])
def test_everything_is_in_reach_on_a_phone_and_with_large_text(settings, width, size):
    ai = AI(books="client")
    ai.code["lines"][2]["do"]["command"] = '& "$env:USERPROFILE\\.local\\bin\\claude.exe" auth login'
    page = settings(ai, width=width)
    page.evaluate("size => PraxeumBooksTextSize.apply(size)", size)
    for choice in ("claude", "key", "local"):
        _choose(page, choice)
        if size == 100:
            assert page.evaluate(SPILLS) == [], choice
        assert page.evaluate("() => { const c = document.getElementById('content'); return c.scrollWidth - c.clientWidth; }") <= 0, choice


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_its_words_can_be_read_in_both_themes(settings, theme):
    ai = AI(books="client")
    page = settings(ai)
    _theme(page, theme)
    swept = {}
    for choice in ("claude", "key", "local", "none"):
        _choose(page, choice)
        if choice == "local":
            page.click("text=Find it")
            page.wait_for_selector("#ed-ai-model:not([disabled])")
        page.evaluate("document.getElementById('toast-container').replaceChildren()")  # still fading in
        swept[theme, choice] = page.evaluate(PAGE_SWEEP)
    ai.off, ai.books = False, "own"
    ai.config |= {"provider": "openai", "model": "gpt-x", "has_api_key": True}
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_selector("#ed-ask")
    _ask(page, "How much?")
    swept[theme, "ask"] = page.evaluate(PAGE_SWEEP)
    assert any("You spent" in it["text"] for it in swept[theme, "ask"])
    ai.answer = _wished(page.inbox, *THREE, asks={"question": "Which Miller?", "choices": ["Miller & Sons"]}, stopped="It stopped.")
    _ask(page, "A wish")
    page.wait_for_selector('.ed-card[data-ref="WISHC4"]')
    swept[theme, "wish"] = page.evaluate(PAGE_SWEEP)
    assert any("Which Miller" in it["text"] for it in swept[theme, "wish"])
    assert below_threshold(swept) == []


@pytest.mark.parametrize("size", [100, 150])
def test_a_wish_is_in_reach_on_a_phone(wishing, size):
    long = "Miller & Sons Heating, Cooling and Refrigeration Services of Greater Astoria, LLC and Partners"
    page = wishing(*THREE, ("WISHD5", f"Invoice: {long}, $1,450.00", LOOK), asks={"question": f"Which one: {long}?", "choices": [long[:80], "x" * 80, "No"]}, width=390)
    page.evaluate("size => PraxeumBooksTextSize.apply(size)", size)
    _ask(page, WISH)
    page.wait_for_selector('.ed-card[data-ref="WISHD5"]')
    if size == 100:
        assert page.evaluate(SPILLS) == []
    assert page.evaluate("() => { const c = document.getElementById('content'); return c.scrollWidth - c.clientWidth; }") <= 0
    for name in ("Go", "Answer", "Look at them"):
        assert page.get_by_role("button", name=name, exact=True).bounding_box()["height"] >= 20
