"""Tax season as one: the pages in a browser over the app's own answers, the
pack against the pages, and the stand-in of the other browser tests against
the server."""

import csv
import io
import zipfile
from datetime import date, datetime, time
from types import SimpleNamespace

import pytest

pytest.importorskip("playwright.sync_api")

from app.edition.tax import facts, payroll, season  # noqa: E402
from app.models.payroll import PayRun  # noqa: E402
from app.services import payroll_service  # noqa: E402
from app.services.tax_forms.form_940 import FUTA_CREDIT_REDUCTION  # noqa: E402
from tests.edition.tax_books import TODAY, Workshop  # noqa: E402
from tests.edition.tax_fake import Tax  # noqa: E402
from tests.edition.test_browser_inbox import SETTLE  # noqa: E402
from tests.edition.test_browser_tax import _press, _row, show_fixture  # noqa: E402,F401
from tests.test_theme_contrast import browser_fixture  # noqa: E402,F401


NOON = datetime.combine(TODAY, time(12))


@pytest.fixture(autouse=True)
def then(monkeypatch):
    monkeypatch.setattr(season, "today", lambda: TODAY)
    monkeypatch.setattr(payroll, "_today", lambda: TODAY)


@pytest.fixture
def full(client, seed_accounts, db_session):
    return Workshop(client, db_session).everybody().payroll(months=(1, 2, 12))


def served(client):
    """What the page asks for is answered by the app itself."""

    def handle(route):
        asked = route.request
        said = client.request(asked.method, asked.url.split("/", 3)[3].join(("/", "")), content=asked.post_data_buffer, headers={"Content-Type": "application/json"})
        route.fulfill(status=said.status_code, headers={k: v for k, v in said.headers.items() if k != "content-length"}, body=said.content)

    return SimpleNamespace(handle=handle)


def _answer_everything(page):
    """Every question of the page, with its proposal or the plainest answer."""
    for _ in range(40):
        q = page.locator("#tx-questions .tx-ask form, #tx .tx-first form")
        if not q.count():
            return
        left = page.inner_text("#tx .tx-ask p")
        key, kind = q.get_attribute("data-key"), q.get_attribute("data-kind")
        if kind == "yesno":
            q.get_by_role("button", name="Yes" if key == "sut_paid_on_time" else "No", exact=True).click()
        else:
            box = q.locator('input[type="text"], input[type="number"]')
            if box.count() and not box.input_value():
                box.fill("0" if key in ("deposits", "futa_deposits", "other_forms") else "123-4567")
            elif not box.count() and not q.locator("input:checked").count():
                (q.locator('input[value="none"]') if kind == "many" else q.locator("input")).first.check()
            q.get_by_role("button", name="Save").click()
        page.wait_for_function("left => { const p = document.querySelector('#tx .tx-ask p'); return !p || p.innerText !== left || !document.querySelector('#tx form.tx-q'); }", arg=left)
        page.evaluate(SETTLE)
    raise AssertionError("the questions do not end")


@pytest.mark.parametrize("rest, said", [("Answer them", "You have answered everything we ask you."), ("Leave the rest to my accountant", "You left the rest to your accountant.")])
def test_the_accountants_way_from_the_first_press_to_the_pack(full, show, tmp_path, rest, said):
    page = show(served(full.client), day=NOON)
    for form in ("Contractor forms (1099)", "Payroll forms (W-2, 941, 940)"):
        page.get_by_role("group", name=form).get_by_label("My accountant").check()
        page.wait_for_function("name => [...document.querySelectorAll('#tx fieldset')].find(f => f.innerText.includes(name))?.querySelector(':checked') || document.querySelector('.tx-steps')", arg=form)
        page.evaluate(SETTLE)
    page.wait_for_selector(".tx-steps")
    _press(page, "Continue")
    page.get_by_role("link", name="Go: Decide whether 4 vendors get a 1099, and which one.").click()
    page.wait_for_selector("#tx-people .tx-sort")
    for left in (3, 2, 1, 0):
        card = page.locator("#tx-people .tx-sort").first
        if not card.locator("select").input_value():
            card.locator("select").select_option("nec")
        card.get_by_role("button").click()
        page.wait_for_function("n => document.querySelectorAll('#tx-people .tx-sort').length === n", arg=left)
    page.click("text=Back to Tax season")
    page.wait_for_selector("#tx-questions form")
    _answer_everything(page)
    assert "Your accountant may know the answers to the last" in page.inner_text("#tx-rest")
    _press(page, rest)
    page.wait_for_function("() => !document.querySelector('#tx-rest')")
    _answer_everything(page)
    assert said in page.inner_text("#tx-questions")
    along = page.locator("#tx-along li").count()

    page.click("#tx-make")
    page.uncheck("#tx-books")
    with page.expect_download() as saved:
        page.get_by_role("button", name="Make it").click()
    assert saved.value.suggested_filename == "Tax pack 2026 Harbor Light Woodworks.zip"
    saved.value.save_as(tmp_path / "pack.zip")
    pack = zipfile.ZipFile(tmp_path / "pack.zip")
    rows = [r for name in ("941.csv", "940.csv") for r in csv.DictReader(io.StringIO(pack.read(name).decode("utf-8-sig")))]
    # the pack has what the pages have, line for line
    for at, form, quarter in (("941-1", "941", "Q1"), ("941-4", "941", "Q4"), ("940", "940", ""), ("w3", "W-3", "")):
        page.evaluate("at => App.navigate('#/tax-season/' + at)", at)
        page.wait_for_function("words => document.querySelector('.page-header h2')?.innerText.includes(words) && document.querySelector('.tx-sheet')", arg=f"Form {form}")
        page.evaluate(SETTLE)
        shown = dict(page.evaluate("() => [...document.querySelectorAll('#tx tr[data-row]')].map(tr => [[tr.dataset.row.split('|')[0], tr.querySelector('th').innerText, tr.dataset.row.split('|')[2]].join('|'), tr.querySelector('.tx-value > span').innerText.replace(/,/g, '')])"))
        packed = {f"{r['Part']}|{r['Line or box']}|{r['What the form says']}": {"X": "Tick this box"}.get(r["Value"], r["Value"].replace(",", "")) for r in rows if (r["Form"], r["Quarter"]) == (form, quarter) and r["Part"] not in ("Tax by payday", "Check") and r["State"] != "open"}
        assert len(packed) > 15
        assert packed == {k: v for k, v in shown.items() if k in packed}
    # what the page said would go along is what the pack asks
    asked = list(csv.DictReader(io.StringIO(pack.read("questions.csv").decode("utf-8-sig"))))
    assert len([r for r in asked if r["State"] == "open"]) == along > 0


def test_filing_oneself_every_figure_is_final_and_a_change_is_told(full, show, db_session):
    full.files("me", "me")
    for name in ("Pier 9 Storage", "Cobalt Supply Inc", "Quill Law Office", "Mill Yard"):
        full.say((f"vendor:{full.vendors[name]}", "sort_1099", "nec"))
    page = show(served(full.client), day=NOON)
    _answer_everything(page)
    quarter = "/941-4"
    page.evaluate("at => App.navigate('#/tax-season' + at)", quarter)
    page.wait_for_selector(".tx-sheet")
    page.evaluate(SETTLE)
    assert not [w for w in ("Not final", "Not answered", "Still open", "Our proposal") if w in page.inner_text("#tx")]
    assert _row(page, "2").locator("[data-copy]").get_attribute("data-copy") == "8000.00"
    page.fill("#tx-number-941-Q4", "CONF-1")
    _press(page, "I have filed this")
    page.wait_for_selector("text=confirmation CONF-1")

    run = db_session.query(PayRun).filter(PayRun.pay_date == date(2026, 12, 31)).one().id
    assert full.client.post(f"/api/payroll/{run}/void", json={}).status_code == 200
    db_session.expire_all()
    page.evaluate("at => App.navigate('#/tax-season' + at)", quarter)
    page.wait_for_selector("text=The books changed after you filed this.")
    assert "Line 2, Wages, tips, and other compensation: 8,000.00 then, 0.00 now" in page.inner_text("#tx")
    page.click("text=Back to Tax season")
    page.wait_for_selector("text=The figures changed after you filed Form 941, Q4.")
    assert "Line 1: 2 then, 0 now; line 2: 8,000.00 then, 0.00 now" in page.inner_text("#tx")


def test_the_number_of_an_employee_is_one_press_from_the_w2(full, show):
    full.files(payroll="me")
    page = show(served(full.client), f"/w2-{full.people[0]}", day=NOON)
    row = _row(page, "a")
    assert "Not shown here" in row.inner_text() and "9999" in row.inner_text() and "219" not in page.inner_text("#tx")
    opened = page.evaluate("() => { let id; EmployeesPage.showForm = n => { id = n; }; document.querySelector('#tx tr[data-row*=\"|a|\"] .tx-do button').click(); return id; }")
    assert opened == full.people[0]


# -- the stand-in ----------------------------------------------------------------


def _keys(row) -> set:
    return set(row) - {"said"}  # the stand-in's own note


def test_the_stand_in_answers_in_the_servers_shapes(full):
    """The other browser tests are worth something only as long as it does."""
    fake = Tax("me", "me")
    full.files("me", "me")
    full.mark("nec", "filed")
    ours, theirs = full.get("2026"), fake.overview(2026)
    assert set(ours) - set(theirs) == {"checked"} and set(theirs) <= set(ours)
    for part in ("dates", "checklist", "questions"):
        want = _keys(ours[part][0])
        assert all(_keys(x) == want for x in (*ours[part], *theirs[part])), part
    assert {d["item"] for d in theirs["dates"]} <= set(season.ITEMS)
    full.files("accountant", "accountant")
    full.pack()
    full.mark("pack", "handed")
    fake.handle(SimpleNamespace(request=SimpleNamespace(url="http://x/api/edition/tax/2026/pack", method="POST", post_data='{"full_tins": false}'), fulfill=lambda **_: None))
    fake._answer("POST", "marks", 2026, {}, {"item": "pack", "state": "handed"})
    real, made = full.get("2026")["marks"]["pack"], fake.marks["pack"]
    assert set(real) == set(made) and set(real["parts"]["payroll"]) == set(made["parts"]["payroll"])
    assert set(full.get("2026/contractors")["w9"]) == set(fake._answer("GET", "contractors", 2026, {}, None)[1]["w9"])
    people = full.get("2026/contractors")["people"]
    assert _keys(people[0]) == _keys(fake._answer("GET", "contractors", 2026, {}, None)[1]["people"][0])
    assert _keys(full.get("2026/forms/w2")["people"][0]) == _keys(fake.form("w2", {})[1]["people"][0])
    for form, query in (("941", {"period": "Q4"}), ("w2", {"who": str(full.people[0])})):
        real = full.get(f"2026/forms/{form}?" + "&".join(f"{k}={v}" for k, v in query.items()))
        made = fake.form(form, query)[1]
        assert _keys(real) == _keys(made), form
        assert _keys(real["lines"][0]) == _keys(made["lines"][0])


def test_the_apps_tax_tables_are_the_facts():
    """The app's paychecks are worked out with the numbers of the forms."""
    assert payroll_service.ss_wage_base(2026) == facts.of("ss.most") and payroll_service.FUTA_WAGE_BASE == facts.of("futa.most")
    assert payroll_service.MEDICARE_ADDITIONAL_THRESHOLD == facts.of("medicare.more")
    rates = payroll_service.SS_RATE, payroll_service.MEDICARE_RATE, payroll_service.MEDICARE_ADDITIONAL_RATE, payroll_service.FUTA_EFFECTIVE_RATE
    assert rates == tuple(facts.of(k) for k in ("ss.rate", "medicare.rate", "medicare.more_rate", "futa.rate"))
    assert FUTA_CREDIT_REDUCTION[2026] == facts.of("futa.reduction")
