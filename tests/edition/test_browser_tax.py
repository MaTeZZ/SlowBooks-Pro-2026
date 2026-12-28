"""Tax season in a real browser, over the contract's answers (tax_fake)."""

import re
from datetime import datetime

import pytest

pytest.importorskip("playwright.sync_api")

from tests.edition.inbox_fake import Inbox  # noqa: E402
from tests.edition.tax_fake import Tax, question  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE  # noqa: E402
from tests.test_browser_ui import _open  # noqa: E402
from tests.test_theme_contrast import PAGE_SWEEP, _theme, below_threshold, browser_fixture  # noqa: E402,F401

LINK = '#sidebar .nav-link[data-page="tax-season"]'
BEFORE = "() => document.querySelector('" + LINK + "').closest('li').previousElementSibling.querySelector('[data-page]').dataset.page"
FOCUS = "() => document.activeElement.getAttribute('aria-label') || document.activeElement.textContent.trim()"


@pytest.fixture(name="show")
def show_fixture(browser):
    pages = []

    def start(tax, at="", width=1280, role=None, inbox=None, ready="#tx", day=datetime(2027, 1, 4, 12)):
        page = _open(browser, width, 900, "#/")
        pages.append(page)
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(str(e)))
        page.clock.set_fixed_time(day)
        page.route("**/api/edition/**", (inbox or Inbox([])).handle)
        page.route("**/api/edition/tax/**", tax.handle)
        if role:
            page.evaluate("role => App.setRole(role)", role)
        page.evaluate("at => App.navigate(at)", at if at.startswith("#") else f"#/tax-season{at}")
        page.wait_for_selector(ready)
        page.evaluate(SETTLE)
        return page

    yield start
    for page in pages:
        assert page.errors == []
        page.close()


def _press(page, name, within="#tx"):
    """The button of that name, or whose name begins with "name,"."""
    page.locator(within).get_by_role("button", name=re.compile(f"^{re.escape(name)}(,|$)")).click()
    page.evaluate(SETTLE)


def _row(page, line):
    return page.locator(f'#tx tr[data-row*="|{line}|"]')


def _put(tax):
    return [(a["about"], a["key"], a["value"]) for method, what, body in tax.calls if what == "answers" for a in body["answers"]]


# -- the entry -------------------------------------------------------------------


def test_the_entry_is_under_tax_forms_and_moves_beside_reports_when_those_are_away(show):
    page = show(Tax())
    assert page.evaluate(BEFORE) == "hr-tax-forms"
    assert page.is_visible(LINK) and "active" in page.get_attribute(LINK, "class")
    # Settings hides the whole section: ours is not a part of it
    page.evaluate("App.applyHiddenMenu({ hidden_menu: JSON.stringify(['section:Payroll & HR']) })")
    page.evaluate("App.settings = { hidden_menu: JSON.stringify(['section:Payroll & HR']) }; App.applyHiddenMenu(App.settings)")
    assert page.evaluate(BEFORE) == "reports"
    assert page.is_visible(LINK) and not page.is_visible('#sidebar .nav-link[data-page="hr-tax-forms"]')
    # and back, and its own choice under Settings counts
    page.evaluate("App.settings = { hidden_menu: '[]' }; App.applyHiddenMenu(App.settings)")
    assert page.evaluate(BEFORE) == "hr-tax-forms"
    page.evaluate("App.settings = { hidden_menu: JSON.stringify(['tax-season']) }; App.applyHiddenMenu(App.settings)")
    assert not page.is_visible(LINK)
    assert page.evaluate("FastRack.byId('edition_tax').target") == "#/tax-season"


def test_a_bookkeeper_has_the_entry_beside_reports(show):
    page = show(Tax())
    page.evaluate("document.querySelector('#sidebar .nav-link[data-page=\"hr-tax-forms\"]').parentElement.dataset.hiddenRole = '1'; App.syncSidebarHidden()")
    assert page.evaluate(BEFORE) == "reports"
    assert page.is_visible(LINK)


def test_the_year_is_the_one_that_ended_until_the_end_of_april(show):
    page = show(Tax())
    season = "(...d) => EditionTax.season(new Date(...d))"
    assert [page.evaluate(f"d => ({season})(...d)", d) for d in ([2026, 11, 28], [2027, 0, 1], [2027, 3, 30], [2027, 4, 1])] == [2026, 2026, 2026, 2027]
    assert page.input_value("#tx-year") == "2026"
    page.select_option("#tx-year", "2027")
    page.wait_for_selector("text=has not checked the tax rules for 2027")
    assert page.locator("#tx li, #tx table").count() == 0


def test_tax_forms_points_here(show):
    page = show(Tax(), "#/hr/tax-forms", ready="#w2-year")
    assert page.locator("#page-content .page-header + p a").get_attribute("href") == "#/tax-season"


# -- who files -------------------------------------------------------------------


def test_it_asks_who_files_before_anything_else(show):
    tax = Tax(None, None)
    page = show(tax)
    counts = []
    page.on("request", lambda r: r.url.endswith("/api/edition/count") and counts.append(r))
    assert page.locator("#tx .tx-steps").count() == 0
    page.get_by_role("group", name="Contractor forms (1099)").get_by_label("My accountant").check()
    page.wait_for_function("() => document.querySelector('[name=tx-who-contractors]:checked')")
    assert page.locator("#tx .tx-steps").count() == 0, "the other half is still open"
    page.get_by_role("group", name="Payroll forms (W-2, 941, 940)").get_by_label("I do").check()
    page.wait_for_selector(".tx-steps")
    assert _put(tax) == [("company", "who_files_contractors", "accountant"), ("company", "who_files_payroll", "me")]
    assert len(counts) == 2, "who files decides what is due: the number at the Inbox goes with it"
    assert len(page.locator(".tx-who input:checked").all()) == 2, "the choices stay until they are done with"
    _press(page, "Continue")
    assert page.inner_text("#tx-who-line").startswith("Your accountant files the 1099s. You file the payroll forms.")
    assert page.evaluate(FOCUS) == "Change who files"
    _press(page, "Change who files")
    assert page.locator(".tx-who input:checked").count() == 2


def test_the_arrow_keys_reach_every_choice(show):
    """The browser chooses with each arrow: nothing may close under it."""
    tax = Tax("accountant", None, {"payroll": False})
    page = show(tax)
    _press(page, "Change who files")
    for value in ("payroll_company", "me"):
        page.keyboard.press("ArrowDown")
        page.wait_for_function("v => document.querySelector('.tx-who input:checked')?.value === v && document.activeElement.value === v", arg=value)
        page.evaluate(SETTLE)
    assert [v for _, _, v in _put(tax)][-1] == "me" and tax.who["contractors"] == "me"
    # two at once: the last one counts
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    page.wait_for_function("() => document.querySelector('.tx-who input:checked')?.value === 'accountant' && !!document.querySelector('#tx-pack')")
    page.evaluate(SETTLE)
    assert tax.who["contractors"] == "accountant" and page.evaluate("document.activeElement.value") == "accountant"


def test_only_what_the_company_has_is_shown(show):
    page = show(Tax(None, None, {"payroll": False}))
    assert page.locator(".tx-who legend").all_inner_texts() == ["Contractor forms (1099)"]
    page = show(Tax(None, None, {"payroll": False, "contractors": False}))
    said = page.inner_text("#tx")
    assert "nothing to file for 2026" in said
    assert page.locator("#tx button, #tx .note--caution").count() == 0
    # somebody is marked already: no word about marking
    tax = Tax(None, None, {"payroll": False, "contractors": False})
    tax.below = "1 contractor was paid less than $2,000, so no 1099 is needed."
    page = show(tax)
    said = page.inner_text("#tx")
    assert tax.below in said and "mark them" not in said
    assert page.get_by_role("link", name="Look at the payments").get_attribute("href") == "#/tax-season/contractors"
    # tax held back makes a 1099 due for any amount: that can still be said
    page.get_by_role("button", name="I held back tax from somebody").click()
    page.wait_for_function(SETTLE)
    assert ("PUT", "answers", {"answers": [{"about": "company", "key": "withheld_24", "value": "yes"}]}) in tax.calls


def test_the_contractors_page_says_what_is_not_settled(show):
    tax = Tax("me", "accountant")
    ada = next(p for p in tax.people if p["name"] == "Ada Finch")
    ada.update(sure=False, missing=["The books start after June 30, 2026. What you paid before is not in this sum: see the questions."],
               no_pay=[{"date": "2026-05-05", "what": "Expense", "number": "", "amount": "90.00", "account": "Travel"}])  # fmt: skip
    page = show(tax, "/contractors")
    page.evaluate("document.querySelectorAll('#tx details').forEach(d => { d.open = true; })")
    hers = page.locator('[data-vendor="15"]').inner_text()
    assert "The books start after June 30" in hers and "this is no pay for work" in hers and "Travel" in hers
    assert "Not decided (1)" in page.inner_text("#tx-people") and "Subcontractor Costs" in page.locator('[data-vendor="12"]').inner_text()
    assert "Sending them on paper?" in page.inner_text("#tx")
    tax.online_only = True
    assert "Sending them on paper?" not in show(tax, "/contractors").inner_text("#tx")


# -- my accountant files ---------------------------------------------------------


def test_the_accountants_way_is_three_steps(show):
    page = show(Tax())
    assert page.locator(".tx-steps h3").all_inner_texts() == ["Fill in what your accountant needs", "Answer a few questions", "Give your accountant the tax pack"]
    assert page.locator("#tx-list .ed-card__do a").evaluate_all("all => all.map(a => a.getAttribute('href'))") == ["#/vendors/13", "#/tax-season/contractors", "#/payroll"]
    assert "Fri, Jan 15, 2027" in page.inner_text("#tx-pack") and "our advice" in page.inner_text("#tx-pack")
    # the official dates are one line until they are opened
    assert not page.is_visible("text=Form 941 for October to December")
    page.click("#tx .tx-fold summary >> text=Official dates")
    assert page.is_visible("text=Form 941 for October to December")
    assert page.inner_text("#tx").count("files nothing") == 1


def test_questions_come_one_at_a_time(show):
    tax = Tax()
    page = show(tax)
    legend = page.locator("#tx-questions legend")
    assert legend.all_inner_texts() == ["What is the legal name of the business?"]
    _press(page, "Save")
    assert legend.inner_text() == "How often do you pay payroll tax to the IRS?"
    _press(page, "Skip")
    assert legend.inner_text().startswith("How much payroll tax did you pay")
    _press(page, "I don’t know")
    # nothing ticked is an answer too, once it is saved
    assert legend.inner_text() == "Which of these pay items are tips?"
    _press(page, "Save")
    page.fill("#tx-a", "600 123 456")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelector('#tx-questions legend').textContent.includes('overtime')")
    # what the server proposes is filled in, and said to be a proposal
    assert page.input_value("#tx-a") == "66.59"
    assert "Our proposal" in page.inner_text("#tx-questions")
    _press(page, "Save")
    assert legend.inner_text() == "How often do you pay payroll tax to the IRS?", "the skipped one comes back"
    _press(page, "Save")
    page.wait_for_selector("text=Choose or type an answer")
    page.get_by_label("Once a month").check()
    _press(page, "Save")
    assert "All answered." in page.inner_text("#tx-questions")
    assert _put(tax) == [
        ("company", "legal_name_ok", "Harbor Light Woodworks"), ("quarter:4", "deposits", "unknown"), ("company", "tip_items", ["none"]), ("state:WA", "state_id", "600 123 456"),
        ("employee:1", "overtime_ok", "66.59"), ("company", "deposit_schedule", "monthly"),
    ]  # fmt: skip


def _his(tax):
    """What the accountant may know comes behind what only the owner can."""
    for q in tax.questions:
        q["accountant"] = q["key"] in ("legal_name_ok", "deposit_schedule", "deposits", "state_id")
    tax.questions.sort(key=lambda q: q["accountant"])
    return tax


@pytest.mark.parametrize("width", [1280, 390])
def test_the_rest_can_be_left_to_the_accountant(show, width):
    tax = _his(Tax())
    page = show(tax, width=width)
    asked = page.locator("#tx-questions legend")
    assert asked.all_inner_texts() == ["Which of these pay items are tips?"] and "2 left" in page.inner_text(".tx-ask"), "only what is the owner's to say"
    _press(page, "Save")
    assert page.locator("#tx-rest").count() == 0
    _press(page, "Save")
    rest = page.locator("#tx-rest")
    assert rest.locator("p").all_inner_texts() == ["Your accountant may know the answers to the last 4 questions, about tax payments and numbers."] and asked.count() == 0
    assert rest.locator("button").all_inner_texts() == ["Answer them", "Leave the rest to my accountant"]
    boxes = rest.locator("button").evaluate_all("all => all.map(b => { const r = b.getBoundingClientRect(); return [r.left >= 0, r.right <= innerWidth, r.height >= 20]; })")
    assert all(all(b) for b in boxes)
    tax.for_accountant = [q["text"] for q in tax.questions if q["accountant"]]
    _press(page, "Leave the rest to my accountant")
    assert _put(tax)[-1] == ("company", "rest_to_accountant", "yes")
    said = page.inner_text("#tx-questions")
    assert "You left the rest to your accountant." in said and "4 questions go to your accountant with the tax pack" in said
    assert page.inner_text("#tx-questions h3") == "Your answers" and page.evaluate(FOCUS) == "Your answers"
    # and one of them answered after all
    page.click("text=Answered (6)")
    assert page.locator("#tx-answered strong").all_inner_texts().count("Left to your accountant") == 4
    _press(page, "Change: What is your employer number with Washington?")
    page.fill("#tx-a", "600 123")
    page.keyboard.press("Enter")
    page.wait_for_function("() => [...document.querySelectorAll('#tx-answered strong')].some(s => s.textContent === '600 123')")
    assert page.locator("#tx-answered strong").all_text_contents().count("Left to your accountant") == 3
    # a new question that only the owner can answer is asked, whatever was left
    tax.questions.insert(0, question("sick_pay", "Did an insurance company pay sick pay?"))
    page.evaluate("App.navigate(location.hash)")
    page.wait_for_selector("#tx-questions legend")
    assert asked.inner_text() == "Did an insurance company pay sick pay?" and page.locator("#tx-rest").count() == 0


def test_the_rest_can_be_answered_and_left_halfway(show):
    tax = _his(Tax())
    for q in tax.questions:
        q["value"] = None if q["accountant"] else "0"
    page = show(tax)
    _press(page, "Answer them")
    legend = page.locator("#tx-questions legend")
    assert legend.inner_text() == "What is the legal name of the business?" and "4 left" in page.inner_text(".tx-ask")
    _press(page, "Save")
    assert legend.inner_text() == "How often do you pay payroll tax to the IRS?"
    _press(page, "Leave the rest to my accountant")
    assert [q["left"] for q in tax.questions if q["accountant"]] == [False, True, True, True]
    assert page.locator("#tx-questions legend").count() == 0


def _loose(n=2):
    rows = [("t1:85000", "CHECK 1344", "Subcontractor Costs", "850.00"), ("t2:38000", "CHECK 1377", "Repairs & Maintenance", "380.00")]
    rows += [(f"t{i}:100", f"CHECK {i}", "Repairs & Maintenance", "1.00") for i in range(3, n + 1)]
    items = [{"id": i, "date": "2026-12-31", "text": text, "account": account, "amount": amount, "who": None} for i, text, account, amount in rows]
    return question("unnamed_1099:123000", f"{n} payments name no vendor, $1,230.00 in all.", "payments", choices=[["12", "Mara Quill"], ["13", "Tomas Reed"]], items=items, owner=True)


@pytest.mark.parametrize("width", [1280, 390])
def test_go_leads_to_the_payments_that_name_nobody(show, width):
    tax = Tax()
    tax.questions.append(_loose(20))
    tax.checklist = [{"key": "unnamed", "text": "20 payments name no vendor.", "go": "question:unnamed_1099", "n": 20, "more": "", "link": None}]
    page = show(tax, width=width)
    assert page.inner_text("#tx-questions legend") == "What is the legal name of the business?"
    _press(page, "Go: 20 payments name no vendor.")
    assert page.inner_text("#tx-questions legend").startswith("20 payments")
    assert page.locator("[data-pay]:visible").count() == 8 and page.locator("text=Show 12 more").count() == 1
    _press(page, "Save")
    page.wait_for_selector("text=Choose who got a payment first")
    assert not _put(tax)
    _press(page, "Choose who got CHECK 1344")
    pick = page.get_by_label("Who got CHECK 1344, $850.00")
    assert pick.locator("option").all_inner_texts() == ["Choose...", "Mara Quill", "Tomas Reed", "Nobody who needs a 1099"] and pick.evaluate("e => e === document.activeElement")
    pick.select_option("13")
    over = page.evaluate("() => [...document.querySelectorAll('#tx-questions *')].filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth).length")
    assert over == 0
    _press(page, "Save")
    assert _put(tax) == [("company", "unnamed_1099:123000", ["t1:85000=13"])]
    # once it is answered, the same button opens the answer
    tax.questions[-1].update(key="unnamed_1099=no", value="no")
    page.evaluate("App.navigate(location.hash)")
    page.wait_for_selector("#tx-answered")
    _press(page, "Go: 20 payments name no vendor.")
    assert page.locator('#tx-answered [data-key="unnamed_1099=no"] form').is_visible()
    page.locator("#tx-answered").get_by_role("button", name="No, none of them").click()
    page.wait_for_function("() => !document.querySelector('#tx-answered form')")
    assert _put(tax)[-1] == ("company", "unnamed_1099=no", "no")


@pytest.mark.parametrize("width", [1280, 390])
def test_yes_or_no_beside_each_of_several_payments(show, width):
    tax = Tax()
    several = _loose(3) | {"key": "also_paid:123100", "about": "vendor:13", "text": "3 payments have the name Tomas Reed in the text, $1,231.00 in all. Did Tomas Reed get that money?", "choices": [["yes", "Yes"], ["no", "No"]]}
    tax.questions = [several]
    page = show(tax, width=width)
    _press(page, "Save")
    page.wait_for_selector("text=Choose Yes or No beside a payment first")
    pick = page.get_by_label("Yes or no for CHECK 1344, $850.00")
    assert pick.locator("option").all_inner_texts() == ["Choose...", "Yes", "No"]
    pick.select_option("yes")
    page.get_by_label("Yes or no for CHECK 1377, $380.00").select_option("no")
    assert page.evaluate("() => [...document.querySelectorAll('#tx-questions *')].filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth).length") == 0
    _press(page, "Save")
    assert _put(tax) == [("vendor:13", "also_paid:123100", ["t1:85000=yes", "t2:38000=no"])]
    tax.questions = [several | {"value": None}]
    page.evaluate("App.navigate(location.hash)")
    _press(page, "Yes, all of them")
    assert _put(tax)[-1] == ("vendor:13", "also_paid:123100", "yes")
    page.wait_for_selector("#tx-answered")
    assert page.locator("#tx-answered strong").first.text_content() == "Yes"


def test_a_question_that_another_window_answered_gives_way_to_the_next(show):
    tax = Tax()
    tax.old = {"legal_name_ok"}
    page = show(tax)
    assert page.inner_text("#tx-questions legend") == "What is the legal name of the business?"
    _press(page, "Save")
    page.wait_for_selector("text=Here are the questions as they are now")
    assert page.inner_text("#tx-questions legend") == "How often do you pay payroll tax to the IRS?"


def test_what_goes_to_the_accountant_is_said_when_all_is_answered(show):
    tax = Tax()
    tax.for_accountant = ["What is the legal name of the business?", "Which form do you send the IRS for payroll tax?"]
    page = show(tax)
    assert "go to your accountant" not in page.inner_text("#tx-questions"), "not while there is something to answer"
    tax.questions = []
    page.evaluate("App.navigate(location.hash)")
    page.click("text=2 questions go to your accountant with the tax pack")
    said = page.inner_text("#tx-questions")
    assert "You have answered everything we ask you." in said and "Which form do you send" in said and "All answered." not in said


def test_go_opens_the_employee_it_names(show):
    """The page of all employees is closed when payroll is switched off."""
    tax = Tax()
    tax.checklist = [{"key": "employees", "text": "Sam Boyd: The home address is not complete.", "go": "employee:2", "n": 1, "more": "", "link": None}]
    page = show(tax)
    page.evaluate("EmployeesPage.showForm = id => { window.opened = id; }")
    _press(page, "Go: Sam Boyd: The home address is not complete.")
    assert page.evaluate("opened") == 2


def test_an_answer_can_be_changed(show):
    tax = Tax()
    tax.questions[1]["value"], tax.questions[2]["value"], tax.questions[3]["value"] = "monthly", "unknown", ["4", "7"]
    page = show(tax)
    page.click("text=Answered (3)")
    assert page.locator("#tx-questions li strong").all_inner_texts() == ["Once a month", "I don’t know", "Counter tips, Bonus"]
    _press(page, "Change: How often do you pay payroll tax to the IRS?")
    form = page.locator('li form[data-key="deposit_schedule"]')
    assert form.get_by_label("Once a month").is_checked()
    form.get_by_label("Within days of each payday").check()
    form.get_by_role("button", name="Save").click()
    page.wait_for_function("() => document.querySelector('#tx-questions li strong').textContent.startsWith('Within')")
    assert _put(tax) == [("company", "deposit_schedule", "semiweekly")]


def test_the_tax_pack(show):
    tax = Tax()
    page = show(tax)
    assert page.locator("#tx-handed").count() == 0, "nothing is given that was not made"
    _press(page, "Make the tax pack")
    said = page.inner_text("#tx-pack-form")
    assert "the figures for the 1099s and the payroll forms, every payment to a contractor" in said and "The forms themselves are not in it" in said
    assert not page.is_visible("#tx-password")
    page.check("#tx-tins")
    page.fill("#tx-password", "wrong")
    _press(page, "Make it", "#modal")
    page.wait_for_function("() => document.querySelector('#tx-error').textContent === 'That is not your password.'")
    page.fill("#tx-password", "right-pass")
    with page.expect_download() as got:
        _press(page, "Make it", "#modal")
    assert got.value.suggested_filename == "Tax pack 2026 Harbor Light.zip"
    page.wait_for_selector("#modal-overlay", state="hidden")
    _press(page, "Make the tax pack")
    page.uncheck("#tx-books")
    with page.expect_download():
        _press(page, "Make it", "#modal")
    packs = [body for _, what, body in tax.calls if what == "pack"]
    assert packs[1:] == [{"full_tins": True, "books": True, "password": "right-pass"}, {"full_tins": False, "books": False}]
    page.wait_for_selector("#tx-handed")
    _press(page, "I have given it to my accountant")
    assert "Given to your accountant on Wed, Jan 20, 2027 by ana." in page.inner_text("#tx-pack")
    assert tax.marks["pack"]["state"] == "handed" and page.locator("#tx-handed").count() == 0
    # taken back, and given again
    _press(page, "Undo: given to my accountant")
    assert tax.marks["pack"]["state"] is None and "Given to" not in page.inner_text("#tx-pack")
    _press(page, "I have given it to my accountant")
    # the books change: a new one is made, and can be given
    tax.warnings = ["The figures changed after you made the tax pack that your accountant has. Make a new one."]
    _press(page, "Make the tax pack")
    with page.expect_download():
        _press(page, "Make it", "#modal")
    page.wait_for_selector("text=I have given the new one to my accountant")
    _press(page, "I have given the new one to my accountant")
    assert page.locator("#tx-handed").count() == 0


def test_a_pack_that_is_old_before_it_is_given(show):
    tax = Tax()
    tax.marks["pack"] = tax._pack_mark() | {"made": {"at": "2027-01-04T18:00:00+00:00", "changed": True}}
    tax.not_over = True
    page = show(tax)
    said = page.inner_text("#tx-pack")
    assert "Made on Mon, Jan 4, 2027. The books changed since. Make a new one before you give it to anybody." in said
    assert "The year is not over yet." in said and "Make a new one after December 31, 2026." in said


def test_a_pack_that_was_not_made_says_why(show):
    page = show(Tax())
    _press(page, "Make the tax pack")
    for answer, said in (
        (lambda r: r.fulfill(status=502, body="<html>Bad gateway</html>"), "The tax pack could not be made (HTTP 502)"),
        (lambda r: r.fulfill(status=422, json={"detail": [{"message": "Not a year."}]}), "Not a year."),
        (lambda r: r.abort(), "PraxeumBooks stopped answering. Start it again, then make the pack again."),
    ):
        page.route("**/tax/2026/pack", answer)
        _press(page, "Make it", "#modal")
        page.wait_for_function("said => document.querySelector('#tx-error').textContent === said", arg=said)
        assert page.is_enabled("#modal [type=submit]")


# -- I file myself ---------------------------------------------------------------


def test_filing_oneself_starts_with_the_sign_ups(show):
    tax = Tax("me", "me")
    page = show(tax)
    assert page.locator(".tx-steps h3").all_inner_texts() == ["Do these first", "Fill in what is missing", "Answer a few questions", "Copy the figures onto the forms"]
    first = page.locator("#tx-dates li")
    assert first.count() == 1 and "Sign up with Social Security" in first.inner_text()
    forms = page.locator("#tx-forms > .ed-cards > li")
    assert forms.count() == 3
    assert forms.nth(0).inner_text().split("\n")[:2] == ["Fri, Jan 29, 2027", "at the latest Mon, Feb 1, 2027"]
    assert forms.locator("a").evaluate_all("all => all.map(a => a.getAttribute('href'))") == ["#/tax-season/941-4", "#/tax-season/w2", "#/tax-season/contractors"]
    # what a form of one person asks is asked there
    assert "overtime" not in page.inner_text("#tx-questions")
    tax.questions[5]["value"] = "66.59"
    page.evaluate("App.navigate(location.hash)")
    page.click("text=Answered (1)")
    assert "overtime?" in page.inner_text("#tx-questions details"), "and changed here"
    assert page.locator("#tx-pack").count() == 0
    _press(page, "Done: Sign up with Social Security for W-2 Online")
    page.wait_for_selector("#tx-dates .badge")
    assert (tax.marks["bso"]["state"], page.evaluate(FOCUS)) == ("filed", "Not done yet: Sign up with Social Security for W-2 Online")
    _press(page, "Not done yet: Sign up with Social Security for W-2 Online")
    page.wait_for_selector("#tx-dates .badge", state="detached")


def test_a_day_that_has_passed_is_said(show):
    tax = Tax("me", "me")
    tax.dates[1]["late"] = True
    page = show(tax)
    assert "This day has passed." in page.inner_text("#tx-dates")


def test_a_payroll_company_and_an_accountant(show):
    page = show(Tax("accountant", "payroll_company"))
    assert "Ask your payroll company whether" in page.inner_text("#tx-dates")
    assert page.locator("#tx-pack a").all_inner_texts() == ["Contractors"]
    tax = Tax("accountant", "payroll_company")
    tax.questions = []  # what only the payroll company knows is not asked
    page = show(tax, "/941-4")
    said = page.inner_text("#tx")
    assert "Compare it with the copy that your payroll company gives you." in said
    # what is not asked here is said once, and not on every line
    assert "Tips, family, sick pay and pay from outside PraxeumBooks are not looked at here. Your payroll company has them." in said and "First say which pay items are tips." not in said


def test_what_is_open_on_one_persons_w2_is_told_before_it_is_opened(show):
    tax = Tax("accountant", "me")
    page = show(tax, "/w2")
    cards = page.locator("#tx .ed-card")
    assert "One question is open." in cards.nth(0).inner_text() and "open." not in cards.nth(1).inner_text()
    for q in tax.questions:
        q["value"] = q["value"] or (None if q["about"] == "employee:1" else "x")
    page = show(tax)
    assert "1 question is asked on the W-2 of Lena Ortiz." in page.inner_text("#tx-questions") and "All answered." not in page.inner_text("#tx-questions")
    next(q for q in tax.questions if q["about"] == "employee:1")["value"] = "66.59"
    page = show(tax)
    assert "All answered." in page.inner_text("#tx-questions") and page.locator("#tx-on-w2").count() == 0


# -- a form ----------------------------------------------------------------------


def _clipboard(page):
    page.evaluate("""() => { window.copied = []; Object.defineProperty(navigator, 'clipboard', { value: { writeText: t => { window.copied.push(t); return Promise.resolve(); } }, configurable: true });
        Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true }); }""")


def test_a_form_line_by_line(show):
    page = show(Tax("me", "me"), "/941-4")
    assert page.inner_text(".page-header h2") == "Form 941: payroll tax of the quarter"
    assert page.locator(".tx-links a").get_attribute("href").startswith("https://www.irs.gov/")
    assert _row(page, "2").locator(".tx-value").inner_text() == "28,450.00"
    assert _row(page, "7").locator(".tx-value").inner_text() == "-0.02"
    assert _row(page, "1").locator(".tx-value").inner_text() == "3"
    assert _row(page, "16").locator(".tx-value").inner_text() == "Tick this box"
    assert "Our proposal. Please check it." in _row(page, "16.month3").inner_text()
    assert _row(page, "16.month3").locator("th").inner_text() == "16", "the number the form has"
    assert _row(page, "Name").locator("th").inner_text() == ""
    assert "For October to December 2026. Edition of the form: Rev. March 2026." in page.inner_text("#tx")
    assert page.locator("#tx > .note--caution").all_inner_texts() == ["A pay run of December 30 is still a draft. It is not in these figures."]
    # a line that stays empty is not among the lines to copy
    assert _row(page, "4").count() == 0
    page.click("text=3 lines stay empty")
    assert "Only after a letter from the IRS about tips." in page.inner_text("#tx")
    page.click("text=Why the Tax Forms page shows other figures")
    assert "There: 29,650.00." in page.inner_text("#tx")


def test_copy_gives_what_a_form_takes_and_remembers_it(show):
    page = show(Tax("me", "me"), "/941-4")
    _clipboard(page)
    _press(page, "Copy line 2")
    _press(page, "Copy line 7")
    assert page.evaluate("copied") == ["28450.00", "-0.02"]
    assert _row(page, "2").get_by_role("button").inner_text() == "Copied"
    # an answer draws the page again: what was copied is still marked
    _press(page, "Answer for line 13")
    page.keyboard.type("6746.83")
    page.keyboard.press("Enter")
    page.wait_for_function("() => !document.querySelector('.tx-answer')")
    assert _row(page, "13").locator(".tx-value").inner_text() == "6,746.83"
    assert page.locator("#tx .tx-copied").count() == 2
    assert page.evaluate(FOCUS).startswith("Copy line 13")


def test_a_line_without_a_number_is_copied_by_its_words(show):
    page = show(Tax("me", "me"), "/w2-1")
    _clipboard(page)
    _press(page, "Copy Employee’s first name and initial")
    assert page.evaluate("copied") == ["Lena"]
    assert page.locator("#tx .tx-filed").count() == 0, "a person's form is not filed by itself"
    assert page.locator(".tx-back a").get_attribute("href") == "#/tax-season/w2"


def test_the_question_of_a_line_opens_under_it(show):
    tax = Tax("me", "me")
    page = show(tax, "/941-4")
    _press(page, "Answer for line 5b")
    assert page.locator(".tx-answer legend").inner_text() == "Which of these pay items are tips?"
    assert page.evaluate("document.activeElement.value") == "4"
    page.click("text=Not now")
    assert page.locator(".tx-answer").count() == 0
    assert page.evaluate(FOCUS).startswith("Answer for line 5b")
    assert tax.calls == []


def test_a_figure_that_hangs_on_an_answer_is_not_copied_before_it(show):
    page = show(Tax("me", "me"), "/941-4")
    name = _row(page, "Name")
    assert name.locator(".tx-value").inner_text().split("\n") == ["Harbor Light Woodworks", "Not final"]
    assert name.get_by_role("button").count() == 0
    # the form's own questions stand above it, one at a time
    assert page.inner_text(".tx-first h3") == "A few questions first"
    assert page.inner_text(".tx-first legend") == "What is the legal name of the business?"
    _press(page, "Save")
    page.wait_for_function("() => document.querySelector('.tx-first legend').textContent.startsWith('How much payroll tax')")
    assert name.get_by_role("button").all_inner_texts() == ["Copy", "Change"]
    _press(page, "Skip")
    assert page.inner_text(".tx-first legend") == "Which of these pay items are tips?"


def test_a_form_the_accountant_files_asks_only_what_the_page_asks(show):
    tax = Tax()
    page = show(tax, "/941-4")
    assert "goes into the tax pack" in page.inner_text("#tx")
    assert page.locator(".tx-filed").count() == 0
    asked = tax.questions
    tax.overview = lambda year, was=tax.overview: was(year) | {"questions": [q for q in asked if q["key"] == "tip_items"]}
    page.evaluate("App.navigate(location.hash)")
    page.wait_for_selector("text=One question first")
    assert page.inner_text(".tx-first legend") == "Which of these pay items are tips?"
    assert _row(page, "13").locator(".tx-value").inner_text() == "Still open"
    assert "Our proposal. Please check it." in _row(page, "Name").inner_text()


def test_i_have_filed_this(show):
    tax = Tax("me", "me")
    page = show(tax, "/941-4")
    page.get_by_label("Confirmation number, if you got one").fill("A-77")
    _press(page, "I have filed this")
    page.wait_for_selector(".tx-filed .badge")
    assert "confirmation A-77" in page.inner_text(".tx-filed")
    assert (tax.marks["941:Q4"]["state"], tax.marks["941:Q4"]["note"]) == ("filed", "A-77")
    tax.marks["941:Q4"]["changed"] = [{"line": "2", "before": "28450.00", "now": "26450.00"}]
    page.evaluate("App.navigate(location.hash)")
    page.wait_for_selector("text=The books changed after you filed this.")
    assert "Line 2, Wages, tips, and other compensation: 28,450.00 then, 26,450.00 now" in page.inner_text("#tx")
    _press(page, "Not filed yet: this")
    page.wait_for_selector("text=I have filed this")


def test_the_people_on_the_payroll(show):
    page = show(Tax("me", "me"), "/w2")
    assert page.locator("#tx li").nth(1).inner_text().split("\n")[:2] == ["Sam Boyd", "No Social Security number."]
    assert page.get_by_role("link", name="Open the W-2 of Lena Ortiz").get_attribute("href") == "#/tax-season/w2-1"


# -- the contractors -------------------------------------------------------------


def test_the_contractors(show):
    tax = Tax("me", "me")
    page = show(tax, "/contractors")
    assert page.locator("#tx-people h3").all_inner_texts() == ["You decide (1)", "Get a 1099 (2)"]
    reed = page.locator('[data-vendor="13"]')
    assert "No tax number." in reed.inner_text()
    reed.locator("summary").click()
    assert "Visa: $300.00" in reed.inner_text() and "reports these" in reed.inner_text()
    assert reed.get_by_role("link", name="Open the form of Tomas Reed").get_attribute("href") == "#/tax-season/nec-13"
    # the server's idea is chosen, the person says it
    pick = page.get_by_label("Should Pier 9 Storage get a 1099? You paid $9,600.00.")
    assert pick.input_value() == "misc:1"
    pick.select_option("none:corporation")
    _press(page, "Save for Pier 9 Storage")
    page.wait_for_selector("text=Need no 1099 (2)")
    assert _put(tax) == [("vendor:14", "sort_1099", "none:corporation")]
    page.click("text=Need no 1099 (2)")
    assert "You said: No form: it is a corporation" in page.inner_text('[data-vendor="14"]')
    _press(page, "Change what you said about Pier 9 Storage")
    assert page.input_value('[data-vendor="14"] select') == "none:corporation"


def test_choices_for_the_other_vendors_stay_when_one_is_saved(show):
    """And a Save that follows at once is not lost."""
    tax = Tax("me", "me")
    first = next(p for p in tax.people if p["asks_sort"])
    for n, name in ((21, "Hale CPA"), (22, "Valley Supply Inc")):
        tax.people.append(first | {"vendor_id": n, "name": name})
    page = show(tax, "/contractors")
    picks = {14: "none:corporation", 21: "nec", 22: "none:goods"}
    for n, value in picks.items():
        page.locator(f'[data-vendor="{n}"] select').select_option(value)
    _press(page, "Save for Pier 9 Storage")
    page.wait_for_function("() => document.querySelectorAll('.tx-sort').length === 2")
    assert [page.input_value(f'[data-vendor="{n}"] select') for n in (21, 22)] == ["nec", "none:goods"]
    page.evaluate("() => document.querySelectorAll('.tx-sort button').forEach(b => b.click())")
    page.wait_for_function("() => !document.querySelector('.tx-sort')")
    assert _put(tax) == [(f"vendor:{n}", "sort_1099", value) for n, value in picks.items()]


# -- who may see what ------------------------------------------------------------


def test_a_bookkeeper_is_shown_no_way_to_payroll_figures(show):
    tax = Tax()
    tax.admin = False
    page = show(tax, role="bookkeeper")
    assert page.locator("#tx-pack a").all_inner_texts() == ["Contractors"]
    _press(page, "Make the tax pack")
    assert page.is_visible("#tx-books") and not page.is_visible("#tx-tins")
    said = page.inner_text("#tx-pack-form")
    assert "The payroll part is not in it. An administrator has to make that pack." in said and "the figures for the 1099s, every payment" in said
    with page.expect_download():
        _press(page, "Make it", "#modal")
    page.wait_for_selector("#tx-handed")
    _press(page, "I have given it to my accountant")
    assert "The contractor part was given on Wed, Jan 20, 2027 by ana. The payroll part was not. An administrator makes that pack." in page.inner_text("#tx-pack")
    tax.who["payroll"] = "me"
    page = show(tax, role="bookkeeper")
    assert page.locator('#tx a[href*="w2"], #tx a[href*="941"], #tx a[href*="940"]').count() == 0
    assert "Only an administrator sees the payroll figures." in page.inner_text("#tx")
    # and what is payroll's he does not call done
    assert page.locator('[data-item="bso"]').count() == 1 and page.locator('[data-item="bso"] button').count() == 0
    tax.who["payroll"], tax.has["contractors"] = "accountant", False
    page = show(tax, role="bookkeeper")
    assert page.locator("#tx-pack button").count() == 0 and "an administrator makes it" in page.inner_text("#tx-pack")


def test_an_accountants_copy_shows_the_forms_to_read(show):
    tax = Tax(None, None)
    tax.copy = True
    page = show(tax)
    assert "ask your client for the tax pack" in page.inner_text("#tx") and "Who files?" not in page.inner_text("#tx")
    assert page.locator("#tx .ed-cards a").evaluate_all("all => all.map(a => a.getAttribute('href').split('/').pop())") == ["contractors", "w2", "941-1", "941-2", "941-3", "941-4", "940", "w3"]
    page = show(tax, "/941-4")
    assert "What your client answered is not in this copy." in page.inner_text("#tx") and page.locator("#tx [data-ask], #tx .tx-first").count() == 0
    page = show(tax, "/contractors")
    assert page.locator("#tx-people h3").all_inner_texts() == ["Not decided (1)", "Get a 1099 (2)"] and page.locator("#tx form").count() == 0
    assert "A Form W-9 is one page" in page.inner_text("#tx")


@pytest.mark.parametrize("role", ["readonly", "accountant"])
def test_a_sign_in_that_only_reads_changes_nothing(show, role):
    for who, at in (("accountant", ""), ("me", ""), ("me", "/941-4"), ("me", "/contractors"), (None, "")):
        page = show(Tax(who, who), at, role=role)
        shown = page.locator("#tx").get_by_role("button").evaluate_all("all => all.filter(b => b.offsetParent && !b.disabled).map(b => b.textContent)")
        assert set(shown) <= {"Copy"}, (who, at)
        assert page.locator("#tx :is(input, select):not(:disabled):visible").count() == 0, (who, at)


# -- the Inbox -------------------------------------------------------------------


class Reminded(Inbox):
    def _answer(self, method, path, query, body):
        status, said, *more = super()._answer(method, path, query, body)
        due = [{"item": "w2", "title": "W-2s", "date": "2027-02-01", "late": False}, {"item": "945", "title": "Form 945", "date": "2027-01-01", "late": True}]
        if path == "/inbox" and query["group"] == "open":
            said["reminders"] = due
        if path == "/count":
            said["waiting"] += len(due)
        return status, said, *more


def test_the_inbox_says_what_is_due(show):
    tax, inbox = Tax(), Reminded([])
    page = show(tax, "#/inbox", inbox=inbox, ready="#ed-open")
    page.evaluate("EditionInbox.count()")
    assert "Nothing is waiting" not in page.inner_text("#ed-open")
    assert page.is_hidden("#ed-news")
    cards = page.locator("[data-tax]").all_inner_texts()
    assert "By Mon, Feb 1, 2027" in cards[0] and "This was due on Fri, Jan 1, 2027" in cards[1]
    _press(page, "Remind me in a week: W-2s", "#ed-open")
    assert tax.calls == [("POST", "marks", {"item": "w2", "state": "later", "until": "2027-01-11"})]


# -- how it looks ----------------------------------------------------------------

EVERY = [("accountant", ""), ("copy", ""), ("me", ""), (None, ""), ("me", "/941-4"), ("me", "/w2"), ("me", "/w2-1"), ("me", "/contractors")]


def _its(who):
    tax = Tax(None if who == "copy" else who, None if who == "copy" else who)
    tax.copy = who == "copy"
    tax.not_over = True
    tax.marks["pack"] = tax._pack_mark() | {"parts": {"contractors": {"by": "ana", "at": "2027-01-04T18:00:00+00:00"}}, "made": {"at": "2027-01-04T18:00:00+00:00", "changed": True}}
    return tax


def test_text_reads_in_both_themes(show):
    for who, at in EVERY:
        page = show(_its(who), at)
        page.evaluate("document.querySelectorAll('#tx details').forEach(d => { d.open = true; })")
        if at == "/941-4":
            _press(page, "Answer for line 13")
        for theme in ("light", "dark"):
            _theme(page, theme)
            assert below_threshold({(theme, at): page.evaluate(PAGE_SWEEP)}) == [], (who, at, theme)


def test_on_a_phone_nothing_is_past_the_edge(show):
    for who, at in EVERY:
        page = show(_its(who), at, width=390)
        page.evaluate("document.querySelectorAll('#tx details').forEach(d => { d.open = true; })")
        if at == "/941-4":
            _press(page, "Answer for line 13")
        over = page.evaluate("() => [...document.querySelectorAll('#tx *')].filter(e => e.offsetParent && e.getBoundingClientRect().right > innerWidth).map(e => e.outerHTML.slice(0, 80))")
        assert over == [], (who, at)


def test_what_the_server_says_is_text(show):
    bad = '<img src=x onerror="window.hit=1">'
    tax = Tax("me", "me")
    tax.checklist = [{"key": bad, "text": bad, "go": "javascript:window.hit=1", "n": 1, "more": bad, "link": {"text": bad, "url": "javascript:window.hit=1"}}]
    tax.for_accountant, tax.below = [bad], bad
    tax.questions = [question(bad, bad, "choice", help=bad, choices=[[bad, bad]])]
    tax.warnings = [bad]
    tax.dates = [d | {"title": bad, "for_whom": bad, "more": bad, "link": {"text": bad, "url": "javascript:window.hit=1"}} for d in tax.dates]
    tax.people = [p | {"name": bad, "company": bad, "missing": [bad]} for p in tax.people]
    for at in ("", "/contractors"):
        page = show(tax, at)
        assert bad in page.inner_text("#tx")
        assert page.locator("#tx img, #tx a[href^=javascript]").count() == 0
        assert page.evaluate("window.hit") is None
