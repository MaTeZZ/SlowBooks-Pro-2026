"""A PDF through PDFium: words with their places, and pages as pictures. Only the reader's own process runs this
(worker.py): PDFium is not safe in two threads, and a file of 3 kB can make it take 12 GB.

A PDF can say one thing to a program and show another to a person. So every
word is looked for on the drawn page, and what nobody can see is left out and
told about.
"""

import ctypes
import io
import re
import unicodedata

import pypdfium2 as pdfium
import pypdfium2.raw as c

from app.edition.reading import Page, Unreadable, Word

DPI = 200
SCAN_DPI = 250
SIDE = 4000  # of a drawn page: a page may claim to be 1.4 km wide
LETTERS = 60_000  # a dense statement page has 6,000
SLANT = 0.985  # the cosine of 10 degrees: letters less turned than that are joined to words as they stand
INVISIBLE = c.FPDF_TEXTRENDERMODE_INVISIBLE
ODD = {0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, *range(0x202A, 0x202F), *range(0x2066, 0x206A), *range(0xE0000, 0xE0080)}
MONEY = re.compile(r"\d[\d,. ]*[.,]\d{2}(?!\d)")


class _Word:
    __slots__ = ("text", "x0", "y0", "x1", "y1", "size", "mode", "over", "around", "foot")

    def __init__(self, text, x0, y0, x1, y1, size, mode=0, over=True, around=None, foot=0.0):
        self.text, self.x0, self.y0, self.x1, self.y1 = text, x0, y0, x1, y1
        self.size, self.mode, self.over, self.foot = size, mode, over, foot
        self.around = around  # the field it was typed into: its ink is somewhere in there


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

    def _draw(self, page, dpi: int, grey: bool = True, turned: int = 0):
        scale = min(dpi / 72, SIDE / max(*page.get_size(), 1))
        im = page.render(scale=scale, grayscale=grey).to_pil()
        return im.rotate(turned, expand=True) if turned else im, scale

    def some(self, pages: list[int]) -> bytes:
        """These pages as a PDF of their own, just as they are."""
        out, new = io.BytesIO(), pdfium.PdfDocument.new()
        new.import_pages(self.doc, pages)
        new.save(out)
        return out.getvalue()

    def picture(self, i: int, width: int):
        page = self.doc[i]
        try:
            # by the shorter side: the person may see it turned
            return self._draw(page, min(400, int(72 * width / max(min(page.get_size()), 1)) + 1), grey=False)[0].convert("RGB")
        finally:
            page.close()

    def marks(self, seen: Page) -> list[list[bytes]]:
        """Pictures that may be a stamp: the coloured and the thick ink of a scan, and on a page of text what was laid on it after its words."""
        from app.edition.reading import pictures

        page = self.doc[seen.n - 1]
        try:
            if seen.source == "scan":
                im = self._draw(page, 150, grey=False)[0].convert("RGB")
                return pictures.marks(im.rotate(seen.turned, expand=True, fillcolor="white") if seen.turned % 360 else im)
            boxes, words = [], False
            for o in page.get_objects(filter=[c.FPDF_PAGEOBJ_IMAGE, c.FPDF_PAGEOBJ_TEXT], max_depth=1):
                words = words or o.type == c.FPDF_PAGEOBJ_TEXT
                if words and o.type == c.FPDF_PAGEOBJ_IMAGE:
                    boxes.append(o.get_bounds())
            if not 0 < len(boxes) < 20:
                return []
            im, k = self._draw(page, 150, grey=False)
            m, out = _shown(page), []
            for bounds in boxes:
                x0, y0, x1, y1 = (int(v * k) for v in _box(m, *bounds))
                box = max(0, x0), max(0, y0), min(im.width, x1), min(im.height, y1)
                if box[2] - box[0] > 40 and box[3] - box[1] > 16:
                    piece = im.crop(box).convert("RGB")
                    out.append(pictures.stamped(piece.rotate(seen.turned, expand=True, fillcolor="white") if seen.turned else piece))
            return out[-4:]
        finally:
            page.close()

    def total(self, i: int, box, pages: list[Page]):
        """The line of page i that has the amount in `box`, as a picture; from
        where to where the amount stands in it; and the amount alone, larger."""
        from app.edition.reading import pictures, words

        seen = next(p for p in pages if p.n == i + 1)
        row = next(r for r in words.rows(seen) if box[0] >= r.words[0].x0 and box[2] <= r.words[-1].x1 and r.y0 <= box[1] and box[3] <= r.y1)
        high, page, edge = max(row.y1 - row.y0, 1), self.doc[i], 60
        w, h = page.get_size()
        back = {0: lambda x, y: (x, y), 90: lambda x, y: (w - y, x), 180: lambda x, y: (w - x, h - y), 270: lambda x, y: (y, h - x)}[int(seen.turned)]

        def cut(x0, x1, letters):
            """Only this piece is drawn: a page may claim to be 1.4 km wide."""
            y0, y1, k = max(0, row.y0 - 0.3 * high), min(seen.height, row.y1 + 0.3 * high), letters / high
            (ax, ay), (bx, by) = back(x0, y0), back(x1, y1)
            left, right, top, bottom = min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)
            im = page.render(scale=k, grayscale=True, crop=(left, h - bottom, w - right, top)).to_pil()
            return pictures.on_white(im.rotate(seen.turned, expand=True), edge), [(x - x0) * k + edge for x in (box[0], box[2])]

        try:
            line, (x0, x1) = cut(max(0, row.words[0].x0 - high, box[0] - 40 * high), min(seen.width, box[2] + 0.3 * high), 36)
            return line, (x0 - 10, x1 + 10), cut(max(0, box[0] - 0.3 * high), min(seen.width, box[2] + 0.3 * high), 60)[0]
        finally:
            page.close()

    def read(self, i: int):
        """(page, picture, points of the picture for one of the page).
        No picture: the words are the PDF's own and stand on the page."""
        page = self.doc[i]
        try:
            w, h = page.get_size()
            out = Page(i + 1, round(w, 1), round(h, 1), "text")
            under = _under_a_scan(page)
            turned, words, across = _words(page, under)
            typed, stamps = _typed(self.doc, page, turned)
            words, apart = _with_cents(words + typed)
            im, scale = self._draw(page, DPI, turned=turned)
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
            # The few words stay with it, for when no text reader finds more.
            out.words, out.turned = seen, turned
            if not scan:
                hidden = {id(x) for x, _ in _unseen(across, im, scale, scan)}
                out.across = [text for x in across if id(x) not in hidden and (text := " ".join(x.text.translate(clear).split())[:200])][:50]
                out.shown = apart
            out.across += stamps
            if turned in (90, 270):
                out.width, out.height = out.height, out.width
            if scan or len(seen) < 5 and high - low > 24:
                out.source = "scan"
                return (out, *self._draw(page, SCAN_DPI))
            return out, None, scale
        finally:
            page.close()


def _shown(page, turned: int = 0):
    """The six numbers that take a point of the PDF to the page as drawn (turned, cropped), from the top left.
    `turned`: and then turned so many degrees against the clock."""
    w, h = page.get_size()
    x, y, k = ctypes.c_int(), ctypes.c_int(), 1000

    def at(px, py):
        c.FPDF_PageToDevice(page, 0, 0, int(w * k), int(h * k), 0, px, py, x, y)
        return x.value / k, y.value / k

    def upright(p):
        x, y = p
        return {0: (x, y), 90: (y, w - x), 180: (w - x, h - y), 270: (h - y, x)}[turned]

    (ox, oy), (ax, ay), (bx, by) = map(upright, (at(0, 0), at(100, 0), at(0, 100)))
    return (ax - ox) / 100, (ay - oy) / 100, (bx - ox) / 100, (by - oy) / 100, ox, oy


def _box(m, left, bottom, right, top):
    xs = (m[0] * left + m[2] * bottom + m[4], m[0] * right + m[2] * top + m[4])
    ys = (m[1] * left + m[3] * bottom + m[5], m[1] * right + m[3] * top + m[5])
    return min(xs), min(ys), max(xs), max(ys)


def _way(text, n: int, shown) -> int:
    """How far the page must be turned for most of its letters to stand
    upright: a page can be saved lying on its side, words and all."""
    ways, m = {0: 0, 90: 0, 180: 0, 270: 0}, c.FS_MATRIX()
    for i in range(0, n, max(1, n // 400)):
        if c.FPDFText_GetUnicode(text, i) > 32 and c.FPDFText_GetMatrix(text, i, m):
            right, down = shown[0] * m.a + shown[2] * m.b, shown[1] * m.a + shown[3] * m.b
            ways[(0 if right >= 0 else 180) if abs(right) >= abs(down) else 90 if down > 0 else 270] += 1
    return max(ways, key=ways.get)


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


def _with_cents(words: list[_Word]) -> tuple[list[_Word], str | None]:
    """Raised cents that stand a little further off than _words() joins them: "$1,234   38". Two small raised figures
    right behind a whole amount, and nothing behind them. Still further off nobody can say, and the second answer is
    what a person sees there."""
    out, gone, far = [], set(), None
    small = [w for w in words if re.fullmatch(r"\d\d", w.text)]
    whole = [w for w in words if re.fullmatch(r"[$€£(-]*\d[\d,]*", w.text) and w.foot] if small else []
    for cents in small[:500]:
        near = lambda w: w.size > 1.2 * cents.size and 0.12 * w.size < w.foot - cents.foot < 0.7 * w.size and 0 <= cents.x0 - w.x1 < 2 * w.size  # noqa: E731
        was = next((w for w in whole if w.mode == cents.mode and w.over == cents.over and near(w)), None)
        if was is None or id(was) in gone or any(w is not cents and abs(w.foot - was.foot) < was.size and -1 < w.x0 - cents.x1 < was.size for w in words):
            continue
        if cents.x0 - was.x1 < 0.7 * was.size:
            was.text += "." + cents.text
            was.y0, was.x1 = min(was.y0, cents.y0), cents.x1
            gone.add(id(cents))
        else:
            far = far or f"{was.text} {cents.text}"
    out = [w for w in words if id(w) not in gone]
    return out, far


def _words(page, under: set | None) -> tuple[int, list[_Word], list[_Word]]:
    """How far the page is to be turned, its own text, and what stands slanted or on its side in it (a PAID across the
    page): those are no part of a line. A word ends at a space, a gap or a new line: some programs place every letter
    alone, or write a page column by column."""
    text = page.get_textpage()
    try:
        n = text.count_chars()
        if n > LETTERS:
            raise Unreadable("too_big")
        turned = _way(text, n, _shown(page))
        shown, m = _shown(page, turned), c.FS_MATRIX()
        left, right, bottom, top, foot_x, foot_y = (ctypes.c_double() for _ in range(6))
        whole = c.FS_RECTF()  # a letter with the room its font gives it; the box above holds its ink alone
        out, cur, last, end, high, objects = [], None, None, 0.0, 0, {}
        across, slant, spaced = [], None, False  # slant: the way of the last slanted letter, its foot and size
        host, base, big = None, 0.0, 0.0  # the word behind which small raised figures stand; where its others stand, and their size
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
                    spaced = spaced or c.FPDFText_IsGenerated(text, i) != 1  # PDFium makes up a new line behind every slanted letter
                continue
            c.FPDFText_GetCharBox(text, i, left, right, bottom, top)
            x0, y0, x1, y1 = _box(shown, left.value, bottom.value, right.value, top.value)
            c.FPDFText_GetLooseCharBox(text, i, whole)
            from_, _, to, _ = _box(shown, whole.left, whole.bottom, whole.right, whole.top)
            obj = c.FPDFText_GetTextObject(text, i)
            key = ctypes.addressof(obj.contents) if obj else 0
            if key not in objects:
                objects[key] = c.FPDFTextObj_GetTextRenderMode(obj) if obj else 0
            mode, over = objects[key], not (under and key in under)
            c.FPDFText_GetMatrix(text, i, m)
            size = max(c.FPDFText_GetFontSize(text, i) * (abs(m.b * m.b + m.d * m.d) ** 0.5 or 1), 0.1)
            c.FPDFText_GetCharOrigin(text, i, foot_x, foot_y)  # not its ink: in Georgia a 7 hangs lower than a 1
            at, foot, _, _ = _box(shown, foot_x.value, foot_y.value, foot_x.value, foot_y.value)
            right_, down = shown[0] * m.a + shown[2] * m.b, shown[1] * m.a + shown[3] * m.b
            if (long := (right_ * right_ + down * down) ** 0.5) and (right_ / long < SLANT):
                way, high_ = (right_ / long, down / long), max(c.FPDFText_GetFontSize(text, i) * (m.a * m.a + m.b * m.b) ** 0.5, 0.1)
                if slant:
                    (dx, dy), (ax, ay), _ = slant
                    along, off = (at - ax) * dx + (foot - ay) * dy, abs((at - ax) * dy - (foot - ay) * dx)
                if slant and dx * way[0] + dy * way[1] > 0.99 and off < 0.5 * high_ and -0.1 * high_ < along < 2.2 * high_ and across[-1].mode == mode and across[-1].over == over:
                    w = across[-1]
                    w.text += " " * spaced + ch
                    w.x0, w.y0, w.x1, w.y1 = min(w.x0, x0), min(w.y0, y0), max(w.x1, x1), max(w.y1, y1)
                else:
                    across.append(_Word(ch, x0, y0, x1, y1, high_, mode, over))
                slant, spaced, cur, host = (way, (at, foot), high_), False, None, None
                continue
            # $162 with a small raised 38 behind it is $162.38, never $16,238. One figure alone, or one behind cents, is the mark
            # of a footnote: a word of its own, so that $95.90 stays an amount. PDFium may see a new line there: not `cur`.
            was = out[-1] if out else None
            if (
                was and ch.isdigit() and (host or re.search(r"\d\.?$", was.text)) and was.mode == mode and was.over == over
                and size < 1.05 * big and 0.12 * big < base - foot < 0.7 * big and -0.5 * size < x0 - was.x1 < 0.3 * big
            ):
                if host is None:
                    host = was
                    out.append(cur := _Word(ch, x0, y0, x1, y1, size, mode, over, foot=foot))
                elif len(was.text) == 1 and not re.search(r"[.,]\d\d\.?$", host.text):
                    out.pop()
                    host.text += ("" if host.text[-1] == "." else ".") + was.text + ch
                    host.x0, host.y0, host.x1, host.y1 = min(host.x0, was.x0, x0), min(host.y0, was.y0, y0), max(host.x1, was.x1, x1), max(host.y1, was.y1, y1)
                    cur, host = host, None
                else:
                    was.text += ch
                    was.x0, was.y0, was.x1, was.y1 = min(was.x0, x0), min(was.y0, y0), max(was.x1, x1), max(was.y1, y1)
                    cur = was
                end, last = to, (x0, y0, x1, y1)
                continue
            host, base, big = None, foot, size
            joins = cur and cur.mode == mode and cur.over == over and abs(y1 - cur.y1) < 0.6 * max(size, 1)
            again, last = last == (x0, y0, x1, y1), (x0, y0, x1, y1)  # one shape for several letters, as in "office"
            # Between "71." and "28" a typewriter's letters leave more white than Arial's words do: there the room counts.
            gap, room = x0 - (cur.x1 if cur else 0), from_ - end
            if joins and (again or -0.5 * size < gap < 0.3 * max(size, 1) or 0 < gap < 0.7 * size and abs(room) < 0.1 * size):
                cur.text += ch
                cur.x0, cur.y0, cur.x1, cur.y1 = min(cur.x0, x0), min(cur.y0, y0), max(cur.x1, x1), max(cur.y1, y1)
            else:
                cur = _Word(ch, x0, y0, x1, y1, size, mode, over, foot=foot)
                out.append(cur)
            end = to
        return turned, out, across
    finally:
        text.close()


def _typed(doc, page, turned: int) -> tuple[list[_Word], list[str]]:
    """What a person typed into a form's fields or wrote as a note: it is
    drawn, but it is not in the page's text. And what the stamps say that were put on it."""
    out, stamps, shown = [], [], _shown(page, turned)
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
            elif kind == c.FPDF_ANNOT_STAMP:
                said = [_said(lambda buf, size, key=key: c.FPDFAnnot_GetStringValue(note, key, buf, size)) for key in (b"Contents", b"Name", b"Subj")]
                # its own words, else the name of its kind: "Paid", "SBNotApproved"
                said = next((re.sub(r"(?<=[a-z])(?=[A-Z])|^(?:SB|#|D)+(?=[A-Z])", " ", " ".join(s.split())) for s in said if re.search(r"[^\W\d_]{3}", s)), "")
                if said and not c.FPDFAnnot_GetFlags(note) & c.FPDF_ANNOT_FLAG_HIDDEN:
                    stamps.append(said.strip()[:200])
                continue
            else:
                continue
            r = c.FS_RECTF()
            if not said.strip() or not c.FPDFAnnot_GetRect(note, r):
                continue
            x0, y0, x1, y1 = _box(shown, r.left, r.bottom, r.right, r.top)
            rows = said.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            high = (y1 - y0) / len(rows)
            for k, row in enumerate(rows):
                # where in its box a word stands is not told: from the left, half as wide as high
                wide = min((x1 - x0) / max(len(row), 1), high / 2)
                for word in re.finditer(r"\S+", row):
                    a, b = (x0 + wide * p for p in word.span())
                    out.append(_Word(word[0], a, y0 + k * high, b, y0 + (k + 1) * high, high, around=(x0, y0, x1, y1)))
        finally:
            c.FPDFPage_CloseAnnot(note)
    return out, stamps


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
        x0, y0, x1, y1 = w.around or (w.x0, w.y0, w.x1, w.y1)
        box = [max(0, int(x0 * scale)), max(0, int(y0 * scale)), min(im.width, int(x1 * scale) + 1), min(im.height, int(y1 * scale) + 1)]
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
