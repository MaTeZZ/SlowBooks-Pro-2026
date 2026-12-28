"""Every date, limit, rate and address the Tax season page shows, each with
the document it was read in. Nothing of this kind is written anywhere else.

Read and checked against the IRS's own files on CHECKED, for payments and
wages of YEAR. www.ssa.gov does not let programs read it: a source marked
`look_there` was read as an extract only, so the page names no number from it
as certain and sends the person there.

`python -m app.edition.tax.facts` prints docs/edition/tax-sources.md.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

YEAR = 2026
CHECKED = date(2026, 12, 28)
# The page opens on YEAR, and reminds of it, until this day of the next one.
SEASON_ENDS = date(2027, 4, 30)


@dataclass(frozen=True)
class Source:
    name: str
    edition: str
    url: str
    look_there: bool = False


@dataclass(frozen=True)
class Fact:
    value: object
    source: str  # a key of SOURCES
    where: str
    says: str  # what it is, for the list of sources


SOURCES = {
    "i1099": Source("Instructions for Forms 1099-MISC and 1099-NEC", "Rev. December 2026", "https://www.irs.gov/pub/irs-pdf/i1099mec.pdf"),
    "f1099nec": Source("Form 1099-NEC", "Rev. December 2026", "https://www.irs.gov/pub/irs-pdf/f1099nec.pdf"),
    "f1099misc": Source("Form 1099-MISC", "Rev. December 2026", "https://www.irs.gov/pub/irs-pdf/f1099msc.pdf"),
    "f1096": Source("Form 1096", "2026, created December 4, 2026", "https://www.irs.gov/pub/irs-pdf/f1096.pdf"),
    "c1096": Source("Corrections to Form 1096, box 5 and addresses", "December 18, 2026", "https://www.irs.gov/forms-pubs/form-1096-corrections-to-box-5-instructions-and-filing-addresses"),
    "p1099": Source("Publication 1099", "2026", "https://www.irs.gov/pub/irs-pdf/p1099.pdf"),
    "p5717": Source("Publication 5717, IRIS Taxpayer Portal User Guide", "Rev. September 2026", "https://www.irs.gov/pub/irs-pdf/p5717.pdf"),
    "iris": Source("E-file information returns with IRIS", "December 14, 2026", "https://www.irs.gov/iris"),
    "iristcc": Source("Application for the IRIS sign-up code (TCC)", "November 20, 2026", "https://www.irs.gov/iristcc"),
    "order": Source("Order paper information returns and employer returns", "December 4, 2026", "https://www.irs.gov/EmployerForms"),
    "efile10": Source("26 CFR 301.6011-2, the 10-return rule", "read December 28, 2026", "https://www.law.cornell.edu/cfr/text/26/301.6011-2"),
    "p509": Source("Publication 509, Tax Calendars", "for use in 2027", "https://www.irs.gov/pub/irs-pdf/p509.pdf"),
    "p509_2026": Source("Publication 509, Tax Calendars", "for use in 2026", "https://www.irs.gov/pub/irs-prior/p509--2026.pdf"),
    "p15": Source("Publication 15, Employer's Tax Guide", "for use in 2027", "https://www.irs.gov/pub/irs-pdf/p15.pdf"),
    "p15_2026": Source("Publication 15, Employer's Tax Guide", "for use in 2026", "https://www.irs.gov/pub/irs-prior/p15--2026.pdf"),
    "fw9": Source("Form W-9", "Rev. March 2024", "https://www.irs.gov/pub/irs-pdf/fw9.pdf"),
    "f941": Source("Form 941", "Rev. March 2026", "https://www.irs.gov/pub/irs-pdf/f941.pdf"),
    "i941": Source("Instructions for Form 941", "Rev. March 2026", "https://www.irs.gov/pub/irs-pdf/i941.pdf"),
    "f941sb": Source("Schedule B (Form 941)", "Rev. March 2024", "https://www.irs.gov/pub/irs-pdf/f941sb.pdf"),
    "f940": Source("Form 940", "2026", "https://www.irs.gov/pub/irs-pdf/f940.pdf"),
    "f940sa": Source("Schedule A (Form 940)", "2026", "https://www.irs.gov/pub/irs-pdf/f940sa.pdf"),
    "i940": Source("Instructions for Form 940", "2026", "https://www.irs.gov/pub/irs-pdf/i940.pdf"),
    "i944": Source("Instructions for Form 944", "2026", "https://www.irs.gov/pub/irs-pdf/i944.pdf"),
    "i945": Source("Instructions for Form 945", "2026", "https://www.irs.gov/pub/irs-pdf/i945.pdf"),
    # irs-pdf/fw2.pdf and fw3.pdf are the forms for 2027 already
    "fw2": Source("Form W-2", "2026", "https://www.irs.gov/pub/irs-prior/fw2--2026.pdf"),
    "fw3": Source("Form W-3", "2026", "https://www.irs.gov/pub/irs-prior/fw3--2026.pdf"),
    "iw2w3": Source("General Instructions for Forms W-2 and W-3", "2026", "https://www.irs.gov/pub/irs-prior/iw2w3--2026.pdf"),
    "ttoc": Source("Treasury Tipped Occupation Codes", "read December 28, 2026", "https://www.irs.gov/TippedOccupations"),
    "disaster": Source("Tax relief in disaster situations", "read December 28, 2026", "https://www.irs.gov/newsroom/tax-relief-in-disaster-situations"),
    "bso": Source("Social Security, Business Services Online", "extract read December 28, 2026", "https://www.ssa.gov/bso/bsowelcome.htm", look_there=True),
}

_2000, _600, _10, _ANY = Decimal("2000"), Decimal("600"), Decimal("10"), Decimal("0.01")
_FEB_1 = date(2027, 2, 1)

FACTS = {
    # -- when it is due --------------------------------------------------------
    "due.nec": Fact(_FEB_1, "p509", "p. 4; i1099mec p. 9", "Form 1099-NEC, to the IRS and to the contractor, on paper or online"),
    "due.misc.copies": Fact(_FEB_1, "p509", "p. 4", "Form 1099-MISC, to the person who was paid"),
    "due.misc.paper": Fact(date(2027, 3, 1), "p509", "p. 4", "Form 1099-MISC to the IRS on paper, with Form 1096"),
    "due.misc.online": Fact(date(2027, 3, 31), "p509", "p. 4", "Form 1099-MISC to the IRS online"),
    "due.w2": Fact(_FEB_1, "iw2w3", "p. 2 and 7", "Form W-2, to Social Security and to the employees"),
    "due.941": Fact(_FEB_1, "p509", "p. 6", "Form 941 for October to December 2026"),
    "due.940": Fact(_FEB_1, "i940", "p. 4", "Form 940 for 2026"),
    "due.944": Fact(_FEB_1, "i944", "p. 5", "Form 944 for 2026"),
    "due.945": Fact(_FEB_1, "i945", "p. 3", "Form 945 for 2026"),
    "due.all_paid": Fact(date(2027, 2, 10), "i940", "p. 4; 26 CFR 31.6071(a)-1", "Forms 941, 940, 944 and 945, when all their tax was paid on time and in full"),
    "due.futa": Fact(_FEB_1, "i940", "p. 5", "The rest of the 2026 federal unemployment tax, when it is more than $500"),
    "due.suta": Fact(_FEB_1, "i940", "p. 5", "State unemployment tax for 2026, for the full credit on Form 940"),
    "deposit.monthly": Fact(date(2027, 1, 15), "p509", "p. 6", "Payroll tax of December 2026, for a business that pays once a month"),
    # {(first and last of a run of paydays): when its tax is due}
    "deposit.semiweekly": Fact(
        {
            (date(2026, 12, 19), date(2026, 12, 22)): date(2026, 12, 28), (date(2026, 12, 23), date(2026, 12, 25)): date(2026, 12, 30),
            (date(2026, 12, 26), date(2026, 12, 29)): date(2027, 1, 4), (date(2026, 12, 30), date(2026, 12, 31)): date(2027, 1, 6),
        },
        "p509_2026", "p. 11", "Payroll tax of the paydays December 19 to 31, for a business that pays within days of each payday",
    ),  # fmt: skip
    # -- how much --------------------------------------------------------------
    "limit.nec:1a": Fact(_2000, "i1099", "p. 1 and 8", "1099-NEC box 1a, work by somebody who is no employee"),
    "limit.nec:3": Fact(_ANY, "i1099", "p. 11", "1099-NEC box 3, excess golden parachute payments"),
    "limit.misc:1": Fact(_2000, "i1099", "p. 2 and 5", "1099-MISC box 1, rent"),
    "limit.misc:2": Fact(_10, "i1099", "p. 2 and 5", "1099-MISC box 2, royalties"),
    "limit.misc:3": Fact(_2000, "i1099", "p. 2 and 5", "1099-MISC box 3, prizes and other income"),
    "limit.misc:5": Fact(_ANY, "i1099", "p. 2", "1099-MISC box 5, fishing boat proceeds"),
    "limit.misc:6": Fact(_2000, "i1099", "p. 2 and 6", "1099-MISC box 6, medical and health care"),
    "limit.misc:8": Fact(_10, "i1099", "p. 2 and 7", "1099-MISC box 8, payments in place of dividends or interest"),
    "limit.misc:9": Fact(_2000, "i1099", "p. 2 and 7", "1099-MISC box 9, crop insurance"),
    "limit.misc:10": Fact(_600, "i1099", "p. 2 and 7", "1099-MISC box 10, a settlement paid to a lawyer"),
    "limit.misc:11": Fact(_600, "i1099", "p. 7", "1099-MISC box 11, fish bought for resale for cash"),
    "limit.withheld": Fact(_ANY, "i1099", "p. 2 and 8", "Any 1099 when the 24% was held back"),
    "withheld.percent": Fact(24, "p1099", "p. 20", "Tax held back from a contractor who gives no tax number"),
    "efile.count": Fact(10, "efile10", "(c)(1); Publication 1099 p. 10", "This many 1099 and W-2 forms together must be sent online"),
    "deposit.small": Fact(Decimal("2500"), "i941", "p. 8 and 13", "Payroll tax of a quarter below this may be paid with Form 941"),
    "deposit.945": Fact(Decimal("2500"), "i945", "p. 5", "Tax held back from contractors: from this much in the year it has to be sent in during the year"),
    "deposit.next_day": Fact(Decimal("100000"), "i941", "p. 12 and 13", "So much payroll tax on one day is due the next business day"),
    "futa.deposit": Fact(Decimal("500"), "i940", "p. 5", "Federal unemployment tax above this must be paid electronically"),
    # -- how long it takes -----------------------------------------------------
    "futa.quarters": Fact(Decimal("500"), "i940", "p. 14", "Form 940 shows the tax of each quarter only above this"),
    "futa.employer": Fact(Decimal("1500"), "i940", "p. 3", "Wages of a quarter that make a business file Form 940"),
    # What the forms are worked out with. The app has its own tables for its
    # paychecks: tests/edition/test_tax_whole.py holds them against these.
    "ss.most": Fact(Decimal("184500"), "i941", "p. 1", "Social security tax is due on a person's pay up to this"),
    "ss.rate": Fact(Decimal("0.062"), "i941", "p. 1 and 10", "Social security tax, for the employee and the employer each"),
    "medicare.rate": Fact(Decimal("0.0145"), "i941", "p. 1 and 10", "Medicare tax, for the employee and the employer each"),
    "medicare.more_rate": Fact(Decimal("0.009"), "i941", "p. 10 and 11", "Additional Medicare tax, the employee's alone"),
    "medicare.more": Fact(Decimal("200000"), "i941", "p. 5 and 10", "Additional Medicare tax is taken from a person's pay above this"),
    "futa.most": Fact(Decimal("7000"), "i940", "p. 3 and 5", "Federal unemployment tax is due on a person's pay up to this"),
    "futa.rate": Fact(Decimal("0.006"), "i940", "p. 6 and 10", "Federal unemployment tax where state tax was paid"),
    "futa.excluded": Fact(Decimal("0.054"), "i940", "p. 11", "Added to it where no state tax had to be paid"),
    "futa.reduction": Fact({"CA": Decimal("0.015")}, "f940sa", "p. 2", "Credit reduction: added to it for pay in these states"),
    "occupations": Fact("app/edition/tax/occupations.py", "ttoc", "the whole list", "Codes of tipped work, W-2 box 14b"),
    "iris.days": Fact(45, "p5717", "p. 8", "Days the IRS asks for before the IRIS sign-up code is there"),
    "order.days": Fact(15, "order", "tax year 2026 products", "Business days until ordered paper forms arrive"),
    # -- Form 1096 -------------------------------------------------------------
    "1096.nec": Fact(("1a", "3"), "c1096", "the correction; Form 1096 p. 3", "Boxes that Form 1096 box 5 adds up for 1099-NEC"),
    "1096.misc": Fact(("1", "2", "3", "5", "6", "8", "9", "10", "11"), "f1096", "p. 3", "Boxes that Form 1096 box 5 adds up for 1099-MISC"),
    "1096.where": Fact(
        {
            "Internal Revenue Service, P.O. Box 149213, Austin, TX 78714-9213": "AL AZ AR DE FL GA KY ME MA MS NH NJ NM NY NC OH TX VT VA",
            "Internal Revenue Service Center, P.O. Box 219256, Kansas City, MO 64121-9256": "AK CO HI ID IL IN IA KS MN MO MT NE NV ND OK OR SC SD TN UT WA WY",
            "Internal Revenue Service Center, 1973 North Rulon White Blvd., Ogden, UT 84201": "CA CT DC LA MD MI PA RI WV WI",
        },
        "f1096", "p. 2", "Where paper 1099 forms go, by the state of the business",
    ),  # fmt: skip
}

# Our own advice, not the government's: said as such where it is shown.
ADVICE = {
    "pack": date(2027, 1, 15),  # leaves an accountant two weeks
    "safer": date(2027, 1, 29),  # the last working day before February 1
    "sign_up": date(2027, 1, 4),  # four weeks before February 1
    "order": date(2027, 1, 8),  # 15 business days before February 1
}

# Where a form is filed or looked at: the page's buttons. (words, source)
LINKS = {
    "941": [("Form 941 at the IRS", "f941"), ("Schedule B", "f941sb"), ("How to fill it in", "i941")],
    "940": [("Form 940 at the IRS", "f940"), ("Schedule A", "f940sa"), ("How to fill it in", "i940")],
    "w2": [("Social Security, Business Services Online", "bso"), ("Form W-2 for 2026 (PDF)", "fw2"), ("How to fill it in", "iw2w3")],
    "w3": [("Form W-3 for 2026 (PDF)", "fw3"), ("How to fill it in", "iw2w3")],
    "nec": [("The IRS filing site, IRIS", "iris"), ("Form 1099-NEC (PDF)", "f1099nec"), ("How to fill it in", "i1099")],
    "misc": [("The IRS filing site, IRIS", "iris"), ("Form 1099-MISC (PDF)", "f1099misc"), ("How to fill it in", "i1099")],
    "1096": [("Order the paper form", "order"), ("Form 1096, to look at", "f1096")],
}


def of(key: str):
    return FACTS[key].value


def limit(box: str) -> Decimal:
    return of(f"limit.{box}")


def links(form: str) -> list[dict]:
    return [{"text": text, "url": SOURCES[source].url} for text, source in LINKS[form]]


def link(source: str, text: str | None = None) -> dict:
    return {"text": text or SOURCES[source].name, "url": SOURCES[source].url}


def long_date(day: date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _shown(value) -> str:
    if isinstance(value, date):
        return long_date(value)
    if isinstance(value, Decimal):
        return "any amount" if value == _ANY else f"${value:,}" if value >= 1 else f"{(value * 100).normalize()}%"
    if isinstance(value, tuple) and isinstance(value[0], date):
        return " to ".join(_shown(day) for day in value)
    if isinstance(value, dict):
        return "; ".join(f"{_shown(k)}: {_shown(v)}" for k, v in value.items())
    return ", ".join(value) if isinstance(value, tuple) else str(value)


def as_page() -> str:
    out = [
        "# Where the Tax season page has its dates, limits and addresses",
        "",
        f"For payments and wages of {YEAR}, filed in {YEAR + 1}. Checked {long_date(CHECKED)}.",
        "Made from `app/edition/tax/facts.py` with `python -m app.edition.tax.facts`: change it there.",
        "",
        "| What | Value | Document | Where |",
        "|---|---|---|---|",
    ]
    out += [f"| {f.says} | {_shown(f.value)} | [{SOURCES[f.source].name}]({SOURCES[f.source].url}) | {f.where} |" for f in FACTS.values()]
    out += ["", "## Our own advice", "", "Not from the government, and said so on the page.", ""]
    words = {"pack": "Give the accountant the tax pack", "safer": "Aim for this day instead of February 1", "sign_up": "Start the sign-ups at Social Security and the IRS", "order": "Order paper forms"}
    out += [f"- {words[k]}: {long_date(v)}" for k, v in ADVICE.items()]
    out += ["", "## Documents", "", "| Document | Edition | Address |", "|---|---|---|"]
    out += [f"| {s.name} | {s.edition}{' (could not be read by a program: look there yourself)' if s.look_there else ''} | {s.url} |" for s in SOURCES.values()]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    print(as_page(), end="")
