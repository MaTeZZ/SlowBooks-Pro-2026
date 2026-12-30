"""A mixed pile dropped at once: which account paid, several papers in one
file, files that are no paper, and what an AI read on a page."""

import io
import json
import os
import shutil
import time
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from app.edition import documents, folder
from app.edition.reading import Facts, Page, Value, Word, fields, pictures, statement, worker
from app.models.accounts import Account, AccountType
from app.models.banking import BankAccount
from app.models.transactions import Transaction
from tests.edition.ai_server import LocalAI, said as ai_said
from tests.edition.papers import make
from tests.edition.papers_fake import change, codes, drop, item, lay, paper, pdf, read, shell, yes
from tests.edition.statement_books import Books
from tests.edition.test_bad_ai import ai, world  # noqa: F401  (fixtures)
from tests.edition.test_cards import books  # noqa: F401
from tests.edition.test_checks import DAY, ago, known  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401
from tests.edition.test_folder import desk as at_home, looks, watched  # noqa: F401



def said(one, code="paid_from"):
    [c] = [c for c in one["checks"] if c["code"] == code]
    return c["level"], c["text"]


def source(one):
    return one["steps"][-1]["body"].get("paid_from_account_id")


# -- the digits of a card ------------------------------------------------------


@pytest.mark.parametrize("lines, digits", [
    (["VISA ************1234   70.87"], ["1234"]), (["US DEBIT", "Card #: XXXXXXXXXXXX5678   1.00"], ["5678"]), (["Visa Credit", "ACCT. 1234   156.14"], ["1234"]),
    (["VISA 1234   37.13"], ["1234"]), (["Visa (1234)   14.14"], ["1234"]), (["AMEX ~** \"3001   202.00"], ["3001"]), (["Paid with Visa eee 1234   96.00"], ["1234"]),
    (["PineRewards member ****8812", "VISA ****1234   14.59"], ["1234"]), (["GIFT CARD ****9999"], []), (["Order paid with Visa ****1234"], ["1234"]),
    (["Merchant ID ****0042", "MC ****1234"], ["1234"]), (["VISA AUTH 1234"], []), (["ACCT 1234"], []), (["Statement period ending 2026"], []), (["STORE 1234 VISA   9.00"], []),
    (["VISA ****1234   20.00", "MASTERCARD ****7777   5.00"], ["1234", "7777"]), (["Your account ending 5678"], ["5678"]),
])  # fmt: skip
def test_the_digits_on_a_slip_that_are_a_cards(lines, digits):
    assert [last for *_, last in fields.card_numbers(lines)] == digits
    found = fields.find([lay(["SHELL", *lines])]).account_last4
    assert (found and found.value) == (digits[0] if digits else None)


def test_of_several_numbers_the_one_in_the_books_paid(desk, known):  # noqa: F811
    """A club's number stands above the card's, covered in the same way."""
    one = item(desk, read(desk, shell(DAY, visa="Bonus ****8812") .replace(b'"Bonus ****8812"', b'"Bonus ****8812", "VISA ****4417   42.50"')))
    assert source(one) == known["1000"]
    assert said(one) == ("ok", "The paper says it was paid with the card or account ending 4417, which is Checking.")


def test_two_of_ones_own_cards_are_asked_about(desk, known, db_session):  # noqa: F811
    db_session.add(BankAccount(name="Visa", account_id=known["visa"], last_four="0021"))
    db_session.commit()
    level, text = said(item(desk, read(desk, shell(DAY, visa="Visa ending 4417").replace(b'"Visa ending 4417"', b'"Visa ending 4417   20.00", "Visa ending 0021   22.50"'))))
    assert level == "look" and "more than one of your cards or accounts: ending 4417 and 0021" in text


def test_a_card_is_known_after_one_correction(desk, known):  # noqa: F811
    """A debit card has other digits than its account, and few people write
    them down on the Banking page."""
    first = read(desk, shell(ago(3), shell="NEW SHOP", visa="Visa ending 5555"))
    level, text = said(item(desk, first))
    assert level == "look" and "ending 5555. PraxeumBooks does not know which of yours that is." in text and "is a guess" in text
    change(desk, first, paid_from_account_id=known["1010"], expense_account_id=known["fuel"])
    assert yes(desk, first).json()["state"] == "applied"
    second = item(desk, read(desk, shell(DAY, visa="Visa ending 5555")))
    assert source(second) == known["1010"], "though every entry of Shell's was paid from Checking"
    assert said(second) == ("ok", "Paid from Savings, as you chose before for the card or account ending 5555.")
    # another card is still another
    assert said(item(desk, read(desk, shell(ago(1), visa="Visa ending 5556"))))[0] == "look"


def test_a_guess_that_was_let_through_is_not_taken_for_knowledge(desk, known):  # noqa: F811
    first = read(desk, shell(ago(3), visa="Visa ending 5555"))
    assert yes(desk, first).json()["state"] == "applied"
    level, text = said(item(desk, read(desk, shell(DAY, visa="Visa ending 5555"))))
    assert level == "look" and "One such paper was entered from Checking before. Is that the one?" in text


def test_an_entry_that_was_voided_teaches_nothing(desk, known):  # noqa: F811
    first = read(desk, shell(ago(3), visa="Visa ending 5555"))
    change(desk, first, paid_from_account_id=known["1010"])
    yes(desk, first)
    assert desk.post(f"/api/edition/proposals/{first['item']['ref']}/undo").status_code == 200
    assert "does not know which of yours" in said(item(desk, read(desk, shell(DAY, visa="Visa ending 5555"))))[1]


def test_the_name_of_the_card_when_its_digits_cannot_be_read(desk, known, db_session):  # noqa: F811
    db_session.add(BankAccount(name="Business Visa", account_id=known["visa"], last_four="0021"))
    db_session.commit()
    one = item(desk, read(desk, shell(DAY, visa="VISA EFEX EEERK D534")))
    assert source(one) == known["visa"] and one["state"] == "needs_you"
    assert said(one) == ("look", "The paper says Visa, and Visa is your one card with that name. Check that it is the one.")
    # a debit card draws on the bank account, whatever name is on it; and a sign at the till is no payment
    for n, line in enumerate(("VISA DEBIT", "We accept Visa")):
        assert said(item(desk, read(desk, shell(ago(n + 1), visa=line))))[1].startswith("Paid from Checking, as in your last entries")


def test_cash_comes_out_of_the_cash_box(desk, known, db_session):  # noqa: F811
    data = shell(DAY, visa="CASH   50.00")
    assert said(item(desk, read(desk, data)))[1] == "The paper says cash. Was this paid from Checking?"
    box = Account(name="Petty Cash", account_number="1050", account_type=AccountType.ASSET, bank_kind="bank")
    db_session.add(box)
    db_session.commit()
    one = item(desk, read(desk, shell(ago(1), visa="CASH   50.00")))
    assert source(one) == box.id and one["state"] == "needs_you"
    assert said(one) == ("look", "The paper says cash. Was this paid from Petty Cash?")


# -- what is printed -----------------------------------------------------------


@pytest.mark.parametrize("change_, total", (("4.33", Decimal("15.67")), ("4.23", None)))
def test_cash_and_change_say_the_total_once_more(change_, total):
    """The tax could not be read, so nothing adds up. What was handed over and
    what came back do."""
    page = replace(lay(["SHELL", DAY, "Towels   9.99", "Block   4.49", "SUBTOTAL   14.48", "SALES TAX   1.79", "TOTAL   $15.67", "CASH   20.00", f"CHANGE   {change_}"]), source="picture", ocr="tesseract")
    found = fields.find([page])
    assert (found.total and found.total.value, found.adds) == (total, False), "and a person still looks"


def test_the_other_currency_is_said_before_the_category_is_chosen(desk):  # noqa: F811
    one = item(desk, read(desk, pdf(["NEW SHOP", DAY, "Subtotal   EUR 40.00", "Tax   EUR 2.50", "Total   EUR 42.50"])))
    assert {"needs", "paper_total"} <= codes(one, "stop") and "The paper is in EUR" in said(one, "paper_total")[1]


def test_an_amount_typed_before_the_category_counts(desk, known):  # noqa: F811
    """The entry came to nothing yet when it was typed, and the card went on
    asking for an amount that was there."""
    seen = read(desk, pdf(["NEW SHOP", DAY, "Subtotal   EUR 40.00", "Tax   EUR 2.50", "Total   EUR 42.50"]))
    change(desk, seen, amount="46.16")
    one = change(desk, seen, expense_account_id=known["fuel"])
    assert not codes(one, "stop") and said(one, "paper_total")[0] == "look", one["checks"]
    assert yes(desk, seen).json()["state"] == "applied"


def test_a_bill_that_was_paid_by_card_is_entered_as_paid(desk, known, monkeypatch):  # noqa: F811
    monkeypatch.setattr(documents, "_facts_of", lambda pages: fields.find(pages))
    lines = ["ZETA SUPPLY", "Invoice INV-7", f"Invoice date: {DAY}", f"Due date: {DAY}", "Bill to: Bee Co", "Subtotal   $100.00", "Sales tax   $8.25", "Total   $108.25"]
    paid = item(desk, read(desk, pdf([*lines, "Paid by Visa ending 4417   $108.25", "Balance due   $0.00"])))
    assert (paid["kind"], source(paid), paid["amount"], paid["state"]) == ("expense", known["1000"], "108.25", "needs_you")
    assert "it is entered as paid" in said(paid, "paid")[1] and "not_this_kind" not in codes(paid)
    # part of it paid, or with a card that nobody knows: it stays a bill
    for end in (["Paid by Visa ending 4417   $50.00", "Balance due   $58.25"], ["Paid by Visa ending 9999   $108.25", "Balance due   $0.00"]):
        assert item(desk, read(desk, pdf([*lines, *end])))["kind"] == "bill"


# word, left, top, right, bottom: as Tesseract gave them for a scan that lies a little askew
ASKEW = (
    "Credit 50 87.8 76 95.6; card 79 87.8 98 95.3; statement 101 88.1 145 95.3; Moss 50 99.4 73 106.6; Lane 77 99.4 98 106.6; Studio 101 98.5 129 106.3; LLC 133 98.8 150 106.0; Account 49 110.6 "
    "86 117.8; number 89 110.0 122 117.5; ending 125 109.7 154 119.2; in 158 109.7 165 116.9; 3001 169 109.7 190 116.9; Statement 50 121.8 95 129.0; period 98 121.0 125 130.8; 12/01/2026 129 "
    "120.7 178 128.4; through 181 120.4 215 129.9; 12/20/2026 219 120.1 268 127.9; Previous 54 144.9 92 152.4; balance 96 144.6 130 152.1; 100.00 321 143.1 351 150.6; Payments 54 160.4 98 169.6; "
    "and 101 159.6 117 167.3; credits 121 159.6 149 167.0; 0.00 332 158.1 351 165.6; Purchases 54 175.1 101 182.6; 311.54 322 173.4 351 180.9; New 55 190.7 74 197.9; balance 77 190.1 111 197.6; "
    "411.54 322 188.6 351 195.8; Date 54 205.6 75 212.8; Description 117 203.3 171 215.7; Amount 518 202.5 555 209.7; 12/06 55 220.6 79 228.4; CEDAR 117 220.6 151 227.8; FORK 155 220.3 182 227.5; "
    "FUEL 185 220.0 210 227.5; 0044 213 220.0 235 227.2; 49.12 530 217.4 555 224.9; 12/15 55 234.4 79 246.5; PENSION 117 235.6 161 243.1; BIRKENHOF 165 235.0 222 242.8; MUSTERSTADT 226 234.7 300 "
    "242.2; 219.40 525 232.7 555 240.2; 12/18 55 249.7 79 261.8; CEDAR 117 250.8 151 258.0; FORK 155 250.6 182 257.8; FUEL 185 250.3 210 257.8; 0044 213 250.3 235 257.5; 43.02 531 248.0 555 255.2 "
)  # fmt: skip


def test_a_day_that_lies_lower_than_its_line_on_a_scan():
    """The box round "12/15" is higher than those of the words beside it, and
    its middle lower. Two of three lines had lost their day by that."""
    words = [Word(w[0], *map(float, w[1:])) for w in (one.split() for one in ASKEW.split("; "))]
    [account] = statement.read([Page(1, 612.0, 792.0, "scan", words=words, ocr="tesseract")])
    assert [(ln.date, ln.doubt, ln.amount) for ln in account.lines] == [(date(2026, 12, d), "", Decimal(much)) for d, much in ((6, "-49.12"), (15, "-219.40"), (18, "-43.02"))]


@pytest.mark.parametrize("second, sure", [("12/10/2026", False), ("12/19/2026", True), ("Dec 19, 2026 2:05 PM", True), ("l2/1o/2O26", True), ("", True)])
def test_a_day_on_a_photo_is_read_twice(monkeypatch, second, sure):
    """Nothing adds up to a day: 12/10 was read as 12/19, and the card said nothing."""
    from app.edition.reading import ocr

    page = replace(lay(["SHELL", "12/19/2026", "TOTAL   $15.67"]), source="picture", ocr="tesseract")
    day = fields.find([page]).date
    im, places = Image.new("RGB", (1200, 1600), "white"), []
    out = io.BytesIO()
    im.save(out, "PNG")
    monkeypatch.setattr(ocr, "at", lambda jpeg, place, engine: places.append(place) or second)
    monkeypatch.setattr(documents, "_engine", lambda: None)
    assert documents._another_day(out.getvalue(), [page], day, None) is not sure
    assert places == [(day.box[0] / 600, day.box[1] / 800, day.box[2] / 600, day.box[3] / 800)]
    assert documents._another_day(out.getvalue(), [replace(page, source="text", ocr=None)], day, None) is False and len(places) == 1, "a PDF's own words need no second look"


@pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")
def test_one_place_of_a_page_is_read_by_itself():
    from app.edition.reading import ocr
    from tests.edition.papers.draw import font

    im = Image.new("RGB", (1200, 800), (225, 225, 220))
    pen = ImageDraw.Draw(im)
    for y, text in ((100, "SHELL HARBOR ROAD"), (300, "12/10/2026"), (500, "TOTAL 42.50")):
        pen.text((100, y), text, fill=(40, 40, 40), font=font("dejavu", 40))
    out = io.BytesIO()
    im.save(out, "JPEG")
    assert ocr.at(out.getvalue(), (100 / 1200, 305 / 800, 345 / 1200, 340 / 800), "tesseract") == "12/10/2026"
    assert ocr.at(out.getvalue(), (0.5, 0.5, 0.5, 0.5), "tesseract") == "", "no place at all"


# -- several papers in one file ------------------------------------------------


SLIPS = {
    "fuel": ["CEDAR FORK FUEL", "12/15/2026", "REGULAR 9.9 GAL   34.35", "SUBTOTAL   34.35", "TOTAL   $34.35", "VISA ****1234"],
    "shop": ["PINEBROOK GROCER", "Receipt # 7850", "12/16/2026", "Oat milk   4.79", "Hand soap   4.40", "SUBTOTAL   9.19", "SALES TAX   0.76", "TOTAL   $9.95", "DEBIT ****5678"],
    "tool": ["HARLOW FINCH HARDWARE", "Receipt # 4260", "12/17/2026", "Sanding block   4.49", "SUBTOTAL   4.49", "SALES TAX   0.37", "TOTAL   $4.86", "VISA ****1234"],
}


def shift(page, x=0, y=0):
    return [Word(w.text, w.x0 + x, w.y0 + y, w.x1 + x, w.y1 + y) for w in page.words]


def photo_of(*places) -> Page:
    """Slips on one picture: (name, left, top)."""
    words = [w for name, x, y in places for w in shift(lay(SLIPS[name]), x, y)]
    return Page(1, 1000.0, 900.0, "picture", words=words, ocr="tesseract")


def test_each_page_is_a_paper_when_each_proves_itself():
    pages = [lay(lines, n) for n, lines in enumerate(SLIPS.values(), 1)]
    assert fields.apart(pages) == [[[1, None]], [[2, None]], [[3, None]]]
    back = Page(2, 600.0, 800.0, "scan")  # nothing on the back of the first
    assert fields.apart([pages[0], back, replace(pages[1], n=3)]) == [[[1, None], [2, None]], [[3, None]]]


@pytest.mark.parametrize("places", [(("shop", 0, 0), ("tool", 500, 20)), (("shop", 0, 0), ("fuel", 0, 260)), (("shop", 0, 0), ("tool", 500, 20), ("fuel", 0, 300))])
def test_slips_on_one_photo_are_told_apart(places):
    parts = fields.apart([photo_of(*places)])
    assert len(parts) == len(places) and all(len(part) == 1 and part[0][0] == 1 for part in parts)
    for (name, x, y), [[_, (left, top, right, bottom)]] in zip(sorted(places, key=lambda p: (p[2] > 100, p[1])) if len(places) < 3 else (), parts):
        assert all(left <= w.x0 and w.x1 <= right and top <= w.y0 and w.y1 <= bottom for w in shift(lay(SLIPS[name]), x, y)), name


@pytest.mark.parametrize("what, pages", {
    "one receipt": [lay(SLIPS["shop"])],
    "two copies of one slip": [lay(SLIPS["shop"]), lay([*SLIPS["shop"], "CUSTOMER COPY"], 2)],
    "one that does not add up": [lay(SLIPS["shop"]), lay([line.replace("4.86", "9.86") for line in SLIPS["tool"]], 2)],
    "one without a day": [lay(SLIPS["shop"]), lay([line for line in SLIPS["tool"] if "/2026" not in line], 2)],
    "a bill of two pages": [lay(["ZETA SUPPLY", "Invoice Z-1", "Invoice date: 12/02/2026", "Due date: 12/30/2026", "Boards   40.00"]), lay(["Zeta Supply Z-1 page 2", "Nails   10.00", "Subtotal   50.00", "Tax   4.00", "Total due   $54.00"], 2)],
}.items())  # fmt: skip
def test_what_is_one_paper_stays_one(what, pages):
    assert fields.apart(pages) == [], what


def test_a_bill_of_two_pages_and_a_receipt_behind_it():
    bill = [lay(["ZETA SUPPLY", "Invoice Z-1", "Invoice date: 12/02/2026", "Due date: 12/30/2026", "Boards   40.00"]), lay(["page 2", "Nails   10.00", "Subtotal   50.00", "Tax   4.00", "Total due   $54.00"], 2)]
    assert fields.apart([*bill, lay(SLIPS["tool"], 3)]) == [[[1, None], [2, None]], [[3, None]]]


def test_the_search_for_cuts_ends():
    """A page of nothing but gaps and totals."""
    words = [Word(t, x * 90.0, y * 30.0, x * 90.0 + 60, y * 30.0 + 12) for y in range(120) for x, t in enumerate(("TOTAL", "sale", "9.99", "TOTAL", f"{y}.17"))]
    begin = time.process_time()
    assert fields.apart([Page(1, 600.0, 3700.0, "picture", words=words)]) == []
    assert time.process_time() - begin < 2 * fields.SECONDS


def test_pieces_that_grow_without_end_are_not_kept(two_bills, monkeypatch):
    monkeypatch.setattr(worker, "PICTURE", 40_000)
    with pytest.raises(worker.Unreadable) as exc:
        worker.cut(two_bills[0], [[[1, None, 0]]] * 40)
    assert exc.value.code == "too_big"


def test_a_piece_of_a_picture_is_cut_where_it_was_seen():
    im = Image.new("RGB", (1000, 500), "white")
    im.paste("red", (500, 0, 1000, 500))
    out = io.BytesIO()
    im.rotate(90, expand=True).save(out, "PNG")  # it lay on its side
    [(left, a), (right, b)] = worker.cut(out.getvalue(), [[[1, [0, 0, 0.5, 1], 270]], [[1, [0.5, 0, 1, 1], 270]]])
    assert (a, b) == ("jpg", "jpg")
    for data, colour in ((left, (255, 255, 255)), (right, (254, 0, 0))):
        with Image.open(io.BytesIO(data)) as piece:
            assert piece.size == (500, 500) and all(abs(x - y) < 6 for x, y in zip(piece.getpixel((250, 250)), colour))
    assert pictures.piece(im, [0.5, 0, 9, 1], 0).size == (500, 500), "a place outside the page is none"


@pytest.fixture(scope="module")
def two_bills():
    """(one PDF of two bills, what is printed on each)"""
    out, want = PdfWriter(), []
    for vendor, number, day, what in (("Quill Street Signs", "QS-70", 12, "Yard sign"), ("Marrow Bay Packaging", "MB/2026/344", 13, "Mailer box S")):
        one, said_ = make.bill(vendor, number, date(2026, 11, day), [(what, 12, Decimal("9.50"))], 1, "0.0825", date(2026, 12, day))
        out.append(PdfReader(io.BytesIO(one)))
        want.append({"vendor": vendor, "number": number, "total": str(said_["total"])})
    data = io.BytesIO()
    out.write(data)
    return data.getvalue(), want


def _locked(data, password="letmein"):
    w = PdfWriter(clone_from=io.BytesIO(data))
    w.encrypt(password, "owner", algorithm="AES-256")
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def test_a_file_of_two_bills_becomes_two_papers(client, seed_accounts, two_bills):
    data, want = two_bills
    ref = drop(client, data, "december.pdf")["ref"]
    assert documents.run() == 3, "the file, then each of its papers"
    whole = paper(client, ref)
    assert (whole["shown"], whole["item"], whole["why"]) == ("aside", None, "This file holds 2 papers. Each of them is a paper of its own here.")
    pieces = [d for d in client.get("/api/edition/documents").json()["documents"] if d["ref"] != ref][::-1]
    assert [d["name"] for d in pieces] == ["december (1 of 2).pdf", "december (2 of 2).pdf"]
    assert [(d["vendor"], d["number"], d["amount"], d["shown"], d["pages"]) for d in pieces] == [(w["vendor"], w["number"], w["total"], "in_inbox", 1) for w in want]
    # the file that was dropped is still there, byte for byte, and known when it comes again
    assert client.get(f"/api/edition/documents/{ref}/file").content == data
    assert "It holds several papers" in drop(client, data)["said"]
    assert len(PdfReader(io.BytesIO(client.get(f"/api/edition/documents/{pieces[1]['ref']}/file").content)).pages) == 1
    # read anew, it makes no second pair
    assert client.post(f"/api/edition/documents/{ref}/again").status_code == 200
    documents.run()
    assert paper(client, ref)["shown"] == "aside" and len(client.get("/api/edition/documents").json()["documents"]) == 3


def test_a_locked_file_is_not_taken_apart_by_itself(client, seed_accounts, two_bills):
    """Its pieces would lie in the books without the lock."""
    ref = drop(client, _locked(two_bills[0]), "locked.pdf")["ref"]
    documents.run()
    client.post(f"/api/edition/documents/{ref}/password", json={"password": "letmein"})
    documents.run()
    seen = paper(client, ref)
    assert seen["shown"] == "in_inbox" and seen["several"] is True and "several" in codes(item(client, seen))
    refused = client.post(f"/api/edition/documents/{ref}/split")
    assert (refused.status_code, refused.json()["detail"]) == (409, documents.CUT_LOCKED)
    assert item(client, seen)["state"] == "needs_you", "its card is still there"


def test_a_crash_in_between_loses_nothing(client, seed_accounts, two_bills, monkeypatch):
    ref, finish = drop(client, two_bills[0])["ref"], documents._finish

    def dies(row, **values):
        monkeypatch.setattr(documents, "_finish", finish)
        raise KeyboardInterrupt

    monkeypatch.setattr(documents, "_finish", dies)
    with pytest.raises(KeyboardInterrupt):
        documents.run()
    documents.run()
    found = client.get("/api/edition/documents").json()["documents"]
    assert len(found) == 3 and paper(client, ref)["shown"] == "aside" and sum(d["shown"] == "in_inbox" for d in found) == 2


def test_a_person_says_that_each_page_is_a_paper(client, seed_accounts, two_bills, monkeypatch):
    real = worker.facts
    monkeypatch.setattr(worker, "facts", lambda *a, **k: (lambda f, *more: (replace(f, parts=[]), *more))(*real(*a, **k)))
    ref = drop(client, two_bills[0], "december.pdf")["ref"]
    documents.run()
    seen = paper(client, ref)
    assert seen["several"] and 'Press "Each page is its own paper" above the paper' in said(item(client, seen), "several")[1]
    after = client.post(f"/api/edition/documents/{ref}/split")
    assert after.status_code == 200 and after.json()["shown"] == "aside", after.text
    assert item(client, seen["item"]["ref"])["state"] == "rejected"
    documents.run()
    assert sorted(d["amount"] for d in client.get("/api/edition/documents").json()["documents"] if d["shown"] == "in_inbox") == sorted(w["total"] for w in two_bills[1])
    assert client.post(f"/api/edition/documents/{ref}/split").status_code == 200, "again: they are there"
    documents.run()
    assert len(client.get("/api/edition/documents").json()["documents"]) == 3


def test_what_cannot_be_taken_apart_says_what_to_do(desk):  # noqa: F811
    seen = read(desk, shell(DAY))
    refused = desk.post(f"/api/edition/documents/{seen['ref']}/split")
    assert (refused.status_code, refused.json()["detail"]) == (409, documents.ONE_PAPER)
    assert item(desk, seen)["state"] == "ready"
    yes(desk, seen)
    assert desk.post(f"/api/edition/documents/{seen['ref']}/split").json()["detail"] == documents.DECIDED


def test_no_assistant_takes_a_file_apart(world, ai, two_bills):  # noqa: F811
    ref = drop(world, two_bills[0])["ref"]
    assert ai("propose")("POST", f"/api/edition/documents/{ref}/split", json={}).status_code == 403


# -- what an AI read -----------------------------------------------------------


def _got(**given):
    """As page_ai.Facts: None for what was not read."""
    from app.edition import page_ai

    return page_ai.Facts(kind="receipt", adds=True, currency="USD", sure=dict.fromkeys(given, True), **{k: Value(str(v), v, 1, ()) for k, v in given.items()})


def test_what_an_ai_left_out_costs_nothing_else():
    own = fields.find([lay(["SHELL", "Receipt # 4137", "VISA ****1234"])])
    out, how, _ = documents._joined([(lay([]), _got(vendor="Shell", date=date(2026, 12, 5), total=Decimal("49.12")))], own)
    assert how == "ai" and (out.vendor.value, out.total.value, out.tax, out.tip) == ("Shell", Decimal("49.12"), None, None)
    assert (out.number.value, out.account_last4.value) == ("4137", "1234"), "what the app read itself stays"


def test_two_shops_on_two_pages_are_not_one_receipt():
    """Who it is from came off the first page, and the money off the last."""
    first, last = _got(vendor="Cedar Fork Fuel", total=Decimal("34.35")), _got(vendor="Harlow Finch Hardware", date=date(2026, 12, 16), total=Decimal("14.59"))
    own = fields.find([lay(["x"])])
    out, _, _ = documents._joined([(lay([]), first), (lay([], 3), last)], own)
    assert out.more_than_one and (out.total, out.date) == (None, None)
    # one picture with two on it: what the AI took is of one of them, and the card says that there is another
    out, _, _ = documents._joined([(lay([]), last)], replace(own, more_than_one=True))
    assert (out.more_than_one, out.total.value, out.adds) == (True, Decimal("14.59"), None)


@pytest.fixture
def blind(client, seed_accounts, monkeypatch):
    """An AI on this computer that sees no pictures, so it may read no page."""
    from app.edition import ai_local

    monkeypatch.setattr(ai_local, "on_server", lambda: False)
    monkeypatch.setattr(ai_local, "_known", {})
    seen = []
    program = LocalAI(answer=lambda body: seen.append(body) or ai_said('{"account": "2"}'), models=("qwen3:8b",), own={"/api/show": {"capabilities": ["completion"]}})
    assert client.put("/api/edition/ai", json={"books": "own", "local_url": program.url, "local_scope": "computer"}).status_code == 200
    assert client.put("/api/analytics/ai-config", json={"provider": "local", "model": "qwen3:8b"}).status_code == 200
    assert client.put("/api/edition/ai", json={"pages": True}).status_code == 422
    client.program = program
    yield client, seen
    program.close()


def test_a_local_ai_without_eyes_still_has_an_idea(blind, db_session):
    """It is told a name and the list of accounts, and no page."""
    from app.edition import page_ai

    client, seen = blind
    accounts = db_session.query(Account).filter(Account.account_type == AccountType.EXPENSE).order_by(Account.id).limit(3).all()
    assert page_ai.suggest_category(db_session, "Copperline Office Supply", None, accounts) == accounts[1].id
    assert len(seen) == 1 and "image" not in str(seen)
    client.put("/api/edition/ai", json={"off": True})
    assert page_ai.suggest_category(db_session, "Copperline Office Supply", None, accounts) is None and len(seen) == 1


def test_the_shops_of_a_statement_get_ideas_and_no_more(blind, db_session):
    """One request with the names alone. The line still waits for the person."""
    import re

    client, seen = blind
    shop = Books(client, db_session)
    ref = shop.statement(("2026-09-03", "-12.00", "POS RIVERBEND PARKING 0044 PORTLAND ME"), ("2026-09-05", "-96.00", "LANTERN WEB HOSTING"), ("2026-09-06", "-300.00", "ZELLE TO M REYES"), ("2026-09-07", "-5.00", "CHECK 1060"), ("2026-09-08", "900.00", "LANTERN MOBILE"), ("2026-09-09", "-31.00", "POS PINEBROOK GROCER 0044 PORTLAND ME"), ("2026-09-10", "6.00", "PINEBROOK GROCER REFUND"))
    vendor = shop.post("/api/vendors", name="Pinebrook Grocer")["id"]
    shop.post("/api/expenses", date="2026-08-02", vendor_id=vendor, expense_account_id=shop.spend[1], paid_from_account_id=shop.bank, amount="20.00")
    assert len(seen) == 0
    asked = []

    def answer(body):
        asked.append(str(body))
        number = {name: n for n, name in re.findall(r"(\d+): ([^\\]+?)\\\\?n", asked[-1])}
        return ai_said(json.dumps({"shops": [{"shop": "1", "account": number["Fuel"]}, {"shop": "2", "account": "none"}, {"shop": "77", "account": "1"}, {"shop": "1", "account": "x"}]}))

    fuel = shop.post("/api/accounts", name="Fuel", account_type="expense")["id"]
    client.program.answer = answer
    documents._ideas([ref])
    assert len(asked) == 1 and "riverbend parking portland me" in asked[0] and "lantern hosting" in asked[0]
    assert not any(secret in asked[0] for secret in ("REYES", "reyes", "0044", "12.00", "96.00", "4417", "1060"))
    lines = shop.see(ref)["lines"]
    assert [ln["fate"] for ln in lines] == ["ask"] * 7 and [ln.get("idea") and ln["idea"]["account_id"] for ln in lines] == [fuel, None, None, None, None, shop.spend[1], shop.spend[1]]
    assert lines[5]["why"] == "No rule says what this is. Your entries for Pinebrook Grocer say so." and "pinebrook" not in asked[0], "their own entries come first"
    assert lines[0]["why"].endswith("The AI has an idea.") and not lines[0]["account_id"]
    assert shop.say(ref, {"n": 1, "account_id": fuel})["lines"][0]["fate"] == "post", "only when the person says so"


# -- files that are no paper ---------------------------------------------------


@pytest.mark.parametrize("name, data, says", [
    ("Transactions.CSV", b"Date,Description,Amount\n", "press \"Import file\""),
    ("export", b"OFXHEADER:100\n<OFX><BANKMSGSRSV1><BANKACCTFROM><BANKID>1<ACCTID>000999005678\n<ACCTTYPE>CHECKING", "for the account ending 5678"),
    ("letter.docx", b"PK\x03\x04", "save it as a PDF"), ("bill.eml", b"From: a", "This is a saved mail"), ("papers.zip", b"PK\x03\x04", "Open it, and drop the files in it"),
    ("IMG_1.HEIC", b"\0\0\0\x24ftypheic", "save a copy as JPEG, and drop that one"), ("strange.xyz", b"abc", "takes PDF files and pictures"),
])  # fmt: skip
def test_a_file_that_is_no_paper_says_what_to_do(client, name, data, says):
    answer = client.post("/api/edition/documents", files={"file": (name, data, "application/octet-stream")})
    assert answer.status_code == 415 and says in answer.json()["detail"]


def test_nothing_in_the_folder_is_passed_over_in_silence(at_home, watched):  # noqa: F811
    for name in ("statement.csv", "letter.docx", "desktop.ini", "Thumbs.db", "~$letter.docx", ".hidden", "half.pdf.crdownload"):
        (watched / name).write_bytes(b"x")
    (watched / "empty.pdf").write_bytes(b"")
    os.utime(watched / "empty.pdf", (time.time() - 3600,) * 2)
    assert looks() == 0
    told = {p["name"]: p["why"] for p in folder.state()["problems"]}
    assert set(told) == {"statement.csv", "letter.docx", "empty.pdf"} and "Import file" in told["statement.csv"]
    assert (watched / "statement.csv").exists(), "it is left where it is"


# -- a statement beside the pile -----------------------------------------------


@pytest.mark.parametrize("more", [{}, {"date": "Pump 3"}])
def test_a_line_whose_receipt_still_lacks_its_category(desk, known, more):  # noqa: F811
    """Its card has no amount yet. Entered from the statement as well, it would
    be in the books twice."""
    from app.edition import statements
    from tests.edition.statement_books import reading

    seen = read(desk, shell(DAY, shell="NEW SHOP", visa="Visa ending 4417", **more))
    assert item(desk, seen)["amount"] is None
    on = date.fromisoformat(DAY)
    ref = statements.propose("PAGES1", reading([(DAY, "-42.50", "POS NEW SHOP 0044")], last4="4417", days=(on, on)), None, "admin")
    [line] = desk.get(f"/api/edition/statements/{ref}").json()["lines"]
    assert (line["fate"], line["how"]) == ("ask", "double") and "Another item in the Inbox has this amount" in line["why"]
    first = lambda: [c["text"] for c in desk.get(f"/api/edition/statements/{ref}").json()["checks"] if c["code"] == "papers_first"]  # noqa: E731
    assert first() == ["1 line has a receipt or another item waiting in the Inbox. Decide that one first. This statement then finds what is in your books by itself."]
    change(desk, seen, expense_account_id=known["fuel"], **({} if not more else {"date": DAY}))
    assert yes(desk, seen).json()["state"] == "applied"
    [line] = desk.get(f"/api/edition/statements/{ref}").json()["lines"]
    assert (line["fate"], line["how"]) == ("there", "match") and first() == []


def test_receipts_and_their_statement_make_one_entry_each(desk, known, db_session):  # noqa: F811
    from app.edition import statements
    from tests.edition.statement_books import reading

    seen = read(desk, shell(DAY))
    before = db_session.query(Transaction).count()
    assert yes(desk, seen).json()["state"] == "applied"
    on = date.fromisoformat(DAY)
    ref = statements.propose("PAGES2", reading([(DAY, "-42.50", "POS SHELL OIL 0044")], last4="4417", days=(on, on)), None, "admin")
    [line] = desk.get(f"/api/edition/statements/{ref}").json()["lines"]
    assert (line["fate"], line["how"]) == ("there", "match"), line
    assert yes(desk, ref).json()["state"] == "applied"
    assert db_session.query(Transaction).count() == before + 1



# -- what must never come out as ready -----------------------------------------


def real_finder(monkeypatch):
    monkeypatch.setattr(documents, "_facts_of", lambda pages: fields.find(pages))


LUNCH = ["SHELL", f"Date: {DAY}", "Lunch   28.00", "Subtotal   28.00", "Sales tax   2.04", "Total   30.04", "Visa ending 4417"]
WITH_TIP = ["SHELL", f"Date: {DAY}", "Subtotal   30.04", "Tip   6.00", "Total   36.04", "Visa ending 4417"]


@pytest.mark.parametrize("what, first, second", [
    ("a restaurant's bill and its card slip", LUNCH, WITH_TIP),
    ("the two the other way round, the name longer", [*WITH_TIP, "Auth # 5512"], ["SHELL HARBOR ROAD", *LUNCH[1:], "Check # 118"]),
    ("a bill and the receipt for it", ["ZETA SUPPLY", "Invoice # A-100", f"Invoice date: {DAY}", "Subtotal   100.00", "Tax   8.00", "Total due   $108.00"], ["ZETA SUPPLY", "Receipt # R-555", f"Date: {DAY}", "Subtotal   100.00", "Tax   8.00", "Total   $108.00"]),
])  # fmt: skip
def test_two_slips_of_one_payment_are_not_two_papers(what, first, second):
    """Each proves itself, and the lunch would be paid twice."""
    assert all(fields.find([lay(lines)]).adds for lines in (first, second))
    assert fields.apart([lay(first), lay(second, 2)]) == [], what


def test_two_fills_at_one_shop_are_still_two_papers():
    other = [line.replace("34.35", "20.10").replace("12/15", "12/16") for line in SLIPS["fuel"]]
    same_price = [line.replace("12/15", "12/17") for line in SLIPS["fuel"]]
    assert len(fields.apart([lay(SLIPS["fuel"]), lay(other, 2), lay(same_price, 3)])) == 3


def test_a_card_slip_with_the_tip_on_a_photo_of_its_own(desk, known, monkeypatch):  # noqa: F811
    real_finder(monkeypatch)
    bill = read(desk, pdf(LUNCH))
    alone = item(desk, bill)
    slip = read(desk, pdf(WITH_TIP))
    # it was ready in the list before the other one came: with many at once it is not entered either
    many = desk.post("/api/edition/proposals/approve-batch", json={"items": [{"ref": alone["ref"], "content_hash": alone["content_hash"]}], "shown_total": "30.04"})
    assert (alone["state"], many.status_code) == ("ready", 409)
    for seen, other in ((bill, "$36.04"), (slip, "$30.04")):
        level, text = said(item(desk, seen), "card_slip")
        assert level == "look" and f"is in the Inbox, for {other}" in text and item(desk, seen)["state"] == "needs_you"
    assert yes(desk, slip).json()["state"] == "applied"
    assert "is in your books, for $36.04" in said(item(desk, bill), "card_slip")[1]
    assert desk.post(f"/api/edition/proposals/{slip['item']['ref']}/undo").status_code == 200
    assert "card_slip" not in codes(item(desk, bill)), "it was undone"
    # the same amounts on another day are another lunch
    later = read(desk, pdf([line.replace(DAY, ago(9)) for line in LUNCH]))
    assert "card_slip" not in codes(item(desk, later))


def test_a_number_that_only_looks_like_a_cards():
    for line in ("AUTH CODE ****4417", "Tax ID **-***4417", "Employee XXXX4417", "TRACE ***4417", "Ref ....4417", "Invoice ...4417", "DL# *****4417"):
        assert fields.card_numbers(["MASTERCARD", line]) == [], line
    says = lambda *lines: [(says, last) for says, *_, last in fields.card_numbers(list(lines))]  # noqa: E731
    assert says("Visa ending 4417") == says("Card number", "************4417") == says("AUTH 0099 VISA ****4417") == [(True, "4417")]
    assert says("Your account ending 4417", "Paid by check 1021") == [(False, "4417")], "it can be the number the shop knows its customer by"


@pytest.mark.parametrize("lines, text", [
    (["Your account ending 4417"], "the paper does not say clearly that it is the card's"),
    (["Visa ending 4417   20.00", "Cash   22.50"], "which is not the whole total"),
])  # fmt: skip
def test_digits_that_do_not_prove_the_account(desk, known, monkeypatch, lines, text):  # noqa: F811
    real_finder(monkeypatch)
    one = item(desk, read(desk, pdf(["SHELL", f"Date: {DAY}", "Unleaded   40.00", "Subtotal   40.00", "Sales tax   2.50", "Total   42.50", *lines])))
    assert (source(one), one["state"]) == (known["1000"], "needs_you")
    level, why = said(one)
    assert level == "look" and text in why


def test_the_right_digits_under_the_name_of_another_card(desk, known, db_session):  # noqa: F811
    db_session.add(BankAccount(name="Business Visa", account_id=known["visa"], last_four="0021"))
    db_session.commit()
    assert said(item(desk, read(desk, shell(DAY, visa="Visa ending 0021"))))[0] == "ok"
    one = item(desk, read(desk, shell(ago(1), visa="Mastercard ending 0021")))
    assert said(one) == ("look", "The paper says Mastercard, and its digits 0021 are the ones of Visa. Check that it was paid from Visa.") and one["state"] == "needs_you"


def test_two_accounts_with_the_same_ending_are_asked_about_each_time(desk, known, db_session):  # noqa: F811
    db_session.add(BankAccount(name="Visa", account_id=known["visa"], last_four="4417"))
    db_session.commit()
    first = read(desk, shell(ago(3), shell="ZETA SUPPLY"))
    why = "The paper says a card or account ending 4417, and more than one of yours ends in that: Checking and Visa. Check which one paid."
    assert said(item(desk, first)) == ("look", why)
    change(desk, first, paid_from_account_id=known["visa"])
    assert yes(desk, first).json()["state"] == "applied"
    # the answer is remembered as the likelier one, and is no proof
    second = item(desk, read(desk, shell(ago(1), shell="ZETA SUPPLY").replace(b'"Visa ending', b'"Bonus ****8812", "Visa ending')))
    assert (source(second), said(second), second["state"]) == (known["visa"], ("look", why), "needs_you")


def test_a_card_that_only_the_ai_saw(desk, known, monkeypatch):  # noqa: F811
    """The words of the paper know nothing of it."""
    def found(pages):
        facts = fields.find(pages)
        facts.account_last4 = replace_value("4417")
        return facts

    monkeypatch.setattr(documents, "_facts_of", found)
    one = item(desk, read(desk, pdf(LUNCH[:-1])))
    assert said(one) == ("look", "The AI read a card ending 4417, which is Checking. PraxeumBooks could not find that number on the paper. Check that it was paid from Checking.")


def replace_value(text):
    from app.edition.reading import Value

    return Value(text, text, 1, (0, 0, 0, 0))


def test_a_day_and_a_name_that_two_readers_took_differently():
    own = fields.find([lay(["SHELL", "12/05/2026", "Total   49.12", "Return by 12/31/2026"])])
    looks = lambda **got: [text for code, text in documents._joined([(lay([]), _got(total=Decimal("49.12"), **got))], own)[2] if code == "two_readings"]  # noqa: E731
    assert looks(vendor="Shell Oil", date=date(2026, 12, 5)) == []
    assert looks(vendor="Shell", date=date(2026, 12, 31)) == ["PraxeumBooks took Dec 5, 2026 for the date, and the AI took Dec 31, 2026."]
    assert looks(vendor="Harbor Diner", date=date(2026, 12, 5)) == ["PraxeumBooks took SHELL for the name, and the AI took Harbor Diner."]


def test_the_bill_of_a_credit_card_gets_no_category(client, seed_accounts, db_session):
    """"Chase" is a vendor for its fees. With that category on the card's bill
    everything bought with the card would be an expense twice."""
    from app.edition import statements

    shop, asked = Books(client, db_session), []
    vendor = shop.post("/api/vendors", name="Chase")["id"]
    shop.post("/api/expenses", date="2026-08-02", vendor_id=vendor, expense_account_id=shop.spend[1], paid_from_account_id=shop.bank, amount="20.00")
    bills = ("CHASE CREDIT CRD AUTOPAY PPD ID 4760039224", "DISCOVER E-PAYMENT 7001", "AMERICAN EXPRESS ACH PMT M1234", "CARDMEMBER SERV WEB PYMT", "CAPITAL ONE MOBILE PMT", "Citi Card Online Payment")
    others = ("CHASE PLUMBING SUPPLY", "DISCOVER BIKES PAYMENT", "BUSINESS CARD PAYMENT 5521", "RECURRING CARD PAYMENT NETFLIX")
    ref = shop.statement(*((f"2026-09-{n:02d}", f"-{100 + n}.00", words) for n, words in enumerate((*bills, *others), 1)))
    statements.think(ref, lambda db, names: asked.extend(names) or dict.fromkeys(names, shop.spend[2]))
    lines = shop.see(ref)["lines"]
    assert [(ln["fate"], ln.get("idea"), ln["why"]) for ln in lines[: len(bills)]] == [("ask", None, statements.PAYS_A_CARD)] * len(bills)
    assert [ln["idea"]["account_id"] for ln in lines[len(bills) :]] == [shop.spend[1], shop.spend[2], shop.card_ledger, shop.spend[2]]
    assert lines[len(bills)]["why"].endswith("Your entries for Chase say so, if this is that vendor.")
    assert not any(word in " ".join(asked) for word in ("chase", "american", "capital", "cardmember", "citi"))


# -- a large chart of accounts -------------------------------------------------


@pytest.mark.parametrize("form", ["taken", "refused"])
def test_a_long_chart_of_accounts_is_never_cut(client, seed_accounts, db_session, monkeypatch, form):
    """Ollama gives a request 4,096 tokens in all where nobody asks for more,
    and drops what is over without a word: the account at the end of the list
    was then never there to be chosen."""
    from app.edition import ai_local, page_ai

    monkeypatch.setattr(ai_local, "on_server", lambda: False)
    monkeypatch.setattr(ai_local, "_known", {})
    asked = []

    def chosen(words, room):
        """What a model says that sees the last `room` tokens of it."""
        import re

        asked.append((len(words) // 3, room))
        number = re.findall(r"(?m)^(\d+): Repairs of the very last branch office$", words[-room * 3 :])
        return json.dumps({"account": number[0] if number else "1", "shops": [{"shop": "1", "account": number[0] if number else "1"}]})

    def chat(body):
        if form == "refused" and "format" in body:
            return 400, {"error": "this model takes no form"}
        words = "\n".join(m["content"] for m in body["messages"])
        options = body["options"]
        if len(words) // 4 + options["num_predict"] > options["num_ctx"] or body["truncate"]:
            return 400, {"error": "input exceeds maximum context length"}
        return {"model": body["model"], "message": {"role": "assistant", "content": chosen(words, options["num_ctx"])}, "done": True, "done_reason": "stop"}

    program = LocalAI(answer=lambda body: ai_said(chosen("\n".join(str(m["content"]) for m in body["messages"]), 4096 - 1024)), models=("qwen3:8b",), own={"/api/show": {"capabilities": ["completion"]}, "/api/chat": chat})
    try:
        assert client.put("/api/edition/ai", json={"books": "own", "local_url": program.url, "local_scope": "computer"}).status_code == 200
        assert client.put("/api/analytics/ai-config", json={"provider": "local", "model": "qwen3:8b"}).status_code == 200
        accounts = [Account(id=n, name=f"Office supplies and postage of branch number {n} in the north") for n in range(1, 300)]
        accounts.append(Account(id=300, name="Repairs of the very last branch office"))
        # the last of the list; and the first, which a request that is too long loses
        for order in (accounts, accounts[::-1]):
            assert page_ai.suggest_category(db_session, "Copperline Plumbing", None, order) == 300
            assert page_ai.suggest_categories(db_session, ["Copperline Plumbing", *(f"Shop number {n} of the harbor road" for n in range(59))], order) == {"Copperline Plumbing": 300}
    finally:
        program.close()
    assert len(asked) == 4 and all(room >= 16384 for _, room in asked) and max(words for words, _ in asked) > 5000


def test_an_ai_that_read_another_paper(monkeypatch):
    """A clear page of Summit Power, and the answer is another receipt's: what
    the page says itself stays."""
    from types import SimpleNamespace

    page = lay(["Summit Power & Light", "Total 190.12"])
    own = Facts(kind="bill", total=Value("190.12", Decimal("190.12"), 1, (0, 0, 0, 0)))
    wrong = _got(vendor="Fern & Oak Office", date=date(2026, 12, 9), total=Decimal("63.20"))
    monkeypatch.setattr(documents, "_asked", lambda *a: [(page, wrong)])
    wrong.sure = {}
    out, how, looks = documents._ask_ai("REF", b"", SimpleNamespace(pages=[page]), own, None)
    assert out is own and how == "app"
    assert looks == [["two_readings", "The AI read something else on it: Fern & Oak Office, $63.20. None of that is on this paper, so it was not used."]]
    # one thing of it on the page, and it counts as before
    wrong.sure = {"total": True}
    assert documents._ask_ai("REF", b"", SimpleNamespace(pages=[page]), own, None)[1] == "ai"
