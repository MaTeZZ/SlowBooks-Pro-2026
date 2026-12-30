"""What a person's own words hold: the figures, each with what it is (money, a
quantity, a date, a number of something), the days they name, and which of it
stands together. wishes.py holds a card against it.

Nothing here decides what was meant. A figure this cannot place is only not
found, and the person then looks at the card.
"""

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from app.edition.names import one_of, said_words, words_of

# 1,234.56 or 1234.56, and as other languages write it: 1.234,56 and 1 234,56
# (a plain space only before a decimal comma: "in 2026 120") and 1'234.56
THIN = "\u00a0\u202f\u2009'\u2019"
NUMBER = (
    rf"\d{{1,3}}(?:[{THIN}]\d{{3}})+(?:[.,]\d\d)?(?!\d)|\d{{1,3}}(?: \d{{3}})+,\d\d(?!\d)"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:\.\d{3})*,\d\d(?!\d)|\d+(?:\.\d+)?"
)
_SIGN = {"$": None, "us$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "dollar": None, "dollars": None, "buck": None, "bucks": None, "euro": "EUR", "euros": "EUR", "pound": "GBP", "pounds": "GBP", "pesos": "MXN", "peso": "MXN"}
_CODES = "usd|eur|gbp|cad|aud|chf|mxn|jpy|nzd|sek|nok|dkk|pln|inr|cny|brl"
_TIMES = {"k": 1000, "thousand": 1000, "m": 1_000_000, "million": 1_000_000, "hundred": 100}
_UNIT = r"hours?|hrs?|h|x|pcs?|pieces?|days?|weeks?|months?|nights?|times|minutes?|mins?|lbs?|kg|oz|gal|gallons?|miles?|mi|km|ft|units?|boxes|box|people|persons?"
_AMOUNT = re.compile(
    rf"(?P<before>us\$|[$€£¥]|\b(?:{_CODES})(?![a-z]))?\s?(?P<minus>[-\u2212]\s?(?=[$€£¥\d]))?(?P<cur2>[$€£¥])?"
    rf"(?<![\w.,/])(?P<number>\d+,\d(?!\d)|{NUMBER})(?!\d|/\d|[.,]\d)"
    rf"(?:\s?(?P<times>k|m|thousand|million|hundred)\b)?"
    rf"(?:\s?(?P<after>%|percent\b|[€£$]|(?:us )?dollars?\b|bucks?\b|euros?\b|pounds?\b(?= sterling)|pesos?\b|(?:{_CODES})\b))?"
    rf"(?:\s?(?P<cents>cents?\b|¢))?"
    rf"(?P<unit>\s?(?:{_UNIT})\b)?",
    re.I,
)
_SMALL = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * n for n, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_WORDY = "|".join([*_SMALL, *_TENS, "hundred", "thousand"])
_SPELLED = re.compile(rf"\b(?:{_WORDY})(?:(?:[ -]| and )(?:{_WORDY}))*\b(?P<money>\s(?:dollars?|bucks?)\b)?(?P<half>\sand a half\b)?", re.I)
_HALF = re.compile(r"\b(?:(?P<whole>\d+)\s(?:and a half|1/2)|(?P<one>an? \w+ and a half)|(?P<part>[123])/(?P<of>[248])|half an?|half)\b", re.I)
_DOZEN = re.compile(rf"\b(?P<n>half a|an?|\d+|{'|'.join(w for w in _SMALL if w != 'zero')})\s+dozens?\b(?:\s+of\b)?", re.I)
# "1 hour 30 minutes" is one figure, and so is "a quarter of an hour"
_HOURS = re.compile(r"\b(?P<h>\d+|an?|one|two|three|four|five|six|seven|eight)\s?(?:h|hrs?|hours?)\b\.?\s?(?:and\s+|,\s?)?(?P<m>[1-5]?\d)\s?(?:m|mins?|minutes?)\b|\b(?P<h2>\d+)h(?P<m2>[0-5]\d)\b|\b(?P<q>an?|one|three)\s+quarters?\s+(?:of\s+)?(?:an\s+)?hours?\b|\b(?P<q1>quarter)\s+hours?\b", re.I)
_MINUTES = re.compile(r"(?i)min(?:ute)?s?")
_ONE = re.compile(r"\ban?\b(?!\s+(?:bit|lot|few|couple|bunch|little|good|number|total|rate|discount)\b)", re.I)
# "$150 an hour", "150/h": a price for one, which says nothing of how many
_EACH = re.compile(r"\s*(?:/\s?[a-z]+|per\s+(?:\d+|[a-z]+)|an?\s+(?:hour|hr|h|day|week|month|year|night|piece|unit|head|person|box|bag|jar|lb|pound|kg|mile|foot|page|visit|session|minute|min|dozen|hundred|thousand|pair|set|case|tray|crate|pack|carton|gallon|yard|ton)\b|each\b|apiece\b)", re.I)
_HOURLY = re.compile(r"\bhourly\b|\bper hour\b|\brate\b", re.I)
_PRICE_BEFORE = re.compile(r"(?:\bat|@|\bfor|\bà|\bof|\bis|\bcosts?|\bcame to|\bspent|\bpaid|\bprice|\brate|\btotal(?:s|ed)?|=)\s*(?:only|just|about)?\s*$", re.I)
_NOT_A_THING = frozenset(
    "at for to from on in of by and or with paid pay today yesterday tomorrow cash via using each per was is it he she they as off due not but then "
    "please plus less minus total again last this next the a an that which into out more gross net altogether all we i my our his her their "
    "because so if when who after before till until exactly only just also too now later here there card check cheque each apiece extra flat "
    "january february march april may june july august september october november december jan feb mar apr jun jul aug sep sept oct nov dec "
    "monday tuesday wednesday thursday friday saturday sunday".split()
)

# units of time, weight and the like: an item's own price is for one of them
# only when its name or description says so
MEASURES = frozenset(
    "minute min day week month quarter year night dozen box case pack packet carton crate pallet bag roll bundle set pair lb pound kg kilo gram oz ounce ton gal gallon liter litre quart pint mile km kilometer foot feet ft yard meter metre acre person people head".split()
)
HOUR = frozenset(("hour", "hr", "h"))
MINUTE = frozenset(("minute", "min"))
_MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH = r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
_TH = r"(?:st|nd|rd|th)"
_YEAR = r"(?:,?\s+(?P<year>20\d\d))?(?!\d)"
_WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_HOLIDAY = r"(?:christmas|xmas|x-mas|new year(?:['\u2019]?s)?|thanksgiving|black friday|cyber monday|easter|halloween|independence|labor|memorial|veterans|presidents|columbus|valentine(?:['\u2019]?s)?|mother(?:['\u2019]?s)?|father(?:['\u2019]?s)?|boxing|good friday|hanukkah|holidays?)(?: (?:eve|day|monday|weekend))?"
_DAYS = (
    ("iso", re.compile(r"(?<![\d-])(?P<year>20\d\d)-(?P<m>\d\d?)-(?P<d>\d\d?)(?![\d-])")),
    ("us", re.compile(r"(?<![\d$€£.,/-])(?P<m>\d\d?)/(?P<d>\d\d?)(?:/(?P<year>20\d\d|\d\d))?(?![\d/])(?!\s*(?:hours?|hrs?|h|days?|an? hour|of)\b)", re.I)),
    ("dots", re.compile(r"(?<![\d$€£.,])(?P<d>\d\d?)\.(?P<m>\d\d?)\.(?P<year>20\d\d|\d\d)?(?![\d])")),
    ("named", re.compile(rf"\b{_MONTH}\s+(?:the\s+)?(?P<d>\d\d?){_TH}?(?![\d]|[.,]\d){_YEAR}", re.I)),
    ("named", re.compile(rf"(?<![\d$€£.,/-])(?P<d>\d\d?)(?:{_TH}|\.)?\s+(?:of\s+)?{_MONTH}{_YEAR}", re.I)),
    ("nth", re.compile(rf"(?<![\d$€£.,/-])(?P<d>\d\d?){_TH}\b", re.I)),
    ("ago", re.compile(rf"\b(?P<n>\d\d?|an?|{'|'.join([*_SMALL][1:])})\s+(?P<what>days?|weeks?)\s+ago\b", re.I)),
    ("hence", re.compile(r"\b(?:net|(?:due\s+)?(?:in|within))\s+(?P<n>\d{1,3})(?:\s+(?:days|(?P<weeks>weeks?)))?\b(?!\s*(?:hours?|weeks?|months?|minutes?|[.,]\d))", re.I)),
    ("before", re.compile(r"\bthe day before yesterday\b|\bvorgestern\b", re.I)),
    ("yesterday", re.compile(r"\byesterday(?:'s|\u2019s)?\b|\bgestern\b|\bayer\b|\blast night\b", re.I)),
    ("today", re.compile(r"\btoday(?:'s|\u2019s)?\b|\btonight\b|\bthis (?:morning|afternoon|evening)\b|\bheute\b|\bhoy\b", re.I)),
    ("tomorrow", re.compile(r"\btomorrow\b", re.I)),
    ("weekday", re.compile(rf"\b(?:(?P<which>last|this|next|past)\s+)?(?P<day>{'|'.join(_WEEK)}|mon|tues?|wed|thu(?:rs?)?|fri|(?<=\bon )(?:sat|sun)|(?-i:Sat|Sun))\b\.?", re.I)),
    ("end", re.compile(r"\b(?:the )?(?:end|last day) of (?:the|this) month\b|\bmonth[ -]end\b", re.I)),
    ("vague", re.compile(r"\b(?:last|next|this past|previous|the other) (?:week|weekend|month|year|quarter|day)\b|\ba (?:few|couple(?: of)?) (?:days|weeks) ago\b|\bearlier\b|\brecently\b|\bnext time\b"
        # days that are named, and which one it is has to be looked up
        rf"|\b(?:\w+\s+)?(?:days?|weeks?|months?|years?)\s+ago\b|\b(?:(?:in|during|since|late|early|mid)[ -]|(?:the\s+)?(?:end|beginning|start|middle)\s+of\s+){_MONTH.replace('?P<month>', '?:')}(?!\s+(?!20\d\d\b)\d)(?:\s+20\d\d)?"
        rf"|\b(?:(?:at|on|over|during|this)\s+)?(?:the\s+)?weekend\b|\b(?:on|at|over|before|after|since|until|by|for)\s+(?:the\s+)?{_HOLIDAY}\b|\b{_HOLIDAY}\s+(?:eve|day)\b|\bpayday\b", re.I)),
)
_DUE = re.compile(r"\b(?:due|by|until|till|before|payable|pay(?:able)? (?:by|on))\b[^.;\n]{0,12}$", re.I)
_CLOCK = re.compile(r"(?<![\d$])\d{1,2}:\d\d(?:\s?[ap]\.?m\b\.?)?|(?<![\d$.,])\d{1,2}\s?[ap]\.?m\b\.?", re.I)
_NUMBERED = re.compile(
    r"(?:\b(?P<doc>invoices?|inv|bills?|orders?|checks?|cheques?|chk|receipts?)|\b(?:ref(?:erence)?|p\.?o\.?|ticket|account|acct|ending(?: in| with)?|suite|ste|apt|room|unit|phone|tel|zip|number|num|no|nr|code|route|highway)|#)"
    r"\.?[ \t]*(?:number|num|no\.?|nr\.?|#)?[ \t]*[:#]?[ \t]*(?P<number>\d[\w-]*)(?![.,]\d|\w)",
    re.I,
)
_GLUED = re.compile(r"(?<![\w.,-])(?=[\w-]*\d)(?=[\w-]*[^\W\d_])[^\W_][\w-]*", re.I)
_A_UNIT = re.compile(rf"\d+(?:st|nd|rd|th|k|m|{_UNIT}|{_CODES})|x\d+|(?:{_CODES})\d+", re.I)
_PHONE = re.compile(r"(?<![\w$.,-])\(?\d{2,4}\)?(?:[ -]\d{2,5}){1,3}(?![\w,-]|\.\d)")
_YEARS = re.compile(r"(?<![\w$€£.,-])(?:19|20)\d\d(?![\w.,]\d|\w|\s?(?:dollars?|bucks?|euros?|usd|eur|\$|€))", re.I)
_A_YEAR = re.compile(r"\b(?:in|for|of|since|from|year|q[1-4]|fy)\s*$", re.I)
_CUT = re.compile(r"\n+|;|\.(?=\s|$)|[?!](?=\s|$)|,(?=\s)|(?<=\s)(?:and|plus|then|&|\+)(?=\s)", re.I)


def hence(got: dict) -> int:
    """The days of "net 15" and of "in 2 weeks"."""
    return int(got["n"]) * (7 if got.get("weeks") else 1)


@dataclass
class Figure:
    a: int
    b: int
    kind: str  # money | plain | quantity | percent | number | one | name
    values: frozenset
    text: str
    foreign: str | None = None  # the currency it names, when it names one
    marked: bool = False  # it says itself that it is money
    each: bool = False  # the price of one
    per: str = ""  # of one what: "hour" in "$150 an hour"
    unit: str = ""  # what it counts: "minutes", and what stands behind a quantity
    bare: frozenset = frozenset()  # the number as it stands there, where it means another one: 90 of "90 minutes"


@dataclass
class Day:
    a: int
    b: int
    text: str
    due: bool
    fits: object  # date -> bool
    how: str = ""  # which of _DAYS it is, and what stood there
    got: dict = field(default_factory=dict)


@dataclass
class Piece:
    text: str = ""
    quoted: str = ""  # the same as it was typed, for a sentence that quotes it
    figures: list = field(default_factory=list)
    days: list = field(default_factory=list)
    words: set = field(default_factory=set)
    spans: list = field(default_factory=list)  # where it stands


def _decimal(number: str) -> frozenset:
    plain = re.sub(f"[ {THIN}]", "", number)
    out = set()
    if re.search(r",\d{1,2}$", plain):
        plain = plain.replace(".", "").replace(",", ".")
    try:
        out.add(Decimal(plain.replace(",", "")))
        if re.fullmatch(r"\d{1,3}\.\d{3}", plain):  # "1.713" is 1713 in half of Europe
            out.add(Decimal(plain.replace(".", "")))
    except InvalidOperation:
        pass
    return frozenset(out)


def _in_order(text: str) -> bool:
    """Not "forty two fifty", which is 42.50 and never 92."""
    last = None
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in _TENS and last in ("small", "tens") or w in _SMALL and last == "small":
            return False
        last = "small" if w in _SMALL else "tens" if w in _TENS else None
    return True


def _spelled(text: str) -> Decimal:
    total = part = 0
    for w in re.findall(r"[a-z]+", text.lower()):
        if w in _SMALL or w in _TENS:
            part += _SMALL.get(w, 0) or _TENS.get(w, 0)
        elif w == "hundred":
            part = (part or 1) * 100
        elif w == "thousand":
            total, part = total + (part or 1) * 1000, 0
    return Decimal(total + part)


class Said:
    """One text or several, in the order typed. `names`: the names in the
    books, so that the 84 of 84 Lumber is no amount and Miller and Sons is
    not cut in two. `who`: the words that name somebody ("Enter 42 Shell").
    `home`: the company's own currency."""

    def __init__(self, texts: list, names=(), home: str = "USD", today: date | None = None, who=(), spent: bool = False):
        self.spent = spent
        self.texts = [str(t or "") for t in texts]
        self.today, self.home, self.who = today or date.today(), home, frozenset(who)
        self.whole = "\n".join(self.texts)
        self.words = said_words(self.whole)
        self.figures: list[Figure] = []
        self.days: list[Day] = []
        self._kept_whole: list = []
        self._left = self.whole
        self._names(names)
        self._read()
        self.pieces = self._cut()

    @property
    def left(self) -> str:
        """The words, with \\x01 for each letter that was read as a figure or
        a day."""
        return self._left

    def _take(self, a: int, b: int) -> None:
        self._left = self._left[:a] + "\x01" * (b - a) + self._left[b:]

    def _names(self, names) -> None:
        there = set(words_of(self.whole))
        for name in sorted({n for n in names if n and re.search(r"\d|[&,.+]|\band\b", n, re.I)}, key=len, reverse=True):
            parts = [w for w in words_of(name) if w != "and"]
            if len(parts) < 1 or not set(parts) <= there or parts == [p for p in parts if p.isdigit()]:
                continue
            for m in re.finditer(r"(?<!\w)" + r"[\W_]{1,3}(?:and\s+)?".join(map(re.escape, parts)) + r"(?!\w)", self.whole, re.I):
                self._kept_whole.append(m.span())
                for n in re.finditer(r"\w*\d\w*", m[0]):
                    self._take(m.start() + n.start(), m.start() + n.end())

    # -- reading

    def _read(self) -> None:
        for how, pattern in _DAYS:
            for m in pattern.finditer(self._left):
                if fits := self._fits(how, m):
                    due = how == "hence" or bool(_DUE.search(self.whole[: m.start()]))
                    self.days.append(Day(*m.span(), m[0].strip(), due, lambda x, fits=fits, due=due: fits(x, due), how, m.groupdict()))
                    self._take(*m.span())
        self._hours()
        for m in _CLOCK.finditer(self._left):
            self._take(*m.span())
        for m in _NUMBERED.finditer(self._left):
            follows = re.match(r"\s+([a-z]+)", self._left[m.end() :], re.I)
            if m["doc"] and len(m["number"]) < 3 and m["number"].isdigit() and (follows is None or follows[1].lower() not in _NOT_A_THING):
                if follows:
                    continue  # "invoice 3 hours"
            self._number(m.start("number"), m.end("number"))
        for m in _GLUED.finditer(self._left):
            if not _A_UNIT.fullmatch(m[0]):
                self._number(*m.span())
        for m in _PHONE.finditer(self._left):
            if len(re.sub(r"\D", "", m[0])) > 6:
                self._number(*m.span())
        for m in _YEARS.finditer(self._left):
            if _A_YEAR.search(self.whole[: m.start()]) or re.search(rf"{_MONTH}\s*$", self.whole[: m.start()], re.I):
                self._take(*m.span())
        self._halves()
        for m in _AMOUNT.finditer(self._left):
            self._amount(m)
        for m in _SPELLED.finditer(self._left):
            if m["half"]:
                value = _spelled(m[0].lower().replace("and a half", "")) + Decimal("0.5")
            else:
                value = _spelled(m[0])
            self._add(*m.span(), "money" if m["money"] else self._thing_or_plain(m.end(), m.start()), {value} if _in_order(m[0]) else (), marked=bool(m["money"]))
        for m in re.finditer(r"\bx(\d+)\b", self._left, re.I):
            self._add(*m.span(), "quantity", {Decimal(m[1])})
        for m in _ONE.finditer(self._left):
            self._add(*m.span(), "one", {Decimal(1)})
        for f in self.figures:
            self._counts(f)
        self.figures.sort(key=lambda f: f.a)
        self.priced_each = any(f.each for f in self.figures) or bool(_HOURLY.search(self.whole))

    def _add(self, a, b, kind, values, **more) -> None:
        self.figures.append(Figure(a, b, kind, frozenset(values), self.whole[a:b].strip(), **more))
        self._take(a, b)

    def _number(self, a, b) -> None:
        text = self.whole[a:b]
        self._add(a, b, "number", _decimal(text) if text.isdigit() else ())

    def _halves(self) -> None:
        for m in _HALF.finditer(self._left):
            part = Decimal(m["part"]) / Decimal(m["of"]) if m["part"] else Decimal("0.5")
            value = Decimal(m["whole"]) + part if m["whole"] else Decimal("1.5") if m["one"] else part
            self._add(*m.span(), "quantity", {value})

    def _hours(self) -> None:
        for m in _DOZEN.finditer(self._left):
            n = m["n"].lower()
            if n in ("a", "an") and re.search(r"\d\s*$", self.whole[: m.start()]):
                continue  # "$30 a dozen": a price
            n = Decimal("0.5") if n.startswith("half") else Decimal(n) if n.isdigit() else Decimal(_SMALL.get(n, 1))
            self._add(*m.span(), "quantity", {12 * n}, unit="dozen", bare=frozenset({n}))
        for m in _HOURS.finditer(self._left):
            if m["q"] or m["q1"]:
                value = Decimal("0.75" if (m["q"] or "").lower() == "three" else "0.25")
            else:
                h = (m["h"] or m["h2"]).lower()
                value = Decimal(h if h.isdigit() else _SMALL.get(h, 1)) + Decimal(m["m"] or m["m2"]) / 60
            self._add(*m.span(), "quantity", {value}, unit="hours")

    def _counts(self, f) -> None:
        """What a quantity is of. Minutes are sixtieths of an hour: nothing
        is priced by the minute."""
        if f.kind != "quantity" or f.unit:
            return
        inside = re.search(r"(?<=[\d\s])([^\W\d_]+)\s*$", f.text) if f.text[:1].isdigit() else None
        after = re.match(r"\s?([^\W\d_]+)", self.whole[f.b :])
        f.unit = (inside or after)[1].lower() if inside or after else ""
        if not inside:  # "9 full days"
            for word in re.findall(r"[^\W\d_]+", re.match(r"(?:[ -]?[^\W\d_]+){0,3}", self.whole[f.b :])[0]):
                if word.lower() in _NOT_A_THING:
                    break
                if one_of(word) in MEASURES | HOUR:
                    f.unit = word.lower()
                    break
        if _MINUTES.fullmatch(f.unit):
            f.bare, f.values = f.values, frozenset(v / 60 for v in f.values)

    def _amount(self, m) -> None:
        a, b = m.start(), m.end()
        if self._left[m.start("number")] == "\x01":
            return  # the 100 of "$20 per 100"
        lead = len(m[0]) - len(m[0].lstrip())
        a += lead
        values = _decimal(m["number"])
        sign = (m["before"] or m["cur2"] or "").lower()
        after = (m["after"] or "").lower()
        marked = bool(sign or after and after not in ("%", "percent") or m["cents"])
        foreign = None
        if marked and not m["cents"]:
            code = _SIGN.get(sign or after.removeprefix("us "), (sign or after).upper())
            foreign = code if code and code != self.home else "USD" if after.startswith("us ") and self.home != "USD" else None
        if m["times"] and (marked or m["times"].lower() not in ("m",)):
            values = frozenset(v * _TIMES[m["times"].lower()] for v in values)
        if m["cents"]:
            values = frozenset(v / 100 for v in values)
        if after in ("%", "percent"):
            self._add(a, b, "percent", values)
            return
        if m["unit"] and not marked:
            each = bool(_PRICE_BEFORE.search(self.whole[:a])) and m["unit"].strip().lower() in ("h", "hr")
            self._add(a, b, "money" if each else "quantity", values, each=each)
            return
        if m["unit"]:  # "$150 hour"
            b = m.start("unit")
        each = _EACH.match(self._left[b:])
        two_places = bool(re.search(r"[.,]\d\d$", m["number"]))
        per = re.sub(r"(?i)^\s*(?:/|per\b|an?\b)?\s*", "", each[0]).lower() if each else ""
        if marked or two_places and not self._thing(b) or "," in m["number"] and not two_places:
            self._add(a, b, "money", values, foreign=foreign, marked=True, each=bool(each), per=per)
        elif self.spent and two_places and not each and not self._measured(b):  # "Home Depot 187.34 lumber"
            self._add(a, b, "money", values)
        elif each or _PRICE_BEFORE.search(self.whole[:a]) and not self._thing(b):
            self._add(a, b, "money", values, each=bool(each), per=per)
        else:
            self._add(a, b, self._thing_or_plain(b, a), values)
        if each:
            self._take(b, b + each.end())  # its "an" is not one of something

    def _thing(self, b: int) -> bool:
        """Whether a thing follows, of which the figure is then the number."""
        m = re.match(r"[ \t]+([^\W\d_]+)", self._left[b:])
        return bool(m) and m[1].lower() not in _NOT_A_THING and not self.who.intersection(words_of(m[1]))

    def _measured(self, b: int) -> bool:
        m = re.match(r"[ \t]+([^\W\d_]+)", self.whole[b:])
        return bool(m) and one_of(m[1]) in MEASURES

    def _thing_or_plain(self, b: int, a: int) -> str:
        return "quantity" if self._thing(b) or re.match(r"\s*x\b", self._left[b:], re.I) else "plain"

    # -- days

    def _fits(self, how: str, m):
        now, got = self.today, m.groupdict()
        if how in ("iso", "us", "dots", "named"):
            month = _MONTHS[got["month"][:3].lower()] if got.get("month") else int(got["m"])
            d = int(got["d"])
            if how == "us" and month > 12 >= d:
                month, d = d, month
            if not (1 <= month <= 12 and 1 <= d <= 31):
                return None
            year = got.get("year")
            if year:
                whole = int(year) + (2000 if len(year) == 2 else 0)
                return lambda x, _due: (x.year, x.month, x.day) == (whole, month, d)
            return lambda x, due: (x.month, x.day) == (month, d) and -300 <= (x - now).days <= (300 if due else 65)
        if how == "nth":
            d = int(got["d"])
            return (lambda x, _due: x.day == d and abs((x - now).days) <= 31) if 1 <= d <= 31 else None
        if how == "ago":
            n = got["n"].lower()
            n = int(n) if n.isdigit() else _SMALL.get(n, 1)
            on = now - timedelta(days=n * (7 if got["what"].lower().startswith("w") else 1))
            return lambda x, _due: x == on
        if how == "hence":
            return lambda x, _due, n=hence(got): x == now + timedelta(days=n)
        near = {"before": -2, "yesterday": -1, "today": 0, "tomorrow": 1}
        if how in near:
            return lambda x, _due: x == now + timedelta(days=near[how])
        if how == "weekday":
            at = next(n for n, w in enumerate(_WEEK) if w.startswith(got["day"][:3].lower()))
            back = (now.weekday() - at) % 7
            last, which = now - timedelta(days=back), (got["which"] or "").lower()
            if which in ("last", "past") and back == 0:
                last -= timedelta(days=7)
            coming = {last + timedelta(days=7)} | ({last} if back == 0 else set())
            past = {last} | ({now - timedelta(days=7)} if back == 0 else set())
            return lambda x, due: x in (coming if due or which == "next" else past)
        if how == "end":
            ends = {now.replace(day=monthrange(now.year, now.month)[1]), now.replace(day=1) - timedelta(days=1)}
            return lambda x, _due: x in ends
        return lambda _x, _due: False  # "last month": some day, and nobody said which

    # -- what stands together

    def _cut(self) -> list[Piece]:
        spans, cuts, a = [], [], 0
        for m in _CUT.finditer(self.whole):
            inside = any(s < m.end() and m.start() < e for s, e in self._kept_whole)
            # ", $9 each" is the price of what stands before it
            inside = inside or any(f.each and f.a >= m.end() and not self.whole[m.end() : f.a].strip() for f in self.figures)
            inside = inside or any(f.a < m.end() and m.start() < f.b for f in [*self.figures, *self.days])
            if inside:
                continue
            strong = 1 if m[0] == "," else 2 if m[0][0].isalpha() or m[0] in "&+" else 3
            if self.whole[a : m.start()].strip():
                spans.append((a, m.start()))
                cuts.append(strong)
            elif cuts:  # ", and" is one cut
                cuts[-1] = max(cuts[-1], strong)
            a = m.end()
        if self.whole[a:].strip():
            spans.append((a, len(self.whole)))
        counted = [f for f in self.figures if f.kind in ("money", "plain", "quantity", "percent")]
        holds = [any(s <= f.a < e for f in counted) for s, e in spans]
        parts = {n: [spans[n]] for n, there in enumerate(holds) if there}
        for n, span in enumerate(spans):
            if holds[n]:
                continue
            s, e = self._text_at(span[0])
            if s and not any(s <= f.a < e for f in counted):
                continue  # an answer without a figure ("Miller Supply") belongs to no piece more than to another
            # what has no figure goes with the nearer one; as near to both, with both
            before = next((k for k in range(n - 1, -1, -1) if holds[k]), None)
            after = next((k for k in range(n + 1, len(spans)) if holds[k]), None)
            far = {k: max(cuts[min(k, n) : max(k, n)]) for k in (before, after) if k is not None}
            for k, strong in far.items():
                if strong == min(far.values()):
                    parts[k].append(span)
        out, beside = [], {(a[1], b[0]) for a, b in zip(spans, spans[1:])}
        for mine in parts.values():
            piece, end = Piece(), None
            for s, e in sorted(mine):
                # what it was cut at is part of it again: "Miller & Sons"
                between = self.whole[end:s] if end is not None and (end, s) in beside else " "
                piece.quoted += between + self.whole[s:e] if piece.text else self.whole[s:e]
                piece.spans.append((s, e))
                piece.text += self.whole[s:e] + "\n"
                end = e
                piece.figures += [f for f in self.figures if s <= f.a < e]
                piece.days += [d for d in self.days if s <= d.a < e]
            piece.words = said_words(piece.text)
            out.append(piece)
        return out

    def _text_at(self, at: int) -> tuple:
        a = 0
        for t in self.texts:
            if a <= at <= a + len(t):
                return a, a + len(t)
            a += len(t) + 1
        return a, a

