"""A page as the picture an AI is given: small enough, cut when it is long, and
with the bank, card and tax numbers we can find painted over.

It starts from the picture app.edition.reading draws, never from a person's
file. Pillow only, and without the parts that draw text and shapes: the Mac
build leaves them out."""

import base64
import difflib
import io
import re
from dataclasses import dataclass

from PIL import Image

from app.edition import masking

WIDE, HIGH = 1400, 1820  # US Letter at 165 dpi: 7 point print stays 16 pixels high
PARTS = 4  # a long till receipt is cut, never shrunk until it cannot be read
OVERLAP = 0.08
QUALITY = 80
_BLOCK, _AGAIN = 500, 40  # words looked at together, and how many of them again with the next


@dataclass(frozen=True)
class Picture:
    jpeg: bytes
    width: int
    height: int

    @property
    def b64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")


def prepare(im: Image.Image) -> list:
    """The page as 1 to 4 JPEGs, top to bottom."""
    k = min(1.0, WIDE / im.width)
    if im.height * k <= HIGH * 1.15:  # near enough to one page: shrink, do not cut
        k = min(k, HIGH / im.height)
    step = int(HIGH * (1 - OVERLAP))
    k = min(k, (step * (PARTS - 1) + HIGH) / im.height)
    if k < 1:
        im = im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), Image.Resampling.LANCZOS)
    tops = [0]
    while tops[-1] + HIGH < im.height:
        tops.append(tops[-1] + step)
    return [_jpeg(im.crop((0, t, im.width, min(im.height, t + HIGH)))) for t in tops]


def _jpeg(im: Image.Image) -> Picture:
    """An answer to an assistant goes through masking.hide, and by chance (one
    picture in some thousands) base64 has a run that looks like a bank number.
    The same picture a touch smaller does not."""
    for quality in range(QUALITY, QUALITY - 5, -1):
        out = io.BytesIO()
        im.save(out, "JPEG", quality=quality, optimize=True)  # new bytes: no place and no phone goes along
        made = Picture(out.getvalue(), *im.size)
        if masking.hide(made.b64) == made.b64:
            break
    return made


# A run of digits, a space or a hyphen between them at most. Dates, phone
# numbers, amounts and ZIP+4 are taken out first, so none is a part of one.
_RUN = re.compile(r"(?<![\d.,])\d(?:[ -]?\d){5,18}(?!\d|[.,]\d)")
_PLAIN = re.compile(
    r"(?<!\d)(?:\d{1,2}[/.]\d{1,2}[/.]\d{2}(?:\d\d)?|\d{1,2}-\d{1,2}-(?:19|20)\d\d|(?:19|20)\d\d([-/.])(?:0[1-9]|1[0-2])\1(?:0[1-9]|[12]\d|3[01])"
    r"|(?:\(\d{3}\) ?|\d{3}[-. ])\d{3}[-. ]\d{4}|\d{1,3}(?:,\d{3})+(?:\.\d\d)?|\d+\.\d\d|\d{5}-\d{4})(?!\d)"
)
_ID = r"ssn|itin|f?ein|social security|(?:federal|employer|tax(?:payer)?)(?: tax)? ?(?:id(?:entification)?|no)"
_BANKS = r"routing|rtn|aba|iban|sort code|account|acct|a/c"
# over a column: the name, "number", and nothing after it ("Account summary" is no such head)
_HEAD = re.compile(rf"(?i)\b(?:{_BANKS}|card|{_ID})\b(?:\W*(?:number|num|no|id)\b)*\W*$")
_BESIDE = re.compile(rf"(?i)\b(?:(?P<bank>{_BANKS})|{_ID}|(?P<held>checking|savings))\b(?P<between>\D{{0,40}})")
_BANK = re.compile(r"(?i)\b(?:routing|aba|ach|wire|iban|swift|bic|sort code|bank|direct deposit|order of)\b")
_CARD = re.compile(r"(?i)\b(?:card|visa|master ?card|amex|american express|discover|debit|credit)\b")
_BOXES = re.compile(r"(?<!\d)\d(?:[ -]{1,5}\d(?!\d)){8}(?![ -]{1,5}\d)")  # an SSN with each digit in a box of its own
_MISREAD = str.maketrans("OoQlI|SsB", "000111558")


_WORD = re.compile(r"\W*(?:[A-Z]{3,}|[A-Z]?[a-z]{3,}|\$?\d[\d.,/:%-]*\d)\W*")


def readable(page) -> bool:
    """Whether the page's numbers can be looked for at all. From a photo too
    grainy to read a text reader makes a thousand scraps: of those a third
    look like words, of the worst photo it did read three in five."""
    texts = [w.text for w in page.words]
    return bool(texts) and (page.ocr is None or sum(bool(_WORD.fullmatch(t)) for t in texts) * 2 > len(texts))


def secret(lines: list, statement: bool = False) -> list:
    """The words that are bank, card or tax numbers, as far as they can be
    found. `lines` are reading.words.rows(page). What masking tells by the
    words before a number, and what only the page's own order shows: a number
    under its name, or known by its own check digits."""
    # "000987654321 11/01/2026": masking takes the day for the number's end
    found = {tuple(w) for w in _named(lines) if not re.fullmatch(r"\d\d?/\d\d?/\d+\W*", w.text)}
    texts = [_PLAIN.sub(lambda m: "~" * len(m[0]), re.sub(r"\S+", _figures, line.text)) for line in lines]
    for n, line in enumerate(lines):
        for a, b in _numbers(lines, texts, n, statement):
            found |= {tuple(w) for w, (x, y) in zip(line.words, line.spans) if x < b and y > a}
        for m, a, b in _under(lines, texts, n):
            found |= {tuple(w) for w, (x, y) in zip(lines[m].words, lines[m].spans) if x < b and y > a}
    return [w for line in lines for w in line.words if tuple(w) in found]


def _figures(m) -> str:
    """0009876S4321: a number a text reader got one letter wrong in."""
    return m[0].translate(_MISREAD) if sum(c.isdigit() for c in m[0]) * 2 > len(m[0]) else m[0]


def _numbers(lines, texts, n, statement):
    """In one line: beside its name, a card's, a routing number, a check's foot."""
    text = texts[n]
    runs = list(_RUN.finditer(text))
    near = any(_BANK.search(t) for t in texts[max(0, n - 3) : n + 4])
    if (boxes := _BOXES.search(text)) and re.search(rf"(?i)\b(?:{_ID})\b", "\n".join(texts[max(0, n - 3) : n + 2])):
        yield boxes.span()
    for name in _BESIDE.finditer(text):
        run = next((r for r in runs if r.start() == name.end()), None)
        # six digits beside "account" are a customer's number, unless a bank is spoken of
        if run and not masking._SOMETHING_ELSE.search(name["between"]) and (near or not name["bank"]) and (len(run[0]) > 7 or not name["held"]):
            yield run.span()
    bare = not re.search(r"[A-Za-z]{2}", text)
    for i, run in enumerate(runs):
        digits = re.sub(r"\D", "", run[0])
        # beside a card's name one wrongly read digit must not leave it open
        if len(digits) >= 13 and (_CARD.search(text) or _luhn(digits) and re.fullmatch(r"\d{4}([ -])\d{4}\1\d{4}\1\d{1,7}", run[0])):
            yield run.span()
        if statement and len(digits) >= 8:
            yield run.span()
        # the checksum alone would take one invoice number in ten
        if (len(digits) == 9 or bare and re.match(r"\d{9}\b", run[0])) and _routing(digits[:9]) and (near or bare and (len(digits) > 14 or runs[i + 1 :])):
            if not masking._SOMETHING_ELSE.search(text[max(0, run.start() - 20) : run.start()]):
                yield run.span()
                # and the account's number, which stands right before or behind it
                yield from (r.span() for r in runs[max(0, i - 1) : i + 2] if bare or not re.search(r"\w", text[min(run.end(), r.end()) : max(run.start(), r.start())]))


def _under(lines, texts, n):
    """Under a name that stands over its column, as long as numbers go on."""
    for a, b in lines[n].cells:
        head = texts[n][a:b][-60:]
        if not _HEAD.search(head) or re.search(r"\d{4}", head):
            continue
        left, _, right, _ = lines[n].box(a, b)
        last = n
        for m in range(n + 1, min(n + 13, len(lines))):
            if m > last + 2:
                break
            for c, d in lines[m].cells:
                x0, _, x1, _ = lines[m].box(c, d)
                cell = texts[m][c:d]
                if min(right, x1) - max(left, x0) <= 0 or masking._SOMETHING_ELSE.search(cell):
                    continue
                for run in _RUN.finditer(cell):
                    last = m
                    yield m, c + run.start(), c + run.end()


def _luhn(digits: str) -> bool:
    return len(set(digits)) > 1 and sum(int(c) if i % 2 == 0 else sum(divmod(2 * int(c), 10)) for i, c in enumerate(reversed(digits))) % 10 == 0


def _routing(digits: str) -> bool:
    return len(set(digits)) > 1 and sum(int(c) * k for c, k in zip(digits, (3, 7, 1) * 3)) % 10 == 0


def _named(lines: list) -> list:
    """What masking.hide takes out of the page's running text."""
    flat = [(w, n) for n, line in enumerate(lines) for w in line.words]
    found = []
    # in blocks, because comparing two long lists of the same word takes for
    # ever, and overlapping, because a number can stand on the line after its name
    for start in range(0, len(flat), _BLOCK - _AGAIN):
        block = flat[start : start + _BLOCK]
        text, last = [], None
        for w, n in block:
            text.append(("" if last is None else " " if n == last else "\n") + w.text.strip())
            last = n
        before, after = [w.text.strip() for w, _ in block], masking.hide("".join(text)).split()
        if after == before:
            continue
        for tag, a, b, _, _ in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
            if tag != "equal":
                found += [w for w, _ in block[a:b]]
    return found


def text(lines: list, hidden: list) -> str:
    """The page's words without the ones covered in its picture."""
    gone, out = {tuple(w) for w in hidden}, []
    for line in lines:
        said, last = "", 0
        for w, (a, b) in zip(line.words, line.spans):
            between, last = line.text[last:a], b
            if tuple(w) not in gone:
                said += between + w.text
            elif len(between) > 1 or not said.endswith(masking.HIDDEN):  # four groups of a card are one number
                said += between + masking.HIDDEN
        out.append(said)
    return "\n".join(out)


def cover(im: Image.Image, words: list, wide: float, high: float) -> Image.Image:
    """These words painted over; `wide` and `high` are the page's size in the
    words' own measure."""
    im = im.copy()
    across, down = im.width / (wide or im.width), im.height / (high or im.height)
    for w in words:
        im.paste("black", (int(w.x0 * across) - 2, int(w.y0 * down) - 2, int(w.x1 * across) + 3, int(w.y1 * down) + 3))
    return im
