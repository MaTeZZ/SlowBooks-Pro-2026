"""The lines of a bank or card statement, from words with places, and the sums
that say whether they were read right.

    read(pages)                       one Account for each account in the file
    from_ai(pages)                    the same from what an AI copied off the pages
    settle(account, card)             its amounts as the books want them
    prove(account, last4, card)       [(level, code, sentence)]

Pure: nothing of the app, no file, no database. The reader gives one reading
and never makes a number up: every amount is a word on the page. Whether the
reading is right is for prove() to say, by the statement's own sums. What no
sum proves is a day and the words of a line, so a person sees each line beside
its place on the page.
"""

import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from app.edition.reading import words as printed

MOST_PAGES, MOST_LINES, MOST_WORDS = 60, 2000, 120_000
ZERO = Decimal(0)


TOO_LONG = f"This statement is too long to read in one piece: at most {MOST_PAGES} pages and {MOST_LINES:,} lines. Ask your bank for one file a month."
COMMA_CENTS = "This statement writes amounts as 1.234,56. PraxeumBooks cannot read that yet. Your bank may offer the same month as a CSV file."


class NotRead(ValueError):
    """`sentence` is for the person."""

    def __init__(self, sentence: str):
        self.sentence = sentence
        super().__init__(sentence)


@dataclass
class Line:
    n: int  # from 1, oldest first
    page: int
    y: float  # the middle of the line, in the page's own units
    date: date | None
    payee: str  # the first printed line of its words
    words: str  # all of them
    amount: Decimal  # money into the account above zero, money out below; on a card a purchase is below
    balance: Decimal | None  # as printed
    check_no: str | None = None
    pending: bool = False
    # an amount or a day somebody else read (an AI) and nothing confirms
    doubt: str = ""
    # what settle() works from: the amount as printed, "in" or "out" when its
    # column or section says so, and whether it had a sign of its own
    printed: Decimal = ZERO
    side: str = ""
    signed: bool = False


@dataclass
class Account:
    last4: str | None = None
    card: bool | None = None  # None: the statement does not say
    start: date | None = None
    end: date | None = None
    opening: Decimal | None = None  # as printed: what a card owes is above zero
    closing: Decimal | None = None
    lines: list[Line] = field(default_factory=list)
    totals: list = field(default_factory=list)  # [in | out | check, amount, count or None, the words]
    daily: list = field(default_factory=list)  # [day, balance]
    odd: list = field(default_factory=list)  # [page, amount] in the table that belong to no line
    said: list = field(default_factory=list)  # [level, code, sentence] about the file itself
    clear: bool = True  # the sums fit one way of reading the signs, not two
    # {"opening" or "closing": "cr" or "dr"} as printed beside it. Whether that
    # is owed or held is known with the kind of account, so settle() says it
    marks: dict = field(default_factory=dict)

    def plain(self) -> dict:
        """For JSON: amounts and days as text."""
        return _plain(asdict(self))

    @classmethod
    def of(cls, plain: dict) -> "Account":
        money = lambda v: None if v is None else Decimal(v)  # noqa: E731
        day_ = lambda v: None if v is None else date.fromisoformat(v)  # noqa: E731
        lines = [Line(**{**ln, "date": day_(ln["date"]), "amount": money(ln["amount"]), "balance": money(ln["balance"]), "printed": money(ln["printed"])}) for ln in plain["lines"]]
        return cls(**{
            **plain, "lines": lines, "start": day_(plain["start"]), "end": day_(plain["end"]),
            "opening": money(plain["opening"]), "closing": money(plain["closing"]),
            "totals": [[k, money(a), n, w] for k, a, n, w in plain["totals"]], "daily": [[day_(d), money(b)] for d, b in plain["daily"]],
        })  # fmt: skip


def _plain(value):
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value) if isinstance(value, (Decimal, date)) else value


# -- what a word is ------------------------------------------------------------

_MINUS = "-\u2212"
_AMOUNT = re.compile(rf"(?P<a>[{_MINUS}+(]?)\$?(?P<b>[{_MINUS}]?)(?P<n>\d{{1,3}}(?:,\d{{3}})+|\d{{1,12}})?\.(?P<c>\d\d)(?P<z>\)?(?:[{_MINUS}]|CR|DR|cr|dr)?)")
_COMMA_CENTS = re.compile(r"[-(]?\d{1,3}(?:\.\d{3})*,\d\d[-)]?")  # 1.234,56
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}\.?"
_DATES = [
    re.compile(rx, re.I)
    for rx in (
        r"(?P<y>20\d\d)-(?P<m>\d\d)-(?P<d>\d\d)",
        r"(?P<m>\d{1,2})[/-](?P<d>\d{1,2})[/-](?P<y>20\d\d|\d\d)",
        r"(?P<m>\d{1,2})/(?P<d>\d{1,2})",
        _MON + r" (?P<d>\d{1,2}),? (?P<y>20\d\d)",
        r"(?P<d>\d{1,2}) " + _MON + r",? (?P<y>20\d\d)",
        _MON + r" (?P<d>\d{1,2})",
        r"(?P<d>\d{1,2}) " + _MON,
        r"(?P<d>\d{1,2})-" + _MON + r"(?:-(?P<y>20\d\d|\d\d))?",
    )
]


def amount(text: str):
    """(value, whether it had a sign, "cr" | "dr" | "") or None. "CR" is money
    in for the account's holder."""
    m = _AMOUNT.fullmatch(text) if len(text) < 30 else None
    if not m or (m["a"] == "(") != m["z"].startswith(")"):
        return None
    if len(re.sub(r"\D", "", text)) > 14:
        return None  # no amount a book has room for
    value, end = Decimal(f"{(m['n'] or '0').replace(',', '')}.{m['c']}"), m["z"].lower()
    minus = m["a"] in (*_MINUS, "(") or bool(m["b"]) or end.endswith(tuple(_MINUS))
    return (-value if minus else value), (minus or m["a"] == "+"), end[-2:] if end[-2:] in ("cr", "dr") else ""


def day(text: str):
    """(year or None, month, day) or None."""
    text = text.strip(" .,;|'")  # a speck on a scan is read as one of these
    for rx in _DATES if len(text) < 25 else ():
        if m := rx.fullmatch(text):
            g = m.groupdict()
            month, year = MONTHS[g["mon"][:3].lower()] if g.get("mon") else int(g["m"]), g.get("y") and int(g["y"])
            year = year + 2000 if year is not None and year < 100 else year
            try:
                date(year or 2024, month, int(g["d"]))
            except ValueError:
                return None
            return year, month, int(g["d"])
    return None


# -- the words banks use -------------------------------------------------------

_ROLES = [  # a column's heading, in the order they are tried
    ("balance", r"(account |running |daily |ending |ledger )?balance"),
    ("out", r"withdrawals?( amount)?|debits?( amount)?|money out|paid out|payments out|subtractions|charges|withdrawals?/debits?"),
    ("in", r"deposits?( amount)?|credits?( amount)?|money in|paid in|payments in|additions|deposits?/credits?"),
    ("amount", r"(transaction )?amount( \(usd\))?|\$ amount|usd"),
    ("post", r"post(ing|ed)?( date)?|date posted|value date"),
    ("date", r"(trans(action)?\.? |effective |activity )?date|day|trans\.?"),
    ("check", r"(check|cheque|chk)( (no|number|#)\.?)?|check/ref.*|no\.|number"),
    ("text", r"(transaction )?(description|details|particulars|activity|narrative)|merchant.*|payee.*|transactions?|description.*"),
]
_SECTIONS = [  # what the lines under a heading are
    ("skip", r"(daily|ending daily|end of day)( ledger| ending| account)? balances?|daily balance summary|balance (history|summary)|account summary|interest charge calculation|fee summary|.*year[- ]to[- ]date.*|important .*"),
    ("pending", r"pending( transactions?)?.*|.*not yet posted.*|authori[sz]ations.*"),
    ("in", r"(electronic |other |mobile )*(deposits?|credits?|additions)(( and| &|,|/) ?(other )?(credits?|additions|deposits?|interest))*"),
    ("in", r"payments?(( and| &|,|/) ?(other )?(credits?|returns|adjustments))+|(returns|refunds|credits).*"),
    ("check", r"checks?( paid| cleared)?(( and| &) .*)?|cheques( paid)?"),
    ("out", r"(electronic |other |atm |card |atm (and|&) debit card )*(withdrawals?|debits?|subtractions|payments|purchases|transfers out)(( and| &|,|/) ?(other )?(debits?|withdrawals?|subtractions|payments|purchases|adjustments))*"),
    ("out", r"(service )?(fees?|charges?)(( and| &) .*)?|fees? charged|interest( charged?s?| charge)?|cash advances?|purchases.*"),
]
_ROLES = [(role, re.compile(rx, re.I)) for role, rx in _ROLES]
_SECTIONS = [(kind, re.compile(rx, re.I)) for kind, rx in _SECTIONS]
_OPEN = re.compile(r"(beginning|opening|previous|start(ing)?|prior) (statement |account |ledger )?balance|balance (brought|carried) forward from.*|last statement balance", re.I)
_CLOSE = re.compile(r"(ending|closing|new|end|current statement) (statement |account |ledger )?balance", re.I)
_FORWARD = re.compile(r"balance (brought|carried) forward|carried forward|brought forward", re.I)
_TOTAL = re.compile(r"(?:page )?(?:sub)?total ?(?:for )?(.*)|(.*) (?:sub)?total", re.I)
_CONTINUED = re.compile(r"[ -\u2013(]{0,4}(continued|cont'?d?\.?)\)?$", re.I)
_COUNT = re.compile(r"\((\d{1,4})\)")
_CARD = re.compile(r"credit limit|minimum payment|available credit|credit card statement|payment due date", re.I)
_BANK = re.compile(r"\bchecking\b|\bsavings\b|checks paid|deposits (and|&) (other )?(credits|additions)|\boverdraft", re.I)
_DAY = r"(20\d\d-\d\d-\d\d|\d{1,2}[/-]\d{1,2}(?:[/-](?:20)?\d\d)?|[A-Z][a-z]{2,8}\.? \d{1,2}(?:,? 20\d\d)?|\d{1,2} [A-Z][a-z]{2,8}(?: 20\d\d)?)"
_PERIOD = re.compile(_DAY + r" ?(?:-|\u2013|\u2014|to|through|thru|until) ?" + _DAY, re.I)
_ENDS_ON = re.compile(r"(?<!next )(?<!next statement )(?:statement (?:closing |end )?date|closing date|statement ending|ending balance (?:on|as of)|new balance as of):? " + _DAY, re.I)
_ACCOUNT_NO = re.compile(r"(?:(?<!daily )ending(?: in| with)?|account(?: (?:number|no\.?|#))?:?|card(?: number)?:?) ?([\dXx*\u2022.][\dXx*\u2022. -]{3,40})", re.I)


def _kind(label: str) -> str | None:
    return next((kind for kind, rx in _SECTIONS if rx.fullmatch(label)), None)


def _role(text: str) -> str | None:
    text = text.strip(" :")
    return next((role for role, rx in _ROLES if rx.fullmatch(text)), None) if len(text) < 60 else None


def last4(text: str) -> str | None:
    m = _ACCOUNT_NO.search(text)
    digits = re.sub(r"\D", "", m[1]) if m else ""
    return digits[-4:] if len(digits) >= 4 else None


def _period(text: str):
    """(first day, last day) of the statement; what is not printed is None."""
    ends, found = [date(*b) for m in _ENDS_ON.finditer(text) if (b := day(m[1].replace(".", ""))) and b[0]], []
    for m in _PERIOD.finditer(text):
        a, b = day(m[1].replace(".", "")), day(m[2].replace(".", ""))
        if not a or not b or not b[0]:
            continue
        try:
            end = date(*b)
            start = date(a[0] or end.year, *a[1:])
            if not a[0] and start > end:  # December 12 through January 11, 2026
                start = start.replace(year=end.year - 1)
        except ValueError:
            continue
        if start <= end and (end - start).days <= 400:
            line = text[text.rfind("\n", 0, m.start()) + 1 : m.start()]
            found.append((end not in ends, not re.search(r"period|closing|statement", line, re.I), (end - start).days > 100, len(found), start, end))
    # an offer or a year's points can be printed above the statement's own days
    if found and not (ends and min(found)[0] and min(found)[1]):
        return min(found)[-2:]
    return None, ends[0] if ends else None


NO_DAY = (None, 0, 0)  # a day is printed, and could not be read


def _in_year(d, end: date | None) -> date | None:
    """The day a "12/30" is: the one in the period, or the nearest before it (a
    card's purchase can be older than the statement)."""
    year, month, dd = d
    if year or d == NO_DAY:
        return date(year, month, dd) if year else None
    for y in (end.year, end.year - 1) if end else ():
        try:
            one = date(y, month, dd)
        except ValueError:
            continue
        if one <= end + timedelta(days=5):
            return one
    return None


# -- words to rows -------------------------------------------------------------


@dataclass
class _Cell:
    text: str
    x0: float
    x1: float
    amount: tuple | None = None
    day: tuple | None = None
    words: list = field(default_factory=list)  # (text, x0, x1)


@dataclass
class _Row:
    page: int
    y: float
    h: float  # about the size of the letters
    cells: list
    unit: float = 1  # from here to the page's own units
    scan: bool = False

    @property
    def x0(self) -> float:
        return self.cells[0].x0 if self.cells else 0

    @property
    def text(self) -> str:
        return " ".join(c.text for c in self.cells)


def _rows(page) -> list[_Row]:
    """Distances below are in points on a letter page, so a photo's are
    brought to that size first."""
    if not page.words:
        return []
    k = 612 / max(min(page.width, page.height), 1)
    size = min(max(median(w.y1 - w.y0 for w in page.words) * k / 0.85, 5), 20)
    if page.source != "text":
        # A text reader's boxes are as high as the letters in them: the middle of
        # "12/15" lies lower than that of the words beside it, and it is no line of its own.
        lines = [[((w.y0 + w.y1) / 2 * k, (w.x0 * k, w.x1 * k, w.text)) for w in line.words] for line in printed.rows(page)]
        return [_Row(page.n, min(y for y, _ in line), size, _cells([(text, x0, x1) for _, (x0, x1, text) in line], size), 1 / k, True) for line in lines]
    at = sorted(((w.y0 + w.y1) / 2 * k, w.x0 * k, w.x1 * k, w.text) for w in page.words)
    out, row, top = [], [], 0.0
    for y, x0, x1, text in at:
        if row and y - top > 0.4 * size:
            out.append((top, row))
            row = []
        top = y if not row else top
        row.append((text, x0, x1))
    out.append((top, row))
    return [_Row(page.n, y, size, _cells(sorted(ws, key=lambda w: w[1]), size), 1 / k, page.source != "text") for y, ws in out]


def _cells(ws: list, h: float) -> list[_Cell]:
    """Each amount and each day by itself, the other words joined where they
    stand together."""
    cells, i = [], 0
    while i < len(ws):
        text, x0, x1 = ws[i]
        j = i + 1
        # "$ 1,234.56", "- 12.00", "( 12.00 )", "12.00 CR": one amount in parts
        if text in ("$", *_MINUS, "-$", "(", "($", "USD") and j < len(ws) and ws[j][1] - x1 < 60 and amount(ws[j][0].rstrip(")")):
            text, x1, j = text.replace("USD", "") + ws[j][0], ws[j][2], j + 1
        if j < len(ws) and ws[j][0].lower() in ("cr", "dr", *_MINUS, ")") and ws[j][1] - x1 < 8 and amount(text + ws[j][0]):
            text, x1, j = text + ws[j][0], ws[j][2], j + 1
        if found := amount(text):
            cells.append(_Cell(text, x0, x1, amount=found))
            i = j
            continue
        for n in (3, 2, 1):  # "Sep 2, 2026", "02 Sep", "09/02"
            part = ws[i : i + n]
            said = " ".join(p[0] for p in part).replace("/ ", "/")  # some files place every letter alone
            if len(part) == n and all(b[1] - a[2] < 0.8 * h for a, b in zip(part, part[1:])) and (found := day(said)):
                cells.append(_Cell(said, x0, part[-1][2], day=found))
                i += n
                break
        else:
            text, x0, x1 = ws[i]
            last = cells[-1] if cells else None
            if last and not last.amount and not last.day and x0 - last.x1 < 0.9 * h:
                last.text, last.x1 = f"{last.text} {text}", x1
                last.words.append(ws[i])
            else:
                cells.append(_Cell(text, x0, x1, words=[ws[i]]))
            i += 1
    return cells


# -- columns -------------------------------------------------------------------

_MONEY = ("in", "out", "amount", "balance")


def _headings(row: _Row) -> dict:
    """{role: (x0, x1)} when this row heads a table."""
    found: dict = {}
    if any(c.amount or c.day for c in row.cells):
        return found
    for c in row.cells:
        if role := _role(c.text):
            found.setdefault(role, (c.x0, c.x1))
            continue
        i = 0  # "Withdrawals Deposits": headings set close together
        while i < len(c.words):
            for n in (4, 3, 2, 1):
                part = c.words[i : i + n]
                if len(part) == n and (role := _role(" ".join(w[0] for w in part))):
                    found.setdefault(role, (part[0][1], part[-1][2]))
                    i += n
                    break
            else:
                i += 1
    return found


def _is_table(heads: dict) -> bool:
    return bool({"amount", "in", "out", "balance"} & set(heads) and {"date", "post", "text", "check"} & set(heads))


def _guess(rows: list[_Row]) -> dict:
    """A table without headings: rows that begin with a day and end with
    amounts, in one, two or three columns. The sums say afterwards whether
    this was right."""
    ends = sorted(c.x1 for r in rows if r.cells and r.cells[0].day and r.cells[-1].amount for c in r.cells if c.amount)
    places: list = []
    for x in ends:
        if places and x - places[-1][-1] < 6:
            places[-1].append(x)
        else:
            places.append([x])
    places = [sum(p) / len(p) for p in places if len(p) >= max(2, len(ends) // 20)]
    names = {1: ("amount",), 2: ("amount", "balance"), 3: ("out", "in", "balance")}.get(len(places), ())
    return {name: (x - 30, x) for name, x in zip(names, places)}


def _under(cell: _Cell, cols: dict) -> str | None:
    """The money column an amount stands in: under its heading's right edge or
    its middle. None for a number among the words ("VALUE 25.00 EUR")."""
    best, far = None, 30.0
    for role in _MONEY:
        if role in cols:
            x0, x1 = cols[role]
            off = min(abs(cell.x1 - x1), abs((cell.x0 + cell.x1) / 2 - (x0 + x1) / 2))
            if off <= far:
                best, far = role, off
    return best


# -- the reading ---------------------------------------------------------------


def read(pages) -> list[Account]:
    if len(pages) > MOST_PAGES or sum(len(p.words) for p in pages) > MOST_WORDS:
        raise NotRead(TOO_LONG)
    rows = [r for p in pages for r in _rows(p)]
    whole = "\n".join(r.text for r in rows)
    card = {(True, False): True, (False, True): False}.get((bool(_CARD.search(whole)), bool(_BANK.search(whole))))
    reader = _Reader(rows, _period(whole), card)
    for r in rows:
        reader.take(r)
    said = _about(pages)
    words = whole.split()
    if sum(bool(_COMMA_CENTS.fullmatch(w)) for w in words) > 2 and not any(amount(w) for w in words):
        raise NotRead(COMMA_CENTS)
    scans = {p.n for p in pages if p.source != "text"}
    return [_finished(replace(a, card=card, said=said), scans) for a in reader.accounts if a.lines or a.opening is not None or a.closing is not None]


def _finished(a: Account, scans: set) -> Account:
    """`scans`: the pages read from a picture, where a day can be wrong
    without a word. Days follow each other, so one that does not is asked about."""
    if len(a.lines) > MOST_LINES:
        raise NotRead(TOO_LONG)
    if _newest_first(a.lines):
        a.lines.reverse()  # the balances follow from the last line up
    for n, ln in enumerate(a.lines, 1):
        ln.n = n
    for before, ln, after in zip(a.lines, a.lines[1:], a.lines[2:]):
        if ln.page in scans and before.date and ln.date and after.date and before.date <= after.date and not before.date <= ln.date <= after.date:
            ln.doubt = ln.doubt or "The day of this line does not fit between the lines beside it. Compare it with the page."
    a = replace(settle(a, bool(a.card)), card=a.card)
    # A second list of some lines (the month's fees and refunds) that comes to
    # nothing: the sums cannot tell that each of them is read twice.
    seen, copies = set(), []
    for ln in [*live(a), None]:
        if ln and (key := (ln.date, ln.amount, ln.words)) in seen:
            copies.append(ln)
            continue
        if any(c.amount for c in copies) and not sum((c.amount for c in copies), ZERO):
            for c in copies:
                c.doubt = c.doubt or "This line stands on the statement twice. Compare it with the page: if the second is only a list of the first, take it out."
        copies = []
        if ln:
            seen.add(key)
    return a


def from_ai(pages) -> list[Account]:
    """What an AI copied off each page (page_ai.StatementPage), as one reading.
    An AI can copy a wrong figure neatly: the sums are asked all the same, and
    a day or an amount that was not found on the page is a person's to check."""
    out: list[Account] = []
    first = lambda a, b: a if a is not None else b  # noqa: E731
    for p in pages:
        value = {k: v.value if (v := getattr(p, k)) is not None else None for k in ("last4", "start", "end", "opening", "closing")}
        if not out or value["last4"] and out[-1].last4 not in (None, value["last4"]):
            out.append(Account())
        a = out[-1]
        for k in ("last4", "start", "end", "opening"):
            setattr(a, k, first(getattr(a, k), value[k]))
        a.card, a.closing = first(a.card, p.card), first(value["closing"], a.closing)
        for k in ("opening", "closing"):
            if (v := getattr(p, k)) is not None and v.value == getattr(a, k) and (m := re.search(r"(cr|dr)\W*$", str(v.printed), re.I)):
                a.marks[k] = m[1].lower()
        for ln in p.lines:
            if ln.amount is None:
                a.odd.append([ln.page, ln.words.printed if ln.words else "a line without an amount"])
                continue
            words = str(ln.words.value) if ln.words else ""
            unsure = [k for k in ("date", "amount") if ln.states.get(k) != "on_page"]
            doubt = f"An AI read this line, and its {' and '.join('day' if k == 'date' else k for k in unsure)} could not be found on the page. Compare it with the page." if unsure else ""
            check = re.match(r"(?:check|chk|cheque) ?#? ?(\d{2,8})\b", words, re.I)
            a.lines.append(Line(0, ln.page, ln.y or 0, ln.date.value if ln.date else None, words, words, ln.amount.value, ln.balance.value if ln.balance else None, check[1] if check else None,
                                doubt=doubt, printed=abs(ln.amount.value), side="in" if ln.amount.value > 0 else "out"))  # fmt: skip
    return [_finished(a, {ln.page for ln in a.lines}) for a in out if a.lines or a.opening is not None or a.closing is not None]


def _about(pages) -> list:
    said = []
    if blank := [p.n for p in pages if not p.words and p.source != "text"]:
        said.append(["look", "pages", f"Page {', '.join(map(str, blank))} could not be read."])
    if any(p.unseen for p in pages):
        said.append(["look", "hidden_text", "This file holds text that cannot be seen on the page. It was left out. Compare the lines with the pages."])
    return said


class _Reader:
    """Row by row, from the first page to the last."""

    def __init__(self, rows, period, card=None):
        self.period, self.card = period, card
        self.accounts = [Account(start=period[0], end=period[1])]
        self.guess = {} if any(_is_table(_headings(r)) for r in rows) else _guess(rows)
        self._new_table()

    def _new_table(self):
        self.cols, self.section, self.table = {}, "", False
        self.last = None  # the line above, while its words may go on
        self.last_x = self.last_y = 0.0
        self.head = None  # the row of the table's headings
        self.under = self.lately_in = ""  # the heading a line stands under, and the one of the last day
        self.lately = None  # the day of the line above: some print it once a day

    def take(self, r: _Row) -> None:
        amounts, dates = [c for c in r.cells if c.amount], [c for c in r.cells if c.day]
        plain = " ".join(c.text for c in r.cells if not c.amount and not c.day)[:200]
        label = _COUNT.sub("", _CONTINUED.sub("", plain)).strip(" :.*")
        label = re.sub(r" (on|as of|at)$", "", label)
        self._which_account(r, amounts, dates)
        if self._balance(r, label, plain, amounts, dates) or self._heading(r, label, amounts, dates):
            return
        if self.guess and dates and amounts and r.cells[0].day and not self.cols:
            self.cols, self.table = self.guess, True
        if self.table and not self._more_words(r):
            self._line(r, label, amounts, dates)

    def _signed(self, found) -> Decimal:
        """A balance beside a line or a day: "12.00 DR" at a bank and "12.00 CR"
        on a card stand below zero."""
        value, _, mark = found
        return -abs(value) if mark == ("cr" if self.card else "dr") else value

    def _is(self, side: str, found) -> None:
        setattr(self.account, side, found[0])
        self.account.marks.pop(side, None)
        if found[2]:
            self.account.marks[side] = found[2]

    @property
    def account(self) -> Account:
        return self.accounts[-1]

    def _which_account(self, r, amounts, dates) -> None:
        found = last4(" ".join("|" if c.day else c.text for c in r.cells)) if not amounts else None
        a = self.account
        if not found or found == a.last4 or (dates and (self.table or a.last4)):
            return
        if self.table and self.last and self.last.page == r.page and r.y - self.last_y < 14 and r.x0 > self.last_x + 5:
            return  # the number in a line's own words
        if a.last4 is None:
            a.last4 = found
        elif a.lines or a.opening is not None:
            self.accounts.append(Account(found, start=self.period[0], end=self.period[1]))
            self._new_table()

    def _balance(self, r, label, plain, amounts, dates) -> bool:
        """Balances, totals and the summary at the top, wherever they stand."""
        if not amounts:
            return False
        a = self.account
        if len(amounts) > 1 and not dates and not self.table:  # "Beginning balance 12.00   Ending balance 34.00"
            for left, right in zip(r.cells, r.cells[1:]):
                if right.amount and _OPEN.fullmatch(left.text.strip(" :")) and a.opening is None:
                    self._is("opening", right.amount)
                elif right.amount and _CLOSE.fullmatch(left.text.strip(" :")):
                    self._is("closing", right.amount)
            return True
        value = amounts[-1].amount[0]
        if _OPEN.fullmatch(label):
            if a.opening is None:
                self._is("opening", amounts[-1].amount)
        elif _CLOSE.fullmatch(label):
            self._is("closing", amounts[-1].amount)
        elif _FORWARD.fullmatch(label):
            pass
        elif not dates and (m := _TOTAL.fullmatch(label)):
            kind = _kind((m[1] or m[2] or "").strip())
            if kind in ("in", "out", "check"):
                a.totals.append([kind, abs(value), None, label])
        elif not dates and not self.table and (kind := _kind(label)):
            count = _COUNT.search(plain)
            if kind in ("in", "out", "check"):
                a.totals.append([kind, abs(value), int(count[1]) if count else None, label])
        else:
            return False
        self.last = None
        return True

    def _heading(self, r, label, amounts, dates) -> bool:
        if amounts or dates:
            return False
        heads = _headings(r)
        if _is_table(heads):
            # a heading in two rows: "Posting ... Account" over "date ... balance"
            two = self.head and self.head.page == r.page and r.y - self.head.y < 1.8 * r.h
            self.cols, self.table, self.head = {**heads, **self.cols} if two else heads, True, r
            if self.last and self.last.page != r.page - 1:  # else its words may go on under the heading
                self.last = None
            return True
        kind = _kind(label) if len(r.cells) <= 2 else None
        if kind:
            self.section, self.last, self.under = kind, None, label.lower()
            self.table = self.table or kind != "skip"
        return bool(kind)

    def _more_words(self, r) -> bool:
        """The words of the line above go on, also over a page. They may hold
        a day and a number of their own."""
        last = self.last
        if not last or r.x0 <= self.last_x + 5 or self._money(r):
            return False
        same_page = last.page == r.page
        if same_page:
            goes_on = 0 < r.y - self.last_y < 1.7 * r.h
        else:
            text = self.cols.get("text")
            goes_on = last.page == r.page - 1 and text and abs(r.x0 - text[0]) < 4 and self.head and self.head.page == r.page and r.y - self.head.y < 2.5 * r.h
        if not goes_on:
            return False
        if len(last.words) < 400:
            last.words = f"{last.words} {r.text}"
        if same_page:
            self.last_y = r.y
        else:
            self.head = _Row(r.page, r.y, r.h, [])  # and on, row by row
        return True

    def _money(self, r) -> list:
        edges = [self.cols[role][1] for role in _MONEY if role in self.cols]
        return [c for c in r.cells if c.amount and any(abs(c.x1 - x) < 8 for x in edges)]

    def _line(self, r, label, amounts, dates) -> None:
        if not amounts or self.section == "skip" and not dates:
            return
        a, before = self.account, self.last
        self.last = None
        if self.section == "skip":  # the balance at the end of each day
            a.daily += [[_in_year(d.day, a.end), self._signed(m.amount)] for d, m in zip(dates, amounts)]
            return
        cells = r.cells
        if not dates and self.lately and self.section != "check" and label and self._money(r):
            # 10/29 with a speck on it is no blank: that line has a day of its own
            blank = not re.match(r"\W*\d{1,2}\W\d", label)
            cells = [_Cell("", r.x0, r.x0, day=self.lately if blank else NO_DAY), *cells]
            other = blank and self.lately_in != self.under
        elif not dates:
            if before is not None:
                a.odd += [[r.page, c.text] for c in amounts]
            return
        if (len(dates) > 1 or self.section == "check") and (groups := _abreast(cells)):
            a.lines += [ln for g in groups if (ln := self._made(g, {}, r))]
            return
        line = self._made(cells, self.cols, r)
        if line is None:
            a.odd += [[r.page, c.text] for c in amounts]
            return
        if not dates and line.date and other and a.end:
            line.date = a.end  # interest under a heading of its own: not the day of the last purchase
            line.doubt = "No day is printed beside this line, so it has the last day of the statement."
        elif not dates and r.scan and line.date:
            line.doubt = "No day could be read beside this line, so it has the day of the line above. Compare it with the page."
        a.lines.append(line)
        self.last, self.last_x, self.last_y = line, r.x0, r.y
        if dates and line.date:
            self.lately, self.lately_in = next(c.day for c in cells if c.day and c.day != NO_DAY), self.under

    def _made(self, cells, cols, r) -> Line | None:
        when = [c for c in cells if c.day]
        words = [c for c in cells if not c.day and not c.amount]
        value = balance = None
        side, signed = {"in": "in", "out": "out", "check": "out"}.get(self.section, ""), False
        for c in cells:
            if not c.amount:
                continue
            role = _under(c, cols) if cols else "amount"
            if role is None:
                words.append(c)
            elif role == "balance":
                balance = self._signed(c.amount)
            elif value is None:
                value, signed, mark = c.amount
                side = role if role in ("in", "out") else {"cr": "in", "dr": "out"}.get(mark, side)
            else:
                return None  # two amounts for one line: not a line as we know them
        if value is None:
            return None
        text = " ".join(c.text for c in sorted(words, key=lambda c: c.x0) if c.text != "$")
        first = min((c.x0 for c in words), default=0)
        text = " ".join(" ".join([text, *(c.text for c in when[1:] if c.x0 > first)]).split())
        number = None
        if self.section == "check" and (m := re.fullmatch(r"#?(\d{2,8})\*?", text)):
            number, text = m[1], f"CHECK {m[1]}"
        elif m := re.match(r"(?:check|chk|cheque) ?#? ?(\d{2,8})\b", text, re.I):
            number = m[1]
        return Line(0, r.page, round(r.y * r.unit, 1), _in_year(when[0].day, self.account.end), text, text, value, balance, number,
                    pending=self.section == "pending", printed=value, side=side, signed=signed)  # fmt: skip


def _abreast(cells) -> list | None:
    """Lines printed side by side, each with one day and one amount."""
    groups, group = [], []
    for c in cells:
        group.append(c)
        if c.amount:
            groups.append(group)
            group = []
    return groups if not group and all(sum(1 for c in g if c.day) == 1 for g in groups) else None


def _newest_first(lines) -> bool:
    days = [ln.date for ln in lines if ln.date and not ln.pending]
    return any(a > b for a, b in zip(days, days[1:])) and not any(a < b for a, b in zip(days, days[1:]))


# -- the sums ------------------------------------------------------------------


def live(account: Account) -> list[Line]:
    """The lines the bank has booked."""
    return [ln for ln in account.lines if not ln.pending]


def settle(account: Account, card: bool) -> Account:
    """The same account with each amount as the books want it: money in above
    zero. The heading says which way. Where it does not, the sums choose, and
    only when one way fits. A card's sums fit the other way round as well, so
    whether it is a card comes from the account a person chose."""
    lines, b = live(account), -1 if card else 1
    if account.marks:  # a card's CR is money held, a bank account's DR is money owed
        below = "cr" if card else "dr"
        account = replace(account, **{side: abs(getattr(account, side)) * (-1 if mark == below else 1) for side, mark in account.marks.items() if getattr(account, side) is not None})

    def one(ln: Line) -> Decimal:
        if not ln.side:
            return ln.printed * b
        if ln.signed and card:
            return ln.printed * b
        return abs(ln.printed) * (1 if ln.side == "in" else -1) if ln.side == "out" or not ln.signed else ln.printed

    ways = [[one(ln) for ln in lines]]
    if card or any(ln.signed and ln.side for ln in lines):
        ways += [[b * ln.printed for ln in lines], [ln.printed for ln in lines]]
    if lines and not any(ln.side or ln.signed for ln in lines) and (moved := _from_balances(account, lines, b)):
        ways.append(moved)
    # No way counts that makes money in of what stands without a sign under
    # "Purchases" or "Withdrawals". Only a bank that prints its money out with
    # a minus has money in there: a fee given back, the interest it paid.
    by_sign = not card and any(ln.signed and ln.side == "out" and ln.printed < 0 for ln in lines)
    against = lambda w: not by_sign and any(ln.side == "out" and not ln.signed and v > 0 for ln, v in zip(lines, w))  # noqa: E731
    fit = [w for w in ways if _adds(account, w, b) and not against(w)]
    fit = [w for w in fit if not _breaks(account, lines, w, b)] or fit
    chosen = fit[0] if fit else ways[0]
    amounts = {ln.n: v for ln, v in zip(lines, chosen)}
    out = [replace(ln, amount=amounts.get(ln.n, one(ln))) for ln in account.lines]
    return replace(account, card=card, lines=out, clear=len({tuple(w) for w in fit}) < 2)


def _from_balances(a, lines, b) -> list | None:
    """No column and no section says in or out, but the balance moves."""
    out, before = [], a.opening
    for ln in lines:
        if ln.balance is None or before is None:
            return None
        out.append(ln.printed if b * (ln.balance - before) > 0 else -ln.printed)
        before = ln.balance
    return out


def _adds(a, amounts, b) -> bool:
    return a.opening is not None and a.closing is not None and b * a.opening + sum(amounts, ZERO) == b * a.closing


def _breaks(a, lines, amounts, b) -> list[int]:
    """The places where a printed running balance does not follow from the one
    before it. Each is judged by itself."""
    at, out = None if a.opening is None else b * a.opening, []
    for i, (ln, v) in enumerate(zip(lines, amounts)):
        at = None if at is None else at + v
        if ln.balance is not None:
            if at is not None and at != b * ln.balance:
                out.append(i)
            at = b * ln.balance
    return out


def missing_before(account: Account, value: Decimal) -> int | None:
    """Where a line of this amount was lost: the number of the line whose
    printed balance is off by just that much."""
    b, before = -1 if account.card else 1, account.opening
    lines = live(account)
    for i in _breaks(account, lines, [ln.amount for ln in lines], b):
        at = before
        for ln in lines[: i + 1]:
            at = ln.balance if ln.balance is not None and ln is not lines[i] else None if at is None else at + b * ln.amount
        if at is not None and b * (lines[i].balance - at) == value:
            return lines[i].n
    return None


def prove(account: Account, last4: str | None, card: bool) -> list[tuple[str, str, str]]:
    """What the statement's own figures say of this reading, for the account a
    person chose. stop: nothing may be entered. look: a person looks."""
    said = [tuple(s) for s in account.said]

    def say(level, code, text):
        said.append((level, code, text))

    a = account if account.card is card else settle(account, card)
    b, lines = -1 if card else 1, live(a)
    amounts = [ln.amount for ln in lines]
    if account.card is not None and account.card is not card:
        say(*wrong_kind(account.card))
    if last4 and a.last4 and last4 != a.last4:
        say("stop", "account", f"This statement is for the account ending in {a.last4}. You chose the one ending in {last4}.")
    elif not a.last4 or not last4:
        say("look", "account", "The account's last four digits could not be compared. Check that this is the right account.")
    else:
        say("ok", "account", f"The account ends in {a.last4}.")
    many = f"{len(lines)} line{'' if len(lines) == 1 else 's'}"
    if a.opening is None or a.closing is None:
        say("look", "no_balances", "The opening or the closing balance was not found, so nothing proves that every line was read. Type them in, or the lines only go to your bank page.")
    elif not _adds(a, amounts, b):
        off = b * a.closing - b * a.opening - sum(amounts, ZERO)
        say("stop", "sum", f"The opening balance and the {many} do not make the closing balance: ${abs(off):,.2f} of money {'in' if off > 0 else 'out'} is missing.")
    else:
        say("ok", "sum", f"The opening balance and the {many} make the closing balance.")
        if not a.clear:
            say("look", "signs", "Money in and money out could be read either way here. Check that each line goes the right way.")
    if a.opening is not None and any(ln.balance is not None for ln in lines):
        bad, printed = _breaks(a, lines, amounts, b), sum(ln.balance is not None for ln in lines)
        if len(bad) == 1:
            say("stop", "running", f"The balance printed at line {lines[bad[0]].n} does not follow from the line before it. A line, or a page, seems to be missing there.")
        elif bad:
            say("stop", "running", f"{len(bad)} of {printed} printed balances do not follow. The first is at line {lines[bad[0]].n}.")
        else:
            say("ok", "running", f"All {printed} balances printed beside the lines follow.")
    if a.daily and a.opening is not None:
        wrong = _wrong_days(a, lines, b)
        if wrong:
            say("stop", "daily", f"{len(wrong)} of {len(a.daily)} daily balances do not follow. The first is of {wrong[0]:%b} {wrong[0].day}.")
        else:
            say("ok", "daily", f"All {len(a.daily)} daily balances follow.")
    for kind, total, count, words in a.totals:
        if verdict := _total_fits(a, lines, kind, total, count, words):
            say(*verdict)
    if not a.end:
        say("look", "period", "The days this statement covers were not found.")
    if out := [ln for ln in lines if ln.date is None or not _in_period(a, ln.date)]:
        say("stop", "dates", f"{len(out)} line{'' if len(out) == 1 else 's'} {'has' if len(out) == 1 else 'have'} no day within the statement's period. The first is line {out[0].n}.")
    if a.odd:
        say("look", "unread", f"{len(a.odd)} amount{'' if len(a.odd) == 1 else 's'} in the table belong{'s' if len(a.odd) == 1 else ''} to no line. The first is {a.odd[0][1]} on page {a.odd[0][0]}.")
    return said


def wrong_kind(card: bool) -> tuple[str, str, str]:
    one, other = ("credit card", "bank account") if card else ("bank account", "credit card")
    return "stop", "kind", f"This is the statement of a {one}, and you chose a {other}."


def _in_period(a: Account, on: date) -> bool:
    if not a.end:
        return True
    # a card prints the day of the purchase, which can be weeks before
    start = a.start or a.end - timedelta(days=45)
    return start - timedelta(days=60 if a.card else 5) <= on <= a.end + timedelta(days=1)


def _wrong_days(a, lines, b) -> list[date]:
    by_day: dict = {}
    for ln in lines:
        if ln.date:
            by_day[ln.date] = by_day.get(ln.date, ZERO) + ln.amount
    out = []
    for on, balance in a.daily:
        if on and b * a.opening + sum((v for d, v in by_day.items() if d <= on), ZERO) != b * balance:
            out.append(on)
    return out


def _total_fits(a, lines, kind, total, count, words) -> tuple | None:
    """A printed total beside the lines it can stand for. Banks count checks
    and interest in or out of "withdrawals" as they like, so any of those will do."""
    interest = "interest" in words.lower()
    if a.card and kind == "out" and not interest and "purchase" not in words.lower():
        return None
    out = [ln for ln in lines if ln.amount < 0]
    sets = {
        "in": [[ln for ln in lines if ln.amount > 0]],
        "check": [[ln for ln in out if ln.check_no]],
        "out": [out, [ln for ln in out if not ln.check_no], [ln for ln in out if "INTEREST" in ln.words.upper()], [ln for ln in out if "INTEREST" not in ln.words.upper()]],
    }[kind]
    sums = {abs(sum((ln.amount for ln in one), ZERO)) for one in sets}
    if total not in sums:
        return "look", "total", f"\"{words}\" is printed as ${total:,.2f}, and the lines read come to ${min(sums, key=lambda s: abs(s - total)):,.2f}."
    if count is not None and count not in {len(one) for one in sets}:
        return "look", "count", f"\"{words}\" counts {count} lines, and {len(sets[0])} were read."
    return "ok", "total", f"\"{words}\", ${total:,.2f}, agrees."
