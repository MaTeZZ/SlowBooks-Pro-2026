"""A PDF through PDFium: words with their places, and pages as pictures. Only the reader's own process runs this
(worker.py): PDFium is not safe in two threads, and a file of 3 kB can make it take 12 GB.

A PDF can say one thing to a program and show another to a person. So every
word is looked for on the drawn page, and what nobody can see is left out and
told about.
"""

import ctypes
import re
import unicodedata

import pypdfium2 as pdfium
import pypdfium2.raw as c

from app.edition.reading import Page, Unreadable, Word

DPI = 200
SCAN_DPI = 250
SIDE = 4000  # of a drawn page: a page may claim to be 1.4 km wide
LETTERS = 60_000  # a dense statement page has 6,000
INVISIBLE = c.FPDF_TEXTRENDERMODE_INVISIBLE
ODD = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, *range(0x202A, 0x202F), *range(0x2066, 0x206A), *range(0xE0000, 0xE0080)}
MONEY = re.compile(r"\d[\d,. ]*[.,]\d{2}(?!\d)")


class _Word:
    __slots__ = ("text", "x0", "y0", "x1", "y1", "size", "mode", "over")

    def __init__(self, text, x0, y0, x1, y1, size, mode=0, over=True):
        self.text, self.x0, self.y0, self.x1, self.y1 = text, x0, y0, x1, y1
        self.size, self.mode, self.over = size, mode, over


class Pdf:
    def __init__(self, data: bytes, password: str | None = None):
        try:
            self.doc = pdfium.PdfDocument(data, password=password or None)
            # Without this the values typed into a form are neither drawn nor
            # readable. It has to come before the first page is opened.
            self.doc.init_forms()
            self.count = len(self.doc)
        except pdfium.PdfiumError as e:
            raise Unreadable("password" if "password" in str(e).lower() else "damaged") from None

    def _draw(self, page, dpi: int, grey: bool = True):
        scale = min(dpi / 72, SIDE / max(*page.get_size(), 1))
        return page.render(scale=scale, grayscale=grey).to_pil(), scale

    def picture(self, i: int, width: int):
        page = self.doc[i]
        try:
            return self._draw(page, min(400, int(72 * width / max(page.get_width(), 1)) + 1), grey=False)[0].convert("RGB")
        finally:
            page.close()

    def read(self, i: int):
        """(page, picture, points of the picture for one of the page).
        No picture: the words are the PDF's own and stand on the page."""
        page = self.doc[i]
        try:
            w, h = page.get_size()
            out = Page(i + 1, round(w, 1), round(h, 1), "text")
            im, scale = self._draw(page, DPI)
            under = _under_a_scan(page)
            words = _words(page, under) + _typed(self.doc, page)
            scan = under is not None and sum(x.over and x.mode != INVISIBLE for x in words) < 20
            bad = _unseen(words, im, scale, scan)
            out.unseen = worth_telling(bad)
            gone = {id(x) for x, _ in bad}
            clear = str.maketrans(dict.fromkeys(ODD))
            seen = [] if scan else [
                Word(text, *(round(v, 1) for v in (x.x0, x.y0, x.x1, x.y1)))
                for x in words if id(x) not in gone and (text := x.text.translate(clear))
            ]
            low, high = im.getextrema()
            # A few words over a drawn page: letters saved as outlines, or a
            # picture that does not fill the page. An empty page is just empty.
            if scan or len(seen) < 5 and high - low > 24:
                out.source = "scan"
                return (out, *self._draw(page, SCAN_DPI))
            out.words = seen
            return out, None, scale
        finally:
            page.close()


def _shown(page):
    """The six numbers that take a point of the PDF to the page as drawn (turned, cropped), from the top left."""
    w, h = page.get_size()
    x, y, k = ctypes.c_int(), ctypes.c_int(), 1000

    def at(px, py):
        c.FPDF_PageToDevice(page, 0, 0, int(w * k), int(h * k), 0, px, py, x, y)
        return x.value / k, y.value / k

    (ox, oy), (ax, ay), (bx, by) = at(0, 0), at(100, 0), at(0, 100)
    return (ax - ox) / 100, (ay - oy) / 100, (bx - ox) / 100, (by - oy) / 100, ox, oy


def _box(m, left, bottom, right, top):
    xs = (m[0] * left + m[2] * bottom + m[4], m[0] * right + m[2] * top + m[4])
    ys = (m[1] * left + m[3] * bottom + m[5], m[1] * right + m[3] * top + m[5])
    return min(xs), min(ys), max(xs), max(ys)


def _under_a_scan(page) -> set | None:
    """None when no picture fills the page. Else the text drawn before that
    picture: a scanner puts what it read there, or draws it invisible. Words
    on top of a picture are a letterhead's, and count as text."""
    w, h = page.get_size()
    before, under = set(), None
    for o in page.get_objects(filter=[c.FPDF_PAGEOBJ_IMAGE, c.FPDF_PAGEOBJ_TEXT], max_depth=3):
        if o.type == c.FPDF_PAGEOBJ_TEXT:
            before.add(ctypes.addressof(o.raw.contents))
            continue
        left, bottom, right, top = o.get_bounds()
        if (min(right, w) - max(left, 0)) * (min(top, h) - max(bottom, 0)) > 0.6 * w * h:
            under = set(before)
    return under


def _words(page, under: set | None) -> list[_Word]:
    """The page's own text. A word ends at a space, a gap or a new line: some
    programs place every letter alone, or write a page column by column."""
    text = page.get_textpage()
    try:
        n = text.count_chars()
        if n > LETTERS:
            raise Unreadable("too_big")
        shown, m = _shown(page), c.FS_MATRIX()
        left, right, bottom, top = (ctypes.c_double() for _ in range(4))
        out, cur, high, objects = [], None, 0, {}
        for i in range(n):
            u = c.FPDFText_GetUnicode(text, i)
            if 0xD800 <= u < 0xDC00:  # the first half of a letter beyond the first 65,536
                high = u
                continue
            if 0xDC00 <= u < 0xE000:
                u = 0x10000 + ((high - 0xD800) << 10) + (u - 0xDC00) if high else 0
            high = 0
            ch = chr(u) if 0 < u < 0x110000 else ""
            if not ch or ch.isspace() or c.FPDFText_IsGenerated(text, i) == 1:
                if ch != "\x02":  # a word cut at the end of a line goes on
                    cur = None
                continue
            c.FPDFText_GetCharBox(text, i, left, right, bottom, top)
            x0, y0, x1, y1 = _box(shown, left.value, bottom.value, right.value, top.value)
            obj = c.FPDFText_GetTextObject(text, i)
            key = ctypes.addressof(obj.contents) if obj else 0
            if key not in objects:
                objects[key] = c.FPDFTextObj_GetTextRenderMode(obj) if obj else 0
            mode, over = objects[key], not (under and key in under)
            c.FPDFText_GetMatrix(text, i, m)
            size = max(c.FPDFText_GetFontSize(text, i) * (abs(m.b * m.b + m.d * m.d) ** 0.5 or 1), 0.1)
            joins = cur and cur.mode == mode and cur.over == over and abs(y1 - cur.y1) < 0.6 * max(size, 1)
            if joins and -0.5 * size < x0 - cur.x1 < 0.3 * max(size, 1):
                cur.text += ch
                cur.x0, cur.y0, cur.x1, cur.y1 = min(cur.x0, x0), min(cur.y0, y0), max(cur.x1, x1), max(cur.y1, y1)
            else:
                cur = _Word(ch, x0, y0, x1, y1, size, mode, over)
                out.append(cur)
        return out
    finally:
        text.close()


def _typed(doc, page) -> list[_Word]:
    """What a person typed into a form's fields or wrote as a note: it is
    drawn, but it is not in the page's text."""
    out, shown = [], _shown(page)
    form = doc.formenv
    for i in range(min(c.FPDFPage_GetAnnotCount(page), 2000)):
        note = c.FPDFPage_GetAnnot(page, i)
        if not note:
            continue
        try:
            kind = c.FPDFAnnot_GetSubtype(note)
            if kind == c.FPDF_ANNOT_WIDGET and form and c.FPDFAnnot_GetFormFieldType(form, note) in (c.FPDF_FORMFIELD_TEXTFIELD, c.FPDF_FORMFIELD_COMBOBOX):
                said = _said(lambda buf, size: c.FPDFAnnot_GetFormFieldValue(form, note, buf, size))
            elif kind == c.FPDF_ANNOT_FREETEXT:
                said = _said(lambda buf, size: c.FPDFAnnot_GetStringValue(note, b"Contents", buf, size))
            else:
                continue
            r = c.FS_RECTF()
            if not said.strip() or not c.FPDFAnnot_GetRect(note, r):
                continue
            x0, y0, x1, y1 = _box(shown, r.left, r.bottom, r.right, r.top)
            rows = said.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            high = (y1 - y0) / len(rows)
            for k, row in enumerate(rows):
                for word in re.finditer(r"\S+", row):  # its own place in the box is not told: shared out evenly
                    a, b = (x0 + (x1 - x0) * p / len(row) for p in word.span())
                    out.append(_Word(word[0], a, y0 + k * high, b, y0 + (k + 1) * high, high))
        finally:
            c.FPDFPage_CloseAnnot(note)
    return out


def _said(ask) -> str:
    size = min(ask(None, 0), 20_000)
    if size <= 2:
        return ""
    buf = ctypes.create_string_buffer(size)
    ask(ctypes.cast(buf, ctypes.POINTER(c.FPDF_WCHAR)), size)
    return buf.raw.decode("utf-16-le", "replace").split("\0")[0]


def _unseen(words, im, scale, scan) -> list[tuple[_Word, str]]:
    """Words the drawn page does not show, each with why."""
    right, bottom = im.width / scale, im.height / scale
    bad = []
    for w in words:
        if w.x1 < -1 or w.y1 < -1 or w.x0 > right + 1 or w.y0 > bottom + 1:
            bad.append((w, "off the page"))
            continue
        if w.size < 2.5:
            bad.append((w, "too small to read"))
            continue
        if scan:
            continue  # a scanner's words lie under their picture, and are not used
        box = [max(0, int(w.x0 * scale)), max(0, int(w.y0 * scale)), min(im.width, int(w.x1 * scale) + 1), min(im.height, int(w.y1 * scale) + 1)]
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            if any(ch.isalnum() for ch in w.text):
                bad.append((w, "too small to read"))
            continue
        low, high = im.crop(box).getextrema()
        if high - low < 24 or w.mode == INVISIBLE or not w.over:
            bad.append((w, "not visible"))
    whole = " ".join(w.text for w in words)
    # Letters without a shape, and one alphabet's letters inside another's
    # word. The words themselves stay (without the odd letters).
    if odd := "".join(chr(ord(ch) - 0xE0000) if ord(ch) > 0xE0000 else "" for ch in whole if ord(ch) in ODD):
        bad.append((_Word(odd, 0, 0, 0, 0, 0), "letters nobody can see"))
    for text in _mixed(whole):
        bad.append((_Word(text, 0, 0, 0, 0, 0), "look-alike letters"))
    return bad


def _mixed(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[^\W\d_]{4,}", text):
        kinds = {unicodedata.name(ch, "").split(" ")[0] for ch in w}
        if "LATIN" in kinds and kinds & {"CYRILLIC", "GREEK"} and w[0] not in "µμΩ":
            out.append(w)
    return out


def worth_telling(bad) -> dict[str, str]:
    """One pale word is a watermark, and many honest invoices carry a line in
    1 point type. An amount, digits or a sentence nobody can see is worth a word."""
    said = {}
    for w, why in bad:
        said.setdefault(why, []).append(w.text)
    said = {why: " ".join(texts)[:2000] for why, texts in said.items()}
    return {
        why: text for why, text in said.items()
        if why == "look-alike letters" or MONEY.search(text) or len(text.split()) >= 8 or len(re.findall(r"\d", text)) >= 6
        or why == "letters nobody can see" and re.search(r"[A-Za-z]{3}", text)
    }
