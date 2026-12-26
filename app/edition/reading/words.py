"""Words with places to lines, and the amounts that stand on a page."""

import re
from bisect import bisect_left, bisect_right
from decimal import Decimal
from functools import cached_property

from app.edition.reading import Page, Word

SIGNS = r"US\$|CA\$|C\$|[$€£¥]|\b(?:USD|EUR|CAD|GBP|JPY|CHF|AUD)\b"
# the minus of a web page is a sign of its own, or a dash right at the amount: "Plan \u2013 $20.00" and "$5\u2013$10" are none
_MINUS = r"(?:[-\u2212]|(?<!\w)[\u2013\u2014](?=\S))?"
_BEFORE = rf"(?<![\d.,/-])(?P<minus>\(?{_MINUS})\s?(?P<sign>{SIGNS})?\s?(?P<minus2>{_MINUS})"
_AFTER = r"(?![\d%/]|[.,]\d|\s*%)(?P<after>\s?(?:[-\u2212](?!\s?[\d$])|CR\b)|\u2013(?!\S|\s?[\d$])|\))?"
_POINT = re.compile(_BEFORE + r"(?P<number>\d{1,3}(?:,\d{3})+\.\d{2}|\d+\.\d{2}|\d{1,3}(?:,\d{3})+|\d+,\d{2}|\d+)" + _AFTER)  # 22,33 is a point read badly
_COMMA = re.compile(_BEFORE + r"(?P<number>\d{1,3}(?:[. \u00a0\u202f]\d{3})+,\d{2}|\d+,\d{2}|\d{1,3}(?:\.\d{3})+|\d+)" + _AFTER)
# "$162 .38", "$1 62.38", "$ 1 6 2 . 3 8": letters set wide fall apart, and neither a piece nor the rest behind it is an amount
_TORN, _REST = re.compile(r" ?[.,]? ?\d|[⁰¹²³⁴-⁹]"), re.compile(r"[$€£¥] ?\d(?: ?[\d,])* $")
_DECIMALS = {",": re.compile(r"\d,\d{2}(?![\d,])"), ".": re.compile(r"\d\.\d{2}(?!\d)")}


class Line:
    """One printed line. `text` has a word's space inside a cell and three
    between cells, so that a label and its amount far to the right stay one
    line; box(a, b) is the place of a piece of it."""

    def __init__(self, words: list[Word], page: int):
        self.words, self.page = sorted(words, key=lambda w: w.x0), page
        self.y0, self.y1 = min(w.y0 for w in words), max(w.y1 for w in words)
        self.text, self.spans, self.cells = "", [], []
        for before, w in zip([None, *self.words], self.words):
            if before is None or w.x0 - before.x1 > 1.6 * max(self.y1 - self.y0, 1):
                self.text += "   " if before else ""
                self.cells.append([len(self.text), len(self.text)])
            else:
                self.text += " "
            self.spans.append((len(self.text), len(self.text) + len(w.text)))
            self.text += w.text
            self.cells[-1][1] = len(self.text)

    def box(self, a: int, b: int) -> tuple[float, float, float, float]:
        # looked up, not gone through: this is asked for every cell of a line that may have thousands
        inside = self.words[bisect_right(self.spans, a, key=lambda s: s[1]) : bisect_left(self.spans, b, key=lambda s: s[0])] or self.words
        return (min(w.x0 for w in inside), min(w.y0 for w in inside), max(w.x1 for w in inside), max(w.y1 for w in inside))

    @cached_property
    def places(self) -> list[tuple]:
        """(from, to, left, right) of each cell, from the left."""
        return [(a, b, *self.box(a, b)[::2]) for a, b in self.cells]


def rows(page: Page) -> list[Line]:
    """The page's lines from top to bottom."""
    return [Line(ws, page.n) for ws in _rows(page.words)]


def _rows(words: list[Word]) -> list[list[Word]]:
    out = []  # [middle, height, words]
    for w in sorted(words, key=lambda w: w.y0 + w.y1):
        middle, high = (w.y0 + w.y1) / 2, w.y1 - w.y0
        for row in out[-4:]:
            low, tall = sorted((high, row[1]))
            # a full stop on its own sits at the foot of its line, not in the middle
            if abs(row[0] - middle) < (0.55 * tall if w.text in ".," else 0.5 * max(low, 0.6 * tall)):
                row[2].append(w)
                row[0] += (middle - row[0]) / len(row[2])
                row[1] = max(row[1], high)
                break
        else:
            out.append([middle, high, [w]])
    return [r[2] for r in sorted(out, key=lambda r: r[0])]


def lines(page: Page) -> list[str]:
    """The page as text, cells three spaces apart."""
    return [line.text for line in rows(page)]


def mend(words: list[Word]) -> list[Word]:
    """Windows gives the point of 49.13 as a word of its own, or with the
    cents: "49 . 13", "24 .50". Put together again, inside one line only."""
    out = []
    for row in _rows(words):
        row = sorted(row, key=lambda w: w.x0)
        i = 0
        while i < len(row):
            w = row[i]
            for size in (3, 2):
                part = row[i : i + size]
                text = "".join(x.text for x in part)
                # "188, 79": after a comma or a point at the end the cents may stand further off
                gap = 1.2 if re.search(r"\d[.,]$", w.text) and size == 2 else 0.6
                near = all(b.x0 - a.x1 < gap * max(x.y1 - x.y0 for x in part) for a, b in zip(part, part[1:]))
                split = len(part) == size and (part[1].text in ".," if size == 3 else re.match(r"[.,]\d", part[1].text) or re.search(r"\d[.,]$", w.text))
                if split and near and re.fullmatch(r"[$€£(-]*\d[\d,.]*[.,]\d{2}[)-]?", text) and not re.search(r"[.,]\d{2}$", w.text):
                    w = Word(text, w.x0, min(x.y0 for x in part), part[-1].x1, max(x.y1 for x in part))
                    i += size - 1
                    break
            out.append(w)
            i += 1
    return out


class Style:
    """How a document writes its amounts: 1,234.56 or 1.234,56, and whether
    it has cents at all (yen have none)."""

    def __init__(self, texts: list[str]):
        count = {k: sum(len(p.findall(t)) for t in texts) for k, p in _DECIMALS.items()}
        self.comma = count[","] > count["."]
        # "71. 28" has cents as well, torn off: in such a paper a 28 by itself is no amount
        self.whole = not any(count.values()) and not any(re.search(r"\d ?[.,] ?\d ?\d(?! ?\d)", t) for t in texts)

    def money(self, text: str) -> list[tuple[re.Match, Decimal]]:
        """The amounts in a line. A number without cents is one only beside a
        sign of money, or where the whole document has none: 1635 can be 16.35
        with its point lost, or a part's number."""
        out = []
        for m in (_COMMA if self.comma else _POINT).finditer(text):
            number = m["number"]
            cents = re.search(r"[.,]\d{2}$", number)
            if not cents and not m["sign"] and not self.whole or re.match(r"0\d", number):  # "00.50" lost its first digit
                continue
            if not cents and m["sign"] and _TORN.match(text, m.end("number")) or _REST.search(text[max(0, m.start("number") - 20) : m.start("number")]):
                continue
            digits = re.sub(r"\D", "", number)
            if len(digits) > 14:
                continue
            value = Decimal(digits).scaleb(-2 if cents else 0)
            after = (m["after"] or "").strip()
            back = bool(re.search(r"[-\u2212\u2013\u2014]", m["minus"] + m["minus2"])) or after in ("-", "\u2212", "\u2013") or after == ")" and "(" in m["minus"]
            out.append((m, -value if back else value))
        return out


def amounts(page: Page) -> set[Decimal]:
    """Every amount printed on the page, without its minus."""
    texts = lines(page)
    style = Style(texts)
    return {abs(v) for t in texts for _, v in style.money(t)}


def on_page(page: Page, amount: Decimal) -> bool:
    """Does this amount stand on the page, written in any usual way? With or
    without a minus: a credit is printed both ways."""
    return abs(amount) in amounts(page)
