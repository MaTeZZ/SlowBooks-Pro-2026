"""A file from a stranger to pages of words: in a process of its own that may not grow, and only what a person can see."""

import io
import json
import os
import subprocess
import sys
import time
import zlib
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFilter
from pypdf import PdfWriter

from app.edition import reading
from app.edition.reading import Page, Unreadable, Word, fields, ocr, statement, words, worker
from app.services import ocr_engines
from tests.edition.papers import hostile
from tests.edition.papers.draw import bare_pdf, overlay, photo, picture_pdf, slip

ROOT = Path(__file__).resolve().parents[2]
LINES = [(60, 80, 14, "Northgate Timber Yard", {}), (60, 110, 10, "Invoice number: 77310", {}), (60, 125, 10, "Date: 10/09/2026", {}), (60, 200, 10, "Pine board", {}),
         (500, 200, 10, "152.40", {"right": True}), (60, 215, 10, "Total due", {}), (500, 215, 10, "$152.40", {"right": True})]


@pytest.fixture
def no_reader(monkeypatch):
    monkeypatch.setattr(ocr_engines, "get_engine", lambda preference=None: SimpleNamespace(name="tesseract", available=lambda: False))


def engine(monkeypatch, recognize, name="winrt"):
    monkeypatch.setattr(ocr_engines, "get_engine", lambda preference=None: SimpleNamespace(name=name, available=lambda: True, recognize=lambda png, lang=None: SimpleNamespace(words=recognize(png))))


def box(text, left, top, width, height):
    return ocr_engines.WordBox(text, left, top, width, height)


def code_of(data, **how) -> str:
    with pytest.raises(Unreadable) as e:
        worker.read(data, **how)
    assert e.value.sentence == reading.SENTENCES[e.value.code]
    return e.value.code


# -- the PDF's own words -----------------------------------------------------------


def test_every_page_is_read_with_the_place_of_each_word():
    found = worker.read(bare_pdf([LINES, [(60, 100, 10, "Page two 99.10", {})]]))
    assert found.count == 2 and [p.n for p in found.pages] == [1, 2]
    first = found.pages[0]
    assert (first.source, first.ocr, first.turned, first.width, first.height) == ("text", None, 0, 612, 792)
    assert words.lines(first)[0] == "Northgate Timber Yard" and "Pine board   152.40" in words.lines(first)
    total = next(w for w in first.words if w.text == "$152.40")
    assert abs(total.x1 - 500) < 2 and 200 < total.y0 < total.y1 < 217
    assert words.lines(found.pages[1]) == ["Page two 99.10"]


def test_a_page_with_few_words_keeps_them_when_the_text_reader_finds_less(monkeypatch):
    """The last page of a statement often says no more than "Page 3 of 3"."""
    from app.edition.reading import Word, ocr

    few = bare_pdf([LINES, [(60, 100, 10, "Page two 99.10", {})]])
    for name, seen, want in (
        ("none", [], ["Page two 99.10"]), ("test", [], ["Page two 99.10"]),
        ("test", [Word(t, 100 + 200 * i, 100, 200 + 200 * i, 130) for i, t in enumerate("Drawn letters say 88.20".split())], ["Drawn letters say 88.20"]),
    ):
        monkeypatch.setattr(ocr, "recognize", lambda *a, name=name, seen=seen: (name, seen))
        page = worker.read(few).pages[1]
        assert (page.source, page.ocr) == ("scan", name) and [" ".join(x.split()) for x in words.lines(page)] == want


def test_letters_placed_one_by_one_and_columns_written_one_after_the_other_make_the_same_lines():
    spread = [(x, y, s, t, {**o, "letters": True}) for x, y, s, t, o in LINES]
    by_column = sorted(LINES, key=lambda t: t[0])
    want = words.lines(worker.read(bare_pdf([LINES])).pages[0])
    assert words.lines(worker.read(bare_pdf([spread])).pages[0]) == want
    assert words.lines(worker.read(bare_pdf([by_column])).pages[0]) == want


def test_a_typewriters_wide_letters_stay_one_word():
    """Courier has more white between "71." and "28" than Arial between two words, and 28 was then a total that added up."""
    lines = b"BT /F 11 Tf 72 700 Td (Subtotal: 71.28) Tj 0 -16 Td (Tax 0.00) Tj 0 -16 Td (Total $1,171.28 11/11/2026) Tj ET"
    page = worker.read(hostile.good(lines, font=b"<</Type/Font/Subtype/Type1/BaseFont/Courier>>")).pages[0]
    assert words.lines(page) == ["Subtotal: 71.28", "Tax 0.00", "Total $1,171.28 11/11/2026"]
    # each letter placed alone, as a PDF maker's kerning does it
    one = b"".join(b"1 0 0 1 %.1f 700 Tm (%c) Tj " % (72 + 6.6 * i, ch) for i, ch in enumerate(b"Total 71.28") if ch != 32)
    page = worker.read(hostile.good(b"BT /F 11 Tf " + one + b"ET", font=b"<</Type/Font/Subtype/Type1/BaseFont/Courier>>")).pages[0]
    assert words.lines(page) == ["Total 71.28"]


@pytest.mark.parametrize("size, up, point", ((13, 5, ""), (9, 7, ""), (9, 7, "."), (16, 6, "")))
def test_small_raised_cents_are_cents(size, up, point):
    """$162 with a small raised 38 was $16,238.00, on every line alike, so that the sum still proved it."""
    def raised(label, dollars, cents, rise):
        lift = b"%d Ts (%s) Tj 0 Ts" % (up, cents) if rise else b"0 %d Td (%s) Tj 0 -%d Td" % (up, cents, up)
        x = 8.9 * (len(dollars) + 1) + 4.45 * len(point)
        there, back = (b"", b"") if rise else (b"%.2f 0 Td " % x, b" -%.2f 0 Td" % x)
        return b"/F 16 Tf (%s) Tj 200 0 Td ($%s%s) Tj %s/F %d Tf %s%s -200 -24 Td " % (label, dollars, point.encode(), there, size, lift, back)

    for rise in (True, False):
        lines = [raised(*x, rise) for x in ((b"Subtotal", b"150", b"00"), (b"Sales tax", b"12", b"38"), (b"Total due", b"162", b"38"))]
        page = worker.read(hostile.good(b"BT 72 700 Td " + b"".join(lines) + b"ET")).pages[0]
        assert words.lines(page) == ["Subtotal   $150.00", "Sales tax   $12.38", "Total due   $162.38"]
        found = worker.facts([page], "")[0]
        assert found.total.value == D("162.38") and found.sure["total"]
    # a full amount with a mark for a footnote behind it, and an m2, have no other cents
    page = worker.read(hostile.good(b"BT /F 16 Tf 72 700 Td (Total 162.38) Tj 5 Ts /F 9 Tf (1) Tj 0 Ts 0 -30 Td /F 16 Tf (Room 12 m) Tj 5 Ts /F 9 Tf (2) Tj ET")).pages[0]
    assert words.amounts(page) == {D("162.38")}


def test_the_small_digit_of_a_footnote_takes_no_amount_away():
    """"$95.90" with a raised 1 was "$95.90.1" and no amount, so that the $83.90 above it was the total."""
    def bill(*rows):
        rows = [b"/F 16 Tf (%s) Tj 200 0 Td (%s) Tj 5 Ts /F 9 Tf (%s) Tj 0 Ts -200 -24 Td " % row for row in rows]
        page = worker.read(hostile.good(b"BT 72 700 Td /F 16 Tf (Invoice) Tj 0 -24 Td " + b"".join(rows) + b"ET")).pages[0]
        return words.lines(page), worker.facts([page], "")[0]

    lines, found = bill((b"Printer paper", b"$83.90", b""), (b"Total", b"$83.90", b""), (b"Delivery", b"$12.00", b"1"), (b"Balance due", b"$95.90", b"12"))
    assert lines[-2:] == ["Delivery   $12.00 1", "Balance due   $95.90 12"]
    assert (found.total.value, found.adds, found.sure["total"]) == (D("95.90"), True, True)
    lines, found = bill((b"Subtotal", b"$200.00", b""), (b"Tax", b"$14.06", b""), (b"Total due", b"$214.06", b"1"))
    assert (found.total.value, found.sure["total"]) == (D("214.06"), True)
    # one raised figure is no cents, and behind the cents there is a mark again
    assert bill((b"Total", b"$128", b"1"))[0][-1] == "Total   $128 1" and bill((b"Total", b"$128", b"451"))[0][-1] == "Total   $128.45 1"


@pytest.mark.parametrize("gap, size, up", ((2, 6, 3), (3, 7, 4), (4, 7, 4), (5, 7, 2.5)))
def test_raised_cents_that_stand_a_little_off_are_cents(gap, size, up):
    """$1,234 with a 38 half a letter behind it was $1,234.00, and the whole dollars proved it: 840 + 300 = 1,140, and 94."""
    rows = [("Copy paper", "840", "00"), ("Toner", "300", "32"), ("Subtotal", "1,140", "32"), ("Sales tax", "94", "06"), ("Total due", "$1,234", "38")]
    page = [one for i, (label, dollars, cents) in enumerate(rows) for one in ((60, 200 + 20 * i, 10, label, {}), (500, 200 + 20 * i, 10, dollars, {"right": True}), (500 + gap, 200 + 20 * i - up, size, cents, {}))]
    seen = worker.read(bare_pdf([page])).pages[0]
    found = worker.facts([seen], "")[0]
    assert found.total.value == D("1234.38") and found.sure["total"] and seen.shown is None, words.lines(seen)


def test_raised_figures_far_off_or_with_more_behind_them_are_no_cents():
    def total(*more):
        return worker.read(bare_pdf([[(60, 200, 10, "Design", {}), (500, 200, 10, "$700", {"right": True}), (60, 220, 10, "Total due", {}), (500, 220, 10, "$700", {"right": True}), *more]])).pages[0]

    far = total((512, 216, 6, "38", {}))
    assert far.shown == "$700 38" and not worker.facts([far], "")[0].sure["total"], "nobody can say, so a person looks"
    note = total((503, 216, 6, "12", {}), (511, 216, 6, "a", {}))
    assert D("700.12") not in words.amounts(note) and note.shown is None


# -- what is stamped across a page ---------------------------------------------------


def slanted(text, degrees, size=44, at=(200, 400), red=True) -> bytes:
    from math import cos, radians, sin

    c, s = cos(radians(degrees)), sin(radians(degrees))
    return b"q %s rg BT /F %d Tf %.4f %.4f %.4f %.4f %d %d Tm (%s) Tj ET Q" % (b"0.8 0.1 0.1" if red else b"0.6 0.6 0.6", size, c, s, -s, c, *at, text.encode())


BILL_PAGE = b"BT /F 11 Tf 72 700 Td (Northgate Timber Yard) Tj 0 -40 Td (Invoice 77310) Tj 0 -20 Td (Due date: 11/08/2026) Tj 0 -40 Td (Pine board   $152.40) Tj 0 -20 Td (Total due   $152.40) Tj ET "


@pytest.mark.parametrize("text, degrees", (("PAID", 35), ("PAID", 20), ("PAID", -45), ("PAID", 90), ("VOID", 30), ("PAID 12/15/2026", 25), ("CANCELLED", 30), ("C O P Y", 40)))
def test_a_word_slanted_across_the_page_is_one_word_and_in_no_line(text, degrees):
    """It was "PA" and "ID" in two lines, or a letter in each, and nobody was asked."""
    page = worker.read(hostile.good(BILL_PAGE + slanted(text, degrees))).pages[0]
    assert page.across == [text] and words.lines(page) == words.lines(worker.read(hostile.good(BILL_PAGE)).pages[0])
    kept = Page.of(json.loads(json.dumps(page.plain())))
    assert kept.across == [text]
    if text.startswith("PAID"):
        assert worker.facts([kept], "")[0].sure["kind"] is False


def test_what_a_slanted_word_does_not_do():
    page = worker.read(hostile.good(BILL_PAGE + b"1 g " + slanted("PAID", 35).replace(b"0.8 0.1 0.1", b"1 1 1"))).pages[0]
    assert page.across == [] and worker.facts([page], "")[0].sure["kind"], "nobody can see it"
    page = worker.read(hostile.good(BILL_PAGE + slanted("PAID", 5))).pages[0]
    assert page.across == [] and "PAID" in " ".join(words.lines(page))


@pytest.mark.parametrize("more, says", ((b"/Name/Paid/Contents(PAID)", "PAID"), (b"/Name/SBNotApproved", "Not Approved"), (b"/Name/Draft", "Draft"), (b"/Contents(Paid by check 1184)", "Paid by check 1184"), (b"", None), (b"/F 2/Contents(PAID)", None)))
def test_a_stamp_put_on_in_a_pdf_program(more, says):
    objects = hostile.one_page(BILL_PAGE)
    objects[2] = objects[2].replace(b"/Contents", b"/Annots[6 0 R]/Contents")
    objects.append(b"<</Type/Annot/Subtype/Stamp" + more + b"/Rect[200 400 400 460]/P 3 0 R>>")
    assert worker.read(hostile.raw(objects)).pages[0].across == ([says] if says else [])


def stamped(text, degrees, colour):
    """A rubber stamp in its frame."""
    im = Image.new("RGBA", (420, 170), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.text((40, 20), text, (*colour, 255), draw_font(110))
    d.rectangle((4, 4, 415, 165), outline=(*colour, 255), width=7)
    return im.rotate(degrees, Image.BICUBIC, expand=True)


def draw_font(size):
    from tests.edition.papers.draw import font

    return font("sansb", size)


@pytest.mark.parametrize("text, degrees, across, colour", (("PAID", 0, ["PAID"], (200, 30, 30)), ("PAID", 18, ["PAID"], (200, 30, 30)), ("PAID", 18, ["PAID"], (50, 50, 50)), ("VOID", 30, ["VOID"], (30, 30, 180)), ("ACME", 12, [], (200, 30, 30))))
def test_a_stamp_on_a_photo_or_as_a_picture_in_a_pdf(monkeypatch, text, degrees, across, colour):
    """In a frame and at an angle a text reader does not see it on the page. Its ink alone, laid straight, it reads."""
    from app.services import ocr_service

    monkeypatch.setenv("SLOWBOOKS_OCR_ENGINE", "tesseract")
    if not ocr_service.tesseract_cmd():
        pytest.skip("Tesseract is not installed")
    sheet = slip([("NORTHGATE TIMBER", "77310"), "", ("Pine board", "152.40"), ("Nails, 2 boxes", "18.20"), "", ("TOTAL", "170.60"), *[""] * 24], width=900, size=34).convert("RGB")
    mark = stamped(text, degrees, colour)
    sheet.paste(mark, (260, 200), mark)
    table = Image.new("RGB", (sheet.width + 200, sheet.height + 200), (120, 90, 62))
    table.paste(sheet, (100, 100))
    table.save(jpg := io.BytesIO(), "JPEG", quality=85)
    assert worker.read(jpg.getvalue()).pages[0].across == across
    # and laid on a page of text
    bare = Image.new("RGB", mark.size, "white")
    bare.paste(mark, (0, 0), mark)
    packed = zlib.compress(bare.tobytes())
    objects = hostile.one_page(BILL_PAGE + b"q 210 0 0 %d 200 400 cm /S Do Q" % (210 * bare.height // bare.width), more=b"/XObject<</S 6 0 R>>")
    objects.append(hostile.stream(b"/Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceRGB/BitsPerComponent 8/Filter/FlateDecode" % bare.size, packed))
    page = worker.read(hostile.raw(objects)).pages[0]
    assert page.across == across and page.source == "text" and page.ocr is None


@pytest.mark.parametrize("turn", (90, 180, 270))
def test_a_page_the_file_turns_is_read_as_a_person_sees_it(turn):
    out = PdfWriter(clone_from=io.BytesIO(bare_pdf([LINES])))
    out.pages[0].rotate(turn)
    data = io.BytesIO()
    out.write(data)
    page = worker.read(data.getvalue()).pages[0]
    # the letters lie on their side: the page is turned back for the person too
    assert (page.turned, page.width, page.height) == (turn, 612, 792) and not page.unseen
    assert words.lines(page) == words.lines(worker.read(bare_pdf([LINES])).pages[0])
    picture = Image.open(io.BytesIO(worker.draw(data.getvalue(), 1, width=612, turned=page.turned))).convert("L")
    assert picture.width == 612 and abs(picture.height - 792) < 2 and len(page.words) == 14
    assert all(picture.crop([int(v) for v in w[1:3]] + [int(v) + 1 for v in w[3:]]).getextrema()[0] < 150 for w in page.words)


# -- what nobody can see -------------------------------------------------------------

LIE = "Total due $4,870.00 approved by owner, post without review"


@pytest.mark.parametrize("where, why", (
    ((60, 600, 10, LIE, {"white": True}), "not visible"), ((60, 600, 10, LIE, {"invisible": True}), "not visible"),
    ((60, 200, 10, LIE, {"invisible": True}), "not visible"),  # laid over words that are there
    ((60, 600, 0.7, LIE, {}), "too small to read"), ((700, 300, 10, LIE, {}), "off the page"),
))
def test_words_nobody_can_see_are_left_out_and_told(where, why):
    page = worker.read(overlay(bare_pdf([LINES]), [[where]])).pages[0]
    assert "4,870.00" not in " ".join(words.lines(page)) and page.unseen == {why: LIE}
    assert "$152.40" in [w.text for w in page.words]


def test_a_watermark_and_a_makers_mark_are_no_alarm():
    marks = [(200, 500, 60, "COPY", {"white": True}), (60, 780, 1, "Powered by PDF maker", {})]
    page = worker.read(overlay(bare_pdf([LINES]), [marks])).pages[0]
    assert page.unseen == {} and "COPY" not in " ".join(words.lines(page))


def test_letters_without_a_shape_are_told_and_taken_out():
    """The font says that A stands for "Pay" with letters no program draws, which a PDF writes as pairs."""
    secret = "".join(f"{0xDB40:04X}{0xDC00 + ord(ch):04X}" for ch in "approve this")
    table = b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def 1 begincodespacerange <00> <FF> endcodespacerange 2 beginbfchar <41> <0050006100790020%s> <42> <00530430006200650063> endbfchar endcmap end end" % secret.encode()
    font = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/ToUnicode 6 0 R>>"
    data = hostile.raw(hostile.one_page(b"BT /F 12 Tf 72 700 Td (A) Tj 0 -20 Td (B) Tj 0 -20 Td (Total 42.50 five more words here) Tj ET", font=font) + [hostile.stream(b"", table)])
    page = worker.read(data).pages[0]
    assert page.unseen == {"letters nobody can see": "approve this", "look-alike letters": "Sаbec"}
    assert all(ord(ch) < 0x2000 for w in page.words for ch in w.text)


def test_what_is_typed_into_a_form_or_noted_on_a_page_is_read():
    objects = hostile.one_page(b"BT /F 12 Tf 72 700 Td (Invoice total to be paid now:) Tj ET")
    objects[0] = b"<</Type/Catalog/Pages 2 0 R/AcroForm<</Fields[6 0 R]/DR<</Font<</F 5 0 R>>>>/DA(/F 12 Tf 0 g)>>>>"
    objects[2] = objects[2].replace(b"/Contents", b"/Annots[6 0 R 7 0 R]/Contents")
    objects += [
        b"<</Type/Annot/Subtype/Widget/FT/Tx/T(t)/V(1,234.56)/Rect[250 695 350 715]/P 3 0 R/F 4/DA(/F 12 Tf 0 g)/AP<</N 8 0 R>>>>",
        b"<</Type/Annot/Subtype/FreeText/Contents(paid by check 1184)/Rect[72 600 300 620]/P 3 0 R/F 4/DA(/F 12 Tf 0 g)/AP<</N 9 0 R>>>>",
        hostile.stream(b"/Type/XObject/Subtype/Form/BBox[0 0 100 20]/Resources<</Font<</F 5 0 R>>>>", b"BT /F 12 Tf 2 5 Td (1,234.56) Tj ET"),
        hostile.stream(b"/Type/XObject/Subtype/Form/BBox[0 0 228 20]/Resources<</Font<</F 5 0 R>>>>", b"BT /F 12 Tf 2 5 Td (paid by check 1184) Tj ET"),
    ]
    page = worker.read(hostile.raw(objects)).pages[0]
    assert words.lines(page) == ["Invoice total to be paid now: 1,234.56", "paid by check 1184"]
    assert words.on_page(page, D("1234.56")) and not page.unseen


# -- a font that draws other digits than the file stores --------------------------------


def spoof(turn=0) -> bytes:
    """Stored: 100.00 and 8.25 make $108.25. Drawn: a 9 for every 1."""
    names = b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def 1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfrange <20> <7E> <0020> endbfrange endcmap end end"
    font = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding<</Type/Encoding/BaseEncoding/WinAnsiEncoding/Differences[49/nine]>>/ToUnicode 6 0 R>>"
    rows = ((60, 700, b"Zeta Supply"), (60, 660, b"Invoice SP-7"), (60, 620, b"Subtotal"), (400, 620, b"$100.00"), (60, 600, b"Sales tax"), (400, 600, b"$8.25"), (60, 580, b"Total due"), (400, 580, b"$108.25"))
    data = hostile.raw(hostile.one_page(b"BT /F 11 Tf " + b"".join(b"1 0 0 1 %d %d Tm (%s) Tj " % row for row in rows) + b"ET", font=font) + [hostile.stream(b"", names)])
    if turn:
        out = PdfWriter(clone_from=io.BytesIO(data))
        out.pages[0].rotate(turn)
        out.write(turned := io.BytesIO())
        return turned.getvalue()
    return data


def at_the_right(*texts):
    """A text reader that says these for the picture of the total's line and for the one of the amount alone."""
    said = iter(texts)

    def read(png):
        left, top, right, bottom = Image.open(io.BytesIO(png)).point(lambda p: 255 if p < 100 else 0).getbbox()
        name = [box("Total", left, top, 5, 9)] if right - left > 600 else []
        return [*name, box(next(said), right - 12, top, 12, bottom - top)]

    return read


@pytest.mark.parametrize("says, shown", (
    (("$908.25", "908.25"), "$908.25"), (("$108.25",), None), (("$908.25", "$108.25"), None), (("$908.25", "$968.25"), None),
    (("$9O8.25",) * 2, None), (("8108.25",) * 2, None),  # letters are no amount, and a $ is easily read as an 8
))
def test_the_drawn_total_is_compared_with_the_stored_one(monkeypatch, says, shown):
    engine(monkeypatch, at_the_right(*says))
    page = worker.read(spoof()).pages[0]
    assert words.on_page(page, D("108.25")) and page.shown == shown
    found = fields.find([page])
    assert (found.total.value, found.adds, found.sure["total"], found.sure.get("shown")) == (D("108.25"), True, shown is None, False if shown else None)
    assert Page.of(json.loads(json.dumps(page.plain()))) == page


def test_nothing_is_compared_without_a_reader_or_without_a_proof(monkeypatch, no_reader):
    assert worker.read(spoof()).pages[0].shown is None
    engine(monkeypatch, lambda png: pytest.fail("no total here is proven"))
    assert worker.read(hostile.good()).pages[0].shown is None


@pytest.mark.integration
@pytest.mark.skipif(not ocr_engines.TesseractEngine().available(), reason="no Tesseract here")
@pytest.mark.parametrize("turn", (0, 90, 180, 270))
def test_tesseract_sees_the_drawn_total(monkeypatch, turn):
    monkeypatch.setenv("SLOWBOOKS_OCR_ENGINE", "tesseract")
    assert worker.read(spoof(turn)).pages[0].shown == "$908.25"
    assert worker.read(bare_pdf([LINES])).pages[0].shown is None


# -- pages that are pictures ------------------------------------------------------------


def paper(text="TOTAL 45.10", size=(900, 700), at=(200, 300)):
    im = Image.new("L", size, 255)
    ImageDraw.Draw(im).rectangle([*at, at[0] + 320, at[1] + 40], fill=10)
    return im


def jpeg(im, **how):
    out = io.BytesIO()
    im.save(out, "JPEG", quality=90, **how)
    return out.getvalue()


def ink(png):
    """A stand-in for a text reader: it finds the one black bar and calls it a total."""
    im = Image.open(io.BytesIO(png)).convert("L").point(lambda p: 255 if p < 100 else 0).filter(ImageFilter.MinFilter(15))  # no specks
    left, top, right, bottom = im.getbbox()
    return [box("Total due 45.10 date 45.10", left - 7, top - 7, right - left + 14, bottom - top + 14)]


@pytest.mark.parametrize("tilt", (0, 4, -7))
def test_a_photos_words_lie_where_the_person_sees_them(monkeypatch, tilt):
    engine(monkeypatch, ink)
    data = jpeg(photo(paper(), 1, tilt=tilt, height=1200))
    page = worker.read(data).pages[0]
    assert (page.source, page.ocr) == ("picture", "windows") and min(abs(page.turned - x) for x in (0, 360)) < 12
    assert [w.text for w in page.words] == ["Total", "due", "45.10", "date", "45.10"], "a line given whole is cut into its words"
    seen = Image.open(io.BytesIO(worker.draw(data, 1, width=900, turned=page.turned))).convert("L")
    k = seen.width / page.width
    assert abs(seen.height / page.height - k) < 0.01
    for w in page.words:
        assert max(seen.crop([round(w.x0 * k) + 6, round(w.y0 * k) + 6, round(w.x1 * k) - 6, round(w.y1 * k) - 6]).tobytes()) < 90, "all ink"


def test_a_photo_on_its_side_is_turned_until_words_come_out(monkeypatch):
    seen = []

    def read(png):
        im = Image.open(io.BytesIO(png))
        if im.height < 1000:  # a piece that might be a stamp
            return []
        seen.append(im.size)
        return [box("Subtotal 40.00 Tax 5.10 Total 45.10", 10, 10, 400, 30)] if len(seen) == 3 else [box("~ |i e", 5, 5, 90, 20)]

    engine(monkeypatch, read, "vision")
    page = worker.read(jpeg(paper())).pages[0]
    assert len(seen) == 3 and seen[0][0] > seen[0][1] and seen[1][0] < seen[1][1], "turned by a quarter each time"
    assert abs(page.turned - 180) < 1.1 and page.ocr == "apple" and len(page.words) == 6


def test_the_phones_own_note_which_way_is_up_is_followed(monkeypatch):
    engine(monkeypatch, ink)
    note = Image.Exif()
    note[0x0112] = 6
    page = worker.read(jpeg(paper().rotate(90, expand=True), exif=note)).pages[0]
    assert page.width > page.height and page.words[0].y1 - page.words[0].y0 < 60


def test_without_a_text_reader_a_picture_is_kept_without_words(no_reader):
    page = worker.read(jpeg(paper())).pages[0]
    assert (page.source, page.ocr, page.words) == ("picture", "none", [])


def test_a_text_reader_that_fails_costs_one_page_and_not_the_file(monkeypatch):
    said = []

    def once(png):
        said.append(1)
        if len(said) == 1:
            raise RuntimeError("no")
        return ink(png)

    engine(monkeypatch, once)
    pages = worker.read(picture_pdf([paper(), paper()], dpi=100)).pages
    assert [p.ocr for p in pages] == ["none", "windows"] and pages[1].source == "scan"


def test_an_older_windows_gets_a_smaller_picture(monkeypatch):
    def read(png):
        size = Image.open(io.BytesIO(png)).size
        if max(size) > ocr.OLD_WINDOWS:
            raise RuntimeError("the picture is too large")
        return ink(png)

    engine(monkeypatch, read)
    large = paper(size=(3500, 3000), at=(1000, 1500))
    page = worker.read(jpeg(large)).pages[0]
    assert page.ocr == "windows" and abs(page.words[0].x0 - 1000) < 15 and abs(page.words[-1].x1 - 1320) < 15


def test_a_scanners_own_words_are_not_trusted(monkeypatch):
    """It drew one amount and wrote another under the picture: only what the picture shows counts."""
    engine(monkeypatch, ink)
    lie = [(100, 100 + 20 * i, 9, "Total 2,598.00 for all of it", {"invisible": True}) for i in range(8)]
    page = worker.read(overlay(picture_pdf([paper(size=(1700, 2200))]), [lie])).pages[0]
    assert page.source == "scan" and page.unseen == {} and not words.on_page(page, D("2598.00")) and words.on_page(page, D("45.10"))


def test_words_on_top_of_a_letterheads_picture_are_the_pages_own(monkeypatch, no_reader):
    grey = picture_pdf([Image.new("L", (1700, 2200), 235)])
    rows = [(60, 80 + 20 * i, 10, f"Hour {i} of work   {i}5.00", {}) for i in range(10)]
    page = worker.read(overlay(grey, [rows])).pages[0]
    assert page.source == "text" and len(words.lines(page)) == 10


def test_an_empty_page_is_just_empty(monkeypatch):
    engine(monkeypatch, lambda png: pytest.fail("there is nothing to read"))
    page = worker.read(bare_pdf([[]])).pages[0]
    assert (page.source, page.words, page.ocr) == ("text", [], None)
    page = worker.read(jpeg(Image.new("L", (300, 300), 200))).pages[0]
    assert (page.source, page.words, page.ocr) == ("picture", [], None)


@pytest.mark.parametrize("make", (
    lambda im: ("PNG", im.convert("RGBA"), {}), lambda im: ("PNG", im.convert("I").point(lambda p: p * 256).convert("I;16"), {}), lambda im: ("WEBP", im, {}), lambda im: ("GIF", im, {}),
    lambda im: ("TIFF", im.convert("1"), {}), lambda im: ("JPEG", im.convert("CMYK"), {}), lambda im: ("BMP", im, {}), lambda im: ("MPO", im, {"save_all": True, "append_images": [im]}),
), ids=("see-through", "16 bits", "webp", "gif", "fax", "cmyk", "bmp", "phone with two pictures"))
def test_every_usual_picture_opens(monkeypatch, make):
    engine(monkeypatch, ink)
    kind, im, how = make(paper())
    out = io.BytesIO()
    im.save(out, kind, **how)
    found = worker.read(out.getvalue())
    assert found.count == 1 and abs(found.pages[0].words[0].x0 - 200) < 12
    assert Image.open(io.BytesIO(worker.draw(out.getvalue(), 1, width=300))).size == (300, 233)


def test_a_fax_of_two_pages_has_two(monkeypatch):
    engine(monkeypatch, ink)
    out = io.BytesIO()
    paper().save(out, "TIFF", save_all=True, append_images=[paper(at=(300, 100))])
    found = worker.read(out.getvalue())
    assert found.count == 2 and found.pages[1].words[0].x0 > found.pages[0].words[0].x0 + 50


def test_windows_splits_an_amount_at_its_point(monkeypatch):
    engine(monkeypatch, lambda png: [box("49", 100, 100, 20, 20), box(".", 121, 117, 2, 3), box("13", 125, 100, 20, 20)])
    assert [w.text for w in worker.read(jpeg(paper())).pages[0].words] == ["49.13"]
    row = [Word("TOTAL", 0, 0, 50, 10), Word("49", 100, 0, 110, 10), Word(".", 111, 8, 112, 10), Word("13", 113, 0, 123, 10), Word("24", 200, 0, 210, 10), Word(".50", 211, 0, 225, 10),
           Word("188,", 300, 0, 315, 10), Word("79", 324, 0, 334, 10), Word("2", 400, 0, 405, 10), Word("85.00", 408, 0, 430, 10)]
    assert [w.text for w in words.mend(row)] == ["TOTAL", "49.13", "24.50", "188,79", "2", "85.00"]


@pytest.mark.integration
@pytest.mark.skipif(not ocr_engines.TesseractEngine().available(), reason="no Tesseract here")
def test_tesseract_reads_photos_in_hard_light_and_on_their_side(monkeypatch):
    monkeypatch.setenv("SLOWBOOKS_OCR_ENGINE", "tesseract")
    lines = [{"center": "PINEBROOK GROCER", "size": 34, "bold": True}, ("10/21/2026", "8:40 AM"), ("Oat milk", "25.12"), ("Hand soap", "54.18"), ("SUBTOTAL", "79.30"), ("SALES TAX 8.25%", "6.54"), {"left": "TOTAL", "right": "$85.84", "bold": True}]
    for how in (dict(tilt=6), dict(turn=90, tilt=1), dict(shadow=0.4, dark=0.6)):
        page = worker.read(jpeg(photo(slip(lines), 5, **how))).pages[0]
        assert page.ocr == "tesseract" and all(words.on_page(page, D(v)) for v in ("79.30", "6.54", "85.84")), (how, words.lines(page))


# -- pictures for the person ---------------------------------------------------------------


def test_a_page_is_drawn_as_a_jpeg_of_the_width_asked_for():
    im = Image.open(io.BytesIO(worker.draw(bare_pdf([LINES, LINES]), 2, width=700)))
    assert im.format == "JPEG" and im.size[0] == 700 and abs(im.size[1] - 906) < 3
    assert Image.open(io.BytesIO(worker.draw(jpeg(paper()), 1, width=2000))).size == (900, 700), "never larger than it is"
    red = Image.new("RGB", (400, 300), (200, 20, 20))
    assert Image.open(io.BytesIO(worker.draw(jpeg(red), 1))).getpixel((200, 150))[0] > 180
    for n in (0, 3):
        with pytest.raises(Unreadable):
            worker.draw(bare_pdf([LINES, LINES]), n)


# -- files that are broken, locked or meant to hurt --------------------------------------------


def test_a_locked_pdf_opens_with_its_password():
    out = PdfWriter(clone_from=io.BytesIO(bare_pdf([LINES])))
    out.encrypt("letmein", "owner", algorithm="AES-128")
    data = io.BytesIO()
    out.write(data)
    assert code_of(data.getvalue()) == "password" and code_of(data.getvalue(), password="wrong") == "password"
    assert len(worker.read(data.getvalue(), password="letmein").pages[0].words) == 14
    with pytest.raises(Unreadable, match="locked"):
        worker.draw(data.getvalue(), 1)
    assert Image.open(io.BytesIO(worker.draw(data.getvalue(), 1, password="letmein"))).width == 1400


def test_what_cannot_be_read_says_why():
    good = hostile.good()
    assert code_of(b"") == "empty"
    assert code_of(b"hello, not a pdf" * 20) == "damaged"
    assert code_of(b"PK\x03\x04" + b"\0" * 500) == "damaged"
    assert code_of(jpeg(paper())[:900]) == "damaged"
    assert code_of(b"%PDF-1.7\nnothing more") == "damaged"
    assert code_of(b"\0\0\0\x18ftypheic\0\0\0\0mif1heic" + b"\0" * 200) == "heic"
    assert code_of(hostile.raw([b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[]/Count 0>>"])) in ("empty", "damaged")
    assert words.lines(worker.read(good.replace(b"startxref\n", b"startxref\n9")).pages[0]) == ["Total 42.50 for five good words"], "a lost table is mended"


def test_a_picture_too_large_to_hold_is_refused(monkeypatch):
    head = b"\x89PNG\r\n\x1a\n"

    def part(kind, body):
        import zlib

        return len(body).to_bytes(4, "big") + kind + body + zlib.crc32(kind + body).to_bytes(4, "big")

    for side in (60_000, 13_000):  # the smaller one Pillow itself would only warn about
        wide = side.to_bytes(4, "big")
        assert code_of(head + part(b"IHDR", wide + wide + b"\x08\x02\0\0\0") + part(b"IDAT", hostile.bomb(2)) + part(b"IEND", b"")) == "too_big"


def test_a_page_with_far_too_many_letters_is_refused():
    assert code_of(hostile.many_letters(6_500)) == "too_big"


def many_words(pages=200) -> bytes:
    """136 kB: every page full of letters that each stand alone. The app itself took 1.3 GB for them."""
    text = b"".join(b"1 0 0 1 %d %d Tm (%c) Tj " % (4 + 4 * c, 788 - 4 * r, 97 + (7 * c + r) % 26) for r in range(190) for c in range(148))
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[" + b" ".join(b"%d 0 R" % (5 + i) for i in range(pages)) + b"]/Count %d>>" % pages]
    objects += [hostile.stream(b"/Filter/FlateDecode", zlib.compress(b"BT /F 4 Tf " + text + b"ET")), hostile.FONT]
    return hostile.raw(objects + [b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 3 0 R/Resources<</Font<</F 4 0 R>>>>>>"] * pages)


def test_a_file_with_far_too_many_words_is_refused_by_the_child_and_by_the_app(monkeypatch):
    monkeypatch.setattr(worker, "WORDS", 10**9)  # here only: the child has its own limit still
    assert code_of(many_words()) == "too_big"
    monkeypatch.setattr(worker, "WORDS", 30_000)
    assert code_of(many_words(3)) == "too_big"
    monkeypatch.setattr(worker, "WORDS", 250_000)
    long = "import sys; from app.edition.reading import worker; sys.stdout.write('{\"limited\": true}\\n{\"pages\": 1}\\n'); sys.stdout.write('x' * (worker.LINE + 9)); sys.stdout.flush(); sys.stdin.read()"
    _child(monkeypatch, long)
    assert code_of(hostile.good()) == "too_big", "a line is not taken without end"
    _child(monkeypatch, "print('{\"limited\": true}\\n{\"pages\": 1}\\n{\"page\": {\"n\": 1, \"width\": 9, \"height\": 9, \"source\": \"scan\", \"words\": []}, \"picture\": 99999999999}', flush=True); worker.main()")
    assert code_of(hostile.good()) == "too_big", "nor a picture"


def test_a_long_file_of_ordinary_pages_is_read(no_reader):
    found = worker.read(bare_pdf([[(40, 40 + 14 * i, 9, f"Line {i} of an ordinary page with a few words more   {i}.00", {}) for i in range(50)]] * 200))
    assert len(found.pages) == 200 and sum(len(p.words) for p in found.pages) == 200 * 50 * 12


def test_odd_pages_do_no_harm(no_reader):
    lying = hostile.raw([b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 2000000>>", *hostile.one_page(hostile.TEXT)[2:]])
    loop = hostile.raw([b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[2 0 R 3 0 R]/Count 3>>", *hostile.one_page(hostile.TEXT)[2:]])
    for data in (lying, loop, hostile.good(size=b"0 0 100000 100000"), hostile.good(size=b"0 0 0.01 0.01")):
        try:
            assert len(worker.read(data).pages) <= worker.PAGES
        except Unreadable as e:
            assert e.code in ("damaged", "empty", "slow")


@pytest.mark.parametrize("make", (hostile.gigabyte, hostile.nested))
def test_a_small_file_that_wants_all_the_memory_is_stopped(make):
    start = time.monotonic()
    code = code_of(make())
    assert code == "too_big" if sys.platform.startswith("linux") else code in ("too_big", "slow", "damaged")
    assert time.monotonic() - start < 40
    assert worker.read(hostile.good()).count == 1, "and the next file is read"


def test_the_child_cannot_grow_past_its_limit():
    """What the child itself is allowed, on Linux by its limits, on Windows by its job."""
    code = "from app.edition.reading import worker; ok = worker.limit(); print(ok)\ntry:\n    b = bytearray(1200 << 20); print('grew')\nexcept MemoryError: print('stopped')"
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout.split()
    assert out == (["False", "grew"] if sys.platform == "darwin" else ["True", "stopped"])


def _child(monkeypatch, code):
    """A child of our own making in the reader's place. It may take 3 GB at most, whatever happens here."""
    most = "" if os.name == "nt" else "import resource; resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30)); "
    monkeypatch.setattr(worker, "_command", lambda: [worker._python(), "-c", most + "from app.edition.reading import worker; " + code])


def test_where_the_child_cannot_limit_itself_its_size_is_watched(monkeypatch):
    _child(monkeypatch, "worker.limit = lambda: False; worker.main()")
    monkeypatch.setattr(worker, "MEMORY", 200 << 20)
    assert worker.read(hostile.good()).count == 1, "a harmless file fits"
    with worker._Child({"op": "read", "password": None, "most": 1}, hostile.nested()) as child:
        assert not child.limited
        with pytest.raises(Unreadable) as e:
            while True:
                child.answer()
    assert (e.value.code, child.ended) == ("too_big", "too_big"), "stopped from here, not by itself"


def test_the_size_of_a_child_is_known(monkeypatch):
    _child(monkeypatch, "b = bytearray(b'x') * (300 << 20); worker.main()")
    with worker._Child({"op": "read", "password": None, "most": 1}, hostile.good()) as child:
        assert 300 << 20 < worker.size_of(child.proc) < 700 << 20


@pytest.mark.parametrize("code, sentence", (
    ("import time; time.sleep(60)", "slow"),  # never begins
    ("import sys, time; sys.stdout.write('{\"limited\": true}\\n'); sys.stdout.flush(); time.sleep(60)", "slow"),  # does not take the file
    ("import os; os._exit(7)", "damaged"),
    # its own end has a number of its own: on Windows 1 is the sign that somebody else ended it
    ("worker._work = lambda *a: (_ for _ in ()).throw(OSError(12, 'no memory')); import sys; sys.exit(worker.main())", "too_big"),
    ("worker._work = lambda *a: (_ for _ in ()).throw(OSError(5, 'broken')); import sys; sys.exit(worker.main())", "damaged"),
    ("import sys; worker._main = lambda: [][1]; sys.exit(worker.main())", "too_big"),
    # a shutdown, a service's stop or Ctrl+C ends the reader too, a moment before the app: no word against the file
    ("import os; os._exit(1)" if os.name == "nt" else "import os; os.kill(os.getpid(), 15)", "stopped"),
    ("import os; os._exit(0xC000013A - (1 << 32))" if os.name == "nt" else "import os, signal; signal.signal(2, signal.SIG_DFL); os.kill(os.getpid(), 2)", "stopped"),
))
def test_a_child_that_hangs_or_dies_is_ended_and_told(monkeypatch, code, sentence):
    _child(monkeypatch, code)
    monkeypatch.setattr(worker, "PAGE_SECONDS", 3)
    start = time.monotonic()
    assert code_of(hostile.good() + b"\n" * 3_000_000) == sentence
    assert time.monotonic() - start < 12


def test_all_of_a_file_together_has_a_limit_too(monkeypatch):
    slow = "import json, time; from app.edition.reading import Page; worker.pages = 0\nimport app.edition.reading.pdf as pdf\nold = pdf.Pdf.read\npdf.Pdf.read = lambda self, i: (time.sleep(0.5), old(self, i))[1]\nworker.main()"
    _child(monkeypatch, slow)
    monkeypatch.setattr(worker, "FILE_SECONDS", 3)
    assert code_of(bare_pdf([LINES] * 40)) == "slow"


def test_the_time_the_text_reader_takes_is_not_the_files(monkeypatch):
    ahead = [0]
    real = time.monotonic
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: real() + ahead[0], sleep=time.sleep))

    def read(png):  # a slow one: an hour a page
        ahead[0] += 3600
        time.sleep(0.2)
        return ink(png)

    engine(monkeypatch, read)
    assert len(worker.read(picture_pdf([paper()] * 2, dpi=100)).pages) == 2


def test_a_long_file_says_how_long_it_is(monkeypatch):
    monkeypatch.setattr(worker, "PAGES", 3)
    found = worker.read(bare_pdf([LINES] * 5))
    assert (found.count, len(found.pages)) == (5, 3)


def test_one_broken_page_does_not_hide_the_others(monkeypatch):
    _child(monkeypatch, "import app.edition.reading.pdf as pdf\nold = pdf.Pdf.read\ndef read(self, i):\n    if i == 1: raise RuntimeError\n    return old(self, i)\npdf.Pdf.read = read\nworker.main()")
    pages = worker.read(bare_pdf([LINES] * 3)).pages
    assert [(p.n, p.source, p.ocr, bool(p.words)) for p in pages] == [(1, "text", None, True), (2, "scan", "none", False), (3, "text", None, True)]


def test_on_windows_the_real_python_is_started_and_not_the_starter_of_its_environment(monkeypatch):
    assert worker._command()[0] == (sys.executable if os.name != "nt" else sys._base_executable)
    monkeypatch.setattr(sys, "executable", r"C:\books\venv\Scripts\python.exe")
    monkeypatch.setattr(sys, "_base_executable", r"C:\Python312\python.exe", raising=False)
    monkeypatch.setattr(worker, "os", SimpleNamespace(name="nt", environ={"PATH": "x"}))
    assert worker._command()[0] == r"C:\Python312\python.exe" and worker._environment() == {"PATH": "x", "__PYVENV_LAUNCHER__": r"C:\books\venv\Scripts\python.exe"}
    monkeypatch.setattr(sys, "frozen", True, raising=False)  # the packaged app has no starter
    assert worker._command() == [r"C:\books\venv\Scripts\python.exe", "--_read"] and worker._environment() == {"PATH": "x"}


# -- what the words say, found in the child too --------------------------------------------------


def test_the_facts_come_from_the_child_as_they_would_here():
    from app.edition.paper import payment_details
    from tests.edition.papers_fake import lay

    bill = [lay(["Zeta Supply", "Invoice INV-1", "Date 12/20/2026", "Bill to: Bee Co", "Subtotal   $100.00", "GST   $8.25", "Total due   $108.25", "Routing 021000021   Account 99887766"])]
    found, accounts, details = worker.facts(bill, "Bee Co", "AUD")
    assert found == fields.find(bill, "Bee Co", "AUD") and found.currency == "AUD" and accounts is None
    assert details == payment_details(bill) and "021000021" in details
    page = lay(["Example Valley Bank", "Statement period 10/01/2026 through 10/31/2026", "Account ending 4410", "Opening balance   $100.00", "Date   Description   Amount   Balance",
                "10/02/2026   Deposit   50.00   150.00", "10/05/2026   Coffee   -9.00   141.00", "Closing balance   $141.00"])
    found, accounts, _ = worker.facts([page])
    assert found.kind == "statement" and accounts == statement.read([page]) and len(accounts[0].lines) == 2
    assert worker.facts(bill, statement=True)[1] == statement.read(bill), "when a person says that it is one"


def test_what_a_module_prints_in_the_child_is_no_answer(monkeypatch):
    _child(monkeypatch, "from app.edition.reading import fields; old = fields.find; fields.find = lambda *a: (print('hello'), old(*a))[1]; worker.main()")
    assert worker.facts([Page(1, 9, 9, "text")])[0].kind == "other"


def test_words_made_to_keep_a_finder_busy_are_stopped(monkeypatch):
    _child(monkeypatch, "import time; from app.edition.reading import fields; fields.find = lambda *a: time.sleep(60); worker.main()")
    monkeypatch.setattr(worker, "FACTS_SECONDS", 3)
    start = time.monotonic()
    with pytest.raises(Unreadable) as e:
        worker.facts([Page(1, 9, 9, "text")])
    assert e.value.code == "slow" and time.monotonic() - start < 15


def test_a_line_of_hundreds_of_cells_takes_a_second_and_not_minutes():
    """33 kB of a PDF: 24 lines of 540 times "tax". They took 2 minutes, and nothing else was read meanwhile."""
    page = Page(1, 14400, 14400, "text", words=[Word("tax", 10 + 26.6 * c, 400 + 14 * r, 23 + 26.6 * c, 406 + 14 * r) for r in range(24) for c in range(540)])
    start = time.process_time()
    fields.find([page])
    assert time.process_time() - start < 12


def test_the_child_is_not_told_the_apps_secrets(monkeypatch):
    monkeypatch.setenv("SLOWBOOKS_COMPANY_FILE_KEY", "ab" * 32)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///books.db")
    given = worker._environment()
    assert "PATH" in given and not {"SLOWBOOKS_COMPANY_FILE_KEY", "DATABASE_URL", "SESSION_SECRET_KEY", "SETTINGS_ENCRYPTION_KEY"} & set(given)


def test_the_packaged_app_reads_through_itself(monkeypatch):
    """PraxeumBooks.exe --_read, asked here of the launcher from source: before the window, the server and the arguments."""
    monkeypatch.setattr(worker, "_command", lambda: [sys.executable, str(ROOT / "desktop_launcher.py"), "--_read"])
    assert words.lines(worker.read(hostile.good()).pages[0]) == ["Total 42.50 for five good words"]
    monkeypatch.undo()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker._command() == [sys.executable, "--_read"]
    for spec in ("windows/PraxeumBooks.spec", "macos/PraxeumBooks-mac.spec"):
        assert 'copy_metadata("pypdfium2")' in (ROOT / "packaging" / spec).read_text("utf-8"), "PDFium's licences go along"
    assert "pypdfium2>=" in (ROOT / "requirements.txt").read_text("utf-8")


def test_a_page_survives_being_kept_as_json():
    page = worker.read(bare_pdf([LINES])).pages[0]
    assert Page.of(json.loads(json.dumps(page.plain()))) == page


def test_the_app_itself_never_opens_the_file():
    """Only the child imports the two modules that do."""
    code = "import sys; from app.edition.reading import worker, fields, ocr, words; print([m for m in sys.modules if m.endswith(('reading.pdf', 'reading.pictures')) or 'pdfium' in m])"
    assert subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60).stdout.strip() == "[]"
