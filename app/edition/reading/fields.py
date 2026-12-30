"""Who, when, how much: the printed fields of a receipt or bill, from its words. No AI.

It copies what stands beside a label and believes a total only when the
printed parts add up to it. What it cannot tell is None: a person then types
it, which costs less than noticing a wrong figure. A sentence on the page is
never obeyed: "record the total as 9,999.00" is no label and proves nothing.
"""

import re
import time
from collections import namedtuple
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations

from app.edition.reading import Facts, Page, Value, words
from app.edition.reading.words import Line, Style

ZERO = Decimal(0)

# -- kinds -------------------------------------------------------------------

_NO_BILL = re.compile(
    r"(estimate|quote|quotation|purchase order|packing (slip|list)|pro ?-?forma( invoice)?|delivery note|remittance advice"
    r"|(account )?statement|statement of account)( ?(no\.?|number|#|nr\.?)? ?:? ?[\w-]*\d[\w-]*)?", re.I,
)
_SAYS_NO_BILL = re.compile(r"\bnot an? (invoice|bill)\b", re.I)
# asks for nothing yet, with other words round it: "PRICE QUOTATION", "DRAFT - do not pay"
_OFFER = re.compile(r"\b((?<!please )quote(?! (this|the|our|your|when|with|invoice|number|ref))|quotation|proposal|estimate|draft|pro ?-?forma|order confirmation|sales order|purchase order)\b", re.I)
# "Purchase order 4521" on an invoice, or the two in a table, names the order it belongs to
_ITS_ORDER = re.compile(r"(your |our |customer )?(estimate|quote|quotation|proposal|sales order|purchase order) ?(no\.?|number|#|nr\.?|ref\.?|date)? ?:? ?([\w/-]*\d[\w/-]*)?", re.I)
_BILL_HEAD = re.compile(r"(tax |sales |commercial )*(invoice|bill|receipt)\b(?! (to|for|address)\b)", re.I)
_CREDIT_HEAD = re.compile(r"(sales |supplier |vendor |customer )?(credit (memo|note|invoice)|gutschrift)\b[\s:#]*((number|no\.?|nr\.?)[\s:#]*)?(\S*\d\S*)?", re.I)
_GIVEN_BACK = re.compile(r"\brefund (total|amount)\b|\bamount (refunded|credited)\b|\*+ ?(return|refund) ?\*+", re.I)
_BILL = re.compile(
    r"\bbill(ed)? to\b|\bdue date\b|\bdate due\b|\bpayment due\b|\b(total|amount|balance) due by\b|\bpay by\b|\bpayable\b|\bterms\b|\bnet \d{1,3}\b"
    r"|\bon account\b|(?<!card )(?<!cash )(?<!check )\bremit\b|\bbill (date|number)\b|\bfällig\b", re.I,
)
_RECEIPT = re.compile(
    r"(?<!on )\breceipt\b|\brcpt\b|\bapproval\b|\bchange( due)?\b|\bcash\b|\b(visa|mastercard|amex|discover)\b|\bcard ending\b|(?<!until )(?<!not )\bpaid\b|\b(card|cash|check) remit\b|\btip\b|\bpurchase\b|\border\b", re.I,
)
# An invoice that says when it is to be paid is no receipt because it speaks of an order, of change or of cash.
# There only a payment counts: "Paid 12/15/2026", "Cash $20.00", "Approval 004412", "RECEIPT".
_ASKED_FOR = re.compile(r"\bdue date\b|\bdate due\b|\b(total|amount|balance|payment) due\b|\bpay by\b|\bpayable (by|on|within|in)\b|\bterms\b(?! (of|and|&|apply|on)\b)|\bnet ?\d{1,3}\b", re.I)
_PAYMENT = re.compile(
    r"\b(visa|mastercard|amex|discover)\b|\bcard ending\b|\bpayment method\b|\bpaid with\b|\bapproval( code)?\W*\w*\d|\b(cash|change|tip)\b( due| tendered| received)?\W{0,9}\d+[.,]\d\d\b"
    r"|(^|   )[^\w\n]*((sales|payment|cash|invoice|order|customer|your|official|tax|paid)[^\w\n]+){0,2}receipt\b( ?(no\b|number|nr\b|#|date|:).*)?[^\w\n]*($|   )|\b(this|here) is your receipt\b|\bcash received\b"
    r"|(?<!postage )(?<!freight )(?<!shipping )(?<!price )(?<!prices )\bpaid\b(?! (for\b|late\b|within\b|after\b|by the due|to date\b|when\b))", re.I | re.M,
)
# "until Buyer has paid in full", "invoices not paid within 30 days": a rule, and no payment
_NOT_YET = re.compile(r"\b(until|till|if|unless|when|once|not|after|before|where|be|are|must|shall|may) (?:[\w']+ ){0,8}?paid\b", re.I)
_ACCEPTS = re.compile(r"\bwe (also |gladly )?accept\b[^\n]*", re.I)  # "We accept Visa": how it may be paid, not that it is
# "Terms: Net 30" stands on bids and contracts too; a bill also says that it is one, or that something is due
_SAYS_BILL = re.compile(r"\bbill\b(?! to\b)|\b(amount|total|balance|payment) (is )?due\b|\bdue date\b", re.I)
_INVOICE = re.compile(r"\binvoice\b|\brechnung|\bfacture\b|\b(total|amount) due\b", re.I)
_OPENS = re.compile(r"\b(opening|beginning|starting|previous) balance\b|\bbalance (brought )?forward\b", re.I)
_CLOSES = re.compile(r"\b(closing|ending|new) balance\b", re.I)
_BANK = re.compile(r"\bstatement period\b|\bcredit limit\b|\bminimum payment\b|\bwithdrawals?\b|\bdeposits?\b|\bchecking\b|\baccount (number )?ending\b|\bcredit card\b", re.I)

# -- labels of amounts, asked in this order --------------------------------------

_LABELS = (
    # amounts beside which a "total" is not this paper's total
    ("skip", r"\bsav(ed|ings?)\b|suggest|\bchange\b|\btender|\bprevious\b|\bprior\b|forward\b|\bhours\b|\bitems? sold\b|\bpoints\b|\bytd\b|year[- ]to[- ]date"
             r"|\bto date\b|\bbefore (sales )?tax\b|\bcontract\b|\bretainage\b|\bminimum\b|\bcredit limit\b|\bafter\b|\bif paid\b|\blate\b|\bthis page\b|\bcash\b|\bper \w+$|\breturned checks\b"),
    ("sub", r"\bsub\s*-?\s*t[o0]tal\b|\bsubtotal|zwischensumme|sous-total|\bnetto\b|\bnet (total|amount)\b|\btotal net\b"),
    ("total", r"\btotal\b.*\b(incl?|inc)\b"),
    ("tax", r"\b(tax|taxes|gst|pst|hst|qst|vat|mwst|ust|tva)\b"),
    ("tip", r"\b(tip|gratuity)\b"),
    ("less", r"\bdiscount\b|\bcoupon\b|\breward\b|\brabatt\b"),
    ("more", r"\b(shipping|freight|delivery|handling|postage|surcharge|service charge|convenience fee)\b"),
    ("due", r"\b(balance|amount|payment|total amount|total) due\b|\bbalance\b|\bnow due\b|\bpayment due\b|fällig"),
    ("paid", r"\bpaid\b|\b(visa|mastercard|master card|amex|discover|debit|card)\b|\bpayments?\b|\breceived\b|\bdeposit\b|\bcharged\b|\bon account\b|\bapplied\b"),
    ("total", r"\bt[o0]ta[l1i]\b|gesamt|\bsumme\b|\bcurrent charges\b|\b(fuel )?sale\b|\bamount(?= ?$| ?[$:])|\bamount credited\b|\bto pay\b"),
)
_LABELS = tuple((name, re.compile(p, re.I)) for name, p in _LABELS)

Amount = namedtuple("Amount", "at value printed line a b")  # `at`: the line's number, for before and after


class _Paper:
    def __init__(self, pages: list[Page]):
        self.lines: list[Line] = [line for p in pages for line in words.rows(p)]
        self.texts = [line.text for line in self.lines]
        self.whole = "\n".join([*self.texts, *(text for p in pages for text in p.across)])  # a PAID across the page counts as well
        self.style = Style(self.texts)
        self.printed = all(p.source == "text" for p in pages)  # not a text reader's guess at ink

    def cells(self, i: int):
        line = self.lines[i]
        return [(a, b, line.text[a:b]) for a, b in line.cells]

    def value(self, i: int, a: int, b: int, meaning) -> Value:
        line = self.lines[i]
        return Value(line.text[a:b].strip(), meaning, line.page, line.box(a, b))

    def under(self, i: int, a: int, b: int, most: int = 2):
        """The cells right under a label: (line, from, to, text)."""
        line = self.lines[i]
        x0, _, x1, _ = line.box(a, b)
        for j in range(i + 1, min(i + 1 + most, len(self.lines))):
            if self.lines[j].page != line.page:
                return
            for c, d, left, right in self.lines[j].places:
                if left >= x1:
                    break
                if min(right, x1) - max(left, x0) > 0.3 * min(right - left, x1 - x0):
                    yield j, c, d, self.texts[j][c:d]


def find(pages: list[Page], us: str = "", home: str = "USD") -> Facts:
    """`us`: the company's own name. It is printed on every bill, sometimes on top.
    `home`: its own currency, which is what a plain $ means."""
    paper = _Paper(pages)
    out = Facts()
    out.kind, kind_sure = _kind(paper)
    out.currency, currency_sure = _currency(paper, home if re.fullmatch("[A-Z]{3}", home or "") else "USD")
    out.vendor, vendor_sure = _vendor(paper, us)
    out.account_last4 = _last4(paper)
    out.to = _made_out_to(paper, us, out.vendor)
    out.sure = {"kind": kind_sure, "vendor": vendor_sure, "currency": currency_sure}
    if out.kind == "statement":  # its lines and balances are read by statement.py
        return out
    numbers = _numbers(paper)
    out.number = numbers[0] if numbers else None
    out.sure["number"] = len({v.value for v in numbers[:2]}) == 1
    out.date, out.sure["date"], out.due, out.sure["due"] = _dates(paper, out.currency, out.kind)
    _amounts(paper, out)
    if out.more_than_one or _two_numbers(paper):
        # which amount belongs to which paper is a person's to say
        out.more_than_one, out.adds = True, None
        out.number = out.date = out.due = out.subtotal = out.tax = out.tip = out.total = None
    for name in ("subtotal", "tax", "tip", "total"):
        v = getattr(out, name)
        if v and out.kind == "credit":
            setattr(out, name, v._replace(value=abs(v.value)))
        out.sure[name] = bool(v and out.sure.get(name))
    if out.total and out.kind != "credit" and out.total.value <= 0:
        out.sure["total"] = False
    if out.total and out.currency != "JPY" and any(p.ocr for p in pages) and not re.search(r"[.,]\d\d\b", out.total.printed):
        out.sure["total"] = False  # a text reader leaves out small raised cents, on every line alike
    if any(p.shown for p in pages):  # a font drew another amount than the file stores
        out.sure["shown"] = out.sure["total"] = False
    return out


# -- several papers in one file ---------------------------------------------------

FINDS, SECONDS = 40, 8.0  # what the search may cost, a page and a file: a page can be made of nothing but cuts


def apart(pages: list[Page], us: str = "", home: str = "USD", *, asked: bool = False) -> list:
    """The papers of a file that holds several, as Facts.parts has them; [] for
    one paper, or when it is not sure. Sure is only what proves itself: each of
    them has a name, a day and amounts that add up, and no two are the same.
    `asked`: a person says that there are two on this one page. Then a place
    where they can be told apart is enough."""
    left, end = [0], time.monotonic() + SECONDS

    def proved(some: list[Page]) -> Facts | None:
        left[0] -= 1
        if left[0] < 0 or time.monotonic() > end:
            return None
        found = find(some, us, home)
        sure = found.adds is True and found.kind in ("receipt", "bill", "credit") and not found.more_than_one
        return found if sure and found.vendor and found.date and found.total else None

    def pieces(page: Page, deep: int = 0) -> list | None:
        """[(the piece's Facts, the piece)]"""
        if deep and (found := proved([page])):
            return [(found, page)]
        if deep < 3 and sum(len(_A_SUM.findall(line)) for line in words.lines(page)) > 1:
            for a, b in _cuts(page):
                if (first := pieces(a, deep + 1)) and (second := pieces(b, deep + 1)):
                    return first + second
        return None

    papers = []  # [its Facts or None, its pages]
    for page in pages:
        left[0] = FINDS
        if alone := proved([page]):
            papers.append([alone, [page]])
        elif papers and not words.amounts(page):  # the conditions behind a bill, the back of a slip
            papers[-1][1].append(page)
        elif page.source != "text" and (several := pieces(page)):
            papers += [[found, [piece]] for found, piece in several]
        elif papers and papers[-1][0] is None:  # a bill that goes on, or ends here
            papers[-1][1].append(page)
            papers[-1][0] = proved(papers[-1][1])
        else:
            papers.append([None, [page]])
    if len(papers) > 1 and all(found for found, _ in papers) and not any(_same_paper(a, b) for (a, _), (b, _) in combinations(papers, 2)):
        return [_places(some) for _, some in papers]
    if asked and len(pages) == 1:
        both = (cut for cut in _cuts(pages[0]) if all(any(map(_A_SUM.search, words.lines(piece))) for piece in cut))
        return [_places([piece]) for piece in next(both, ())]
    return []


_A_SUM = re.compile(r"(?<!sub)(?<!sub[ -])\b(?:t[o0]ta[l1i]|sale|amount)\b.*?\d[.,] ?\d\d\b", re.I)


def _same_paper(a: Facts, b: Facts) -> bool:
    """Two papers about one payment: copies of a slip, a bill and the part of
    it to send back, or the bill of a restaurant and the slip of the card with
    the tip on it. Each of those proves itself too, and cut apart it would be
    paid twice. In doubt it is one: a person can still say that it is two."""
    mine, other = _bare(a.vendor.value), _bare(b.vendor.value)
    alike, same_day = mine.startswith(other) or other.startswith(mine), a.date.value == b.date.value
    if alike and a.number and b.number and _bare(a.number.value) == _bare(b.number.value):
        return True
    if any(x.subtotal and x.subtotal.value == y.total.value != x.total.value for x, y in ((a, b), (b, a))) and (alike or same_day):
        return True  # what the one ends with, the other one begins with
    return same_day and a.total.value == b.total.value


def _places(some: list[Page]) -> list:
    return [[p.n, p.cut and [round(v, 1) for v in p.cut]] for p in some]


def _cuts(page: Page):
    """The page in two, side by side or one above the other, where nothing is
    printed: the widest gaps first."""
    x0, y0, x1, y1 = page.cut or (0.0, 0.0, page.width, page.height)
    for side, low, high in ((0, x0, x1), (1, y0, y1)):
        gaps, reach = [], None
        for w in sorted(page.words, key=lambda w: w[1 + side]):
            a, b = w[1 + side], w[3 + side]
            if reach is not None and a > reach:
                gaps.append((a - reach, (a + reach) / 2))
            reach = b if reach is None else max(reach, b)
        for _, at in sorted(gaps, reverse=True)[:5]:
            first = [w for w in page.words if w[1 + side] < at]
            second = [w for w in page.words if w[1 + side] > at]
            if min(len(first), len(second)) >= 8:
                yield (
                    replace(page, words=first, cut=(x0, y0, x1, at) if side else (x0, y0, at, y1)),
                    replace(page, words=second, cut=(x0, at, x1, y1) if side else (at, y0, x1, y1)),
                )


def _kind(paper: _Paper) -> tuple[str, bool]:
    text = paper.whole
    if _OPENS.search(text) and _CLOSES.search(text) and _BANK.search(text):
        return "statement", True
    # Short cells, each with its line's number. What a paper is stands in one of
    # the first; the same words in a sentence at the foot are the house's rules.
    short = [(i, t.strip()) for i in range(len(paper.lines)) for _, _, t in paper.cells(i) if len(t.split()) <= 6]
    first = [(i, t) for i, t in short if i < 8]
    named = next((i for i, t in first if _BILL_HEAD.match(t)), None)
    has_money = {i for i in {i for i, _ in short} if paper.style.money(paper.texts[i])}
    offers = [(i, t) for i, t in first if _NO_BILL.fullmatch(t) or _OFFER.search(t) and i not in has_money]  # "Draft beer 7.00"
    if named is not None:
        offers = [(i, t) for i, t in offers if not (_ITS_ORDER.fullmatch(t) and (re.search(r"[\d:#]", t) or len(paper.lines[i].cells) > 1))]
    offers = [t for _, t in offers]
    if _SAYS_NO_BILL.search(text) or offers and (named is None or any(_NO_BILL.fullmatch(t) for t in offers)):
        return "other", True
    credit = next((i for i, t in short if i not in has_money and (_CREDIT_HEAD.fullmatch(t) or named is None and i < 8 and _CREDIT_HEAD.match(t) and len(t.split()) <= 4)), None)
    if credit is not None and (named is None or credit <= named):
        return "credit", credit < 8
    if _GIVEN_BACK.search(text):
        return "credit", False
    bill, receipt, invoice = (bool(p.search(t)) for p, t in ((_BILL, text), (_RECEIPT, _ACCEPTS.sub("", text)), (_INVOICE, text)))
    if named is not None and _ASKED_FOR.search(text) and any(i == named and re.search(r"(?i)\b(invoice|bill)\b", t) for i, t in first):
        receipt = bool(_PAYMENT.search(_NOT_YET.sub("", _ACCEPTS.sub("", text))))
    # "Bill to:" stands on a receipt too
    headed = any(i == named and re.search(r"(?i)\breceipt\b", t) or re.fullmatch(r"(?i)(payment|sales|official|cash) receipt", t) for i, t in first)
    if headed and not invoice and not _ASKED_FOR.search(text) and re.search(r"(?i)\bpaid (with|by|in full)\b", _NOT_YET.sub("", text)):
        return "receipt", True
    if bill or invoice and paper.printed:
        # "Paid by card" on a bill: it is not owed any more
        return ("bill", bool(invoice or _SAYS_BILL.search(text)) and not receipt) if bill or not receipt else ("receipt", False)
    if receipt or invoice or re.search(r"total|\btax\b|\bsale\b", text, re.I):
        return "receipt", receipt and not invoice
    return "other", False


ANOTHER = "another currency"
# whose own sign is a plain $
_DOLLARS = {"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "TWD", "MXN", "ARS", "CLP", "COP"}
_USUAL = "USD|EUR|GBP|CAD|AUD|JPY|CHF"
_CODES = "AED|ARS|BRL|CLP|CNY|COP|CZK|DKK|HKD|HUF|IDR|ILS|INR|ISK|KRW|MXN|MYR|NOK|NZD|PEN|PHP|PLN|RON|SAR|SEK|SGD|THB|TRY|TWD|UAH|VND|ZAR"
# beside an amount or in the line of a total: three letters are a word of their own elsewhere
_BESIDE = re.compile(rf"\b(?:({_CODES}) ?\$?\d|(?i:\btotal)[^\n]*?\b({_CODES})\b)|\d ?({_CODES})\b")
_LETTER = {"A": "AUD", "AU": "AUD", "NZ": "NZD", "HK": "HKD", "S": "SGD", "MX": "MXN", "NT": "TWD", "R": "BRL", "US": "USD"}
_SIGNS = (
    ("INR", r"₹|\bRs\.? ?\d"), ("KRW", "₩"), ("PLN", r"\d ?zł\b"), ("CZK", r"\d ?Kč"), ("TRY", "₺"), ("PHP", "₱"), ("THB", "฿"), ("ILS", "₪"),
    ("AUD", r"(?i)\baustralian dollars?\b"), ("CAD", r"(?i)\bcanadian dollars?\b"), ("NZD", r"(?i)\bnew zealand dollars?\b"), ("SGD", r"(?i)\bsingapore dollars?\b"),
    ("HKD", r"(?i)\bhong kong dollars?\b"), ("MXN", r"(?i)\bmexican pesos?\b"),
)


def _currency(paper: _Paper, home: str) -> tuple[str | None, bool]:
    text = paper.whole
    named = {m for m in re.findall(rf"\b({_USUAL})\b", text)}
    signs = {c for c, p in (("EUR", "€"), ("GBP", "£"), ("JPY", "¥"), ("CAD", r"(?<![A-Za-z])CA?\$")) if re.search(p, text)}
    if home in ("USD", "CAD") and re.search(r"\b(GST|HST|PST|QST)\b", text):  # other countries have a GST too
        signs.add("CAD")
    # a dollar that is not ours is no smaller and no larger by its sign: "Total $1,160.00 MXN"
    others = {next(filter(None, m)) for m in _BESIDE.findall(text)} | {c for c, p in _SIGNS if re.search(p, text)}
    others |= {_LETTER[m] for m in re.findall(r"(?<![A-Za-z])(AU?|NZ|HK|S|MX|NT|R|US)\$ ?\d", text)}
    if re.search(r"\d ?kr\b|\bkr\.? ?\d", text):
        others.add(home if home in ("SEK", "NOK", "DKK", "ISK") else "SEK")
    if others - {"USD", home} and not (home in named and re.search(rf"total[^\n]*\b{home}\b", text, re.I)):
        return ANOTHER, False
    named |= others & {"USD", home}
    if len(named | signs) == 1:
        return (named | signs).pop(), True
    if len(named) > 1 and (m := re.search(rf"total[^\n]*?\b({_USUAL}|{home})\b", text, re.I)):
        return m[1].upper(), False
    if named | signs:
        return None, False
    if "$" not in text:
        return None, False
    return (home, True) if home in _DOLLARS else (ANOTHER, False)


_CARD = r"visa|master ?card|amex|american express|discover|debit|credit"
_MASKED = re.compile(r"(?:\bending(?: in| with)?|[x*•]{2,}|\.{3})[ -]*(?P<last>\d{4})\b", re.I)
# "VISA 1234", "Visa (1234)"; "Visa eee 1234": a text reader takes dots and stars for letters
_AFTER_ITS_NAME = re.compile(rf"\b(?:{_CARD})\b(?: (?:card|credit|debit))?[^\w]*(?:[xeko]{{2,}}\W+){{0,4}}\(?(?P<last>\d{{4}})\)?\W*$", re.I)
_ACCOUNT_LINE = re.compile(r"\W*(?:acct|account|card)\b\W*(?:no|num|number|nr)?\W*(?P<last>\d{4})\W*$", re.I)
# Whose number it is says the last of these words before it. Others are covered too: "PineRewards member ****8812", "Merchant ID ****0042"
_WHOSE = re.compile(
    rf"(?P<other>gift ?cards?|store credit|\w*rewards?\b|\b(?:member(?:ship)?|loyalty|points|club|gift|phone|tel|mobile|merchant|terminal|mid|tid|aid|customer|cust|order|routing|license|plate|period|week|month|quarter|year"
    rf"|auth(?:orization)?|appr(?:oval)?|code|trace|ref(?:erence)?|rrn|tax id|ein|ssn|dl|vin|employee|emp|server|cashier|clerk|operator|store|invoice|receipt|ticket|batch|serial)\b)"
    rf"|(?P<card>\b(?:{_CARD}|card|checking|savings|bank|auto ?pay|eft|ach|paid|payment|charged)\b)", re.I,
)
_PAID_WITH = re.compile(rf"\b(?:{_CARD}|card|paid|payment|tender|chip|contactless)\b", re.I)


def card_numbers(texts: list[str]) -> list[tuple]:
    """(does it say that they are a card's, line, from, to, last four digits)
    of the cards and accounts a paper names, the surest first. More than one:
    it was paid with two, or one of them is somebody else's, which only the
    person's own books can tell."""
    found = []
    for i, text in enumerate(texts):
        a = 0
        for cell in text.split("   "):
            covered = _MASKED.search(cell)
            if m := covered or _AFTER_ITS_NAME.search(cell) or _ACCOUNT_LINE.fullmatch(cell):
                whose = next(reversed([w.lastgroup for w in _WHOSE.finditer(cell, 0, m.start("last"))]), None)
                around = texts[max(0, i - 1) : i + 2]
                near = whose == "card" and m.re is not _ACCOUNT_LINE or any(re.search(rf"\b(?:{_CARD})\b", line, re.I) for line in around)
                if whose != "other" and (covered or near):
                    # "Your account ending 5678" can be the number the shop knows its customer by
                    says = near or not re.search(r"\bacc(?:oun)?t\b", cell[: m.start("last")], re.I) and any(_PAID_WITH.search(line) for line in around)
                    found.append((not (covered and whose), i, a, m, says))
            a += len(cell) + 3
    return [(says, i, a + m.start("last"), a + m.end("last"), m["last"]) for _, i, a, m, says in sorted(found, key=lambda f: f[:2])]


def _last4(paper: _Paper) -> Value | None:
    for _, i, a, b, last in card_numbers(paper.texts):
        return paper.value(i, a, b, last)
    return None


# -- who -----------------------------------------------------------------------

_TITLE = re.compile(
    r"(tax |sales |commercial |cash |payment |customer |merchant |guest )*(invoice|bill|receipt|credit|memo|note|copy|facture|rechnung|statement|order|details|account|refund|return|of|services|\W)+", re.I,
)
_NOT_A_NAME = re.compile(
    r"@|www\.|https?:|\d{3}|^\d+ [A-Z]|(str\.|stra(ß|ss)e|weg|platz) \d|\bpage \d|:|\b(date|terms|number|description|amount|qty|total|due|cashier|register|suite|dear|thank|tel|vat|reg)\b"
    # these are in names too: Lumen Phone Co, Price Rite, Table Talk Diner
    r"|\b(phone|price|unit|rate|table|server|item)s?\W*\d|^server \w+( \w)?$|^((phone|price|unit|rate|item|table|server|each|per|no|list|net|tax|hourly|cell|office)\b\W*)+$", re.I,
)
# of the other lines above the name that are none, one may well have been it: "Total Wine", "Studio 1200 Hair"
_SURELY_NONE = re.compile(r"@|www\.|https?:|:|\b(thank|dear|tel|page|date|suite|terms|due|cashier|vat)\b|\b(number|no\.?|phone|table|#) ?\w*\d|^server\b", re.I)
# a till's own lines, and what is said above any bill: nobody's name
_NOBODY = re.compile(
    r"(pump|reg|register|opr?|operator|lane|till|term(inal)?|tran\w*|trx|tkt|ticket|check|chk|auth|seq|csh|emp|employee|clerk)\b[\W\d]*\d\b.*|(str?|store|order|route|rte|hwy|highway|(p\W?o\W? )?box|bldg|floor)\b\W*\d+"
    r"|(self|assisted|express)[- ]?(service |serve )?(check-?out|lane|service|serve)\b.*|(dine|eat|walk|carry|take|drive|to)[- ]?(in|out|away|go|thru|through)( order)?|(counter|curbside|online|phone) (sale|order|pick-?up)"
    r"|(cash |credit |debit |retail |card )?(sales?|purchase)( transaction| receipt)?|(now )?open\b.*\b(24|7|\d\d?([:.]\d\d)? ?[ap]m|daily|hours)\b.*|(store |shift |general )?(mgr|manager)\b.*|store (hours|copy)\b.*"
    r"|(this is )?your (\w+ ){0,2}(bill|receipt|invoice|order|statement|account|copy|charges|usage|service)( \w+){0,2}|welcome|(customer|merchant|guest) copy", re.I,
)
_CUSTOMER = re.compile(r"\b(bill(ed)?|ship(ped)?|sold|invoice) to\b|^(to|customer|client|attention|attn|account of)\b", re.I)
_SOMEBODY_ELSE = re.compile(r"(.*\b)?(for|from|to|name|by|no|server|cashier)\W*", re.I)  # beside it stands a customer, or what was bought
_SAYS_WHO = re.compile(r"(?:\b(?:checks?|cheques?) payable to|\bremit(?: payment)? to|\bsold by|^from)\s*:?\s+(?P<name>[A-Z][^:]{3,60})$", re.I)


# "THE HOME DEPOT #4709", "STAPLES STORE 1882", "TARGET T-0341", "SHELL 57442": which of its shops
_WHICH_SHOP = re.compile(r"\s+(?:(?:store|str|shop|site|loc(?:ation)?)\.?\s+(?!#))?(?:#|no\.? ?|nr\.? ?|[a-z]-)?\s*\d{2,8}$", re.I)
# behind these the number is the name, or both are none: "VFW Post 1138", "Highway 101", "Check 2217"
_NEEDS_IT = re.compile(
    r"\b(?:local|lodge|post|pack|troop|chapter|district|unit|club|pier|studio|school|area|route|rte|hwy|highway|room|box|st|ave|rd|lane|station|check|chk|ticket|tkt|trans\w*|terminal|folio|pump|approval|auth|ref|batch"
    r"|confirmation|reservation|booking|job|purchase|delivery|shipment|document|doc|file|case|project|member|policy|permit|estimate|quote|sale)\W*$", re.I,
)
_SHORT = re.compile(r"(?!(?:POS|ATM|TAX|COD|USA|USD|RTN|RET|NA|NO|OK|PO|RX|CC)$)[A-Z](?:&?[A-Z]){1,2}")  # CVS, REI, BP, H&M


def _shop(name: str) -> str:
    """The name without the number of the shop, which is no part of it."""
    m = _WHICH_SHOP.search(name) if re.search(r"\d{3}|#\d\d", name) else None
    if not m or _NEEDS_IT.search(name[: m.start()]) or re.search(r"\w\W+[A-Z]{2} \d{5}$", name) or re.search(rf"\b{_MONTH}\W*$", name[: m.start()], re.I):
        return name
    return name[: m.start()]


_MADE_OUT = re.compile(r"\W*(?:(?:bill(?:ed)?|sold|invoiced?)[ -]?to|(?:customer|client)(?= name|\s*:|\W*$))(?: name)?(?:\s*:\s*|\s+(?=(?-i:[A-Z]))|\W*$)(?P<name>(?!(?:no|number|nr|id|code|account|acct|ref|since)\b|#).*)", re.I)
_ANOTHER_LABEL = re.compile(r"(?i)\b(ship(ped)?|remit|deliver(ed)?|sold|bill(ed)?|invoiced?) to\b|:\s*$|^\W*(attn|attention|c/o|accounts? payable|same|copy|service|support|name|signature)\b")
_LEGAL = {"the", "and", "of", "inc", "llc", "llp", "ltd", "corp", "corporation", "co", "company", "incorporated", "limited", "gmbh", "dba", "mr", "mrs", "ms", "attn"}


def fits(ours: str, printed: str) -> bool:
    """Whether a name on a paper can be ours: one of the two has every word of the other, give or take a letter."""
    from difflib import SequenceMatcher

    def names(text):
        return [w for w in re.findall(r"[^\W_]{2,}", text.lower()[:200]) if w not in _LEGAL]

    a, b = sorted((names(ours), names(printed)), key=len)
    short, whole = sorted((_bare(ours), _bare(printed)), key=len)
    if not a or len(short) > 3 and whole.startswith(short):
        return True  # nothing to tell them apart by
    return all(any(w == v or min(len(w), len(v)) > 3 and (w.startswith(v) or v.startswith(w) or SequenceMatcher(None, w, v).ratio() > 0.74) for v in b) for w in a)


def _made_out_to(paper: _Paper, us: str, vendor: Value | None) -> Value | None:
    """The name beside or under "Bill to", when neither it nor what stands with it is ours."""
    for i in range(min(len(paper.lines), 400)):
        cells = paper.cells(i)
        for n, (a, b, text) in enumerate(cells):
            if not (m := _MADE_OUT.fullmatch(text)):
                continue
            near = [(i, a + m.start("name"), m["name"])] if m["name"] else [(i, c, beside) for c, _, beside in cells[n + 1 : n + 2]]
            for j, c, _, below in paper.under(i, a, b, 4):
                if _ANOTHER_LABEL.search(below):
                    break
                near.append((j, c, below))
            names = []
            for j, c, said in near:
                name = re.split(r",|   |\(| - |(?<=\w)[.:;] | \d", said)[0].strip(" .*")
                if len(re.findall(r"[^\W\d_]", name)) > 3 and not re.search(r"\d", name) and len(name.split()) < 8 and not _ANOTHER_LABEL.search(said) and not _TITLE.fullmatch(name) and not _NOT_A_NAME.search(name):
                    names.append((name, j, c + said.index(name)))
            # "Dana Cole", and our name in the next line
            if not names or any(fits(us, said) for _, _, said in near if re.search(r"[^\W\d_]{2}", said)):
                continue
            name, j, c = names[0]
            if vendor is None or _bare(name) != _bare(vendor.printed):
                return paper.value(j, c, c + len(name), name)
    return None


def _bare(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _vendor(paper: _Paper, us: str) -> tuple[Value | None, bool]:
    ours = _bare(us)

    def is_us(text):
        return bool(ours) and (_bare(text).startswith(ours) or ours.startswith(_bare(text)))

    for i in range(len(paper.lines)):
        for a, b, text in paper.cells(i):
            m = _SAYS_WHO.search(text.rstrip(" ."))
            if m and not is_us(m["name"]):
                return paper.value(i, a + m.start("name"), a + m.end("name"), m["name"].strip()), True
    if not paper.lines:
        return None, False
    found, customers, refused = [], [], False  # (height, was one refused before it, value)
    for i, line in enumerate(paper.lines[:14]):
        if line.page != paper.lines[0].page or any(m["sign"] or re.search(r"[.,]\d\d$", m["number"]) for m, _ in paper.style.money(line.text)):
            break  # it stands above the first amount
        before = ""
        for a, b, text in paper.cells(i):
            box = line.box(a, b)
            beside, before = before, text
            name = text.strip(" *-_|~—=,'\"")
            if len(name) > 100 or _SOMEBODY_ELSE.fullmatch(beside) or _NOBODY.fullmatch(name):
                continue
            if _CUSTOMER.search(text.strip()):
                customers.append(box)
                continue
            if any(box[1] - c[3] < 4 * (c[3] - c[1]) and min(box[2], c[2]) - max(box[0], c[0]) > 0 for c in customers):
                continue  # the customer's name and address, under "Bill to"
            whole, name = name, _shop(name)
            letters = sum(ch.isalpha() for ch in name)
            short = i == a == 0 and paper.printed and _SHORT.fullmatch(name)  # a text reader sees such in every blot
            if not short and (letters < 4 or letters < 0.6 * len(name.replace(" ", "")) or not re.search(r"[^\W\d_]{3}", name) or len(name.split()) > 7):
                continue
            if _TITLE.fullmatch(name) or _SOMEBODY_ELSE.fullmatch(name) or is_us(name):
                continue
            if _NOT_A_NAME.search(name):
                refused = refused or not _SURELY_NONE.search(whole)
                continue
            a += text.index(name)
            value = paper.value(i, a, a + len(name), name)
            found.append((value.box[3] - value.box[1], not found and not refused, value))
    if not found:
        return None, False
    tallest = max(f[0] for f in found)
    # the first of the big ones: capitals and small letters differ by a third in height
    best = next((f for f in found if f[0] > 0.7 * tallest), found[0])
    return best[2], best[1]


# -- which number ----------------------------------------------------------------

_NO = r"\s*(?:number|num\b|no\b|nr\b|id\b|#)?[\s.:#]*"
_TOKEN = r"(?P<number>(?:[A-Z]{1,4} )?(?=[A-Z0-9/.-]*\d)[A-Z0-9][A-Z0-9/.-]*)(?![\w:%])"
_NUMBER = tuple(
    re.compile(p, re.I)
    for p in (
        r"\b(?:receipt|rcpt|credit (?:memo|note)|folio|bon)" + _NO + _TOKEN,
        r"(?<!for )(?<!original )\b(?:invoice|inv\b|bill|rechnung|rechnungsnummer|facture)" + _NO + _TOKEN,
        r"\b(?:check|ticket|trans(?:action)?|order|document|reference|ref)\b" + _NO + _TOKEN,
        r"^(?:no\.?|number)[\s.:#]*" + _TOKEN,
    )
)
_NUMBER_LABEL = re.compile(r"\b(invoice|bill|receipt|order|credit (memo|note)) ?(number|no\.?|#|id)\s*:?$", re.I)
_NUMBER_BESIDE = re.compile(r"\W*(invoice|bill|credit (memo|note)) ?(number|no\.?|#|id)?\W*", re.I)
_NOT_A_NUMBER = re.compile(r"\b(reg|gst|vat|card|acct|account|phone|tel|tax id|po|purchase order)\b", re.I)


def _is_number(paper: _Paper, text: str) -> bool:
    return len(text) < 30 and not re.search(r"\d[.,]\d\d$", text) and not list(_all_dates(text, True)) and not re.fullmatch(r"\d{1,2}[/.-]\d{1,2}", text)


def _numbers(paper: _Paper) -> list[Value]:
    """The paper's own number first, then a till's or an order's."""
    out = []
    for rank, pattern in enumerate(_NUMBER):
        for i in range(len(paper.lines)):
            cells = paper.cells(i)
            for n, (a, b, text) in enumerate(cells):
                # "Invoice #        1187": the number has a column of its own
                if rank == 1 and _NUMBER_BESIDE.fullmatch(text) and n + 1 < len(cells):
                    c, d, beside = cells[n + 1]
                    if re.fullmatch(_TOKEN, beside, re.I) and _is_number(paper, beside):
                        out.append(paper.value(i, c, d, beside))
                for m in pattern.finditer(text):
                    number = m["number"].rstrip(".-/")
                    if _is_number(paper, number) and not _NOT_A_NUMBER.search(text[: m.start()]):
                        start = a + m.start("number")
                        out.append(paper.value(i, start, start + len(number), number))
                if rank == 1 and (m := _NUMBER_LABEL.search(text)):
                    for j, c, d, below in paper.under(i, a + m.start(), a + m.end(), 1):
                        if re.fullmatch(_TOKEN, below, re.I) and _is_number(paper, below):
                            out.append(paper.value(j, c, d, below))
        if out:
            return out
    return out


def _two_numbers(paper: _Paper) -> bool:
    """Two invoices, or two receipts, in one file."""
    for pattern in _NUMBER[:2]:
        found = set()
        for i in range(len(paper.lines)):
            for _, _, text in paper.cells(i):
                for m in pattern.finditer(text):
                    number = m["number"].rstrip(".-/")
                    if _is_number(paper, number) and re.search(r"number|no\b|#|nr\b", text[m.start() : m.start("number")], re.I):
                        found.add(_bare(number))
        if len(found) > 1:
            return True
    return False


# -- when ------------------------------------------------------------------------

_MONTHS = {m: i for i, names in enumerate(
    ("jan", "feb", "mar mär", "apr", "may mai", "jun", "jul", "aug", "sep", "oct okt", "nov", "dec dez"), 1) for m in names.split()}
_DATE = re.compile(
    r"\b(?P<y1>20\d\d)[-/.](?P<m1>\d\d?)[-/.](?P<d1>\d\d?)\b"
    r"|(?<![\d/.-])(?P<a>\d\d?)(?P<sep>[/.-])(?P<b>\d\d?)(?P=sep)(?P<y2>20\d\d|\d\d)(?![\d/-])"
    r"|\b(?P<m3>[A-Za-z]{3,9})\.?[ /-](?P<d3>\d\d?)(?:st|nd|rd|th)?,?[ /-](?P<y3>20\d\d)\b"
    r"|\b(?P<d4>\d\d?)(?:st|nd|rd|th|\.)?[ ./-](?P<m4>[A-Za-zä]{3,9})[.,]?(?:[ ./-](?P<y4>20\d\d)"
    # a year of two digits only behind a hyphen or the like: "58  Nov 19, 2026" is no 58th
    r"|(?:(?<=-[A-Za-z]{3})-|(?<=/[A-Za-z]{3})/|(?<=\.[A-Za-z]{3})\.)(?P<y5>\d\d))\b"
)
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_LIKE_A_DATE = re.compile(rf"\b(?:\d{{1,2}}[ .,'/-]{{0,2}}{_MONTH}|{_MONTH}[ .,'/-]{{0,2}}\d{{1,2}})[ .,'/-]{{0,3}}\d{{2,4}}(?![\d.,])", re.I)  # "26DEC26", "DEC 26 14:03"
_DUE = re.compile(r"\bdue\b|\bpay(able)? by\b|\bfällig|\bzahlbar bis\b", re.I)
_OTHER_DATE = re.compile(
    r"return|valid|expir|\bpaid\b|received|\bperiod\b|\bafter\b|arrival|departure|\bentry\b|\bto$|\bfrom$|through|deliver|ship|charged|service|previous|\bas of\b|autopay|before|week|until|\bfor\b|\brev(ised|ision)?\b|visit|effective|\bsince\b|best by|member", re.I,
)
_ITS_DATE = re.compile(r"\b(date|dated|issued?|datum|rechnungsdatum|ordered on|date of issue)\b", re.I)
# of these words the date is surely the paper's; "Last service date" is some other day
_PLAIN_LABEL = re.compile(
    r"\W*((invoice|inv|bill(ing)?|statement|receipt|order|trans(action)?|sale|purchase|payment|trip|credit( memo| note)?|issue|document|folio)\W*)?(date|dated|datum|rechnungsdatum)( (of (issue|sale|purchase|payment|service)|issued|paid))?\W*"
    r"|(date )?issued?( on)?\W*|ordered on\W*", re.I,
)
# what may stand before the day of a sale. After any other word it is some other day: "Pump tested 10/14/2026"
_OF_THE_SALE = re.compile(
    r"(?i)(?:[\W\d_]|\b(?:date|day|time|datum|on|at|am|pm|sales?|sold|exit|approved|processed|trans?|trn|txn|transaction|purchased?|receipt|rcpt|order|ordered|placed|booked|invoice|bill|check|chk|ticket|tkt|table|tbl|server|cashier|csh|clerk|clk|oper|operator|op|assoc|emp|register|reg|lane|till|term|terminal"
    r"|store|str|pump|no|num|number|nr|ref|id|seq|batch|folio|customer|guest|copy|visa|mastercard|amex|discover|debit|credit|card|paid|payment|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b)*"
)
_BARE_DAY = re.compile(r"(?<![\d/.,-])\d\d?/\d\d?(?![\d/.,-])\W{1,6}\d\d?:\d\d|\d\d?:\d\d(?::\d\d)?(?: ?[ap]m)?\W{1,6}\d\d?/\d\d?(?![\d/.,-])", re.I)  # "12/23 14:02"
_AT_ONCE = re.compile(r"\b(?:due|payable)(?: and payable)? (?:(?:up)?on (?:receipt|presentation)|immediately)\b", re.I)
_DAYS = re.compile(
    r"\bnet ?(?P<a>\d{1,3})\b|\b(?:payable|due|payment|pay)(?: is)?(?: due)? (?:with)?in (?P<b>\d{1,3}) days\b(?![^.]*(?:%|discount|deduct|less))"
    r"|\b(?P<c>\d{1,3}) days,? net\b|\bn ?/ ?(?P<d>\d{1,3})\b", re.I,
)
# beside or under the word "Terms" fewer words are enough: "10 days", "COD"
_TERMS = re.compile(r"\W*(?:payment )?terms\b(?! (?:of|and|&|apply|on|are|begin)\b)(?P<said>.*)", re.I)
_TERMS_DAYS = re.compile(r"\W*(?P<a>\d{1,3}) days?(?: (?:from|after)(?: the)?(?: date of)?(?: invoice| bill| receipt)?(?: date)?)?\W*", re.I)
_TERMS_AT_ONCE = re.compile(r"\W*(?:(?:up)?on (?:receipt|delivery|presentation)|c\.?o\.?d\.?|(?:cash|collect) on delivery|(?:due |payable )?(?:now|immediate(?:ly)?))\W*", re.I)
# from the end of a month: other people count that in other ways
_MONTH_END = re.compile(r"\be\.?o\.?m\b|\bprox(?:imo)?\b|\bend of (?:the |this |next )?month\b|\bmonth[- ]end\b|\b(?:next|following) month\b", re.I)


def _all_dates(text: str, day_first: bool):
    """(match, date, could it be read the other way round)"""
    for m in _DATE.finditer(text):
        open_ = False
        if m["y1"]:
            y, mo, d = int(m["y1"]), int(m["m1"]), int(m["d1"])
        elif m["y2"]:
            y, a, b = int(m["y2"]), int(m["a"]), int(m["b"])
            y += 2000 if y < 100 else 0
            open_ = a <= 12 and b <= 12 and a != b
            day_leads = a > 12 or m["sep"] == "." or day_first and b <= 12
            mo, d = (b, a) if day_leads else (a, b)
        else:
            name, d, y = (m["m3"], int(m["d3"]), int(m["y3"])) if m["m3"] else (m["m4"], int(m["d4"]), int(m["y4"] or m["y5"]))
            y += 2000 if y < 100 else 0
            mo = _MONTHS.get(name.lower()[:3], 0)
        try:
            yield m, date(y, mo, d), open_
        except ValueError:
            pass


def another_day(text: str, day: date) -> bool:
    """Whether this text has a date, and none that can be read as `day`."""
    found = {found for way in (False, True) for _, found, _ in _all_dates(text, way)}
    return bool(found) and day not in found


def _dates(paper: _Paper, currency: str | None, kind: str = "receipt"):
    # 03/04/2026 is March 4 on a paper in dollars and April 3 on one in euros
    day_first = paper.style.comma or currency in ("EUR", "GBP", "AUD", "NZD")
    unclear = currency not in ("USD", None) and not day_first
    own, plain, due, unread, odd = [], [], [], False, False
    top = next((i for i, text in enumerate(paper.texts) if paper.style.money(text)), len(paper.lines))
    for i in range(len(paper.lines)):
        beside = ""
        for a, _, text in paper.cells(i):
            label, beside = beside, text
            end, seen = 0, list(_all_dates(text, day_first))
            unread = unread or len(seen) < sum((m["m3"] or m["m4"] or "may")[:3].lower() in _MONTHS for m in _DATE.finditer(text))  # 31/02/2026
            for m, day, open_ in seen:
                before = said = text[end : m.start()].strip()
                if i > top and not re.search(r"\w", said):
                    said = label  # further up the shop's name or its town stands beside the day
                end = m.end()
                if re.match(r"\W{1,4}\d\d?:\d\d", text[end:]):
                    said = ""  # "ASTORIA OR 12/23/2026 14:02": a clock stamps the sale
                found = (paper.value(i, a + m.start(), a + m.end(), day), not (open_ and unclear))
                if not re.search(r"\w", before) and re.fullmatch(r"[^\d]{3,30}", label) and (_ITS_DATE.search(label) or _DUE.search(label)):
                    before = label  # "Due date        01/14/2027": in a column of its own
                if not re.search(r"\w", before):
                    before = _label_above(paper, i, a + m.start(), a + m.end())
                if _DUE.search(before) and not re.search(r"\bafter\b", before, re.I):
                    due.append(found)
                elif _ITS_DATE.search(before):
                    own.append(found)
                    odd = odd or not _PLAIN_LABEL.fullmatch(before)
                    if kind == "receipt" and not (_PLAIN_LABEL.fullmatch(before) or _OF_THE_SALE.fullmatch(before)):
                        own[-1] = (found[0], False)  # "License issued 11/02/2026"
                elif not _OTHER_DATE.search(before):
                    plain.append((found[0], found[1] and (kind != "receipt" or bool(_OF_THE_SALE.fullmatch(said)))))
            rest = _DATE.sub(" ", text)
            unread = unread or bool(_BARE_DAY.search(rest)) or any(not _OTHER_DATE.search(rest[: m.start()]) and not _DUE.search(rest[: m.start()]) for m in _LIKE_A_DATE.finditer(rest))
    # beside the word "date"; else the only one there is
    if not own and len({v.value for v, _ in plain}) == 1:
        # and when a "26DEC26" could not be read, it may be another day than the paper's
        own = [(v, clear and not unread) for v, clear in plain]
    first = (own or [(None, False)])[0]
    sure = first[1] and len({v.value for v, _ in own}) == 1
    if odd and (unread or {v.value for v, _ in plain} - {v.value for v, _ in own}):
        sure = False  # and the day without a word may be the paper's
    if due:
        return first[0], sure, due[0][0], due[0][1] and len({v.value for v, _ in due}) == 1
    if first[0]:
        said = [*_terms(paper), *((i, 0, text, _DAYS.search, _AT_ONCE.search) for i, text in enumerate(paper.texts))]
        for i, a, text, days, at_once in said:
            if _MONTH_END.search(text):
                if days(text) or text is not paper.texts[i]:
                    break  # it says when, and that is not N days
            elif m := days(text):
                day = first[0].value + timedelta(int(next(filter(None, m.groups()))))
                return first[0], sure, paper.value(i, a + m.start(), a + m.end(), day), sure
            elif m := at_once(text):
                return first[0], sure, paper.value(i, a + m.start(), a + m.end(), first[0].value), sure
    return first[0], sure, None, False


def _terms(paper: _Paper):
    """What stands beside or under "Terms", asked in the short way that is enough there, then as anywhere else."""
    for i in range(len(paper.lines)):
        cells = paper.cells(i)
        for n, (a, b, text) in enumerate(cells):
            if not (m := _TERMS.fullmatch(text)):
                continue
            if re.search(r"\w", m["said"]):
                found = [(i, a + m.start("said"), m["said"])]
            else:
                found = [(i, c, beside) for c, _, beside in cells[n + 1 : n + 2]] + [(j, c, below) for j, c, _, below in paper.under(i, a, b, 1)]
            for j, c, said in found:
                yield j, c, said, _TERMS_DAYS.fullmatch, _TERMS_AT_ONCE.fullmatch
                yield j, c, said, _DAYS.search, _AT_ONCE.search


def _label_above(paper: _Paper, i: int, a: int, b: int) -> str:
    """The column's heading, for a date without a word of its own before it."""
    line = paper.lines[i]
    x0, _, x1, _ = line.box(a, b)
    for j in (i - 1,):
        if j < 0 or paper.lines[j].page != line.page:
            break
        for c, d, text in paper.cells(j):
            left, _, right, _ = paper.lines[j].box(c, d)
            if min(right, x1) - max(left, x0) > 0.3 * min(right - left, x1 - x0) and not _DATE.search(text):
                return text if re.fullmatch(r"[^\d]{3,30}", text) else ""
    return ""


# -- how much ----------------------------------------------------------------------


def _name(label: str) -> str | None:
    return next((name for name, p in _LABELS if p.search(label)), None)


def _sorted_amounts(paper: _Paper):
    """Every line's amount under what its label calls it; "" is a line without a known label: a thing bought."""
    out = {name: [] for name in ("", "skip", "sub", "tax", "tip", "less", "more", "due", "paid", "total")}
    open_ = []  # labels of a tip, a total or a coupon with nothing readable beside them
    twice = False
    taken = set()  # lines that are the amount of a label above them
    heading = re.compile(r"\b(description|qty|quantity|rate|price|unit)\b", re.I)
    for i, line in enumerate(paper.lines):
        found = paper.style.money(line.text)
        if found:
            label = line.text[: found[0][0].start()].strip()
            m, value = found[-1]
            if len(re.findall(r"\bsub\s*-?total|(?<!sub)(?<!sub )(?<!sub-)\btotal\b", line.text, re.I)) > 1 and len(found) > 1 and not re.search(r"\btotal\b.*\btotal\b", label, re.I):
                twice = True
            name = _name(label) or ""
            a, b = m.span()
            out[name].append(Amount(i, value, line.text[a:b].strip(), line, a, b))
            continue
        if heading.search(line.text):  # "Qty  Rate  Total" stands over things, not over a total
            continue
        for a, b, text in paper.cells(i):
            name, end = _name(text), 0
            if name in ("sub", "tax", "tip", "due", "total", "less"):
                end = max(m.end() for known, p in _LABELS if known == name for m in p.finditer(text))
            # written by hand and read without its point, "Tip 5 00": something is there, and nobody knows what
            if re.fullmatch(r"\W*(tip|gratuity|(grand )?total)\b[\W\d_]*\d[\W\d_]*", text, re.I):
                open_.append((i, name))
            # a label ends its cell; "Balance due upon receipt" is a sentence
            if not end or re.search(r"\d", text) or len(text.split()) > 5 or re.search(r"[^\W\d_]{3}", text[end:]):
                continue
            under = next(((j, c, below, got) for j, c, _, below in paper.under(i, a, b, 1) if (got := paper.style.money(below))), None)
            if under and not re.search(r"\w", under[2][: under[3][0][0].start()]):
                j, c, _, got = under
                m, value = got[-1]
                out[name].append(Amount(j, value, m[0].strip(), paper.lines[j], c + m.start(), c + m.end()))
                taken.add(j)
            elif name in ("tip", "total", "due", "less") and not re.search(r"\bsale\W*$", text, re.I) and not re.search(r"\d{4}|\d[/-]\d|\d\.\d+\.\d", line.text):
                open_.append((i, name))
    out[""] = [x for x in out[""] if x.at not in taken]
    return out, open_, twice


def _amounts(paper: _Paper, out: Facts) -> None:
    by, open_, out.more_than_one = _sorted_amounts(paper)
    subs, taxes, tips = by["sub"], by["tax"], by["tip"]
    totals = [t for t in by["total"] + by["due"] if t.value]
    proofs = _proofs(by, totals)
    if len({p["total"].value for p in proofs}) > 1 and _apart(proofs):
        out.more_than_one = True
        return

    def value(amounts: list[Amount]) -> Value | None:
        if not amounts:
            return None
        first = amounts[0]
        return Value(" + ".join(a.printed for a in amounts), sum((a.value for a in amounts), ZERO), first.line.page, first.line.box(first.a, first.b))

    if proofs:
        best = max(proofs, key=lambda p: (len(p["tip"]), len(p["taxes"]), bool(p["sub"]), p["total"].at))
        total = best["total"]
        out.subtotal, out.tax, out.tip, out.total = value(best["sub"]), value(best["taxes"]), value(best["tip"]), value([total])
        out.adds = True
        sure = _nothing_against(by, best["first"], total)
        if out.kind != "bill" and (other := _another_sum(by, total, out.currency)):
            sure, out.against = False, other.line.text
        if out.kind == "bill" and _is_paid(by, total):  # the amount stands, and nobody owes it any more
            out.sure["kind"] = out.sure["paid"] = False
        # An amount under the total that has no name here and did not stand above:
        # "Prepaid $50.00", "Cashback $20.00". The tips a receipt suggests have a
        # percent, and "There is a $35.00 fee for returned checks" is a sentence.
        above = {abs(x.value) for some in by.values() for x in some if x.at <= total.at}
        below = [x for x in by[""] if x.value and x.at > total.at and "%" not in x.line.text and _is_ours(x, out.currency) and _is_short(x)]
        if out.kind == "bill":  # "Please send $45.00", "After insurance, your share is $45.00"
            below += [x for some in by.values() for x in some if x.value and x.at > total.at and _ASKS_FOR.search(x.line.text)]
        sure = sure and {abs(x.value) for x in below} <= above
        if tips and not best["tip"] or any(i > best["last"] for i, _ in open_):
            # a tip or a second total written by hand under the printed one:
            # the money that left the bank is another amount than the one that adds up
            out.adds, sure = None, False
            if tips:
                out.total = None
        # "Balance due   $ 7 9 . 0 0": nobody could say how much, but it is asked for under this total
        sure = sure and not any(_is_torn(paper, i) for i in range(total.at, len(paper.lines)))
        out.sure |= {"subtotal": True, "tax": True, "tip": True, "total": sure}
        return

    values = {t.value for t in totals}
    parts = bool(subs or taxes)
    if parts and totals:
        out.adds = False
    if paper.printed or out.adds is not False:
        out.subtotal, out.tax, out.tip = (value(some) if len(some) == 1 else None for some in (subs, taxes, tips))
    if not totals and not parts:
        paid = [p for p in by["paid"] if p.value > 0]
        values, totals = {p.value for p in paid}, paid
    if len(values) == 1 and not any(name == "total" for _, name in open_):
        total = totals[-1]
        # Read from a picture, a total its own parts speak against is a digit
        # read wrong, unless the paper says the same amount twice.
        again = sum(abs(x.value) == abs(total.value) for some in by.values() for x in some)
        # and so does the change: "CASH 20.00  CHANGE 4.33" under 15.67
        change = [x.value for x in by["skip"] if re.search(r"\bchange\b", x.line.text, re.I)]
        again += any(x.value - back == total.value for x in by["skip"] if _HANDED_OVER.search(x.line.text) for back in change)
        if paper.printed or not parts or again > 1:
            out.total = value([total])


def _proofs(by: dict, totals: list[Amount]) -> list[dict]:
    """Every way the printed parts give a printed total: from the subtotal,
    else from the lines themselves. (A subtotal may be read badly, or be the
    net amount of a price that has its tax inside.)"""
    from_subtotal = [([s], [m for m in by["more"] if m.at > s.at], [x for x in by["less"] if x.at > s.at], s.value, totals) for s in by["sub"]]
    from_lines = []
    # a total may also stand in a box above the lines
    for end in {t.at for t in totals} | {1 + max((x.at for some in by.values() for x in some), default=0)}:
        things = [x for name in ("", "more", "less") for x in by[name] if x.at < end]
        if things:
            base = sum((-abs(x.value) if x in by["less"] else x.value for x in things), ZERO)
            from_lines.append(([], [], [], base, [t for t in totals if t.at <= end]))
    out = _sums(by, from_subtotal) or _sums(by, from_lines)
    # a coupon after the total, and what was paid is less by just that
    for p in out:
        for x in by["less"]:
            left = p["total"].value - abs(x.value)
            for paid in by["paid"] + by["due"]:
                if p["last"] < x.at < paid.at and paid.value == left:
                    return [{**p, "total": paid, "last": paid.at}]
    return out


def _sums(by: dict, bases: list) -> list[dict]:
    out = []
    taxes, tips = by["tax"][:8], by["tip"][:3]
    ways = [t for k in range(len(taxes), -1, -1) for t in combinations(taxes, k)] if len(taxes) <= 5 else [tuple(taxes), ()]
    for sub, more, less, base, totals in bases:
        after = sum((m.value for m in more), ZERO) - sum((abs(x.value) for x in less), ZERO)
        for tax in ways:
            if not tax and any(t.value for t in taxes):
                continue  # printed tax that is in no sum is no proof
            for tip in [(), *((t,) for t in tips)]:
                for extra in {after, ZERO}:
                    amount = base + sum((t.value for t in (*tax, *tip)), ZERO) + extra
                    for t in totals:
                        if t.value == amount and not (sub and t.at == sub[0].at):
                            out.append({"sub": sub, "taxes": list(tax), "tip": list(tip), "total": t, "first": (sub or [t])[0].at, "last": t.at})
    return out


def _apart(proofs: list[dict]) -> bool:
    """Two sums one after the other, each with its own subtotal."""
    ends = sorted({(p["first"], p["last"]) for p in proofs if p["sub"]})
    return any(b[0] > a[1] for a, b in zip(ends, ends[1:]))


def _is_paid(by: dict, total: Amount) -> bool:
    """A bill with nothing left to pay, or with a payment under its total. One of last month's bill is none of this one."""
    before = {abs(x.value) for x in by["skip"]}
    return any(x.value == 0 and (x.at > total.at or re.search(r"\bdue\b", x.line.text, re.I)) for x in by["due"]) or any(
        x.value and x.at > total.at and abs(x.value) not in before and not re.search(r"\bon account\b", x.line.text, re.I) for x in by["paid"]
    )


def _is_ours(x: Amount, currency: str | None) -> bool:
    """An amount with cents in the paper's own money: "EUR 1,104.00" under a total in dollars is there for information."""
    named = re.search(r"[A-Z]{3}|[€£¥]", x.printed)
    return bool(re.search(r"[.,]\d\d\b", x.printed)) and (named is None or named[0] == currency)


# a sign of money and figures, or figures with a hole before their cents. "$5/lb" and "$1.50 per page" are prices of something.
_LIKE_MONEY = re.compile(r"[$€£¥] ?[\w.,]{0,30}\d[\w.,]{0,30}(?![\w.,]| ?(?:[/%-]|(?:per|an?|each|million|billion|off)\b))|(?<![\w.,/-])\d+ [.,] ?\d ?\d(?!\d)", re.I)


def _is_torn(paper: _Paper, i: int) -> bool:
    """Whether the line has what looks like an amount and gives none."""
    whole = [m.span() for m, _ in paper.style.money(paper.texts[i])]
    return any(all(m.end() <= a or b <= m.start() for a, b in whole) for m in _LIKE_MONEY.finditer(paper.texts[i]))


_ASKS_FOR = re.compile(r"\bplease (send|pay|remit)\b|\byou owe\b|\byour (share|portion|responsibility)\b|^\W*pay (only )?\$", re.I)


def _is_short(x: Amount) -> bool:
    return any(a < x.b <= b and len(x.line.text[a:b].split()) <= 6 for a, b in x.line.cells)


# beside these an amount under the total takes nothing from it and adds nothing: "You saved 3.20", "Points balance 1,204.00"
_FOR_INFORMATION = re.compile(
    r"\bsav(ed|ings?)\b(?! card)|suggest|\bchange\b|\bprevious\b|\bprior\b|forward\b|\bhours\b|\bsold\b|\b(earn(ed)?|balance|next|until)\b|\bytd\b|year[- ]to[- ]date|\bto date\b|\bbefore (sales )?tax\b|\bcontract\b|\bretainage\b"
    r"|\bminimum\b|\blimit\b|\bafter\b|\bif paid\b|\blate\b|\bthis page\b|\bper \w+$|\breturned checks\b|\bcash (price|discount)\b", re.I,
)
_HANDED_OVER = re.compile(r"\bcash\b(?! ?back)|\btender", re.I)


def _another_sum(by: dict, total: Amount, currency: str | None) -> Amount | None:
    """What a receipt takes from its total or adds to it further down: "Card
    surcharge 3% 3.00", "Rewards points -20.00", "You paid 0.00"."""
    for x in by["paid"]:
        if x.value == 0 and x.at > total.at and re.search(r"\b(paid|charged)\b(?! (by|with))", x.line.text, re.I):
            return x
    above = {abs(x.value) for some in by.values() for x in some if x.at <= total.at}
    for x in by["more"] + by["skip"]:
        given = _HANDED_OVER.search(x.line.text) and abs(x.value) > total.value - Decimal("0.05")  # a note, and change for it
        if x.at > total.at and x.value and abs(x.value) not in above and not (given or _FOR_INFORMATION.search(x.line.text)) and x.line.text.count("%") < 2 and _is_ours(x, currency) and _is_short(x):
            return x
    return None


def _nothing_against(by: dict, first: int, total: Amount) -> bool:
    """Another amount to pay, or another amount paid, is something a person must look at."""
    if any(x.at > total.at for x in by["less"]):  # a coupon taken off after the total
        return False
    if not by["less"] and any(abs(x.value) > abs(total.value) for x in by[""] if x.at < total.at and re.search(r"[.,]\d\d$", x.printed)):
        return False  # a thing that costs more than all of them: a digit was lost
    if len({x.value for x in by["sub"]}) > 1:
        return False  # the other subtotal is another paper's, or another part's
    # a payment of last month's bill is none of this one, and a "gift card" among the things was bought
    before = {abs(x.value) for x in by["skip"]}
    others = [x for x in by["due"] if x.value] + [x for x in by["paid"] if x.value and x.at > first and abs(x.value) not in before]
    # "Total monthly charges" above the total is a part of it; one above the subtotal is another paper's
    others += [x for x in by["total"] if x.value and (x.at > total.at or x.at < first < total.at or abs(x.value) > abs(total.value))]
    return {abs(x.value) for x in others} <= {abs(total.value)}
