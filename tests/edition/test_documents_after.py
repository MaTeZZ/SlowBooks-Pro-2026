"""A paper after its entry: voided or changed on the entry's own page, undone,
a statement whose lines wait, a backup restored in the middle of a reading.
And who then sees it."""

import csv
import io
import json
import re
import sys
import zipfile
from datetime import date

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import edition
from app.edition import documents, page_ai, statements, store
from app.main import app
from app.models.accounts import Account
from app.models.attachments import Attachment
from app.models.stored_files import StoredFile
from tests.edition import papers_fake as fake
from tests.edition.ai_server import far_away
from tests.edition.papers_fake import change, drop, item, paper, pdf, read, shell, yes
from tests.edition.statement_books import reading
from tests.edition.test_ai_use import use as use_ai
from tests.edition.test_cards import books  # noqa: F401  (books is a fixture)
from tests.edition.test_checks import DAY, ago, fuel, known  # noqa: F401  (known is a fixture)
from tests.edition.test_documents import BILL, CREDIT, desk  # noqa: F401  (desk is a fixture)
from tests.edition.test_mcp_inbox import Assistant
from tests.edition.test_page_ai import _plain_answer

PAY = ["Pay by ACH", "Routing number: 021000021", "Account number: 9990001112"]


def bill(n, *more, day=DAY) -> bytes:
    return pdf([BILL[0], f"Invoice {n}", day, *BILL[3:], *more])


def entered(client, data) -> tuple[dict, int]:
    """(the paper, its entry's id), after a yes"""
    seen = read(client, data)
    done = yes(client, seen).json()
    assert done["state"] == "applied", done
    return paper(client, seen["ref"]), done["steps"][-1]["answer"]["id"]


def rows_of(client, year) -> dict:
    """{ref in the file's name: its line of the year's list}"""
    answer = client.get("/api/edition/documents/export", params={"year": year})
    lines = list(csv.reader(io.StringIO(zipfile.ZipFile(io.BytesIO(answer.content)).read(f"{year}/List of papers.csv").decode("utf-8-sig"))))
    return {r[7].rsplit("(", 1)[1][:6]: dict(zip(lines[0], r)) for r in lines[1:]}


# -- voided on the entry's own page --------------------------------------------


@pytest.mark.parametrize("data, page", [(shell(DAY), "expenses"), (bill("Z-101"), "bills"), (pdf(CREDIT), "vendor-credits")])
def test_voided_on_its_own_page_the_paper_is_free_again(desk, db_session, data, page):  # noqa: F811
    seen, old = entered(desk, data)
    assert (seen["shown"], seen["why"]) == ("entered", None)
    assert desk.post(f"/api/{page}/{old}/void").status_code == 200
    now = paper(desk, seen["ref"])
    assert (now["shown"], now["why"], now["item"]["state"]) == ("undone", "Its entry was voided.", "applied")
    assert drop(desk, data)["said"].endswith("and its entry was voided.")
    assert rows_of(desk, int(DAY[:4]))[seen["ref"]]["State"] == "Its entry was voided"

    waits = desk.post(f"/api/edition/documents/{seen['ref']}/again").json()
    assert (waits["shown"], waits["why"]) == ("waiting", None)
    documents.run()
    fresh = paper(desk, seen["ref"])
    assert fresh["shown"] == "in_inbox" and fresh["item"]["ref"] != seen["item"]["ref"] and fresh["entry"] is None, "the queue does not tie it to the void entry"
    if page == "bills":  # the void one keeps its number, and the card says so
        change(desk, fresh, bill_number="Z-101 (2)")
    done = yes(desk, fresh).json()
    assert done["state"] == "applied", done["reason"]
    last = paper(desk, seen["ref"])
    assert last["shown"] == "entered" and last["entry"]["id"] == done["steps"][-1]["answer"]["id"] != old
    kind = last["entry"]["kind"]
    assert db_session.query(Attachment).filter(Attachment.entity_type == kind, Attachment.entity_id == last["entry"]["id"]).count() == 1


def test_changed_and_then_voided(desk, known):  # noqa: F811
    data = shell(DAY)
    seen, old = entered(desk, data)
    new = desk.post(f"/api/expenses/{old}/replace", json=fuel(known, amount="43.50")).json()["id"]
    assert paper(desk, seen["ref"])["shown"] == "entered" and "in your books already" in drop(desk, data)["said"]
    assert desk.post(f"/api/edition/documents/{seen['ref']}/again").json()["detail"] == documents.DECIDED
    desk.post(f"/api/expenses/{new}/void")
    assert paper(desk, seen["ref"])["shown"] == "undone"
    again = desk.post(f"/api/edition/documents/{seen['ref']}/enter", json={"kind": "receipt"}).json()
    assert again["shown"] == "in_inbox" and again["item"]["ref"] != seen["item"]["ref"]


def test_a_bill_changed_in_its_place_and_then_voided(desk, known):  # noqa: F811
    seen, i = entered(desk, bill("Z-101"))
    put = {"date": ago(40), "lines": [{"description": "Paper", "quantity": 1, "rate": "225.00", "account_id": known["6400"]}]}
    assert desk.put(f"/api/bills/{i}", json=put).status_code == 200
    # found by what the bill says now, without the queue
    [found] = desk.get("/api/edition/documents", params={"q": "225.00"}).json()["documents"]
    assert (found["ref"], found["amount"], found["date"], found["shown"]) == (seen["ref"], "225.00", ago(40), "entered")
    assert desk.get("/api/edition/documents", params={"low": 100, "high": 110}).json()["documents"] == []
    line = rows_of(desk, int(ago(40)[:4]))[seen["ref"]]
    assert (line["Amount"], line["Date"], line["State"]) == ("225.00", ago(40), "Entered")
    desk.post(f"/api/bills/{i}/void")
    assert paper(desk, seen["ref"])["shown"] == "undone"
    assert desk.post(f"/api/edition/documents/{seen['ref']}/enter", json={"kind": "bill"}).json()["shown"] == "in_inbox"


def test_a_company_without_papers_has_nothing_to_catch_up_with(desk, caplog):  # noqa: F811
    assert desk.get("/api/edition/documents").json()["documents"] == [] and not caplog.records


def test_the_year_is_right_before_anyone_looked_at_the_list(desk, known):  # noqa: F811
    seen, i = entered(desk, bill("Z-101"))
    day = f"{int(DAY[:4]) - 1}-06-30"
    desk.put(f"/api/bills/{i}", json={"date": day, "lines": [{"description": "Paper", "quantity": 1, "rate": "9.00", "account_id": known["6400"]}]})
    assert rows_of(desk, int(day[:4]))[seen["ref"]]["Amount"] == "9.00"


# -- how a vendor asks to be paid ----------------------------------------------


@pytest.mark.parametrize("how", ["undone", "voided"])
def test_a_forged_bill_that_was_taken_back_vouches_for_nothing(desk, how):  # noqa: F811
    pay = lambda n, *lines: next(c for c in item(desk, read(desk, bill(n, *lines)))["checks"] if c["code"] == "pay_details")  # noqa: E731
    seen, i = entered(desk, bill("F-1", *PAY))
    assert pay("F-2", *PAY)["level"] == "ok"
    if how == "undone":
        assert desk.post(f"/api/edition/proposals/{seen['item']['ref']}/undo").json()["state"] == "undone"
    else:
        desk.post(f"/api/bills/{i}/void")
    said = pay("F-3", *PAY)
    assert said["level"] == "look" and "first paper from Zeta Supply" in said["text"]
    # and the vendor's own is then not the one that differs
    entered(desk, bill("Z-1", *PAY[:2], "Account number: 4471223100"))
    assert pay("Z-2", *PAY[:2], "Account number: 4471223100")["level"] == "ok"
    assert pay("F-4", *PAY)["level"] == "stop"


# -- a statement ---------------------------------------------------------------


@pytest.fixture
def bank(desk, monkeypatch):  # noqa: F811
    """Papers with ACCOUNT STATEMENT on them hold two lines of last December."""
    days = date(2025, 12, 1), date(2025, 12, 31)
    account = lambda: reading([("2025-12-04", "-12.00", "BLUE CUP"), ("2025-12-09", "-80.00", "NORTH FORK")], days=days)  # noqa: E731
    monkeypatch.setattr(statements, "from_pages", lambda ref, pages, actor: [statements.propose(ref, account(), None, actor)])
    return desk


def _on_the_page(client, seen):
    ref = seen["item"]["ref"]
    shown = client.get(f"/api/edition/statements/{ref}").json()
    shown = client.post(f"/api/edition/statements/{ref}/lines", json={"content_hash": shown["content_hash"], "changes": [{"n": ln["n"], "decision": "list"} for ln in shown["lines"]]}).json()
    done = client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": shown["content_hash"]})
    assert done.json()["state"] == "applied", done.text


STATEMENT = pdf(["ACCOUNT STATEMENT", "Blue Cup   12.00"])


def test_a_statement_whose_lines_wait_is_not_in_the_books(bank, monkeypatch):
    count = {"now": (0, 2)}
    monkeypatch.setattr(statements, "waiting", lambda ref: count["now"], raising=False)
    seen = read(bank, STATEMENT)
    assert seen["shown"] == "in_inbox" and seen["lines"] is None
    _on_the_page(bank, seen)
    now = paper(bank, seen["ref"])
    assert (now["shown"], now["lines"]) == ("on_bank_page", {"entered": 0, "waiting": 2})
    assert drop(bank, STATEMENT)["said"] == "This statement is on your bank page already."
    line = rows_of(bank, 2025)[seen["ref"]]
    assert line["State"] == "On the bank page, 2 without a category" and "/Not entered/" not in line["File"]
    assert bank.post(f"/api/edition/documents/{seen['ref']}/again").json()["detail"] == documents.DECIDED
    count["now"] = (2, 0)
    assert paper(bank, seen["ref"])["shown"] == "entered" and "in your books" in drop(bank, STATEMENT)["said"]


@pytest.mark.skipif(not hasattr(statements, "waiting"), reason="statements.waiting comes with the statements' own repairs")
def test_and_the_statement_itself_counts_them(bank):
    seen = read(bank, STATEMENT)
    _on_the_page(bank, seen)
    assert paper(bank, seen["ref"])["lines"] == {"entered": 0, "waiting": 2}


def test_a_statement_is_of_the_day_it_ends(bank):
    seen = read(bank, STATEMENT)
    assert seen["date"] == "2025-12-31"
    years = lambda y: [d["ref"] for d in bank.get("/api/edition/documents", params={"year": y}).json()["documents"]]  # noqa: E731
    assert years(2025) == [seen["ref"]] and years(date.today().year) == []
    assert list(rows_of(bank, 2025)) == [seen["ref"]] and not rows_of(bank, date.today().year)
    with store.write() as c:  # one that was taken in before this was kept
        c.execute(sa.update(store.documents).values(dated=None))
    assert years(2025) == [seen["ref"]]


def test_without_a_date_it_is_of_the_year_it_came_in(desk):  # noqa: F811
    seen = read(desk, fake.photo(), "IMG_1.jpg")
    assert seen["date"] is None
    this = int(seen["received_at"][:4])
    found = desk.get("/api/edition/documents", params={"year": this}).json()["documents"]
    assert [d["ref"] for d in found] == [seen["ref"]] == list(rows_of(desk, this))
    assert desk.get("/api/edition/documents", params={"year": this - 1}).json()["documents"] == []


# -- a backup restored, or a person, in the middle of a reading ----------------


def test_an_old_reading_does_not_write_over_the_next_paper(desk, monkeypatch, db_session):  # noqa: F811
    """A restored backup gives the numbers of the rows out again."""
    from app.edition.reading import worker

    old, new = fake.photo(), shell(DAY)
    monkeypatch.setattr(documents, "LARGE", 1000)
    monkeypatch.setattr(worker, "draw", lambda *a, **k: b"\xff\xd8\xff small")
    opened = documents._open
    refs = {}

    def restored_meanwhile(data, password=None):
        out = opened(data, password)
        with store.write() as c:
            c.execute(sa.delete(store.documents))
            c.execute(sa.delete(documents.FILES))
            for name in ("edition_documents", "stored_files"):
                c.exec_driver_sql("DELETE FROM sqlite_sequence WHERE name = ?", (name,))
        monkeypatch.setattr(documents, "_open", opened)
        refs["new"] = drop(desk, new, "the bill.pdf")["ref"]
        return out

    refs["old"] = drop(desk, old, "IMG_1.jpg")["ref"]
    monkeypatch.setattr(documents, "_open", restored_meanwhile)
    row = documents._claim()
    documents._read_one(row)
    [kept] = db_session.query(StoredFile).filter(StoredFile.kind == documents.KIND).all()
    assert (kept.id, kept.data) == (row.stored_file_id, new), "the same number, and another file"
    now = paper(desk, refs["new"])
    assert (now["state"], now["kind"], now["mime"]) == ("waiting", None, "application/pdf")
    with store.read() as c:
        assert c.execute(sa.select(sa.func.count()).select_from(store.page_reads)).scalar() == 0
    documents.run()
    assert paper(desk, refs["new"])["shown"] == "in_inbox"


@pytest.mark.parametrize("then", ["aside", "deleted"])
def test_a_paper_put_aside_while_it_is_read(desk, monkeypatch, then):  # noqa: F811
    opened, ref, said = documents._open, drop(desk, shell(DAY))["ref"], []

    def meanwhile(data, password=None):
        said.append(desk.delete(f"/api/edition/documents/{ref}").status_code)
        said.append(desk.post(f"/api/edition/documents/{ref}/aside").json().get("shown"))
        if then == "deleted":
            said.append(desk.delete(f"/api/edition/documents/{ref}").status_code)
        return opened(data, password)

    monkeypatch.setattr(documents, "_open", meanwhile)
    documents.run()
    assert said == [409, "aside", 200][: 2 if then == "aside" else 3]
    assert desk.get("/api/edition/inbox").json()["items"] == []
    assert documents.listed() == [] if then == "deleted" else paper(desk, ref)["shown"] == "aside"


# -- who sees it ---------------------------------------------------------------


@pytest.mark.parametrize("role", ["readonly", "accountant"])
def test_who_only_reads_the_books_sees_the_papers_that_are_in_them(bank, role):
    stub = read(bank, pdf(["PAY STUB", "Maria Lopez", "Net pay   2,310.00"]), "paystub.pdf")
    away = read(bank, pdf(["ZETA SUPPLY", "Quote 12", "Total   10.00"]), "quote.pdf")
    bank.post(f"/api/edition/documents/{away['ref']}/aside")
    good, _ = entered(bank, bill("Z-101"))
    statement = read(bank, STATEMENT)
    _on_the_page(bank, statement)
    for n in range(3):
        read(bank, pdf([f"Scribble {n}"]))
    assert bank.post("/api/users", json={"username": role, "password": "Test-password-123!", "role": role, "display_name": role}).status_code in (200, 201)
    them = TestClient(app, headers={"Origin": "http://testserver"})
    assert them.post("/api/auth/login", json={"username": role, "password": "Test-password-123!"}).status_code == 200
    booked = {good["ref"], statement["ref"]}
    assert stub["ref"] in {d["ref"] for d in bank.get("/api/edition/inbox").json()["documents"]}
    assert them.get("/api/edition/inbox").json()["documents"] == [], "nor by its name in the Inbox"
    assert {d["ref"] for d in them.get("/api/edition/documents").json()["documents"]} == booked
    for ref in booked:
        assert them.get(f"/api/edition/documents/{ref}").status_code == 200
        assert them.get(f"/api/edition/documents/{ref}/file").status_code == 200
    for ref in (stub["ref"], away["ref"]):
        for path in ("", "/file", "/pages/1"):
            answer = them.get(f"/api/edition/documents/{ref}{path}")
            assert (answer.status_code, answer.json()["detail"]) == (404, documents.NOT_HERE), path
    assert len(documents.listed(limit=1, only_entered=True)) == 1, "a page of the list is filled from those behind it"


def test_no_connection_hears_of_a_statement(desk, unauthed_client, monkeypatch):  # noqa: F811
    by_word = read(desk, pdf(["EXAMPLE COMMUNITY BANK", "Your money this month", "End   7,730.40"]), "november.pdf")
    assert by_word["kind"] == "other"
    ai = Assistant(desk, unauthed_client, "propose")
    bearer = {"Authorization": "Bearer " + ai.token}
    plain = {"Authorization": "Bearer " + desk.post("/api/tokens", json={"label": "Web shop", "role": "readonly"}).json()["token"]}
    told = lambda who: unauthed_client.get("/api/edition/inbox", headers=who).json()["documents"]  # noqa: E731
    assert told(bearer) == told(plain) == [], "not even that a paper is there: that list has a door of its own"
    listed = lambda: [d["ref"] for d in unauthed_client.get("/api/edition/documents", headers=bearer).json()["documents"]]  # noqa: E731
    assert listed() == [by_word["ref"]], "it may help with what nobody knows yet"
    desk.post(f"/api/edition/documents/{by_word['ref']}/enter", json={"kind": "statement"})
    assert documents._row(by_word["ref"]).kind == "other" and documents.closed(documents._row(by_word["ref"]))
    assert listed() == []
    monkeypatch.setitem(sys.modules, "app.edition.page_ai", page_ai)
    monkeypatch.setattr(edition, "page_ai", page_ai, raising=False)
    page = unauthed_client.get(f"/api/edition/documents/{by_word['ref']}/pages/1", headers=bearer)
    assert (page.status_code, page.json()["detail"]) == (403, page_ai.NO_STATEMENTS)


def test_an_assistant_cannot_hang_an_entry_on_them(desk, known, unauthed_client):  # noqa: F811
    ai = Assistant(desk, unauthed_client, "propose")
    body = {"date": DAY, "expense_account_id": known["fuel"], "paid_from_account_id": known["1000"], "amount": "5.00", "payee": "X"}
    say = lambda ref: ai.call("propose_entry", steps=[{"method": "POST", "path": "/api/expenses", "body": body}], document=ref, reason="r")[1]  # noqa: E731
    statement = read(desk, pdf(["ACCOUNT STATEMENT", "November", "nothing"]), "st.pdf")
    away = read(desk, pdf(["ZETA SUPPLY", "Quote 12", "Total   77.13"]), "quote.pdf")
    desk.post(f"/api/edition/documents/{away['ref']}/aside")
    for one, stays in ((statement, "needs_you"), (away, "aside")):
        said = say(one["ref"])
        assert "There is no such paper in the Inbox" in said and "77.13" not in said
        assert paper(desk, one["ref"])["shown"] == stays
    first = read(desk, bill("Z-9"))
    one = item(desk, first)
    desk.post(f"/api/edition/proposals/{one['ref']}/reject", json={"content_hash": one["content_hash"]})
    assert "Saved to the Inbox" in say(first["ref"]) and paper(desk, first["ref"])["shown"] == "in_inbox", "after a \"not this\" it may do better"


def test_the_entry_as_a_person_changed_it_is_what_is_kept(desk):  # noqa: F811
    seen = read(desk, shell(DAY))
    change(desk, seen, amount="40.00")
    yes(desk, seen)
    assert paper(desk, seen["ref"])["amount"] == "40.00"



# -- what goes out for a category ----------------------------------------------


def test_only_the_vendors_name_is_sent_for_a_category(desk, db_session, monkeypatch):  # noqa: F811
    """The app read this paper by itself, and Settings says that the words of
    such a paper are sent to nobody."""
    monkeypatch.setitem(sys.modules, "app.edition.page_ai", page_ai)
    monkeypatch.setattr(edition, "page_ai", page_ai, raising=False)
    monkeypatch.setenv("SLOWBOOKS_DESKTOP", "1")
    far, sent = far_away(monkeypatch), []
    use_ai(desk, "anthropic")
    store.save_setting("ai_pages", "1", "t")

    def answer(request):
        sent.append(json.loads(request.content)["messages"][0]["content"][-1]["text"])
        return _plain_answer(request, {"account": re.search(r"(?m)^(\d+): Rent", sent[-1])[1]})

    far.answer = answer
    seen = read(desk, pdf(["HARBOR CLINIC", DAY, "Patient Maria Lopez, 14 Elm St", "Therapy session for anxiety   100.00", "Subtotal   100.00", "Sales tax   8.25", "Total   108.25"]))
    one = item(desk, seen)
    assert seen["how"] == "app" and "is only an idea" in str(one["checks"])
    assert db_session.get(Account, one["steps"][-1]["body"]["expense_account_id"]).name.startswith("Rent")
    [said] = sent
    assert "HARBOR CLINIC" in said and not any(word in said for word in ("Lopez", "Therapy", "Elm", "108"))
