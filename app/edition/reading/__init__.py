"""Reading a receipt, a bill or a statement: what is printed on it, and where.

    worker.read(data)      a file to pages of words, in a process of its own
    worker.draw(data, n)   one page as a picture for the person
    worker.facts(pages)    what they say, found in a process of its own too
    fields.find(pages)     vendor, date, amounts of a receipt or bill
    fields.apart(pages)    where one paper ends and the next begins, in a file of several
    words.lines(page)      the page as lines of text

What the parts give each other is here. A file comes from strangers: only the
separate process (pdf.py, pictures.py) ever opens it. Everything after that
works on words, and a word is data, never an order. Words can be made to take
hours as well, so the finders have their clock and their limit from there too.
"""

import dataclasses  # by its full name: this package has a module called fields
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import NamedTuple

SENTENCES = {
    "password": "This PDF is locked with a password. Type the password to open it.",
    "damaged": "This file cannot be opened. It may be damaged, or it is not a PDF or a picture.",
    "too_big": "This file is too big to read safely. Try a smaller scan, or save its pages as separate files.",
    "slow": "Reading this file took too long, so it was stopped. Print it to a new PDF and try that one.",
    "heic": "This is an iPhone picture in the HEIC format, which PraxeumBooks cannot open. Open it in your photo program, save a copy as JPEG, and drop that one. "
    "So that the next ones come as JPEG, choose Settings, Camera, Formats, Most Compatible on the iPhone.",
    "empty": "This file is empty.",
    "stopped": "PraxeumBooks was closed while it read this file. Nothing is wrong with the file.",
}


class Unreadable(ValueError):
    """The file cannot be read. `code` for the program, `sentence` for the person."""

    def __init__(self, code: str):
        self.code = code if code in SENTENCES else "damaged"
        self.sentence = SENTENCES[self.code]
        super().__init__(self.sentence)


class Word(NamedTuple):
    text: str
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class Page:
    """One page. Places count from the top left corner, in the units of width
    and height, on the page as worker.draw(data, n, turned=page.turned) shows
    it. `turned` is in degrees against the clock and may be a fraction: a
    photo is laid straight too, not only upright."""

    n: int
    width: float
    height: float
    source: str  # text: the PDF's own words; scan: a PDF page that is a picture; picture: a photo
    turned: float = 0
    words: list[Word] = field(default_factory=list)
    unseen: dict[str, str] = field(default_factory=dict)  # why nobody can see it: the words
    ocr: str | None = None  # windows, apple, tesseract; none: nothing could read this picture
    across: list[str] = field(default_factory=list)  # what stands slanted over it or is stamped on it: in no line, and without a place
    shown: str | None = None  # the amount a person sees where the file's own words say another total
    cut: tuple | None = None  # left, top, right and bottom, when this is only a piece of the page

    def plain(self) -> dict:
        return {f.name: getattr(self, f.name) for f in dataclasses.fields(self)}

    @classmethod
    def of(cls, plain: dict) -> "Page":
        return cls(**{**plain, "words": [Word(*w) for w in plain["words"]]})


@dataclass
class Reading:
    pages: list[Page]
    count: int  # how many the file has; more than len(pages) when it was too long to read whole


class Value(NamedTuple):
    """Something found on the page: as printed, and what it means (a Decimal, a date, or the text)."""

    printed: str
    value: object
    page: int
    box: tuple[float, float, float, float]


VALUES = ("vendor", "date", "number", "due", "subtotal", "tax", "tip", "total", "account_last4")


@dataclass
class Facts:
    """What a receipt or bill says. None: not found, and never a guess.

    On a credit the amounts are how much is given back, without a minus.
    adds: the printed parts add up to the total; None when there is nothing to
    add, or when something keeps the sum from being a proof."""

    kind: str = "other"  # receipt, bill, credit, statement, other
    vendor: Value | None = None
    date: Value | None = None
    number: Value | None = None
    due: Value | None = None
    currency: str | None = None  # None: no sign and no name of one is printed
    subtotal: Value | None = None
    tax: Value | None = None
    tip: Value | None = None
    total: Value | None = None
    account_last4: Value | None = None
    to: Value | None = None  # whom it is made out to, when that is somebody else
    adds: bool | None = None
    more_than_one: bool = False
    # Of a file that is surely several papers, each of them: a list of
    # [page, its left, top, right and bottom on that page, or None for all of it]
    parts: list = field(default_factory=list)
    against: str = ""  # a line under a receipt's total that changes what was paid: "Card surcharge 3.00"
    # Which of them are certain. Only when there is something to say: "paid"
    # False: a bill that nobody owes any more. "shown" False: the drawn page
    # shows another total than the file stores.
    sure: dict[str, bool] = field(default_factory=dict)

    def plain(self) -> dict:
        """For JSON: amounts and dates as text."""
        out = {f.name: getattr(self, f.name) for f in dataclasses.fields(self)}
        for name in (*VALUES, "to"):
            if (v := out[name]) is not None:
                out[name] = [v.printed, v.value.isoformat() if isinstance(v.value, date) else str(v.value), v.page, list(v.box)]
        return out

    @classmethod
    def of(cls, plain: dict) -> "Facts":
        out = dict(plain)
        for name in (*VALUES, "to"):
            if out.get(name) is not None:
                printed, value, page, box = out[name]
                if name in ("date", "due"):
                    value = date.fromisoformat(value)
                elif name in ("subtotal", "tax", "tip", "total"):
                    value = Decimal(value)
                out[name] = Value(printed, value, page, tuple(box))
        return cls(**out)
