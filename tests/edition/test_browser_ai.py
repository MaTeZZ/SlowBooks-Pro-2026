"""AI in Settings, on Analytics and the Inbox's question box, in a real
browser over the contract's answers (ai_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.edition.ai_fake import AI  # noqa: E402
from tests.edition.inbox_fake import Inbox  # noqa: E402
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

    def start(ai, at, ready, role=None, tokens=(), width=1280, height=900):
        page = _open(browser, width, height, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        inbox = Inbox()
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
    page.select_option("#ai-settings-provider", "openai")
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
    assert _text(page, "#ed-ai-month").startswith("This month: about $1.24 of $25.00. A paid AI was asked 14 times.")
    page.fill("#ed-ai-limit", "40.50")
    page.press("#ed-ai-limit", "Enter")
    page.wait_for_function("() => document.getElementById('ed-ai-month').textContent.includes('of $40.50')")
    assert ai.calls == [("PUT", AI_PUT, {"month_limit": "40.50"})]
    page.fill("#ed-ai-limit", "")
    page.click("#ed-ai-limit-save")
    assert len(ai.calls) == 1, "an empty box is asked about, not sent"


def test_a_bookkeeper_may_only_turn_it_off(settings):
    ai = AI("openai", "gpt-x")
    page = settings(ai, role="bookkeeper")
    assert _text(page, "#settings-edition-ai [data-admin-note] >> nth=0") == "AI settings are changed by an administrator."
    for locked in ('[name="ed-ai-choice"] >> nth=0', '[name="ed-ai-books"] >> nth=0', "#ed-ai-limit"):
        assert page.is_disabled(locked), locked
    assert page.locator("#ed-ai-limit-save").is_hidden()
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
    page.click("text=Find it")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    assert page.evaluate("document.activeElement.id") == "ed-ai-model"
    groups = page.eval_on_selector_all("#ed-ai-model optgroup", "all => all.map(g => [g.label, ...[...g.children].map(o => o.textContent)])")
    assert groups == [["Ollama 0.12.3", "qwen3:14b", "qwen3:32b"], ["LM Studio", "gemma-3-12b"]]
    page.select_option("#ed-ai-model", label="gemma-3-12b")
    page.click("#ed-ai-try")
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent === 'Good for AI Insights. Too small for questions.'")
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
    ai = AI(test=(502, "The AI program did not answer."))
    page = settings(ai, "local")
    page.fill("#ed-ai-url", "http://192.168.1.20:11434")
    page.press("#ed-ai-url", "Enter")
    page.wait_for_selector("#ed-ai-model:not([disabled])")
    assert ai.calls[0] == ("PUT", AI_PUT, {"local_url": "http://192.168.1.20:11434", "local_scope": "network"})
    page.click("#ed-ai-try")  # its one model is chosen already
    page.wait_for_function("() => document.getElementById('ed-ai-said').textContent === 'The AI program did not answer.'")
    assert ai.calls[-1][2] == {"url": "http://192.168.1.20:11434", "model": "gemma3:27b", "scope": "network"}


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
    assert page.get_by_label("Ask about your books").count() == 1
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
    ({}, None, "No AI is connected yet. AI settings"),
    ({}, "bookkeeper", None),  # nothing to say to who cannot connect one
    ({"provider": "openai", "model": "gpt-x", "books": "client"}, "bookkeeper", "These are a client's books. Note the client's yes first."),
])  # fmt: skip
def test_with_no_ai_ready_the_box_gives_way_to_one_line(open_page, ai, role, line):
    page = open_page(AI(**ai), "#/inbox", ".ed-tabs", role=role)
    assert page.locator("#ed-ask").count() == 0
    assert page.locator(".ed-ai-quiet").all_inner_texts() == ([line] if line else [])


def test_who_may_ask(open_page):
    for role, boxes in (("accountant", 1), ("readonly", 0)):
        page = open_page(AI("openai", "gpt-x"), "#/inbox", ".ed-tabs", role=role)
        assert page.locator("#ed-ask").count() == boxes, role
        if boxes:
            _ask(page, "Asked by an accountant?")
            assert page.locator(".ed-answer").count() == 1


# -- how it looks ----------------------------------------------------------------

SPILLS = """() => { const width = document.documentElement.clientWidth;
    return [...document.querySelectorAll('#settings-edition-ai *, .ed-ask *, #ed-answers *')].filter(el => {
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
    ai.config |= {"provider": "openai", "model": "gpt-x"}
    page.evaluate("App.navigate('#/inbox')")
    page.wait_for_selector("#ed-ask")
    _ask(page, "How much?")
    swept[theme, "ask"] = page.evaluate(PAGE_SWEEP)
    assert any("You spent" in it["text"] for it in swept[theme, "ask"])
    assert below_threshold(swept) == []
