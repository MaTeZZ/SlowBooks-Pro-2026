"""A statement in the Inbox, in a real browser (documents_fake)."""

import pytest

pytest.importorskip("playwright.sync_api")

from tests.app_questions import on_question  # noqa: E402
from tests.edition.inbox_fake import item, step  # noqa: E402
from tests.edition.documents_fake import ACCOUNTS, LINES, Papers, paper, statement, statement_item  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE, browser_fixture, open_inbox_fixture  # noqa: E402,F401
from tests.edition.test_browser_papers import MARK, SEEN  # noqa: E402
from tests.test_browser_ui import API  # noqa: E402


@pytest.fixture(autouse=True)
def _accounts(monkeypatch):
    monkeypatch.setitem(API, "/api/accounts", ACCOUNTS)


@pytest.fixture(name="show")
def show_fixture(open_inbox):
    def start(inbox, **more):
        page = open_inbox(inbox, "#/inbox/STATE4", ready="#ed-item", **more)
        page.evaluate(SETTLE)
        return page

    return start


def _group(page, key):
    return page.locator(f'#ed-st-lines [data-group="{key}"] li').evaluate_all("all => all.map(li => Number(li.dataset.line))")


def _choose(page, words):
    """Type a category and take it, as a person does."""
    page.wait_for_function("() => document.activeElement.matches('.ed-line__edit input')")
    page.keyboard.type(words)
    page.keyboard.press("Enter")


def _now_open(page, n):
    page.wait_for_function("n => document.querySelector('.ed-line--open')?.dataset.line === String(n)", arg=n)
    page.evaluate(SETTLE)


def test_the_lines_stand_in_groups_with_what_will_become_of_them(show):
    page = show(Papers())
    said = page.inner_text("#ed-item")
    assert "8 lines: 4 will be entered, 3 need you, 1 already there." in said
    assert "Sep 1, 2026 to Sep 30, 2026. Opening $5,000.00, in $450.41, out $1,734.72, closing $3,715.69." in said
    assert page.locator(".ed-st-group summary").all_inner_texts() == ["Need you (3)", "Will be entered (4)", "Already there (1)"]
    assert (_group(page, "ask"), _group(page, "post"), _group(page, "there")) == ([4, 5, 7], [1, 3, 6, 8], [2])
    assert page.locator("#ed-item [type=submit]").inner_text() == "Enter 4 lines"
    line = " ".join(page.locator('[data-line="3"] .ed-line').inner_text().split())
    assert line == "Sep 3 SHELL OIL 5744 6200 - Fuel -$42.50"


def test_a_line_shows_its_place_on_the_page(show):
    inbox = Papers()
    page = show(inbox)
    page.focus('[data-line="6"] .ed-line')
    mark = page.evaluate(MARK)
    y = inbox.statement["lines"][5]["y"] / 792
    assert mark[1] < y < mark[3] and mark[3] - mark[1] < 0.035
    assert mark[0] < 0.05 and mark[2] > 0.95


def test_a_line_on_a_later_page_turns_to_it(show):
    inbox = Papers()
    inbox.statement, pages = statement(LINES * 12)
    inbox.paper("PSTATE").update(paper("PSTATE", "long.pdf", words=pages, size=(612, 792), item={"ref": "STATE4", "state": "needs_you"}, kind="statement"))
    page = show(inbox)
    assert page.text_content("#ed-paper-n") == "Page 1 of 3"
    page.focus('[data-line="86"] .ed-line')
    assert page.text_content("#ed-paper-n") == "Page 3 of 3"
    assert page.evaluate(MARK)


def test_choosing_goes_from_line_to_line_by_keyboard_alone(show):
    inbox = Papers()
    page = show(inbox)
    assert page.evaluate("document.activeElement.closest('li')?.dataset.line") == "4", "the first one that needs somebody"
    page.keyboard.press("Enter")
    _choose(page, "meals")
    _now_open(page, 5)
    assert inbox.calls == [("POST", "/statements/STATE4/lines", {"content_hash": "1" * 64, "changes": [{"n": 4, "account_id": 8}]})]
    assert "SQ *TIDE COFFEE: Meals." in page.inner_text("#ed-st-said")
    _choose(page, "rent")
    _now_open(page, 7)
    _choose(page, "tools")
    page.wait_for_function("() => document.activeElement.type === 'submit'")
    assert inbox.calls[2][2] == {"content_hash": "3" * 64, "changes": [{"n": 7, "account_id": 9}]}
    assert page.locator("#ed-item [type=submit]").inner_text() == "Enter 7 lines"
    assert "7 will be entered, 0 need you" in page.inner_text("#ed-st-top")
    assert page.inner_text("#modal-title") == "Checking 4417, September 2026: 8 lines, 0 need you"


def test_a_choice_made_while_the_one_before_is_saved_is_not_lost(show):
    inbox = Papers()
    page = show(inbox)
    page.evaluate("""() => { const post = API.post; API.post = async (...a) => { await new Promise(r => setTimeout(r, 150)); return post.apply(API, a); }; }""")
    # three lines, faster than the answers come
    page.evaluate("() => Promise.all([[4, 8], [5, 4], [7, 9]].map(([n, account_id]) => EditionStatements._change([{ n, account_id }], n)))")
    sent = [body for _, path, body in inbox.calls if path.endswith("/lines")]
    assert [b["changes"][0]["n"] for b in sent] == [4, 5, 7]
    assert len({b["content_hash"] for b in sent}) == 3, "each is made on the statement as the one before left it"
    assert [x["account"] for x in inbox.statement["lines"] if x["n"] in (4, 5, 7)] == ["Meals", "Rent", "Tools"]
    page.wait_for_function("() => document.querySelector('.ed-actions [type=submit]').textContent === 'Enter 7 lines'")


def test_always_is_offered_after_a_person_chose_and_says_what_came_of_it(show):
    inbox = Papers()
    page = show(inbox)
    page.click('[data-line="3"] .ed-line')
    page.wait_for_selector("#ed-st-category", state="attached")
    assert "As in your last 3 entries for this name." in page.inner_text('[data-line="3"]')
    assert page.locator('button:text("Always do this?")').count() == 0
    page.click('[data-line="7"] .ed-line')
    _choose(page, "tools")
    _now_open(page, 4)
    page.click("#ed-st-said button")
    page.wait_for_function("() => document.getElementById('ed-st-said').textContent.includes('It fits 14 lines you entered before.')")
    assert inbox.calls[-1] == ("POST", "/statements/STATE4/always", {"n": 7})
    assert page.locator("#ed-st-said button").count() == 0
    # words that name nobody make no rule, and the server says so
    inbox.always = {"no": True, "sentence": "The bank's words for this line do not say who it was, so PraxeumBooks asks each time."}
    page.click('[data-line="5"] .ed-line')
    _choose(page, "rent")
    page.wait_for_function("() => document.getElementById('ed-st-said').textContent.includes('ZELLE')")
    page.click("#ed-st-said button")
    page.wait_for_function("() => document.getElementById('ed-st-said').textContent.includes('PraxeumBooks asks each time.')")


def test_a_new_rule_decides_the_lines_like_it_and_the_yes_counts_them(show):
    inbox = Papers()
    inbox.statement, pages = statement(LINES * 3)
    page = show(inbox)
    page.click('[data-line="7"] .ed-line')
    _choose(page, "tools")
    _now_open(page, 12)
    assert page.locator("#ed-item [type=submit]").inner_text() == "Enter 13 lines"
    page.click("#ed-st-said button")
    page.wait_for_function("() => document.querySelector('#ed-item [type=submit]').innerText === 'Enter 15 lines'")
    assert "15 will be entered, 6 need you" in page.inner_text("#ed-st-top")
    assert page.evaluate("document.querySelector('.ed-line--open').dataset.line") == "12", "the line being decided stays open"


def test_a_line_can_stay_on_the_bank_page_or_be_the_same_payment(show):
    inbox = Papers()
    inbox.statement["lines"][4].update(question=True, how="near", why="Your bank page has the same amount on Sep 7, 2026. Is it this payment?")
    page = show(inbox)
    page.click('[data-line="4"] .ed-line')
    page.click('button:text-is("Bank page only")')
    _now_open(page, 5)
    assert _group(page, "list") == [4]
    assert "Is it this payment?" in page.inner_text('[data-line="5"]') and page.locator("#ed-st-category").count() == 0
    assert page.evaluate("document.activeElement.textContent") == "Yes, it is the same"
    page.keyboard.press("Enter")
    _now_open(page, 7)
    assert _group(page, "there") == [2, 5]
    assert [c[2]["changes"] for c in inbox.calls] == [[{"n": 4, "decision": "list"}], [{"n": 5, "decision": "same"}]]


@pytest.mark.parametrize("state", ["needs_you", "applied"])
def test_what_is_left_to_do_on_the_bank_page_is_said_on_its_line(show, state):
    """A yes to "Is this its payment?" pays no bill, and the line said so only when it was opened."""
    inbox = Papers(items=[statement_item(state=state)])
    say = "You said that this pays bill 7 of Harbor Fuel. It stays open until you press Match on this line on your bank page."
    inbox.statement["state"] = state
    inbox.statement["lines"][4].update(fate="list", how="chosen", why=say, to_do=True)
    inbox.statement["lines"][3].update(fate="list", how="chosen", why="It only goes to your bank page, as you chose.")
    page = show(inbox)
    assert _group(page, "list") == [4, 5]
    assert page.locator('[data-group="list"] .ed-why').all_inner_texts() == [say]


def test_a_line_left_without_a_category_can_get_one_after_all(show):
    inbox = Papers()
    inbox.statement["lines"][3].update(fate="list", how="chosen", decision="list", why="It goes to your bank page without a category, as you chose.")
    page = show(inbox)
    page.click('[data-line="4"] .ed-line')
    assert page.locator('button:text-is("Bank page only")').count() == 0
    _choose(page, "meals")
    _now_open(page, 5)
    assert inbox.calls[0][2]["changes"] == [{"n": 4, "account_id": 8, "decision": None}]


def test_what_was_checked_follows_each_change(show):
    inbox = Papers()
    page = show(inbox)
    inbox.statement["checks"] = [{"level": "stop", "code": "sum", "text": "The lines come to $18.00 more than the closing balance."}]
    page.click('[data-line="4"] .ed-line')
    _choose(page, "meals")
    _now_open(page, 5)
    assert "$18.00 more" in page.inner_text(".ed-check--stop") and page.is_disabled("#ed-item [type=submit]")


def test_a_wrongly_read_line_can_be_put_right(show):
    inbox = Papers()
    page = show(inbox)
    page.click('[data-line="3"] .ed-line')
    page.click('button:text-is("Correct this line")')
    page.wait_for_selector("#ed-st-amount")
    page.fill("#ed-st-amount", "-24.50")
    page.keyboard.press("Enter")
    page.wait_for_selector("#ed-st-amount", state="detached")
    assert inbox.calls == [("POST", "/statements/STATE4/lines", {"content_hash": "1" * 64, "changes": [{"n": 3, "amount": "-24.50"}]})], "Enter saves the line and enters nothing"
    page.click('[data-line="3"] .ed-line')
    assert "You changed this line. On the page PraxeumBooks read: -42.50." in page.inner_text('[data-line="3"]')


def test_a_line_can_be_taken_out_and_one_added(show):
    inbox = Papers()
    page = show(inbox)
    asked = []
    on_question(page, lambda d: (asked.append(d.message), d.accept()))
    page.click('[data-line="5"] .ed-line')
    page.click('button:text-is("Correct this line")')
    page.click('button:text-is("This line is not on the page")')
    page.wait_for_selector('[data-line="5"]', state="detached")
    assert asked == ["Take ZELLE TO M REYES, -$300.00, out of this list?"]
    page.click('summary:text("Something was read wrong")')
    page.fill("#ed-new-date", "2026-09-18")
    page.fill("#ed-new-amount", "-12.00")
    page.fill("#ed-new-payee", "FERRY")
    page.click('button:text-is("Add the line")')
    page.wait_for_selector('.ed-line:has-text("FERRY")')
    assert [{k: v for k, v in c[2].items() if k != "content_hash"} for c in inbox.calls] == [
        {"changes": [], "remove": [5]}, {"changes": [], "add": [{"date": "2026-09-18", "amount": "-12.00", "payee": "FERRY", "page": 1}]}]
    # the one a person added has no place on the page, and one taken out can come back
    page.focus('.ed-line:has-text("FERRY")')
    page.click('summary:text("Something was read wrong")')
    page.click('button:text-is("Put it back")')
    page.wait_for_selector('[data-line="5"]')
    assert inbox.calls[-1][2]["changes"] == [{"n": 5, "removed": False}]


def test_a_balance_read_wrong_can_be_put_right(show):
    inbox = Papers()
    page = show(inbox)
    page.click('summary:text("Something was read wrong")')
    page.fill("#ed-new-opening", "5009.00")
    page.click('button:text-is("Save the balances")')
    page.wait_for_function("() => document.getElementById('ed-st-top').textContent.includes('Opening $5,009.00')")
    assert inbox.calls == [("POST", "/statements/STATE4/lines", {"content_hash": "1" * 64, "changes": [], "opening": "5009.00", "closing": "3715.69"})]


@pytest.mark.parametrize("how, there", [("closed", False), ("no_day", False), ("no_category", True)])
def test_a_category_is_asked_for_only_where_it_can_be_used(show, how, there):
    inbox = Papers()
    inbox.statement["lines"][3].update(how=how, why="Its day could not be read. Type it in.")
    page = show(inbox)
    page.click('[data-line="4"] .ed-line')
    page.evaluate(SETTLE)
    assert (page.locator("#ed-st-category").count() == 1) == there
    assert (page.locator("#ed-st-date").count() == 1) == (how == "no_day")


def test_the_account_is_asked_for_before_the_yes(show):
    inbox = Papers()
    inbox.statement["account"]["bank_account_id"] = None
    inbox.statement["checks"].insert(0, {"level": "stop", "code": "which_account", "text": "Choose the account this statement is for."})
    page = show(inbox)
    assert page.evaluate("document.activeElement.id") == "ed-st-account"
    assert page.is_disabled("#ed-item [type=submit]")
    page.select_option("#ed-st-account", "1")
    page.wait_for_function("() => !document.querySelector('#ed-item [type=submit]').disabled")
    assert inbox.calls == [("POST", "/statements/STATE4/account", {"bank_account_id": 1})]


def test_a_first_statement_says_where_to_add_the_account(show):
    inbox = Papers()
    inbox.statement["account"]["bank_account_id"], inbox.statement["banks"] = None, []
    inbox.statement["checks"].insert(0, {"level": "stop", "code": "which_account", "text": "The account ending in 4417 is not on your Banking page yet.", "links": [{"text": "Open Banking", "hash": "#/banking"}]})
    page = show(inbox)
    assert "is not on your Banking page yet" in page.inner_text("#ed-st-top .ed-note")
    assert page.locator('.ed-check--stop a[href="#/banking"]').inner_text() == "Open Banking"


def test_an_account_out_of_use_is_not_shown_as_another(show):
    """It is no choice any more, and the list must not stand on the next one."""
    inbox = Papers()
    inbox.statement["account"]["bank_account_id"] = 77
    page = show(inbox)
    assert page.evaluate("[document.activeElement.id, document.getElementById('ed-st-account').value]") == ["ed-st-account", ""]


@pytest.mark.parametrize("how", ["near", "set_aside"])
def test_a_line_that_is_there_already_can_be_another_one(show, how):
    inbox = Papers()
    inbox.statement["lines"][1].update(fate="there", how=how, why="Your bank page has it already: Sep 1, 2026.")
    page = show(inbox)
    page.click('[data-group="there"] summary')
    page.click('[data-line="2"] .ed-line')
    page.click('button:text-is("It is another one")')
    page.wait_for_function("() => EditionStatements._line(2).fate === 'ask'")
    assert inbox.calls[-1][2]["changes"] == [{"n": 2, "decision": "other"}]


@pytest.mark.parametrize("open_, yes", [(("2026-08-31", 990.0), True), (("2026-08-31", 990.0), False), (("2026-09-30", 3715.69), None)])
def test_another_months_reconciliation_is_not_opened_without_a_word(show, monkeypatch, open_, yes):
    """One is open: August's. The person says which figures it is to have."""
    inbox = Papers()
    inbox.items[-1].update(state="applied", reason=None)
    monkeypatch.setitem(API, "/api/banking/reconciliations/9/transactions", {"id": 9, "statement_date": open_[0], "statement_balance": open_[1]})
    page = show(inbox)
    asked, put = [], []
    on_question(page, lambda d: (asked.append(d.message), d.accept() if yes else d.dismiss()))
    page.route("**/api/banking/reconciliations", lambda r: r.fulfill(status=409, json={"detail": {"message": "One is open", "existing_id": 9}}))
    page.route("**/api/banking/reconciliations/9", lambda r: (put.append(r.request.post_data_json), r.fulfill(status=200, json={"id": 9})))
    page.evaluate("() => { BankingPage.showReconcileView = id => { window.shown = id; }; }")
    page.click('button:text-is("Reconcile this statement")')
    page.wait_for_function("() => window.shown === 9")
    assert len(asked) == (yes is not None) and put == ([{"statement_date": "2026-09-30", "statement_balance": "3715.69"}] if yes else [])
    if asked:
        assert "Aug 31, 2026 with $990.00" in asked[0] and "Sep 30, 2026 with $3,715.69" in asked[0]


def test_an_undone_statement_says_where_its_lines_are(show):
    inbox = Papers()
    inbox.items[-1].update(state="undone", reason="Its lines are set aside on your bank page, under \"Show excluded\".")
    assert 'under "Show excluded"' in show(inbox).inner_text("#ed-st-top")


def test_what_does_not_add_up_cannot_be_entered(show):
    inbox = Papers()
    inbox.statement["checks"][0] = {"level": "stop", "code": "sum", "text": "The lines come to $9.00 less than the closing balance."}
    page = show(inbox)
    assert page.is_disabled("#ed-item [type=submit]")
    assert "The lines come to $9.00 less" in page.inner_text("#ed-st-top")
    assert "The lines come to $9.00 less" in page.inner_text(".ed-check--stop")


def test_the_yes_says_what_came_of_it_and_the_dialog_stays(show):
    inbox = Papers()
    inbox.approve = lambda it, _b: inbox._decided(it, "applied", "3 lines are entered. 1 is on the bank page: SHELL OIL 5744, the period is closed.")
    page = show(inbox)
    page.evaluate(SEEN)
    page.click("#ed-item [type=submit]")
    page.wait_for_function("() => document.querySelector('#ed-item')?.innerText.includes('3 lines are entered.')")
    assert inbox.calls == [("POST", "/proposals/STATE4/approve", {"content_hash": "1" * 64, "password": None})]
    page.evaluate(SETTLE)
    assert page.evaluate("document.activeElement.textContent").startswith("Done. 3 lines are entered.")
    assert page.locator('#ed-item a[href="#/banking/1"]').inner_text() == "Open the bank page"
    assert page.locator("#ed-item").get_by_role("button", name="Undo").count() == 1
    assert page.locator("#ed-item [type=submit]").count() == 0
    assert page.locator(".ed-st-group summary").all_inner_texts() == ["Not entered (3)", "With a category (4)", "Already there (1)"]
    # its lines can still be read, and not decided any more
    page.click('[data-line="3"] .ed-line')
    assert page.locator("#ed-st-category").count() == 0


def test_a_statement_that_changed_meanwhile_is_shown_as_it_is(show):
    inbox = Papers()
    page = show(inbox)
    inbox.statement["content_hash"] = "8" * 64
    page.click('[data-line="4"] .ed-line')
    _choose(page, "meals")
    page.wait_for_selector(".toast-error")
    assert "changed after it was shown to you" in page.inner_text(".toast-error")
    page.wait_for_function("() => EditionInbox._item.content_hash === '8'.repeat(64)")
    assert _group(page, "ask") == [4, 5, 7]


def test_an_idea_is_no_choice(show):
    inbox = Papers()
    inbox.statement["lines"][3]["idea"] = {"account_id": 8, "account": "Meals"}
    page = show(inbox)
    assert "Meals" not in page.inner_text("#ed-st-lines")
    page.click('[data-line="4"] .ed-line')
    assert "An idea: Meals" in page.inner_text('[data-line="4"]')
    page.click('button:text-is("Use it")')
    _now_open(page, 5)
    assert inbox.calls[0][2]["changes"] == [{"n": 4, "account_id": 8}]


def test_what_a_statement_says_is_text(show):
    bad = '<img src=x onerror="window.hit=1">'
    inbox = Papers()
    inbox.statement["lines"][3].update(payee=bad, words=bad + "2", why=bad, idea={"account_id": 8, "account": bad}, was={"payee": bad, "amount": bad}, decision="list")
    inbox.statement["checks"][0]["text"] = bad
    page = show(inbox)
    page.click('[data-line="4"] .ed-line')
    assert bad in page.inner_text('[data-line="4"]')
    assert page.evaluate("[window.hit, document.querySelectorAll('#ed-item img, #ed-item a').length]") == [None, 0]


def test_who_may_only_look_sees_the_lines_and_changes_none(show):
    page = show(Papers(), role="accountant")
    page.click('[data-line="4"] .ed-line')
    assert page.locator("#ed-st-category").count() == 0
    assert page.locator("#ed-item").get_by_role("button", name="Enter 4 lines").count() == 0


def test_the_arrows_go_from_line_to_line(show):
    page = show(Papers())
    page.focus('[data-line="7"] .ed-line')
    page.keyboard.press("ArrowDown")
    assert page.evaluate("document.activeElement.closest('li').dataset.line") == "1"
    page.keyboard.press("ArrowUp")
    assert page.evaluate("document.activeElement.closest('li').dataset.line") == "7"


def test_on_a_phone_a_line_leads_to_its_place_on_the_page(show):
    page = show(Papers(), width=390, height=844)
    page.click(".ed-paper__fold")
    page.click('[data-line="4"] .ed-line')
    page.click('button:text-is("Show it on the page")')
    assert page.is_visible("#ed-paper-view") and page.evaluate("document.activeElement.id") == "ed-paper-view"
    assert page.evaluate("document.querySelector('.ed-paper__mark').getBoundingClientRect().top") > 0


def test_three_hundred_lines_stay_quick(show):
    inbox = Papers()
    inbox.statement, pages = statement(LINES * 38)
    inbox.paper("PSTATE").update(paper("PSTATE", "long.pdf", words=pages, size=(612, 792), item={"ref": "STATE4", "state": "needs_you"}, kind="statement"))
    page = show(inbox)
    assert page.locator("#ed-st-lines li").count() == 304
    took = page.evaluate("""() => { const t = performance.now(); for (const n of [4, 5, 7, 12, 13]) { EditionStatements.toggle(n); document.body.offsetHeight; } return (performance.now() - t) / 5; }""")
    assert took < 200, took
    assert page.locator("#ed-item select").count() == 2, "one list of accounts, for the line that is open"
    page.keyboard.press("Escape")


def test_a_done_statement_does_not_list_a_link_for_every_line(show):
    done = statement_item(state="applied", decided_by="ana", decided_at="2026-12-24T19:00:00+00:00")
    done["steps"] = [step(1, "/api/bank-import/import-csv/1", "applied")] + [step(n, f"/api/banking/transactions/$1.lines.{n}/add", "applied", [["transactions", n]]) for n in range(2, 40)]
    page = show(Papers(items=[done, item("OTHER2", "Expense: Ferry, $9.00", "9.00", [])]))
    assert page.locator("#ed-st-top a").all_inner_texts() == ["Open the bank page"]


def test_a_done_statement_can_be_reconciled(show):
    page = show(Papers(items=[statement_item(state="applied", decided_by="ana", decided_at="2026-12-24T19:00:00+00:00")]))
    sent = []
    page.route("**/api/banking/reconciliations", lambda route: (sent.append(route.request.post_data_json), route.fulfill(status=409, json={"detail": {"message": "One is open.", "existing_id": 77}})))
    page.evaluate("() => { BankingPage.showReconcileView = id => { window.shown = id; }; BankingPage.renderRegister = async () => ''; BankingPage.mountRegister = () => {}; }")
    on_question(page, lambda q: q.dismiss())  # the open one stays as it is
    page.click('button:text-is("Reconcile this statement")')
    page.wait_for_function("() => window.shown === 77")
    assert sent == [{"account_id": 1, "statement_date": "2026-09-30", "statement_balance": "3715.69"}]
    assert page.evaluate("location.hash") == "#/banking/1"


def test_a_done_statement_has_nothing_to_enter_in_its_title(open_inbox):
    done = statement_item(state="applied", reason="3 lines wait on your bank page.") | {"title": "Checking 4417, September 2026: 8 lines, 4 to enter, 3 need you"}
    page = open_inbox(Papers(items=[done]), "#/inbox?show=done")
    assert page.inner_text(".ed-title") == "Checking 4417, September 2026: 8 lines" and "3 lines wait on your bank page." in page.inner_text(".ed-card")
    page.click(".ed-title")
    page.wait_for_selector("#ed-item")
    assert page.text_content("#modal-title") == "Checking 4417, September 2026: 8 lines"
