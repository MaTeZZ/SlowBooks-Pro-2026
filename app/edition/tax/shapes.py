"""What a form of the Tax season page is made of.

A line is "exact" (the books say it, or a formula that ties out), "proposal"
(our best figure, the person confirms it), "ask" (only the person knows; no
value) or "blank" (leave it empty; the note says why).
"""

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

STATES = ("exact", "proposal", "ask", "blank")
LEVELS = ("ok", "warn", "stop")

# A kind of question: payments, each with a place to say who got it.
PAYMENTS = "payments"

# The value of a box to tick.
TICK = "X"

CENT = Decimal("0.01")


def money(value) -> Decimal:
    """`value` as an amount with two decimals, half a cent up."""
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class Line:
    line: str  # "5a.1": line 5a, column 1
    label: str  # the form's own words
    value: Decimal | str | None
    state: str
    note: str | None = None
    key: str | None = None  # the question that fills this line
    about: str | None = None  # and who it is about: "company", "quarter:4", ...
    part: str = ""  # the heading it stands under: "Schedule A", "Form 2 of 2"

    def __post_init__(self):
        if self.state not in STATES:
            raise ValueError(f"no such state: {self.state}")
        if self.state in ("ask", "blank") and self.value is not None:
            raise ValueError(f"line {self.line} is {self.state} and has a value")
        if self.state in ("exact", "proposal") and self.value is None:
            raise ValueError(f"line {self.line} is {self.state} and has no value")


@dataclass
class Form:
    form: str  # "941"
    year: int
    period: str | None  # "Q4"
    title: str
    edition: str
    lines: list[Line] = field(default_factory=list)
    checks: list[tuple[str, str]] = field(default_factory=list)  # (level, text)
    # (line, what the app's own print says, why it is not the same)
    differs: list[tuple[str, Decimal | str | None, str]] = field(default_factory=list)
    # Form 941: (pay day, tax of that day) for Schedule B
    days: list[tuple[date, Decimal]] = field(default_factory=list)

    def get(self, line: str, part: str | None = None) -> Line | None:
        for row in self.lines:
            if row.line == line and (part is None or row.part == part):
                return row
        return None

    def value(self, line: str, part: str | None = None):
        row = self.get(line, part)
        return row.value if row else None

    def plain(self) -> dict:
        return plain(asdict(self))


@dataclass
class Question:
    key: str
    about: str  # "company", "employee:ID", "vendor:ID", "quarter:N", "state:CA"
    text: str
    help: str
    kind: str  # "yesno", "choice", "money", "text", "many", PAYMENTS
    choices: list[tuple[str, str]] = field(default_factory=list)
    suggested: str | list | None = None
    value: str | list | None = None
    needed_for: list[str] = field(default_factory=list)
    # The accountant cannot find it out from the books: asked of the owner
    # also when an accountant files.
    owner: bool = False
    # The accountant who files may know it: such a question can be left to him,
    # and whether it was.
    accountant: bool = False
    left: bool = False
    items: list[dict] = field(default_factory=list)  # of PAYMENTS
    # Not for the page. The answer is kept for each of these: (key, [what it is
    # about, one by one]). And what is kept beside it, to tell when it is old.
    covers: tuple | None = None
    beside: dict | None = None

    def plain(self) -> dict:
        return plain({k: v for k, v in asdict(self).items() if k not in ("covers", "beside")})


def plain(value):
    """`value` as JSON has it: amounts as text with two decimals, days as
    2026-12-31, tuples as lists."""
    if isinstance(value, Decimal):
        return str(money(value))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value
