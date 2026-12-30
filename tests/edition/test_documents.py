"""Papers from the drop to the entry, and found again."""

import csv
import io
import re
import zipfile
from datetime import date

import pytest
import sqlalchemy as sa

from app.edition import checks, documents, store
from app.models.attachments import Attachment
from app.models.banking import BankAccount
from app.models.bills import Bill
from app.models.contacts import Vendor
from app.models.stored_files import StoredFile
from app.models.vendor_credits import VendorCredit
from app.services import backup_files, file_store, replace_transaction
from tests.edition import papers_fake as fake
from tests.edition.papers_fake import SHELL, change, codes, drop, item, lay, paper, pdf, read, shell, yes
from tests.edition.test_cards import _made, books  # noqa: F401  (books is a fixture)
from tests.edition.test_checks import DAY, ago, bill, fuel, known  # noqa: F401  (known is a fixture)

BILL = ["ZETA SUPPLY", "Invoice Z-101", DAY, "Subtotal   100.00", "Sales tax   8.25", "Amount due   108.25"]
CREDIT = ["ZETA SUPPLY", "Credit memo CM-7", DAY, "Subtotal   20.00", "Total   20.00"]


@pytest.fixture
def desk(known, client, db_session, monkeypatch):  # noqa: F811
    """A company with a past, and a card ending 4417 it pays with."""
    db_session.add(BankAccount(name="Checking", account_id=known["1000"], last_four="4417"))
    db_session.commit()
    fake.use(monkeypatch)
    monkeypatch.setattr(documents, "_passwords", {})
    return client


def counted(client, which) -> int:
    """Of the number in the menu, what is about papers and their items. The
    books have a recurring invoice that is due and without a choice: one more."""
    assert set(client.get("/api/edition/inbox").json()["more"]) == {"due"}
    now = client.get("/api/edition/count").json()
    assert now["more"] == 1
    return now[which] - now["more"]


def alone(client, path):
    return client.get(path).json()


# -- what each kind becomes ----------------------------------------------------


def test_a_receipt_with_nothing_wrong_is_ready_and_kept_with_its_entry(desk, known):  # noqa: F811
    data = shell(DAY)
    took = drop(desk, data, "shell.pdf")
    assert (took["state"], took["again"]) == ("waiting", False)
    documents.run()
    seen = paper(desk, took["ref"])
    one = item(desk, seen)
    assert (one["state"], one["origin"], one["document"], one["amount"]) == ("ready", "document", took["ref"], "42.50"), one["checks"]
    assert {c["level"] for c in one["checks"]} == {"ok"}
    assert {"paper_adds", "which_vendor", "paid_from", "category", "date"} <= codes(one)
    body = one["steps"][0]["body"]
    assert body == {"vendor_id": known["shell"], "date": DAY, "amount": "42.50", "expense_account_id": known["fuel"], "paid_from_account_id": known["1000"]}
    assert seen["marks"]["1.body.amount"]["page"] == 1 and seen["shown"] == "in_inbox"

    done = yes(desk, seen).json()
    assert done["state"] == "applied"
    entry = done["steps"][0]["answer"]["id"]
    seen = paper(desk, took["ref"])
    assert seen["shown"] == "entered" and seen["entry"]["hash"] == f"#/expenses/{entry}"
    attached = alone(desk, f"/api/attachments/expense/{entry}")
    assert [a["filename"] for a in attached] == ["shell.pdf"]
    assert desk.get(f"/api/attachments/download/{attached[0]['id']}").content == data, "byte for byte"
    documents.link()
    documents.link()
    assert len(alone(desk, f"/api/attachments/expense/{entry}")) == 1


def test_a_bill(desk, known, db_session):  # noqa: F811
    seen = read(desk, pdf(BILL))
    one = item(desk, seen)
    assert one["state"] == "ready" and one["kind"] == "bill", one["checks"]
    made = yes(desk, seen).json()["steps"][0]["answer"]
    row = db_session.get(Bill, made["id"])
    assert (row.bill_number, str(row.total), row.vendor_id, len(row.lines)) == ("Z-101", "108.25", known["zeta"], 1)
    assert "$8.25 tax included" in row.lines[0].description
    assert len(alone(desk, f"/api/attachments/bill/{row.id}")) == 1


def test_a_credit_memo_is_a_vendor_credit(desk, known, db_session):  # noqa: F811
    seen = read(desk, pdf(CREDIT))
    one = item(desk, seen)
    assert (one["kind"], one["title"], one["state"]) == ("vendor_credit", "Vendor credit CM-7: Zeta Supply, $20.00", "ready"), one["checks"]
    assert "Accounts Payable down $20.00" in one["lines"] and len(one["lines"]) == 2
    made = yes(desk, seen).json()["steps"][0]["answer"]["id"]
    row = db_session.get(VendorCredit, made)
    assert (str(row.total), row.ref_number, row.vendor_id) == ("20.00", "CM-7", known["zeta"])
    assert len(alone(desk, f"/api/attachments/vendor_credit/{made}")) == 1
    # the same number once more is refused, the same amount is asked about
    again = item(desk, read(desk, pdf([*CREDIT, "copy"])))
    assert "same_number" in codes(again, "stop")
    other = item(desk, read(desk, pdf([CREDIT[0], "Credit memo CM-8", *CREDIT[2:]])))
    assert "same_amount" in codes(other, "look")
    undone = desk.post(f"/api/edition/proposals/{one['ref']}/undo").json()
    assert undone["state"] == "undone"
    db_session.expire_all()
    assert row.status.value == "void"


def test_a_credit_used_on_a_bill_is_not_undone_here(desk, known):  # noqa: F811
    due = _made(desk, "/api/bills", bill(known))
    seen = read(desk, pdf(CREDIT))
    made = yes(desk, seen).json()["steps"][0]["answer"]["id"]
    assert item(desk, seen)["can_undo"] is True
    assert desk.post(f"/api/vendor-credits/{made}/apply", json={"bill_id": due["id"], "amount": 5}).status_code == 200
    assert item(desk, seen)["can_undo"] is False


def test_a_new_vendor_is_step_one_or_one_that_is_there(desk, known, db_session):  # noqa: F811
    seen = read(desk, pdf(["NORTH FORK TOOLS LLC", *BILL[1:]]))
    one = item(desk, seen)
    assert [s["path"] for s in one["steps"]] == ["/api/vendors", "/api/bills"] and one["state"] == "needs_you"
    assert one["steps"][0]["body"] == {"name": "North Fork Tools LLC"}, "the name and nothing else of the paper"
    chosen = change(desk, seen, paper_vendor_id=known["zeta"])
    assert [s["path"] for s in chosen["steps"]] == ["/api/bills"] and chosen["steps"][0]["body"]["vendor_id"] == known["zeta"]
    assert "The paper says NORTH FORK TOOLS LLC, and this entry is for Zeta Supply." in [c["text"] for c in chosen["checks"]]
    # and with the new one, through to the attachment
    other = read(desk, pdf(["NORTH FORK TOOLS LLC", "Invoice N-1", *BILL[2:]]))
    category = next(f["key"] for f in item(desk, other)["card"]["fields"] if f["key"].endswith("lines.0.account_id"))
    change(desk, other, **{category.split(".body.")[-1]: known["6400"]})
    done = yes(desk, other).json()
    assert done["state"] == "applied", done["reason"]
    assert db_session.query(Vendor).filter(Vendor.name == "North Fork Tools LLC").count() == 1
    assert len(alone(desk, f"/api/attachments/bill/{done['steps'][1]['answer']['id']}")) == 1


@pytest.mark.parametrize("lines, says", [
    (["ZETA SUPPLY", "Quote 12", "Total   10.00"], "does not look like"),
    (["SHELL", "Reminder", DAY, "Total   10.00"], "does not look like"),
])  # fmt: skip
def test_what_needs_a_person_first(desk, lines, says):
    seen = read(desk, pdf(lines))
    assert seen["item"] is None and seen["shown"] == "needs_you" and says in seen["why"]
    assert counted(desk, "needs_you") == 1
    assert [d["ref"] for d in desk.get("/api/edition/inbox").json()["documents"]] == [seen["ref"]]
    entered = desk.post(f"/api/edition/documents/{seen['ref']}/enter", json={"kind": "receipt"}).json()
    assert entered["item"] and entered["why"] is None
    assert desk.get("/api/edition/inbox").json()["documents"] == []


def test_a_picture_nobody_could_read_can_be_entered_by_hand(desk, known):  # noqa: F811
    seen = read(desk, fake.photo(), "IMG_1.jpg")
    assert seen["shown"] == "needs_you" and seen["item"] is None
    desk.post(f"/api/edition/documents/{seen['ref']}/enter", json={"kind": "receipt"})
    one = item(desk, paper(desk, seen["ref"]))
    asked = [c["text"] for c in one["checks"] if c["level"] == "stop"]
    assert one["state"] == "needs_you" and len(asked) == 4 and not [t for t in asked if "required" in t]
    assert yes(desk, one["ref"]).status_code == 409
    one = change(desk, one["ref"], vendor_id=known["shell"], date=DAY, amount="12.00", expense_account_id=known["fuel"], paid_from_account_id=known["1000"])
    assert not codes(one, "stop") and {"pages", "paper_total"} <= codes(one, "look")
    assert yes(desk, one["ref"]).json()["state"] == "applied"


# -- the queue -----------------------------------------------------------------


def test_one_after_the_other_and_what_cannot_be_read(desk):
    refs = [drop(desk, data)["ref"] for data in (shell(DAY), pdf([], error="damaged"), pdf(BILL))]
    assert desk.get("/api/edition/count").json()["to_read"] == 3
    assert documents.run() == 3 and documents.run() == 0
    shown = [paper(desk, r) for r in refs]
    assert [d["state"] for d in shown] == ["read", "stuck", "read"]
    assert shown[1]["code"] == "damaged" and "cannot be opened" in shown[1]["why"]


def test_an_error_of_ours_is_a_sentence_and_the_next_one_is_read(desk, monkeypatch):
    real = documents._facts_of
    monkeypatch.setattr(documents, "_facts_of", lambda pages: 1 / 0 if len(pages) == 2 else real(pages))
    bad, good = drop(desk, pdf(["a"], ["b"]))["ref"], drop(desk, shell(DAY))["ref"]
    documents.run()
    assert paper(desk, bad)["why"] == documents.NOT_READ and paper(desk, good)["item"]


def test_a_pause_keeps_them_waiting(desk):
    desk.put("/api/edition/settings", json={"paused": True})
    ref = drop(desk, shell(DAY))["ref"]
    assert documents.run() == 0 and paper(desk, ref)["state"] == "waiting"
    desk.put("/api/edition/settings", json={"paused": False})
    assert documents.run() == 1


def test_a_file_that_stopped_the_app_twice_is_left_alone(desk):
    ref = drop(desk, shell(DAY))["ref"]
    for expected in ("waiting", "stuck"):
        assert documents._claim().ref == ref
        with store.write() as c:  # another start of the app
            c.execute(sa.update(store.documents).values(boot_id="gone"))
        documents._left_behind()
        assert paper(desk, ref)["state"] == expected
    assert paper(desk, ref)["why"] == documents.STOPPED
    desk.post(f"/api/edition/documents/{ref}/again")
    documents.run()
    assert paper(desk, ref)["item"], "a person asked for it once more"


def test_a_stop_after_the_item_and_a_yes_before_the_queue(desk):
    """The paper still says it waits, and its entry is in the books."""
    seen = read(desk, shell(DAY))
    yes(desk, seen)
    with store.write() as c:
        c.execute(sa.update(store.documents).values(state="waiting"))
    documents.run()
    assert paper(desk, seen["ref"])["shown"] == "entered" and desk.get("/api/edition/inbox").json()["items"] == []


def test_closing_the_app_is_not_the_files_fault(desk):
    ref = drop(desk, shell(DAY))["ref"]
    for _ in range(4):
        assert documents._claim().ref == ref
        documents.let_go()
        documents._left_behind()
    assert paper(desk, ref)["state"] == "waiting"


def test_a_password_opens_it_and_is_not_kept(desk, db_session):
    seen = read(desk, pdf(SHELL_TODAY := [line.format(day=DAY) for line in SHELL], password="letmein-77"))
    assert (seen["state"], seen["code"]) == ("stuck", "password")
    send = lambda word: desk.post(f"/api/edition/documents/{seen['ref']}/password", json={"password": word})  # noqa: E731
    send("wrong")
    documents.run()
    assert paper(desk, seen["ref"])["why"] == documents.WRONG_PASSWORD
    assert send("letmein-77").status_code == 200
    documents.run()
    assert item(desk, paper(desk, seen["ref"]))["amount"] == "42.50" and SHELL_TODAY
    for name in sa.inspect(db_session.connection()).get_table_names():
        for row in db_session.execute(sa.text(f'SELECT * FROM "{name}"')):
            if name != "stored_files":  # the file of this test says it aloud
                assert "letmein-77" not in repr(tuple(row)), name


# -- taken in ------------------------------------------------------------------


@pytest.mark.parametrize("data, status, says", [
    (b"", 400, "empty"), (b"hello", 415, "JPEG"), (b"GIF89a" + b"x" * 50, 415, "PDF"), (b"<html>%PD", 415, "PDF"),
    (b"\0\0\0\x18ftypheic" + b"x" * 40, 415, "Most Compatible"), (b"%PDF-" + b"x" * documents.MAX_BYTES, 413, "25 MB"),
])  # fmt: skip
def test_what_is_not_taken(desk, data, status, says):
    answer = desk.post("/api/edition/documents", files={"file": ("a.pdf", data, "application/pdf")})
    assert answer.status_code == status and says in answer.json()["detail"]
    assert documents.listed() == []


def test_the_same_file_again_says_what_became_of_it(desk):
    data = shell(DAY)
    first = drop(desk, data)
    says = lambda: drop(desk, data, "other.pdf")  # noqa: E731
    assert says()["again"] is True and says()["ref"] == first["ref"]
    documents.run()
    assert "Inbox already" in says()["said"]
    yes(desk, paper(desk, first["ref"]))
    assert "in your books already" in says()["said"]
    one = item(desk, paper(desk, first["ref"]))
    assert desk.post(f"/api/edition/proposals/{one['ref']}/undo").json()["state"] == "undone"
    assert "was undone" in says()["said"] and paper(desk, first["ref"])["shown"] == "undone"
    assert desk.post(f"/api/edition/documents/{first['ref']}/again").status_code == 200
    documents.run()
    new = paper(desk, first["ref"])
    assert new["item"]["ref"] != one["ref"] and new["shown"] == "in_inbox"
    fresh = item(desk, new)
    desk.post(f"/api/edition/proposals/{fresh['ref']}/reject", json={"content_hash": fresh["content_hash"]})
    assert "Not this" in says()["said"]
    assert len(documents.listed()) == 1


def test_entered_again_after_an_undo_it_belongs_to_the_new_entry(desk):
    seen = read(desk, shell(DAY))
    yes(desk, seen)
    desk.post(f"/api/edition/proposals/{seen['item']['ref']}/undo")
    old = paper(desk, seen["ref"])["entry"]["id"]
    desk.post(f"/api/edition/documents/{seen['ref']}/again")
    documents.run()
    yes(desk, paper(desk, seen["ref"]))
    now = paper(desk, seen["ref"])["entry"]["id"]
    assert now != old
    assert [len(alone(desk, f"/api/attachments/expense/{i}")) for i in (old, now)] == [1, 1]


def test_an_undo_of_a_new_vendors_first_paper_when_the_vendor_is_in_use(desk, known, db_session):  # noqa: F811
    """The money was out, and the paper went on as "Entered" and could not be entered again."""
    one, two = (read(desk, shell(ago(n), shell="RIVERBEND HARDWARE #22")) for n in (1, 12))
    for seen in (one, two):
        change(desk, seen, expense_account_id=known["6400"])
        assert yes(desk, seen).json()["state"] == "applied"
    at = f"/api/edition/proposals/{one['item']['ref']}"
    back = desk.post(f"{at}/undo").json()
    assert (back["state"], back["reason"]) == ("undone", "Riverbend Hardware #22 is used by other entries, so it stays.")
    assert [s["state"] for s in desk.get(at).json()["steps"]] == ["applied", "undone"] and desk.get(at).json()["can_undo"] is False
    assert paper(desk, one["ref"])["shown"] == "undone" and paper(desk, two["ref"])["shown"] == "entered"
    assert desk.post(f"/api/edition/documents/{one['ref']}/again").status_code == 200
    documents.run()
    fresh = item(desk, paper(desk, one["ref"]))
    assert [s["path"] for s in fresh["steps"]] == ["/api/expenses"] and yes(desk, paper(desk, one["ref"])).json()["state"] == "applied"
    assert db_session.query(Vendor).filter(Vendor.name.like("Riverbend%")).count() == 1


def test_two_papers_that_say_the_same_are_two_items(desk):
    one, two = read(desk, shell(DAY)), read(desk, shell(DAY, count=1, note="another file"))
    assert one["item"]["ref"] != two["item"]["ref"]
    assert "in_inbox" in codes(item(desk, two), "look")
    # and one that was entered is still a question for the next
    yes(desk, one)
    three = read(desk, shell(DAY, note="a third"))
    assert "same_amount" in codes(item(desk, three), "look")


def test_a_file_attached_by_hand_before_is_known(desk, known):  # noqa: F811
    entry = _made(desk, "/api/expenses", fuel(known, date=ago(1), amount="7.00"))["id"]
    data = shell(DAY)
    assert desk.post(f"/api/attachments/expense/{entry}", files={"file": ("a.pdf", data, "application/pdf")}).status_code == 201
    assert "attached" in codes(item(desk, read(desk, data)), "look")


@pytest.mark.parametrize("given, kept", [
    ("../../etc/passwd", "passwd"), ("C:\\Users\\me\\bill.pdf", "bill.pdf"), ("a\u202egpj.exe", "agpj.exe"), ("a\x00b\n.pdf", "ab.pdf"),
    ("", "document"), ("...", "..."), ("x" * 400 + ".pdf", "x" * 196 + ".pdf"),
])  # fmt: skip
def test_names_are_only_names(given, kept):
    assert documents.plain_name(given) == kept


def test_a_large_photo_is_kept_smaller_and_known_by_the_file_that_came(desk, monkeypatch, db_session):
    from app.edition.reading import worker

    asked = []

    def draw(data, n, *, width, turned=0, password=None):
        asked.append((width, turned))
        return b"\xff\xd8\xff small"

    monkeypatch.setattr(worker, "draw", draw)
    monkeypatch.setattr(documents, "LARGE", 1000)
    shapes = {(3000, 4000, 0): 1500, (4000, 3000, 0): 2000, (3000, 4000, 90): 2000, (900, 6400, 0): 900, (1500, 6400, 1.5): 1000}
    for n, ((wide, high, turned), width) in enumerate(shapes.items()):
        monkeypatch.setattr(documents, "_open", lambda data, password=None, p=(wide, high, turned): fake.Reading([fake.Page(1, p[0], p[1], "picture", p[2])], 1))
        data = fake.photo(n)
        seen = read(desk, data, "IMG.jpg")
        assert asked[-1] == (width, 0), (wide, high, turned)
        assert (seen["received_bytes"], seen["kept_bytes"]) == (len(data), 9)
        assert drop(desk, data)["again"] is True
    # read again, it is not made smaller once more; and of a fax no page is lost
    before = len(asked)
    desk.post(f"/api/edition/documents/{seen['ref']}/aside")
    desk.post(f"/api/edition/documents/{seen['ref']}/again")
    documents.run()
    read(desk, b"II*\0" + b"x" * 2000, "fax.tif")
    assert len(asked) == before
    db_session.query(StoredFile).filter(StoredFile.original_name == "fax.tif").delete()
    assert {len(r.data) for r in db_session.query(StoredFile).filter(StoredFile.kind == documents.KIND)} == {9}


# -- kept with the entry -------------------------------------------------------


def _attachments(db, kind, i):
    db.expire_all()
    return db.query(Attachment).filter(Attachment.entity_type == kind, Attachment.entity_id == i).all()


def test_an_entry_changed_on_its_own_page_takes_the_paper_along(desk, known, db_session):  # noqa: F811
    seen = read(desk, shell(DAY))
    old = yes(desk, seen).json()["steps"][0]["answer"]["id"]
    new = desk.post(f"/api/expenses/{old}/replace", json=fuel(known, amount="43.50")).json()["id"]
    assert len(_attachments(db_session, "expense", new)) == 1, "at once, for the page that opens next"
    now = paper(desk, seen["ref"])
    assert (now["entry"]["id"], now["amount"]) == (new, "43.50")
    # and where that was missed, the queue finds it
    third = desk.post(f"/api/expenses/{new}/replace", json=fuel(known, amount="44.50")).json()["id"]
    with store.write() as c:
        c.execute(sa.update(store.documents).values(record_id=old))
    db_session.query(Attachment).filter(Attachment.entity_id == third).delete()
    db_session.commit()
    documents.link()
    assert paper(desk, seen["ref"])["entry"]["id"] == third and len(_attachments(db_session, "expense", third)) == 1


def test_deleting_the_attachment_keeps_the_paper(desk, db_session):
    data = shell(DAY)
    seen = read(desk, data)
    entry = yes(desk, seen).json()["steps"][0]["answer"]["id"]
    assert desk.delete(f"/api/attachments/{_attachments(db_session, 'expense', entry)[0].id}").status_code == 200
    documents.link()
    assert _attachments(db_session, "expense", entry) == [], "it is not put back against the person's wish"
    assert desk.get(f"/api/edition/documents/{seen['ref']}/file").content == data


def test_other_files_are_deleted_as_before(desk, known, db_session):  # noqa: F811
    made = desk.post(f"/api/attachments/vendor/{known['shell']}", files={"file": ("a.pdf", b"%PDF-1", "application/pdf")}).json()["id"]
    desk.delete(f"/api/attachments/{made}")
    assert db_session.query(StoredFile).count() == 0


def test_void_keeps_the_paper_too(desk, db_session):
    seen = read(desk, shell(DAY))
    entry = yes(desk, seen).json()["steps"][0]["answer"]["id"]
    assert desk.post(f"/api/expenses/{entry}/void").status_code == 200
    documents.link()
    assert len(_attachments(db_session, "expense", entry)) == 1 and documents.listed(q="shell")


def test_the_first_screen_opens_a_large_backup_too(monkeypatch, tmp_path):
    """Moving to a new computer: the launcher opens the backup, before the app has run."""
    import desktop_launcher

    monkeypatch.setattr(backup_files, "BACKUP_FILE_MAX_BYTES", 1024**3)
    seen = []
    monkeypatch.setattr(backup_files, "add_company_from_backup", lambda *a, **k: seen.append(backup_files.BACKUP_FILE_MAX_BYTES) or {"error": "no"})
    screen = next(c for c in vars(desktop_launcher).values() if isinstance(c, type) and hasattr(c, "_open_backup_path"))
    asked = screen.__new__(screen)
    monkeypatch.setattr(screen, "_set_startup_status", lambda *a: None)
    asked._backup_choice = None
    screen._open_backup_path(asked, str(tmp_path / "b.sbbackup"))
    assert seen == [documents.BACKUP_MOST]


def test_a_limit_somebody_chose_stays(monkeypatch):
    monkeypatch.setattr(backup_files, "BACKUP_FILE_MAX_BYTES", 1024)
    documents.larger_backups()
    assert backup_files.BACKUP_FILE_MAX_BYTES == 1024


def test_a_copy_for_the_accountant_with_many_papers_can_be_opened(desk):
    large = b"PK\x03\x04" + b"x" * (21 * 1024 * 1024)
    answer = desk.post("/api/accountants-copy/open", files={"file": ("x.sbacopy", large)}, data={"passphrase": "p"})
    assert answer.status_code != 413 and "too large" not in answer.text
    assert desk.post("/api/accountants-copy/changes/preview", files={"file": ("x.json", large)}).status_code == 413, "what comes back is small"


def test_upstream_calls_the_functions_put_in():
    """An update that takes them by another way loses papers without a word."""
    assert file_store.delete_stored._ours and replace_transaction.replace._ours
    assert backup_files.BACKUP_FILE_MAX_BYTES == documents.BACKUP_MOST and "20 GB" in backup_files.TOO_LARGE_MESSAGE
    source = lambda m: open(m.__file__, encoding="utf-8").read()  # noqa: E731
    assert "    delete_stored(db, stored)" in source(file_store)
    from app.routes import accountants_copy

    assert accountants_copy.read_limited._ours and "await read_limited(file, label=\"accountant's copy\")" in source(accountants_copy)
    from app.routes import expenses, vendor_credits

    for module in (expenses, vendor_credits):  # looked up when it is called
        assert re.search(r"\n    from app.services.replace_transaction import replace\n", source(module))


# -- decided -------------------------------------------------------------------


def test_aside_delete_and_their_limits(desk):
    seen = read(desk, pdf(["ZETA SUPPLY", "Quote 12", "Total   10.00"]))
    ref = seen["ref"]
    assert desk.post(f"/api/edition/documents/{ref}/aside").json()["shown"] == "aside"
    assert counted(desk, "waiting") == 0
    assert desk.delete(f"/api/edition/documents/{ref}").status_code == 200
    assert desk.get(f"/api/edition/documents/{ref}").status_code == 404
    with store.read() as c:
        assert c.execute(sa.select(sa.func.count()).select_from(store.page_reads)).scalar() == 0
        told = [r.data for r in c.execute(sa.select(store.evidence).where(store.evidence.c.event == "paper_deleted"))]
    assert "paper.pdf" in told[0] and "sha256" in told[0]
    held = read(desk, shell(DAY))["ref"]
    for do in ("again", "aside"):
        assert desk.post(f"/api/edition/documents/{held}/{do}").json()["detail"] == documents.IN_INBOX
    assert desk.delete(f"/api/edition/documents/{held}").status_code == 409
    yes(desk, paper(desk, held))
    assert desk.post(f"/api/edition/documents/{held}/enter", json={"kind": "bill"}).json()["detail"] == documents.DECIDED
    desk.post(f"/api/edition/proposals/{paper(desk, held)['item']['ref']}/undo")
    assert "stays" in desk.delete(f"/api/edition/documents/{held}").json()["detail"]


def test_a_company_from_before_the_papers(desk, db_session):
    """Its tables get what is new, and what was in them stays."""
    ref = read(desk, shell(DAY))["item"]["ref"]
    with store.write() as c:
        c.exec_driver_sql("DROP TABLE edition_documents")
        c.exec_driver_sql("DROP TABLE edition_page_reads")
        c.exec_driver_sql("DROP INDEX ix_edition_proposals_document")
        c.exec_driver_sql("ALTER TABLE edition_proposals DROP COLUMN document")
        store._set(c, "schema", "3")
    assert [i["ref"] for i in desk.get("/api/edition/inbox").json()["items"]] == [ref]
    db_session.query(StoredFile).delete()
    db_session.commit()
    assert read(desk, shell(DAY, note=2))["item"]


# -- found again ---------------------------------------------------------------


@pytest.fixture
def archive(desk):
    for lines, name in (
        ([*BILL, "Größe 100% wool_blend"], "=cmd.pdf"), ([line.format(day=ago(3)) for line in SHELL], "s.pdf"), (["ZETA SUPPLY", "Quote 5", "Total   1,234.50"], "q.pdf"),
    ):
        read(desk, pdf(lines), name)
    return desk


@pytest.mark.parametrize("query, found", [
    ({}, 3), ({"q": "unleaded"}, 1), ({"q": "zeta 108.25"}, 1), ({"q": "$1,234.50"}, 1), ({"q": "GRÖSSE"}, 1), ({"q": "100%"}, 1), ({"q": "wool_blend"}, 1), ({"q": "%"}, 1),
    ({"q": "nothing"}, 0), ({"vendor": "zet"}, 2), ({"year": date.today().year + 1}, 0), ({"low": 100, "high": 109}, 1), ({"state": "needs_you"}, 1), ({"state": "aside"}, 0),
    ({"q": "Z-101"}, 1), ({"q": "'; DROP TABLE x"}, 0),
])  # fmt: skip
def test_search(archive, query, found):
    answer = archive.get("/api/edition/documents", params=query)
    assert answer.status_code == 200 and len(answer.json()["documents"]) == found
    assert answer.json()["kept"]["files"] == 3


def test_a_page_of_the_list(archive):
    rows = documents.listed(limit=2)
    assert len(rows) == 2 and len(documents.listed(before=rows[-1]["id"])) == 1


def test_an_entry_is_found_by_the_name_it_was_entered_under(desk, known, db_session):  # noqa: F811
    seen = read(desk, pdf(["ZETA", *BILL[1:]]))
    change(desk, seen, **{"lines.0.account_id": known["6400"]})
    yes(desk, seen)
    assert paper(desk, seen["ref"])["vendor"] == "Zeta Supply" and documents.listed(q="supply")


def test_a_year_taken_along(archive):
    entered = next(d for d in documents.listed() if d["name"] == "=cmd.pdf")
    yes(archive, paper(archive, entered["ref"]))
    year = int(DAY[:4])
    answer = archive.get("/api/edition/documents/export", params={"year": year})
    assert answer.status_code == 200 and f"Papers {year}.zip" in answer.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(answer.content))
    names = z.namelist()
    assert f"{year}/Zeta Supply/{DAY} Zeta Supply 108.25 ({entered['ref']}).pdf" in names
    assert sum(n.startswith(f"{year}/Not entered/") for n in names) == len(names) - 2
    rows = list(csv.reader(io.StringIO(z.read(f"{year}/List of papers.csv").decode("utf-8-sig"))))
    mine = dict(zip(rows[0], next(r for r in rows if entered["ref"] in r[7])))
    assert mine["Name when it came"] == "'=cmd.pdf" and mine["State"] == "Entered" and len(mine["SHA-256 as it came"]) == 64
    assert archive.get("/api/edition/documents/export", params={"year": 0}).status_code == 422


@pytest.mark.parametrize("name, safe", [("CON", "CON_"), ("a/b:c?", "a_b_c_"), ("x. ", "x"), ("", "No name"), (None, "No name"), ("lpt1.txt", "lpt1.txt_")])
def test_folders_windows_takes(name, safe):
    assert documents._for_windows(name) == safe


def test_a_page_as_a_picture(desk, monkeypatch):
    from app.edition.reading import Unreadable, worker

    drawn = []

    def draw(data, n, *, width, turned=0, password=None):
        drawn.append((n, width))
        if n > 1:
            raise Unreadable("damaged")
        return b"\xff\xd8\xff"

    monkeypatch.setattr(worker, "draw", draw)
    ref = read(desk, shell(DAY))["ref"]
    for _ in range(2):
        answer = desk.get(f"/api/edition/documents/{ref}/pages/1", params={"width": 99999})
        assert answer.headers["content-type"] == "image/jpeg" and "no-store" in answer.headers["cache-control"]
    assert drawn == [(1, 3000)], "drawn once"
    assert desk.get(f"/api/edition/documents/{ref}/pages/9").status_code == 422


# -- who may -------------------------------------------------------------------


def test_only_a_person_takes_in_and_opens(desk, unauthed_client):
    ref = read(desk, shell(DAY))["ref"]
    token = desk.post("/api/tokens", json={"label": "my script", "role": "bookkeeper"}).json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}
    for method, path in (("GET", ""), ("GET", f"/{ref}"), ("GET", f"/{ref}/file"), ("GET", f"/{ref}/pages/1"), ("GET", "/export?year=2026"), ("POST", f"/{ref}/again"), ("DELETE", f"/{ref}")):
        assert unauthed_client.request(method, f"/api/edition/documents{path}", headers=bearer).status_code == 403, path
        assert unauthed_client.request(method, f"/api/edition/documents{path}").status_code == 401, path
    assert unauthed_client.post("/api/edition/documents", headers=bearer, files={"file": ("a.pdf", shell(ago(1)), "application/pdf")}).status_code == 403
    assert len(documents.listed()) == 1


def test_a_field_the_card_does_not_have(desk):
    seen = read(desk, shell(DAY))
    one = item(desk, seen)
    for key, value in (("1.body.nope", "x"), ("paper.vendor_id", "x")):
        answer = desk.post(f"/api/edition/proposals/{one['ref']}/change", json={"content_hash": one["content_hash"], "fields": {key: value}})
        assert answer.status_code == 422, key


def test_the_words_of_a_page():
    assert [w.text for w in lay(["a b   c"]).words] == ["a", "b", "c"]
    assert checks.plain_number("Z-101") == "Z 101"
