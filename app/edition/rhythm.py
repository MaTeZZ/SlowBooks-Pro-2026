"""What a person's words say of an invoice that comes again and again: how
often, from when, how long, and whether it should go out by itself.

    "Invoice Miller $500 on the 1st of every month for 6 months"
      often  monthly      nth  the 1st      runs  6 months

said.py reads the figures and the days in the same words. Of a recurring
invoice it reads them in what is left without the words found here, or the 6
of "6 months" would be a quantity. As there: what this cannot place is only
not found, and the person then looks at the card.
"""

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta

# what upstream's recurring invoices can do, in the words the person reads
OFTEN = {"daily": "every day", "weekly": "every week", "semimonthly": "twice a month", "monthly": "every month", "quarterly": "every 3 months", "yearly": "every year"}
LAST_DAY = 0  # in place of a day of the month
MOST = 1000  # invoices counted of one schedule

_NUMBERS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())} | {"a": 1, "an": 1, "other": 2, "second": 2, "third": 3, "fourth": 4, "sixth": 6, "eighteen": 18, "twenty four": 24, "twenty-four": 24, "thirty six": 36, "thirty-six": 36}
_N = r"(?:\d{1,3}(?:st|nd|rd|th)?|twenty[ -]four|thirty[ -]six|" + "|".join(w for w in _NUMBERS if len(w) > 2 and " " not in w and "-" not in w) + ")"
_WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_WEEKDAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|mon|tues?|wed|thu(?:rs?)?|fri|sat"
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fifth": 5, "tenth": 10, "fifteenth": 15, "twentieth": 20, "last": LAST_DAY}
_NTH = r"(?:\d\d?(?:st|nd|rd|th)|" + "|".join(_ORDINALS) + ")"
_UNIT = r"(?:day|week|month|quarter|year|fortnight)"
_INVOICES = r"(?:invoices?|bills?|payments?|instal?lments?)"
# (unit, how many of it): what the app has for it
_HAS = {("day", 1): "daily", ("week", 1): "weekly", ("month", 1): "monthly", ("month", 3): "quarterly", ("quarter", 1): "quarterly", ("month", 12): "yearly", ("year", 1): "yearly"}
_ADVERBS = {
    "daily": "daily", "weekly": "weekly", "monthly": "monthly", "quarterly": "quarterly", "yearly": "yearly", "annually": "yearly", "annual": "yearly",
    "semimonthly": "semimonthly", "biweekly": None, "fortnightly": None, "bimonthly": None, "semiannually": None, "semiannual": None, "biannually": None, "biannual": None,
    "semiyearly": None, "halfyearly": None,
}  # fmt: skip
# "monthly" is how often in "$500 monthly for hosting" and "a monthly
# invoice"; in "the monthly retainer" it is a name
_THEN = rf"(?=\s*(?:$|[.,;:!?)\n$€£\d]|(?:recurring\s+|repeating\s+)?{_INVOICES}\b|(?:for|at|from|starting|start|beginning|begin|until|till|through|on|by|and|with|to|of|in|as|please|automatically|now|today|tomorrow)\b))"

_OF_MONTH = r"(?:of\s+|in\s+)?(?P<each>every|each|the|a|per)\s+(?P<gap>other\s+)?months?\b"
_PATTERNS = (
    # what cannot be done comes before what looks like it
    ("odd", re.compile(rf"\b(?:on\s+)?(?:the\s+)?(?:{_NTH}|\d)\s+(?:{_WEEKDAY}|(?:business|working|week)\s?days?)\b\s+{_OF_MONTH}|\b(?:every|each)\s+(?:{_NTH})\s+(?:{_WEEKDAY})\b", re.I)),
    ("nth", re.compile(rf"\b(?:on\s+)?(?:the\s+)?(?P<nth>{_NTH})(?:\s+days?)?(?:\s*(?:and|&|,)\s*(?:on\s+)?(?:the\s+)?(?P<and>{_NTH})(?:\s+day)?)?\s+{_OF_MONTH}", re.I)),
    ("nth", re.compile(rf"\b(?P<each>every|each)\s+(?P<nth>\d\d?(?:st|nd|rd|th))(?:\s+(?:and|&)\s+(?:the\s+)?(?P<and>\d\d?(?:st|nd|rd|th)))?(?:\s+(?:of|in)\s+the\s+month)?\b(?!\s+(?:{_UNIT}|{_WEEKDAY}))", re.I)),
    ("nth", re.compile(r"\b(?:on\s+)?(?:the\s+)?(?P<nth>\d\d?(?:st|nd|rd|th))\s+and\s+(?:the\s+)?(?P<and>\d\d?(?:st|nd|rd|th))\b", re.I)),
    ("nth", re.compile(rf"\bon\s+the\s+(?P<nth>first|fifth|tenth|fifteenth|twentieth|last(?=\s+day))(?:\s+day)?\b(?!\s+(?:of\s+)?(?:{_WEEKDAY}|{_MONTH}))", re.I)),
    ("edge", re.compile(rf"\b(?:at\s+|on\s+|by\s+)?(?:the\s+)?(?P<edge>beginning|start|end|close)\s+{_OF_MONTH}", re.I)),
    ("times", re.compile(rf"\b(?P<n>once|twice|{_N}\s+times|\d+\s?x)\s+(?:a|per|every|each|in\s+a)\s+(?P<unit>{_UNIT})\b", re.I)),
    ("month", re.compile(rf"\b(?:every|each)\s+(?P<month>{_MONTH})(?:\s+(?:the\s+)?(?P<nth>\d\d?)(?:st|nd|rd|th)?\b)?", re.I)),
    ("every", re.compile(rf"\b(?:every|each)\s+(?:single\s+)?(?:(?P<n>{_N})\s+)?(?P<unit>{_UNIT}|{_WEEKDAY})s?\b(?!\s+of\b)", re.I)),
    ("odd", re.compile(r"\b(?:every|each)\s+(?:business|working|week)\s?days?\b|\b(?:every|each)\s+(?:\w+\s+)?(?:hours?|minutes?|fortnights?)\b|\bhalf[ -]yearly\b|\bevery\s+half\s+(?:a\s+)?year\b", re.I)),
    ("again", re.compile(r"\b(?P<unit>day|week|month|quarter|year)\s+(?:to|by|after|on)\s+(?P=unit)\b", re.I)),
    ("adverb", re.compile(r"\b(?P<word>(?:semi|bi)-?\s?(?:weekly|monthly|annual(?:ly)?|yearly)|half-?yearly|daily|weekly|fortnightly|monthly|quarterly|yearly|annual(?:ly)?)\b", re.I)),
    ("weekdays", re.compile(r"\b(?:on\s+)?(?P<unit>(?:mon|tues|wednes|thurs|fri|satur|sun)day)s\b", re.I)),
)
_FOR_ONE = re.compile(r"(?<!\w)(?:/\s?|\bper\s+|(?<!for )(?<!in )(?<!within )(?<!after )(?<!half )\ba\s+)(?P<unit>month|week|year|quarter|mo|wk|yr|qtr)\b\.?(?!\s+(?:ago|from\s+(?:now(?!\s+on)|today)|later|or|early|late))|(?<=\d)/(?P<short>mo|wk|yr|qtr|month|week|year|quarter)\b\.?", re.I)
_LONG = {"mo": "month", "wk": "week", "yr": "year", "qtr": "quarter"}

_NO_END = re.compile(r"\b(?:until|till)\s+(?:further notice|(?:i|we|he|she|they)\s+(?:(?:want|decide|choose|ask|tell|write)\w*\s+(?:you\s+)?to\s+(?:stop|end|cancel)\w*|say|says|tell|tells|cancel\w*|stops?|quits?|objects?|complains?|change\w*|end|turn)\b(?:\s+(?:so|you|it|otherwise|stop|to\s+stop|it\s+off|my\s+mind)\b)*|cancel\w*|stopped)|\b(?:indefinitely|forever|without (?:an? )?end(?: date)?|(?:with )?no end(?: date)?|open[ -]ended)\b", re.I)
_RUNS = (
    ("runs", re.compile(rf"\b(?:for|over|during|across)\s+(?:a\s+total\s+of\s+)?(?:the\s+)?(?:next\s+|first\s+|coming\s+|following\s+|only\s+)?(?P<n>{_N}|an?)\s+(?:more\s+)?(?:(?P<how>daily|weekly|monthly|quarterly|yearly|equal)\s+)?(?P<unit>{_UNIT}s?|times|{_INVOICES})\b", re.I)),
    ("runs", re.compile(rf"\b(?:in(?:to)?\s+|as\s+)?(?P<n>{_N})\s+(?:(?P<how>daily|weekly|monthly|quarterly|yearly|equal)\s+)?(?P<unit>times|{_INVOICES})\b(?!\s+(?:a|an|per|every|each)\b)", re.I)),
    ("runs", re.compile(rf"\b(?P<n>{_N})\s+(?P<unit>months|weeks|years|quarters)\s+(?:long|only|in a row|running)\b", re.I)),
    ("half", re.compile(r"\bfor\s+(?:the\s+(?:next|first)\s+)?half\s+a\s+year\b", re.I)),
    ("year", re.compile(r"\b(?:until|till|through|thru|to|for)\s+(?:the\s+)?(?:end|rest|remainder|last day)\s+of\s+(?:the\s+|this\s+)?(?:year\b|(?P<year>20\d\d))|\b(?:until|till|through|thru)\s+year[ -]?end\b|\bthrough\s+(?P<in>20\d\d)\b|\b(?:until|till)\s+(?P<before>20\d\d)\b", re.I)),
    ("month", re.compile(rf"\b(?P<how>until|till|through|thru|to|ending|ends|last one)\s+(?:in\s+)?(?P<whole>(?:the\s+)?end\s+of\s+)?(?P<month>{_MONTH})(?:\s+(?P<year>20\d\d))?(?!\s+(?:the\s+)?\d)", re.I)),
)
_ALL = re.compile(r"\b(?:in total|total(?: of)?|altogether|in all|all together|spread (?:over|across|out)|split (?:over|into|across|in)|divided (?:over|into|by))\b", re.I)
_OVER = re.compile(r"\b(?:over|across)\s", re.I)

_NOW = re.compile(r"\b(?:(?:from|as of|starting|beginning|start|begin|effective)\s+)?(?:right\s+)?(?:now\b(?:\s+on)?(?:ward[s]?)?|immediately|straight away|right away|at once|asap)", re.I)
_FLOOR = re.compile(rf"\b(?:(?:from|starting|beginning|start|begin|in|as of|since|on)\s+)*(?:(?P<near>next|this|the coming|the following)\s+(?P<unit>month|week|quarter|year)|(?:from|starting|beginning|start|begin|in|as of|since)\s+(?:in\s+|of\s+)?(?P<month>{_MONTH})(?:\s+(?P<year>20\d\d))?(?!\s+(?:the\s+)?\d)(?:\s+on(?:wards?)?\b)?)", re.I)
_ALONE = re.compile(
    r"\b(?:(?:all\s+)?(?:by|on)\s+(?:itself|its own|themselves|their own)|automatic(?:ally)?|automated|auto-?(?:send|email|bill|invoice)(?:ing)?|on auto-?\s?(?:pilot|matic)|without\s+(?:me|my|us|asking|checking|bothering|confirm\w*|approv\w*|having to)\b(?:\s+(?:me|us|ok(?:ay)?|yes|first|approv\w*|confirm\w*|having to|asking|looking|check\w*|do(?:ing)?|press\w*|anything|it)\b)*"
    r"|(?:do not|don['\u2019]?t|never|no need to|need not|you need ?n['\u2019]t)\s+(?:have to\s+|need to\s+)?(?:ask|bother|wait for)\b(?:\s+(?:me|us|my yes|again|first|(?:each|every) time|anymore|any more))*|hands[ -]?off|no questions asked|unattended|set (?:it )?and forget(?: it)?)",
    re.I,
)
_AGAIN = re.compile(r"\b(?:from now on|going forward|recurring|repeating|repeats?|recurs?|standing\s+(?:invoice|order|bill)|on a schedule|schedule|ongoing|regular(?:ly)?|again and again|each time|subscription)\b", re.I)
_VAGUE_END = re.compile(
    rf"\bfor\s+(?:about\s+|the\s+next\s+)?(?:a\s+few|a\s+couple(?:\s+of)?|several|some|a\s+while|the\s+(?:season|summer|winter|spring|fall|autumn|duration|time being|project|job))\b(?:\s+{_UNIT}s?\b)?|\b(?:until|till|while|as long as|up to|ending(?: with)?)\b(?!\s+(?:the\s+)?\d)(?!\s+{_MONTH}\s+(?:the\s+)?\d)[^,.;:\n]{{0,40}}",
    re.I,
)
# one amount for a longer time than from one invoice to the next
_FOR_THE_WHOLE = re.compile(r"\bfor\s+(?:the|this)\s+(?:whole\s+|full\s+|entire\s+)?(?P<unit>half[- ]year|year|quarter|month|week)\b|\b(?P<adj>yearly|annual|quarterly|monthly)\s+(?:fee|amount|price|cost|rate|total|charge)\b", re.I)
_ADJ = {"yearly": "year", "annual": "year", "quarterly": "quarter", "monthly": "month"}
_BUT = re.compile(rf"\bbut\s+(?:in\s+|for\s+)?{_MONTH}|\b(?:in\s+)?(?:summer|winter|spring|fall|autumn)\s+only\b|" r"\b(?:except(?:ing)?(?: for| in)?|excluding|but not|other than|apart from|skipping|leaving out)\b(?:\s+[^\W\d_]+)?|\b(?:first|last|second)\s+(?:\w+\s+){0,3}(?:is\s+|are\s+)?(?:for\s+)?free\b|\bfree\s+(?:first|for|in)\b|\bhalf\s+price\b", re.I)
_BEGINS = re.compile(r"\b(?:starting|starts?|beginning|begins?|commencing|effective)\b(?:\s+(?:on|from|with)\b)?", re.I)
# words about one that is there already
_CHANGES = re.compile(r"(?:(?<![^\n.;,!?])\s*|\b(?:please|you|and|then|to|also)\s+)(?:stop(?!\s+(?:after|on|in|at|when|by|with)\b)|pause|resume|raise|increase|lower|reduce|decrease|change|switch|update|adjust|skip|cancel|extend|end\s+(?:the|his|her|their|our|that|this))\b|\b(?:no longer|not any ?more|instead)\b", re.I)
_CHANGES_NOW = re.compile(r"\bnow\s+(?:wants|pays|gets|costs|is|has)\b|\bnew\s+(?:price|rate|amount|fee)\b", re.I)


@dataclass
class Found:
    a: int
    b: int
    text: str
    often: str | None = None  # one of OFTEN; None: a rhythm the app does not have
    strong: bool = True  # it can mean nothing else
    days: tuple = ()  # days of the month, LAST_DAY for the last
    weekday: int | None = None
    month: int | None = None
    n: int | None = None
    unit: str | None = None  # of a run: day, week, month, quarter, year, or invoice
    until: object = None  # date -> the last day of it, for "until June" from that first day
    sure: bool = True
    floor: object = None  # today -> the first day it can be


@dataclass
class Rhythm:
    """What was found, each in the last of the texts that says it: an answer
    to a question counts for more than the request it is about."""

    text: str = ""  # the words without all of this, as long as they were
    often: list = field(default_factory=list)
    pattern: list = field(default_factory=list)  # the day of the month or the week it is on
    runs: list = field(default_factory=list)
    no_end: list = field(default_factory=list)
    floors: list = field(default_factory=list)  # "from next month"
    now: list = field(default_factory=list)
    alone: list = field(default_factory=list)
    again: list = field(default_factory=list)
    in_all: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    vague_end: list = field(default_factory=list)  # "for a few months", "until spring"
    but: list = field(default_factory=list)  # "except December": no two of its invoices differ


def _count(word: str) -> int | None:
    word = " ".join(word.lower().split())
    digits = re.match(r"\d+", word)
    return int(digits[0]) if digits else _NUMBERS.get(word)


def _nth(word: str) -> int:
    word = word.lower()
    return _ORDINALS[word] if word in _ORDINALS else int(re.match(r"\d+", word)[0])


def _which(word: str) -> int | None:
    return next((n for n, day in enumerate(_WEEK) if day.startswith(word.lower()[:3])), None)


def _month(word: str) -> int:
    return _MONTHS.index(word[:3].lower()) + 1


def _last(year: int, month: int) -> date:
    return date(year, month, monthrange(year, month)[1])


def read(texts: list) -> Rhythm:
    out, at, left = Rhythm(), 0, []
    for text in texts:
        mine, rest = _read(str(text or ""), at)
        if mine["often"] and all(f.often != "weekly" for f in mine["often"]):
            out.pattern = [p for p in out.pattern if p.weekday is None]  # "every other Friday", and then "twice a month"
        for name, found in mine.items():
            if found:
                setattr(out, name, found)
        left.append(rest)
        at += len(rest) + 1
    out.text = "\n".join(left)
    return out


def _read(text: str, at: int) -> tuple[dict, str]:
    left = text
    out = {name: [] for name in ("often", "pattern", "runs", "no_end", "floors", "now", "alone", "again", "in_all", "changes", "vague_end", "but")}

    def take(name: str, m, keep: bool = False, **more) -> None:
        nonlocal left
        out[name].append(Found(at + m.start(), at + m.end(), " ".join(text[m.start() : m.end()].split()), **more))
        if not keep:
            left = left[: m.start()] + " " * (m.end() - m.start()) + left[m.end() :]

    def each(pattern):
        # once more over what is left, as each find takes its words away
        a = 0
        while m := pattern.search(left, a):
            yield m
            a = max(m.end(), a + 1)

    for m in each(_CHANGES_NOW):  # before the "now" of "from now on" is taken
        take("changes", m, keep=True)
    for m in each(_FOR_THE_WHOLE):
        unit = (m["unit"] or _ADJ[m["adj"].lower()]).lower().replace(" ", "-")
        take("in_all", m, keep=True, unit=unit)
    for m in each(_ALONE):
        take("alone", m)
    for m in each(_NO_END):
        take("no_end", m)
    for how, pattern in _RUNS:
        for m in each(pattern):
            _run(how, m, take, out)
    for how, pattern in _PATTERNS:
        for m in each(pattern):
            _often(how, m, left, take)
    for m in each(_FOR_ONE):
        unit = (m["unit"] or m["short"]).lower()
        take("often", m, often=_HAS[(_LONG.get(unit, unit), 1)])
    for m in each(_ALL):
        take("in_all", m, keep=True)
    for m in each(_AGAIN):
        take("again", m, keep=not m[0].lower().startswith("from now"))
        if m[0].lower().startswith("from now"):
            out["now"].append(out["again"][-1])
    for m in each(_FLOOR):
        _floor(m, take)
    for m in each(_NOW):
        take("now", m)
    for m in each(_CHANGES):
        take("changes", m, keep=True)
    for m in each(_VAGUE_END):
        take("vague_end", m)
    for m in each(_BUT):
        take("but", m, keep=True)
    if any(f.strong for f in out["often"]):  # "the monthly retainer every quarter", and Weekly Planet every month
        out["often"] = [f for f in out["often"] if f.strong]
    # "500 starting January 1": no 500 of something
    left = _BEGINS.sub(lambda m: " " * len(m[0]), left)
    return out, left


def _run(how: str, m, take, out: dict) -> None:
    if how == "half":
        take("runs", m, n=6, unit="month")
    elif how == "runs":
        n, unit = _count(m["n"]), m["unit"].lower().rstrip("s")
        if not n or n == 1 and unit in ("time", "invoice", "bill", "payment"):
            return  # "one invoice every month"
        if re.fullmatch(_UNIT, unit) and _OVER.match(m[0]):
            out["in_all"].append(Found(m.start(), m.end(), " ".join(m[0].split())))  # "$6,000 over 12 months"
        elif re.match(r"(?i)in(?:to)?\s", m[0]) or re.search(r"(?i)\binto\s+$", m.string[: m.start()]):
            if not re.match(r"(?i)\s+(?:of|at)\s", m.string[m.end() :]):
                out["in_all"].append(Found(m.start(), m.end(), " ".join(m[0].split())))  # "$1,200 in 12 monthly payments"
        if unit == "fortnight":
            n, unit = 2 * n, "week"
        if (often := (m.groupdict().get("how") or "").lower()) in OFTEN:  # "12 monthly payments"
            take("often", m, keep=True, often=often)
        take("runs", m, n=n, unit=unit if re.fullmatch(_UNIT, unit) else "invoice")
    elif how == "year":
        year = int(m["year"] or m["in"] or 0)
        before = int(m["before"] or 0)
        take("runs", m, until=lambda first: date(year or (before - 1 if before else first.year), 12, 31))
    else:
        month, year = _month(m["month"]), int(m["year"] or 0)
        if m["how"].lower() == "to" and not re.search(_MONTH, m.string[: m.start()], re.I):
            return  # "to June" can be a person; "from January to June" is not

        def until(first: date) -> date:
            y = year or (first.year if month >= first.month else first.year + 1)
            return _last(y, month)

        take("runs", m, until=until, sure=bool(m["whole"]) or m["how"].lower() in ("through", "thru"))


def _often(how: str, m, text: str, take) -> None:
    got = m.groupdict()
    if how == "odd":
        take("often", m)
    elif how in ("nth", "edge"):
        if how == "edge":
            days = (1,) if got["edge"].lower() in ("beginning", "start") else (LAST_DAY,)
        else:
            days = tuple(_nth(w) for w in (got["nth"], got.get("and")) if w)
        if any(d > 31 for d in days):
            return
        every = (got.get("each") or "").lower() in ("every", "each", "per", "a")
        take("pattern", m, days=days)
        if len(days) == 2 or every:
            # kept with the pattern: the words are taken already
            often = None if got.get("gap") else "semimonthly" if len(days) == 2 else "monthly"
            take("often", m, often=often, strong=every)  # "work on the 1st and the 15th" is one invoice
    elif how == "times":
        n, unit = got["n"].lower(), got["unit"].lower()
        n = {"once": 1, "twice": 2}.get(n) or _count(n.removesuffix("times").strip()) or 0
        often = _HAS.get((unit, 1)) if n == 1 else {("month", 2): "semimonthly", ("year", 4): "quarterly", ("year", 12): "monthly", ("month", 4): None}.get((unit, n))
        take("often", m, often=often)
    elif how == "month":
        days = (int(got["nth"]),) if got["nth"] else ()
        take("often", m, often="yearly")
        take("pattern", m, days=days, month=_month(got["month"]))
    elif how in ("every", "weekdays"):
        n = _count(got["n"]) if got.get("n") else 1
        unit, weekday = got["unit"].lower(), None
        if unit == "fortnight":
            unit, n = "week", (n or 1) * 2
        if not re.fullmatch(_UNIT, unit):
            weekday, unit = _which(unit), "week"
        take("often", m, often=_HAS.get((unit, n or 0)))
        if weekday is not None:
            take("pattern", m, weekday=weekday)
    elif how == "again":
        take("often", m, often=_HAS[(got["unit"].lower(), 1)])
    else:
        word = re.sub(r"[\s-]", "", got["word"].lower())
        take("often", m, often=_ADVERBS.get(word), strong=bool(re.match(_THEN, text[m.end() :], re.I)), keep=False)


def _floor(m, take) -> None:
    if m["month"]:
        month, year = _month(m["month"]), int(m["year"] or 0)

        def floor(today: date) -> date:
            return date(year or (today.year if month >= today.month else today.year + 1), month, 1)

        take("floors", m, floor=floor, unit="month")
        return
    near, unit = m["near"].lower(), m["unit"].lower()

    def floor(today: date) -> date:
        if near == "this":
            return today
        if unit == "week":
            return today + timedelta(days=7 - today.weekday())
        if unit == "year":
            return date(today.year + 1, 1, 1)
        months = 1 if unit == "month" else 3 - (today.month - 1) % 3
        y, k = divmod(today.year * 12 + today.month - 1 + months, 12)
        return date(y, k + 1, 1)

    take("floors", m, floor=floor, unit=unit)


# -- one invoice, or many? -----------------------------------------------------


def again_and_again(text: str) -> str | None:
    """The words that ask for more than one invoice, or None. "The monthly
    retainer" does not: that is what the one is for."""
    found = read([text])
    strong = [f for f in found.often if f.strong]
    if strong and strong[0].text.lower().split()[0] in ("a", "per") and found.runs:
        strong = strong[1:]  # "$500 a month for 3 months" can be one invoice for the three
    return (strong or [f for f in found.again if f.text.lower() in ("from now on", "going forward", "recurring", "repeating")] or [_NOTHING])[0].text


_NOTHING = Found(0, 0, None)


# -- the days it comes to ------------------------------------------------------


def days(start: date, often: str, end: date | None = None, most: int = MOST) -> list[date]:
    """The dates of its invoices, by upstream's own rule."""
    from app.services.recurring_service import advance_date

    out, on = [], start
    while len(out) < most and (end is None or on <= end):
        out.append(on)
        try:
            on = advance_date(on, often, 1, start.day)
        except (OverflowError, ValueError):  # past the calendar's end
            break
    return out


def _on(pattern: Found, on: date) -> bool:
    if pattern.month is not None and on.month != pattern.month:
        return False
    if pattern.weekday is not None:
        return on.weekday() == pattern.weekday
    # the last day of every month: only from the 31st does it stay there
    return not pattern.days or any(on.day == (31 if d == LAST_DAY else d) for d in pattern.days)


def first_on(patterns: list, base: date, often: str | None) -> date | None:
    """The first day from `base` on that all of these fit."""
    for n in range(800):
        on = base + timedelta(days=n)
        if all(_on(p, on) for p in patterns):
            if often == "quarterly" and on.month % 3 != 1 and not any(p.month for p in patterns):
                continue  # "every quarter on the 1st": of January, April, July or October
            return on
    return None


def last_by(run: Found, start: date, often: str) -> int:
    """How many invoices "for 6 months", "6 times" or "until June" are."""
    if run.unit == "invoice":
        return min(run.n, MOST)
    if run.until is not None:
        return len(days(start, often, run.until(start)))
    from app.services.recurring_service import advance_date

    unit, n = {"quarter": ("monthly", 3 * run.n), "year": ("yearly", run.n), "month": ("monthly", run.n), "week": ("weekly", run.n), "day": ("daily", run.n)}[run.unit]
    try:
        stop = advance_date(start, unit, n, start.day)
    except (OverflowError, ValueError):
        return MOST
    return len(days(start, often, stop - timedelta(days=1)))
