"""A file from a stranger to pages of words: in a process of its own that may not grow, and only what a person can see."""

import io
import json
import os
import subprocess
import sys
import time
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFilter
from pypdf import PdfWriter

from app.edition import reading
from app.edition.reading import Page, Unreadable, Word, ocr, words, worker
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
    monkeypatch.setattr(worker, "_command", lambda: [sys.executable, "-c", most + "from app.edition.reading import worker; " + code])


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
