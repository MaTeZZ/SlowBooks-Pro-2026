"""A page as the picture an AI is given: small enough, cut when it is long, and
with the bank and tax numbers we can find painted over.

It starts from the picture app.edition.reading draws, never from a person's
file. Pillow only, and without the parts that draw text and shapes: the Mac
build leaves them out."""

import base64
import difflib
import io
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


def secret(lines: list) -> list:
    """The words that are bank or tax numbers, as masking tells them. `lines`
    are reading.words.rows(page)."""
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


def cover(im: Image.Image, words: list, wide: float, high: float) -> Image.Image:
    """These words painted over; `wide` and `high` are the page's size in the
    words' own measure."""
    im = im.copy()
    across, down = im.width / (wide or im.width), im.height / (high or im.height)
    for w in words:
        im.paste("black", (int(w.x0 * across) - 2, int(w.y0 * down) - 2, int(w.x1 * across) + 3, int(w.y1 * down) + 3))
    return im
