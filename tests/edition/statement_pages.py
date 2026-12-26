"""Made-up statements of made-up banks as pages of words, each with the truth
beside it. No PDF: a page is what the reader hands on, words with places.

Every layout is invented. Not a test itself: test_statement_read.py uses it."""

from collections import namedtuple
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

W, H = 612, 792
OUT = ["HARBOR FUEL 114 PORTLAND ME", "BLUE KETTLE CAFE", "NORTHGATE OFFICE SUPPLY", "CITY WATER DEPT ONLINE PMT", "TALLPINE INSURANCE PREMIUM",
       "RIVERBEND HARDWARE #22", "PARCELWAY SHIPPING 8004410", "LUMEN PHONE CO AUTOPAY", "SQ *JOES TRUCK WASH", "WEB HOSTING ANNUAL 12.00 USD"]  # fmt: skip
IN = ["ACH CREDIT PINE STREET DENTAL INV 2041", "MOBILE DEPOSIT", "CARD SETTLEMENT BATCH 0091", "ACH CREDIT OAK & ELM LLC"]
Word = namedtuple("Word", "text x0 y0 x1 y1")
_NARROW = {**dict.fromkeys(" .,:;/|!()-'", 0.3), **dict.fromkeys("ijlIt", 0.26), **dict.fromkeys("mMwW@%", 0.88)}


def _wide(text, size):
    return size * sum(_NARROW.get(ch, 0.68 if ch.isupper() else 0.556) for ch in text)


class Page:
    """Draws words where a statement would. `ink`: boxes as tight as the letters
    are, as a text reader gives them, on a page measured in dots."""

    def __init__(self, ink=False):
        self.y, self.n, self.on_new, self.size, self.ink = H - 50, 1, None, 9, ink
        self.pages = []
        self._page()

    def _page(self):
        k = 2.6 if self.ink else 1
        self.pages.append(SimpleNamespace(n=self.n, width=W * k, height=H * k, source="scan" if self.ink else "text", turned=0, words=[], unseen={}, ocr=None))

    def text(self, x, s, right=False, size=None, bold=False, dy=0):
        size = size or self.size
        x -= _wide(s, size) if right else 0
        base = H - (self.y + dy)
        for word in s.split(" "):
            wide = _wide(word, size)
            if word:
                low = 0.21 if set(word) & set("gjpqy,") else 0
                y0, y1 = (base - 0.72 * size, base + low * size) if self.ink else (base - 0.93 * size, base + 0.22 * size)
                k = 2.6 if self.ink else 1
                self.pages[-1].words.append(Word(word, x * k, y0 * k, (x + wide) * k, y1 * k))
            x += wide + _wide(" ", size)

    def down(self, h=12):
        self.y -= h
        if self.y < 60:
            self.y = 30
            self.text(W - 50, f"Page {self.n}", right=True, size=7)
            self.n += 1
            self._page()
            self.y = H - 50
            if self.on_new:
                self.on_new()


def money(a, style="plain"):
    s = f"{abs(a):,.2f}"
    if style == "abs" or a >= 0:
        return s
    return {"plain": "-" + s, "trail": s + "-", "paren": f"({s})", "dollar": "-$" + s}[style]


def lines(rng, n, start, end, checks=True):
    days = (end - start).days
    out = []
    for i in range(n):
        d = start + timedelta(days=rng.randint(0, days))
        k = rng.random()
        if k < 0.25:
            out.append([d, rng.choice(IN), D(rng.randint(5000, 250000)) / 100, None])
        elif k < 0.35 and checks:
            no = 1050 + i
            out.append([d, f"CHECK {no}", -D(rng.randint(5000, 90000)) / 100, str(no)])
        else:
            out.append([d, rng.choice(OUT), -D(rng.randint(300, 30000)) / 100, None])
    out.sort(key=lambda r: r[0])
    return out


def truth(rows, opening, start, end, last4, kind="bank", **more):
    return {
        "kind": kind,
        "last4": last4,
        "start": str(start),
        "end": str(end),
        "opening": str(opening),
        "closing": str(opening + sum(r[2] for r in rows)),
        "lines": [[str(r[0]), str(r[2]), r[1], r[3]] for r in rows],
        **more,
    }


def signed(rng, ink=False):  # one signed amount, running balance, full dates, page breaks with the heading again
    s, e = date(2026, 9, 1), date(2026, 9, 30)
    rows, op = lines(rng, 80, s, e), D("5230.11")
    p = Page(ink)
    p.text(50, "Harbor Trust (a made-up bank)", size=14, bold=True)
    p.down(20)
    p.text(50, "Business Checking   Account number: XXXXXX4417")
    p.down()
    p.text(50, "Statement period 09/01/2026 - 09/30/2026")
    p.down(20)
    p.text(50, "Beginning balance on 09/01/2026")
    p.text(560, "$" + money(op), right=True)
    p.down()
    p.text(50, "Ending balance on 09/30/2026")
    p.text(560, "$" + money(op + sum(r[2] for r in rows)), right=True)
    p.down(20)

    def head():
        for x, t, r in ((50, "Date", 0), (120, "Description", 0), (480, "Amount", 1), (560, "Balance", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(14)

    p.on_new = head
    head()
    b = op
    for d, t, a, _ in rows:
        b += a
        p.text(50, f"{d:%m/%d/%Y}")
        p.text(120, t)
        p.text(480, money(a), right=True)
        p.text(560, money(b), right=True)
        p.down()
    return p.pages, [truth(rows, op, s, e, "4417")]


def columns(rng, ink=False):  # withdrawals | deposits | balance, no year, over New Year, balance once a day, brought forward
    s, e = date(2025, 12, 12), date(2026, 1, 11)
    rows, op = lines(rng, 60, s, e), D("812.40")
    p = Page(ink)
    p.text(50, "Cedar Valley Credit Union (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Statement of account ending in 0932, December 12, 2025 through January 11, 2026")
    p.down(24)

    def head():
        for x, t, r in ((50, "Date", 0), (100, "Transaction details", 0), (400, "Withdrawals", 1), (480, "Deposits", 1), (560, "Balance", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(14)

    b = op

    def again():
        head()
        p.text(100, "Balance brought forward")
        p.text(560, money(b), right=True)
        p.down()

    head()
    p.text(50, f"{s:%b} {s.day}")
    p.text(100, "Opening balance")
    p.text(560, money(op), right=True)
    p.down()
    p.on_new = again
    for i, (d, t, a, _) in enumerate(rows):
        b += a
        p.text(50, f"{d:%b} {d.day}")
        p.text(100, t)
        p.text(480 if a > 0 else 400, money(a, "abs"), right=True)
        if i + 1 == len(rows) or rows[i + 1][0] != d:
            p.text(560, money(b), right=True)
        p.down()
    p.text(100, "Closing balance", bold=True)
    p.text(560, money(b), right=True)
    p.down()
    return p.pages, [truth(rows, op, s, e, "0932")]


def sections(rng, ink=False):  # sections with totals, checks three abreast, daily balances beside, no running balance
    s, e = date(2026, 10, 1), date(2026, 10, 31)
    rows, op = lines(rng, 70, s, e), D("10250.00")
    dep = [r for r in rows if r[2] > 0]
    chk = [r for r in rows if r[3]]
    wd = [r for r in rows if r[2] < 0 and not r[3]]
    for r in wd[:3]:
        r[1] += " CARD 5521 REF 000123456789"
    p = Page(ink)
    p.text(50, "Summit & Shore Bank (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Account number 000 123 7781")
    p.text(400, "October 1, 2026 to October 31, 2026")
    p.down(22)
    p.text(50, "Account summary", bold=True, size=11)
    p.down(14)
    cl = op + sum(r[2] for r in rows)
    for t, a in (
        ("Beginning balance", op),
        (f"Deposits and other credits ({len(dep)})", sum(r[2] for r in dep)),
        (f"Withdrawals and other debits ({len(wd)})", sum(r[2] for r in wd)),
        (f"Checks paid ({len(chk)})", sum(r[2] for r in chk)),
        ("Ending balance", cl),
    ):
        p.text(50, t)
        p.text(350, money(a), right=True)
        p.down()
    p.down(10)
    for title, rs in (("Deposits and other credits", dep), ("Withdrawals and other debits", wd)):
        p.text(50, title, bold=True, size=11)
        p.down(14)

        def head(title=title):
            p.text(50, "Date", bold=True)
            p.text(100, "Description", bold=True)
            p.text(560, "Amount", right=True, bold=True)
            p.down(13)

        def cont(title=title, head=head):
            p.text(50, title + " (continued)", bold=True, size=11)
            p.down(14)
            head()

        head()
        p.on_new = cont
        for d, t, a, _ in rs:
            words = t.split()
            p.text(50, f"{d:%m/%d}")
            p.text(560, money(a, "abs"), right=True)
            if len(words) > 6:
                p.text(100, " ".join(words[:6]))
                p.down(10)
                p.text(100, " ".join(words[6:]))
            else:
                p.text(100, t)
            p.down()
        p.text(50, "Total " + title.lower(), bold=True)
        p.text(560, "$" + money(sum(r[2] for r in rs), "abs"), right=True, bold=True)
        p.on_new = None
        p.down(22)
    p.text(50, "Checks paid", bold=True, size=11)
    p.down(14)
    for k in range(3):
        for x, t, r in ((50, "Check", 0), (100, "Date", 0), (190, "Amount", 1)):
            p.text(x + 180 * k, t, right=bool(r), bold=True)
    p.down(13)
    for i in range(0, len(chk), 3):
        for k, (d, t, a, no) in enumerate(chk[i : i + 3]):
            p.text(50 + 180 * k, no)
            p.text(100 + 180 * k, f"{d:%m/%d}")
            p.text(190 + 180 * k, money(a, "abs"), right=True)
        p.down()
    p.text(50, "Total checks paid", bold=True)
    p.text(560, "$" + money(sum(r[2] for r in chk), "abs"), right=True)
    p.down(22)
    p.text(50, "Daily ending balance", bold=True, size=11)
    p.down(14)
    b, daily = op, {}
    for r in rows:
        b += r[2]
        daily[r[0]] = b
    ds = list(daily.items())
    for i in range(0, len(ds), 3):
        for k, (d, b) in enumerate(ds[i : i + 3]):
            p.text(50 + 180 * k, f"{d:%m/%d}")
            p.text(190 + 180 * k, money(b), right=True)
        p.down()
    return p.pages, [truth(rows, op, s, e, "7781")]


def card(rng, ink=False):  # credit card: two dates, purchases up, payments with a minus or CR, last year's dates, fees, interest
    s, e = date(2025, 12, 15), date(2026, 1, 14)
    buys = [[r[0], r[1], -abs(r[2]), None] for r in lines(rng, 35, s, e - timedelta(days=2), checks=False)]
    pays = [[date(2026, 1, 3), "ONLINE PAYMENT THANK YOU", D("900.00"), None], [date(2026, 1, 9), "RIVERBEND HARDWARE #22 RETURN", D("45.10"), None]]
    fees = [[e, "INTEREST CHARGE ON PURCHASES", D("-14.88"), None]]
    op = D("-1204.55")
    rows = pays + buys + fees
    p = Page(ink)
    p.text(50, "Birchwood Card Services (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Card ending in 5521")
    p.text(300, "Statement closing date 01/14/26   12/15/25 - 01/14/26")
    p.down(22)
    cl = op + sum(r[2] for r in rows)
    for t, a in (
        ("Previous balance", -op),
        ("Payments and credits", -sum(r[2] for r in pays)),
        ("Purchases", -sum(r[2] for r in buys)),
        ("Interest charged", D("14.88")),
        ("New balance", -cl),
    ):
        p.text(50, t)
        p.text(300, money(a, "dollar") if a < 0 else "$" + money(a), right=True)
        p.down()
    p.text(50, "Minimum payment due")
    p.text(300, "$35.00", right=True)
    p.down()
    p.text(50, "Credit limit")
    p.text(300, "$12,000.00", right=True)
    p.down(22)

    def head():
        for x, t, r in ((50, "Trans Date", 0), (110, "Post Date", 0), (170, "Merchant name or transaction description", 0), (560, "$ Amount", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(14)

    head()
    p.on_new = head
    for title, rs in (("PAYMENTS AND OTHER CREDITS", pays), ("PURCHASES", buys), ("INTEREST CHARGED", fees)):
        p.text(50, title, bold=True)
        p.down(13)
        for d, t, a, _ in rs:
            q = min(d + timedelta(days=1), e)
            p.text(50, f"{d:%m/%d}")
            p.text(110, f"{q:%m/%d}")
            p.text(170, t)
            p.text(560, money(-a), right=True)
            p.down()
        p.down(6)
    p.text(50, "2026 totals year-to-date", bold=True)
    p.down()
    p.text(50, "Total interest charged in 2026")
    p.text(300, "$14.88", right=True)
    p.down()
    t = truth(rows, op, s, e, "5521", kind="card")
    return p.pages, [t]


def wording(rng, ink=False):  # "Money out / Money in", day-month, trailing minus balance, wrapped lines, a break inside a wrap, amount-like words
    s, e = date(2026, 8, 1), date(2026, 8, 31)
    rows, op = lines(rng, 48, s, e, checks=False), D("150.00")
    for i, r in enumerate(rows):
        if i % 4 == 0:
            r[1] += " VALUE 03 AUG FOREIGN 25.00 EUR AT 1.0912"
    p = Page(ink)
    p.size = 8.5
    p.text(50, "Quayside Business Account (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Account no. 55-20017-3305")
    p.text(330, "Period covered: 1 August 2026 to 31 August 2026")
    p.down(24)

    def head():
        for x, t, r in ((45, "Posting", 0), (110, "Particulars", 0), (400, "Money out", 1), (480, "Money in", 1), (565, "Account", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(10)
        p.text(45, "date", bold=True)
        p.text(565, "balance", right=True, bold=True)
        p.down(14)

    head()
    p.on_new = head
    p.text(110, "Start balance")
    p.text(565, money(op, "trail"), right=True)
    p.down()
    b = op
    for d, t, a, _ in rows:
        b += a
        w = t.split()
        first, rest = " ".join(w[:5]), w[5:]
        p.text(45, f"{d:%d %b}")
        p.text(110, first)
        p.text(480 if a > 0 else 400, money(a, "abs"), right=True)
        p.text(565, money(b, "trail"), right=True)
        while rest:
            p.down(10)
            p.text(110, " ".join(rest[:5]))
            rest = rest[5:]
        p.down(13)
    p.text(110, "End balance")
    p.text(565, money(b, "trail"), right=True)
    p.down()
    return p.pages, [truth(rows, op, s, e, "3305")]


def two_accounts(rng, ink=False):  # two accounts in one file, parentheses, "$" apart, pending lines at the end
    p, ts = Page(ink), []
    s, e = date(2026, 7, 1), date(2026, 7, 31)
    p.text(50, "Maple County Savings (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Combined statement  Jul 1, 2026 - Jul 31, 2026")
    p.down(22)
    for name, last4, op, n in (("Operating account", "2210", D("3000.00"), 22), ("Reserve savings", "8890", D("20000.00"), 5)):
        rows = lines(rng, n, s, e, checks=False)
        p.text(50, f"{name} ending in {last4}", bold=True, size=11)
        p.down(16)
        for x, t, r in ((50, "Date", 0), (110, "Description", 0), (470, "Amount", 1), (560, "Balance", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(14)
        p.text(110, "Beginning balance")
        p.text(560, money(op), right=True)
        p.down()
        b = op
        for d, t, a, _ in rows:
            b += a
            p.text(50, f"{d:%m/%d/%y}")
            p.text(110, t)
            p.text(415, "$")
            p.text(470, money(a, "paren"), right=True)
            p.text(560, money(b, "paren"), right=True)
            p.down()
        p.text(110, "Ending balance")
        p.text(560, money(b), right=True)
        p.down(24)
        ts.append(truth(rows, op, s, e, last4))
    p.text(50, "Pending transactions (not yet posted)", bold=True, size=11)
    p.down(14)
    p.text(50, "07/31/26")
    p.text(110, "HARBOR FUEL 114 PORTLAND ME")
    p.text(470, "(38.00)", right=True)
    p.down()
    return p.pages, ts


def nothing(rng, ink=False):
    p = Page(ink)
    s, e = date(2026, 6, 1), date(2026, 6, 30)
    p.text(50, "Harbor Trust (a made-up bank)", size=14, bold=True)
    p.down(20)
    p.text(50, "Account number: XXXXXX4417  Statement period 06/01/2026 - 06/30/2026")
    p.down(20)
    p.text(50, "Beginning balance")
    p.text(560, "$100.00", right=True)
    p.down()
    p.text(50, "Ending balance")
    p.text(560, "$100.00", right=True)
    p.down(20)
    p.text(50, "No activity this period")
    return p.pages, [truth([], D(100), s, e, "4417")]


def tampered(rng, ink=False):  # one amount was changed: must never be ready
    p = Page(ink)
    s, e = date(2026, 5, 1), date(2026, 5, 31)
    rows, op = lines(rng, 12, s, e), D("900.00")
    p.text(50, "Harbor Trust (a made-up bank)", size=14, bold=True)
    p.down(20)
    p.text(50, "Account number: XXXXXX4417  Statement period 05/01/2026 - 05/31/2026")
    p.down(20)
    p.text(50, "Beginning balance")
    p.text(560, money(op), right=True)
    p.down()
    p.text(50, "Ending balance")
    p.text(560, money(op + sum(r[2] for r in rows)), right=True)
    p.down(20)
    for x, t, r in ((50, "Date", 0), (120, "Description", 0), (480, "Amount", 1)):
        p.text(x, t, right=bool(r), bold=True)
    p.down(14)
    for i, (d, t, a, _) in enumerate(rows):
        p.text(50, f"{d:%m/%d}")
        p.text(120, t)
        p.text(480, money(a + (D(100) if i == 5 else 0)), right=True)
        p.down()
    t = truth(rows, op, s, e, "4417")
    t["must_fail"] = True
    t["bad_line"] = 5
    return p.pages, [t]


def once_a_day(rng, ink=False):  # the date printed once for a day, the balance once at its end, no summary of the period's sums
    s, e = date(2026, 3, 1), date(2026, 3, 31)
    rows, op = lines(rng, 75, s, e, checks=False), D("4410.02")
    p = Page(ink)
    p.text(50, "Larkfield Bank (made up)", size=13, bold=True)
    p.down(18)
    p.text(50, "Account number 4455 6677 1200")
    p.text(330, "Statement period: March 1, 2026 through March 31, 2026")
    p.down(24)

    def head():
        for x, t, r in ((50, "Date", 0), (100, "Description", 0), (400, "Debits", 1), (480, "Credits", 1), (560, "Balance", 1)):
            p.text(x, t, right=bool(r), bold=True)
        p.down(14)

    head()
    p.on_new = head
    p.text(100, "Previous balance")
    p.text(560, money(op), right=True)
    p.down()
    b = op
    for i, (d, t, a, _) in enumerate(rows):
        b += a
        if i == 0 or rows[i - 1][0] != d:
            p.text(50, f"{d:%b %d}")
        p.text(100, t)
        p.text(480 if a > 0 else 400, money(a, "abs"), right=True)
        if i + 1 == len(rows) or rows[i + 1][0] != d:
            p.text(560, money(b), right=True)
        p.down()
    p.text(100, "Ending balance")
    p.text(560, money(b), right=True)
    p.down()
    return p.pages, [truth(rows, op, s, e, "1200")]


def newest_first(rng, ink=False):  # printed from the website: newest line first, no sign on any amount, only the balance says which way
    s, e = date(2026, 4, 1), date(2026, 4, 30)
    rows, op = lines(rng, 45, s, e, checks=False), D("77.77")
    p = Page(ink)
    p.text(50, "Harbor Trust (a made-up bank)", size=13, bold=True)
    p.down(18)
    p.text(50, "Checking account ending in 4417   04/01/2026 - 04/30/2026")
    p.down(18)
    p.text(50, "Opening balance")
    p.text(200, "$" + money(op), right=True)
    p.down()
    p.text(50, "Closing balance")
    p.text(200, "$" + money(op + sum(r[2] for r in rows)), right=True)
    p.down(20)
    for x, t, r in ((50, "Date", 0), (120, "Description", 0), (480, "Amount", 1), (560, "Balance", 1)):
        p.text(x, t, right=bool(r), bold=True)
    p.down(14)
    b, shown = op, []
    for r in rows:
        b += r[2]
        shown.append((r, b))
    for (d, t, a, _), b in reversed(shown):
        p.text(50, f"{d:%m/%d/%Y}")
        p.text(120, t)
        p.text(480, money(a, "abs"), right=True)
        p.text(560, money(b), right=True)
        p.down()
    return p.pages, [truth(rows, op, s, e, "4417")]


ALL = [once_a_day, newest_first, signed, columns, sections, card, wording, two_accounts, nothing, tampered]
