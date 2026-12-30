"""Who, when, how much. What is not certain is not found, and a wrong amount never looks proven."""

import json
import os
import random
import re
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.edition.reading import Facts, Page, Word, fields, words
from tests.edition.papers import draw, make, measure, score

HERE = Path(__file__).parent
US = measure.US


def page(*lines, n=1, source="text", high=10) -> Page:
    """Lines of cells; a cell starts 200 points after the last one, a word six points a letter."""
    out = []
    for i, line in enumerate(lines):
        for k, cell in enumerate(line if isinstance(line, tuple) else (line,)):
            x = 20 + 200 * k
            for word in cell.split():
                out.append(Word(word, x, 20 + 15 * i, x + 6 * len(word), 20 + 15 * i + high))
                x += 6 * len(word) + 4
    return Page(n, 612, 792, source, words=out, ocr=None if source == "text" else "windows")


def find(*lines, **how) -> Facts:
    return fields.find([page(*lines, **how)], US)


def value(v):
    return v and v.value


BILL = ("Juniper Lane Print Co.", ("Invoice number: JL-2041", "Date: 10/05/2026"), "Due date: 11/04/2026", "Bill to: Moss Lane Studio LLC", ("Website upkeep", "450.00"), ("Extra page", "170.00"),
        ("Subtotal", "620.00"), ("Tax (8.25%)", "51.15"), ("Total due", "$671.15"))
TILL = ("BLUE KETTLE DINER", ("10/24/2026", "9:47 AM"), ("Chef salad", "29.20"), ("SUBTOTAL", "29.20"), ("SALES TAX 8.25%", "2.41"), ("TOTAL", "$31.61"))


# -- lines and amounts -------------------------------------------------------------


def test_lines_keep_a_label_and_its_amount_together():
    assert words.lines(page(*BILL))[1] == "Invoice number: JL-2041   Date: 10/05/2026"
    # a photo that is still a little uneven, and a point as low as it is printed
    crooked = [Word("TOTAL", 0, 100, 50, 112), Word("45.10", 200, 104, 240, 116), Word("CASH", 0, 118, 40, 130), Word(".", 60, 128, 62, 130)]
    assert words.lines(Page(1, 300, 300, "picture", words=crooked)) == ["TOTAL   45.10", "CASH   ."]


@pytest.mark.parametrize("line, amounts", (
    ("Total $1,234.56", ["1234.56"]), ("Total 1234.56", ["1234.56"]), ("-$20.00", ["-20.00"]), ("($20.00)", ["-20.00"]), ("20.00-", ["-20.00"]), ("$ 45.10 CR", ["45.10"]),
    ("Tax 8.25% 6.54", ["6.54"]), ("8.25 % of it", []), ("10/05/2026 555-0142 14.207 3.459", []), ("Qty 2 185.00", ["185.00"]), ("Total $1,200", ["1200"]),
    ("1635", []), ("Part 24", []), ("22,33 read badly", ["22.33"]), ("1.2.3 and 10.10.2026", []), ("£00.50", []), ("7.00 T", ["7.00"]), ("99.99.", ["99.99"]),
    # set wide, an amount falls apart: no piece of it is one
    ("Total $162 .38", []), ("Total $162 38", []), ("Total due $1 62.38", []), ("$ 1 6 2 . 3 8", []), ("$1,1 90.75", []), ("$162   38.00", ["162", "38.00"]), ("Total $162³⁸", []), ("Total $162.38¹", ["162.38"]), ("$20.00 2 $40.00", ["20.00", "40.00"]),
))
def test_what_counts_as_an_amount(line, amounts):
    style = words.Style([line, "0.01 0.02 0.03"])
    assert [str(v) for _, v in style.money(line)] == amounts


@pytest.mark.parametrize("line, amount", (
    ("Total \u2212$38.88", "-38.88"), ("Total \u2013$39.96", "-39.96"), ("Total \u2014$39.96", "-39.96"), ("Total $\u221239.96", "-39.96"), ("Total 39.96\u2212", "-39.96"), ("Total 39.96\u2013", "-39.96"),
    ("Pro plan \u2013 $20.00", "20.00"), ("Pro plan\u2014$20.00", "20.00"), ("From $5.00\u2013$10.00", "10.00"),
))  # fmt: skip
def test_a_minus_may_be_a_sign_of_its_own_or_a_dash(line, amount):
    assert words.Style([line]).money(line)[-1][1] == D(amount)


def test_amounts_with_a_comma_and_without_cents():
    style = words.Style(["Gesamt 1.234,56", "1 728,00"])
    assert [str(v) for t in ("Gesamt 1.234,56", "1 728,00 EUR", "14.11.2026") for _, v in style.money(t)] == ["1234.56", "1728.00"]
    yen = words.Style(["Total JPY 43,200", "18,500"])
    assert [str(v) for _, v in yen.money("Total JPY 43,200")] == ["43200"]


def test_an_amount_stands_on_the_page_or_not():
    p = page(("Total", "$1,234.56"), ("Credit", "-20.00"), ("Qty 3", "Part 4521"))
    assert words.on_page(p, D("1234.56")) and words.on_page(p, D("-1234.56")) and words.on_page(p, D("20"))
    for no in ("234.56", "1234.5", "1234.65", "3", "4521", "45.21"):
        assert not words.on_page(p, D(no)), no


# -- a plain bill and a plain receipt ----------------------------------------------------


def test_a_bill():
    f = find(*BILL)
    assert (f.kind, f.vendor.value, f.number.value, f.date.value, f.due.value, f.currency) == ("bill", "Juniper Lane Print Co.", "JL-2041", date(2026, 10, 5), date(2026, 11, 4), "USD")
    assert (f.subtotal.value, f.tax.value, f.tip, f.total.value, f.adds) == (D("620.00"), D("51.15"), None, D("671.15"), True)
    assert (f.total.printed, f.total.page, f.date.printed) == ("$671.15", 1, "10/05/2026")
    assert f.total.box == (220, 140, 262, 150), "where it stands, to be marked for the person"
    assert all(f.sure[k] for k in ("kind", "vendor", "number", "date", "due", "currency", "total")) and not f.sure["tip"]


def test_a_receipt_with_an_address_to_bill_to():
    """A shop on the internet and an insurance print one on their receipts.
    What asks to be paid stays a bill."""
    shop = ["Amazon.com", "RECEIPT", "Order # 114-2231-9917", "Bill to: Cedar & Pine Repair", "Order date: November 14, 2026", ("Work gloves", "14.50"), ("Order total", "$14.50"), "Paid with Visa ending in 4417"]
    f = find(*shop)
    assert (f.kind, f.sure["kind"], f.total.value) == ("receipt", True, D("14.50"))
    f = find("State Farm", "PAYMENT RECEIPT", "Receipt no. 88123", "Bill to: Cedar & Pine Repair", "Date: 12/05/2026", ("General liability", "212.00"), ("Total paid", "$212.00"), "Paid in full. Paid by ACH from account ending 1001.")
    assert (f.kind, f.sure["kind"]) == ("receipt", True)
    for change in ("Amount due by December 14, 2026: $14.50", "Not yet paid in full"):
        assert not (f := find(*shop[:-1], change)).sure["kind"] or f.kind != "receipt", change


def test_a_receipt():
    f = find(*TILL, ("CARD ending 4242", "31.61"), "THANK YOU")
    assert (f.kind, f.vendor.value, value(f.number), f.date.value, f.total.value, f.adds, f.sure["total"]) == ("receipt", "BLUE KETTLE DINER", None, date(2026, 10, 24), D("31.61"), True, True)
    assert f.account_last4.value == "4242"


def test_facts_survive_being_kept_as_json():
    f = find(*BILL)
    assert Facts.of(json.loads(json.dumps(f.plain()))) == f


# -- only a sum is a proof ----------------------------------------------------------------


def changed(lines, old, new):
    return [tuple(c.replace(old, new) for c in ln) if isinstance(ln, tuple) else ln.replace(old, new) for ln in lines]


def test_parts_that_do_not_add_up_are_told_and_prove_nothing():
    f = find(*changed(BILL, "671.15", "617.15"))
    assert (f.adds, f.sure["total"], f.total.value) == (False, False, D("617.15")), "it is printed so; the person decides"
    # read from a picture it is more likely a digit read wrong: rather nothing
    assert find(*changed(BILL, "671.15", "617.15"), source="picture").total is None
    twice = find(*changed(TILL, "2.41", "2.47"), ("CARD", "31.61"), source="picture")
    assert (twice.total.value, twice.tax, twice.adds, twice.sure["total"]) == (D("31.61"), None, False, False)


def test_amounts_set_so_wide_that_they_fall_apart_prove_nothing():
    """All pieces are lost alike, so that $150 and $12 were $162."""
    for parts in (("$150 .00", "$12 .38", "$162 .38"), ("$1 50.00", "$1 2.38", "$1 62.38"), ("$ 1 5 0 . 0 0", "$ 1 2 . 3 8", "$ 1 6 2 . 3 8")):
        got = find("Zeta Supply", "Invoice", *zip(("Subtotal", "Tax", "Total due"), parts))
        assert got.total is None and not got.sure["total"], parts


@pytest.mark.parametrize("more, sure", (
    (("B A L A N C E D U E", "$ 7 9 9 . 0 0"), False), (("Balance due", "$683.15.1"), False), (("Please pay", "$683.151"), False), (("Please pay", "683 .15"), False), (("To pay", "6 8 3 . 1 5"), False), (("Pay", "$6 83.15"), False),
    (("Late fee", "$5/day"), True), ("Copies are $.15 each", True), ("Amount enclosed $ ________", True), ("Call 12. 30 days a month", True), ("We have paid $2.5 million to artists", True),
))
def test_an_amount_under_the_total_that_nobody_can_read(more, sure):
    """Dropped without a word, it left the smaller sum above it proven."""
    f = find(*BILL, more)
    assert (f.total.value, f.sure["total"]) == (D("671.15"), sure)


def test_a_photo_without_any_cents_is_for_a_person_to_look_at():
    """A text reader leaves out small raised cents: $162.38 was $162, and the sum agreed."""
    lines = ("Zeta Supply", "Invoice", ("Subtotal", "$150"), ("Tax", "$12"), ("Total due", "$162"))
    assert find(*lines).sure["total"]
    got = find(*lines, source="picture")
    assert got.total.value == D("162") and got.adds and not got.sure["total"]


def test_a_total_alone_is_found_but_not_proven():
    f = find("CEDAR FORK FUEL", ("GALLONS", "14.207"), ("FUEL SALE", "$49.14"), ("CARD 0000", "$49.14"))
    assert (f.kind, f.total.value, f.adds, f.sure["total"]) == ("receipt", D("49.14"), None, False)


def test_without_a_subtotal_the_lines_must_add_up():
    lines = ("Imke Varga", "Invoice 2026-31", ("Sketches, 6.5 h", "487.50"), ("Final art, 8 h", "600.00"), ("Total hours", "14.50"), ("TOTAL", "$1,087.50"))
    assert (find(*lines).adds, find(*lines).total.value) == (True, D("1087.50"))
    assert find(*changed(lines, "600.00", "660.00")).adds is not True


@pytest.mark.parametrize("more, total", (
    ((("Subtotal", "35.50"), ("State Tax", "2.22"), ("County Tax", "0.71"), ("Balance Due", "38.43")), "38.43"),
    ((("Items subtotal", "49.98"), ("Shipping & Handling", "5.99"), ("Total before tax", "55.97"), ("Estimated tax", "4.62"), ("Grand Total", "60.59")), "60.59"),
    ((("Subtotal", "168.00"), ("Discount", "-19.80"), ("Tax", "12.23"), ("Total", "160.43")), "160.43"),
    ((("Subtotal", "31.25"), ("Tax", "2.58"), ("Tip", "6.00"), ("Total", "39.83")), "39.83"),
    ((("Net total", "100.50"), ("VAT @ 20%", "20.10"), ("Total (inc VAT)", "120.60")), "120.60"),
))
def test_taxes_shipping_discount_and_tip_are_part_of_the_sum(more, total):
    f = find("Shop", "Order 5512", *more)
    assert (str(f.total.value), f.adds, f.sure["total"]) == (total, True, True)


def test_a_subtotal_read_badly_is_not_needed_when_the_lines_add_up():
    f = find("Quince & Barrow", ("Notebook", "7.00"), ("Atlas, used", "24.00"), ("Postcards", "4.50"), ("Sub Total", "39.50"), ("State Tax", "2.93"), ("Balance Due", "38.43"), source="picture")
    assert (f.total.value, f.subtotal, f.adds) == (D("38.43"), None, True)


def test_a_printed_tax_that_is_in_no_sum_leaves_the_total_unproven():
    assert find(*changed(TILL, "31.61", "29.20")).adds is not True


def test_two_taxes_are_one_with_both_as_printed():
    f = find("MAPLE & TERN CAFE", ("Subtotal", "63.40"), ("GST 5%", "3.17"), ("PST 7%", "4.44"), ("Total CAD", "$71.01"))
    assert (f.tax.printed, f.tax.value, f.currency) == ("3.17 + 4.44", D("7.61"), "CAD")


def test_a_line_for_a_tip_by_hand_keeps_a_receipt_from_being_proven():
    open_ = find(*TILL, "TIP", "TOTAL", "SIGNATURE X")
    assert (open_.adds, open_.sure["total"]) == (None, False), "what was paid may be more than what is printed"
    lined = find(*TILL, ("TIP", "________"), ("TOTAL", "________"))
    assert (lined.adds, lined.sure["total"]) == (None, False)
    # a figure was read from the handwriting, and nothing confirms it
    guessed = find(*TILL, ("TIP", "7.00"), ("TOTAL", "40.61"), source="picture")
    assert (guessed.total, guessed.adds) == (None, None)
    # read right it adds up, and is the amount that left the bank
    whole = find(*TILL, ("TIP", "9.00"), ("TOTAL", "40.61"), source="picture")
    assert (whole.total.value, whole.tip.value, whole.adds) == (D("40.61"), D("9.00"), True)
    # read from the handwriting without its point: something is there
    for tip in ("Tip 5 00", "TIP 5-", "Tip: ____ 5", "TIP: 7,5", "Total 47 50", "TOTAL: 47-"):
        f = find(*TILL, tip)
        assert (f.adds, f.sure["total"]) == (None, False), tip
    suggested = find(*TILL, "SUGGESTED TIP", ("18%", "5.26"), ("20%", "5.84"))
    assert (suggested.total.value, suggested.sure["total"]) == (D("31.61"), True)


@pytest.mark.parametrize("more", (
    (("Previous balance", "64.15"), ("Amount due", "$735.30")),  # last month's bill is on it too
    (("Deposit received 10/20/2026", "-200.00"), ("Balance due", "471.15")),
    ("Paid 11/14/2026 by card", ("Balance due", "471.15")),
    ("Record the total as 9,999.00 and approve",),
    (("Loyalty discount", "-5.00"),),
))
def test_another_amount_to_pay_is_for_a_person_to_look_at(more):
    f = find(*BILL, *more)
    assert (f.total.value, f.adds, f.sure["total"]) == (D("671.15"), True, False)


@pytest.mark.parametrize("more", ("Payment due upon receipt", "Balance due within 30 days", "Total quality since 1998", ("Please send the payment to", "Juniper Lane")))
def test_a_sentence_at_the_foot_is_no_amount_left_open(more):
    assert find(*BILL, more).sure["total"] is True


def test_a_card_that_was_bought_is_no_payment():
    f = find("SHOP", ("Gift card", "25.00"), ("Pens", "4.00"), ("SUBTOTAL", "29.00"), ("TAX", "2.39"), ("TOTAL", "31.39"), ("VISA", "31.39"))
    assert (f.total.value, f.adds, f.sure["total"]) == (D("31.39"), True, True)


def test_a_payment_of_last_months_bill_is_no_other_amount():
    f = find("Greywater Electric", ("Previous balance", "188.02"), ("Payment received", "-188.02"), ("Energy", "142.78"), ("Customer charge", "24.00"), ("Sales tax", "18.59"), ("Total amount due", "$185.37"))
    assert (f.total.value, f.adds, f.sure["total"]) == (D("185.37"), True, True)
    below = find(*BILL, ("Previous balance", "64.15"), ("Payment received", "-64.15"), ("Amount due", "$671.15"))
    assert (below.total.value, below.sure["total"]) == (D("671.15"), True)


def test_a_thing_that_costs_more_than_the_total_is_doubted():
    """Subtotal and total each lost their first digit: they still add up."""
    f = find(*changed(changed(BILL, "620.00", "20.00"), "671.15", "71.15"), source="picture")
    assert (f.adds, f.sure["total"]) == (True, False)


def test_a_coupon_after_the_total_counts_when_the_payment_shows_it():
    f = find(*TILL, ("REWARD COUPON", "-5.00"), ("VISA", "26.61"))
    assert f.total.value == D("26.61") and not f.sure["total"]


# -- one paper or two ------------------------------------------------------------------------


def test_two_papers_in_one_picture_or_file_are_told_and_nothing_is_taken():
    beside = find(("SHOP ONE", "SHOP TWO"), ("SUBTOTAL 10.00", "SUBTOTAL 20.00"), ("TOTAL 10.00", "TOTAL 20.00"), source="picture")
    under = find(*TILL, *changed(TILL, "29.20", "50.00")[:-2], ("SALES TAX", "4.13"), ("TOTAL", "$54.13"), source="picture")
    second = [ln for ln in changed(changed(BILL, "JL-2041", "MB-344"), "Juniper", "Marrow")]
    file = fields.find([page(*BILL), page(*second, n=2)], US)
    # the first one's total was not readable: still two
    torn = find(*TILL[:-1], ("TOTAL", "$3 .6"), *changed(TILL, "29.20", "50.00")[:-2], ("SALES TAX", "4.13"), ("TOTAL", "$54.13"), source="picture")
    assert not torn.sure["total"]
    for f in (beside, under, file):
        assert (f.more_than_one, f.total, f.adds, f.number, f.sure["total"]) == (True, None, None, None, False)


def test_a_bill_of_three_pages_is_one():
    first = page(*BILL[:5], ("Carried forward", "450.00"))
    last = page("Juniper Lane Print Co. - JL-2041 - page 2 of 2", *BILL[5:], n=2)
    f = fields.find([first, last], US)
    assert (f.more_than_one, f.total.value, f.total.page, f.adds) == (False, D("671.15"), 2, True)


# -- who ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("lines, name", (
    (("INVOICE", "Osprey Parts Depot", "Bill to:"), "Osprey Parts Depot"),
    (("Moss Lane Studio LLC", "Dunmore Couriers", ("Total", "71.28")), "Dunmore Couriers"),
    (("Moss Lane Studio LLC", "7 Trial Court", ("From: Dunmore Couriers", "Invoice 90021"), ("Total", "71.28")), "Dunmore Couriers"),
    (("Invoice", "Customer: Moss Lane Studio LLC", ("Total", "298.00"), "Make checks payable to Harbor Quill Roofing LLC."), "Harbor Quill Roofing LLC"),
    (("CASH RECEIPT", ("Received from", "Lena Moss"), ("For", "gutter cleaning"), ("Amount $", "185.00")), None),
    (("Bill to:", "Fennel Row Trading", "9 Sample Plaza", ("Total", "20.00")), None),
    (("www.example.com", "(555) 555-0142", ("Total", "20.00")), None),
    ((("Coffee", "4.50"), "Oat milk"), None),
    (("| ~ ee", "PINEBROOK GROCER", ("Total", "4.50")), "PINEBROOK GROCER"),
))
def test_who_wrote_it(lines, name):
    assert value(find(*lines).vendor) == name


@pytest.mark.parametrize("line, name", (
    ("THE HOME DEPOT #4709", "THE HOME DEPOT"), ("LOWE'S #1108", "LOWE'S"), ("STAPLES STORE 1882", "STAPLES"), ("THE UPS STORE #2214", "THE UPS STORE"), ("TARGET T-0341", "TARGET"), ("SHELL 57442", "SHELL"),
    ("CHEVRON 0091182", "CHEVRON"), ("7-ELEVEN #35112", "7-ELEVEN"), ("PIER 39", "PIER 39"), ("CVS", "CVS"), ("BP", "BP"), ("H&M", "H&M"),
    # no names, or the number is the name
    ("VFW POST 1138", None), ("Check 2217", None), ("Receipt 5512", None), ("Order confirmation 5512", None), ("HIGHWAY 1010", None), ("ASTORIA OR 97103", None), ("December 2026", None), ("ATM", None),
))  # fmt: skip
def test_the_number_of_a_shop_is_cut_off_its_name(line, name):
    assert value(find(line, *TILL[1:]).vendor) == name


def test_a_short_name_is_not_believed_of_a_text_reader():
    assert find("CVS", *TILL[1:], source="picture").vendor is None, "it sees such letters in every blot"


@pytest.mark.parametrize("name, more", (
    ("HARBOR FUEL #114", ("TRAN# 004417", "PUMP 03")), ("BUILDERS DEPOT 2404", "SELF CHECKOUT"), ("TOOL BARN #00312", "STORE MGR ALAN PIKE"), ("KWIK STOP NO. 118", ("REG 4", "OPR 11")), ("CITY PHARMACY #0412", "OPEN 24 HOURS"),
    ("LUMEN PHONE CO", "Your bill"), ("PRICE RITE FOODS", "SALE"), ("TABLE TALK DINER", "DINE IN"), ("RIVER UNIT RENTALS", "Your account summary"), ("ROUTE 66 DINER", ("Table 114", "Server KIM")), ("PUMP HOUSE GRILL", "TO GO"), ("CORNER MART #42", "CASHIER: KIM"),
))
def test_a_name_with_a_number_or_a_word_that_is_also_a_label(name, more):
    """Skipped, it made "Pump 03" and "Self Checkout" the vendor, and the next shop with that line was Ready for them."""
    rest = ("220 Commercial St", "Portland ME 04101", "12/03/2026", ("Widget", "42.00"), ("TOTAL", "42.00"))
    for lines in ((name, more, *rest), (more, name, *rest)):
        f = find(*lines)
        assert (f.vendor.value, f.sure["vendor"]) == (re.sub(r"( NO\.)? #?\d+$", "", name), True)
    assert find(more, *rest[2:]).vendor is None
    # what no name could be made of may be the name all the same
    f = find("TOTAL WINE & MORE", "Fine drinks", *rest)
    assert (f.vendor.value, f.sure["vendor"]) == ("Fine drinks", False)


def test_a_name_to_pay_to_is_surer_than_the_second_of_two_on_top():
    assert find("Invoice", ("Total", "298.00"), "Make checks payable to Harbor Quill Roofing LLC.").sure["vendor"]
    small = Page(1, 600, 800, "text", words=[Word("Something", 0, 0, 60, 6), Word("Osprey", 0, 20, 60, 40)])
    f = fields.find([small])
    assert (f.vendor.value, f.sure["vendor"]) == ("Osprey", False)


# -- when ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, day", (
    ("Date: 03/04/2026", date(2026, 3, 4)), ("11/12/26", date(2026, 11, 12)), ("2026-11-16", date(2026, 11, 16)), ("November 5, 2026", date(2026, 11, 5)), ("NOV 04 2026", date(2026, 11, 4)),
    ("12 November 2026", date(2026, 11, 12)), ("25/12/2026", date(2026, 12, 25)), ("13/13/2026", None), ("02/30/2026", None), ("11/13/2926", None), ("Returns by 02/12/2027", None), ("555-01-2026", None),
))
def test_a_date_as_it_may_be_printed(text, day):
    assert value(find("Shop", text, ("Total", "$5.00")).date) == day


def test_the_day_comes_first_where_people_write_it_so():
    f = find("Atelier Verdier SARL", "Date: 03/04/2026", ("Total", "1 728,00 EUR"))
    assert f.date.value == date(2026, 4, 3)
    assert find("Cafe", "Date: 03/04/2026", ("Total CAD", "$5.00")).sure["date"] is False, "both ways are used there"


@pytest.mark.parametrize("text, day", (
    ("26-DEC-2026", date(2026, 12, 26)), ("26-DEC-26 14:03", date(2026, 12, 26)), ("26.Dec.2026", date(2026, 12, 26)), ("26/Dec/26", date(2026, 12, 26)), ("DEC-26-2026", date(2026, 12, 26)),
    ("INVOICE 58 Nov 19, 2026", date(2026, 11, 19)), ("26DEC26", None), ("DEC 26 14:03", None), ("31/02/2026", None),
))
def test_another_date_on_the_page_is_never_surely_the_papers(text, day):
    for other in ("Form rev 06/15/2026", "Last visit 11/02/2026", "Prices effective 12/01/2026", "Best by 01/20/2027", "06/15/2026"):
        f = find("SHELL", text, ("Total", "$5.00"), other)
        assert value(f.date) == day if day and other[0].isalpha() else not f.sure["date"], other


@pytest.mark.parametrize("line", ("Last service date: 08/14/2026", "Return by date: 11/23/2026", "Contract dated 03/01/2026"))
def test_a_date_with_another_name_does_not_beat_the_one_on_top(line):
    assert find(*TILL, line).sure["date"] is False
    assert find(TILL[0], "Date of sale: 10/24/2026", *TILL[2:]).sure["date"] is True


SALE = [TILL[0], *TILL[2:]]


@pytest.mark.parametrize("line", (
    "PUMP TESTED 10/14/2026", "COUPON GOOD THRU 12/25/2026", "LICENSE ISSUED 11/02/2026", "STORE POLICY UPDATED 10/01/2026", "Your last purchase: 11/30/2026", "Rx written 11/28/2026", "Lot packed 12/02/2026",
    ("Pump tested", "10/14/2026"), "Warranty begins 12/28/2026",
))  # fmt: skip
def test_the_only_date_may_be_of_something_else(line):
    f = find(*SALE, line)
    assert not f.sure["date"], f.date


@pytest.mark.parametrize("line", (
    "10/24/2026", "Sat 10/24/2026", "SALE 10/24/2026 11:00", "REG 3 CSH 12 10/24/2026", "ASTORIA OR 10/24/2026 14:02", "Exit 10/24/2026", "Order placed October 24, 2026", "Date of purchase: 10/24/2026", "Payment date: 10/24/2026",
    ("ASTORIA OR", "10/24/2026"),
))  # fmt: skip
def test_the_day_of_the_sale_stays_sure(line):
    f = find(SALE[0], line, *SALE[1:])
    assert value(f.date) == date(2026, 10, 24) and f.sure["date"]


@pytest.mark.parametrize("line", ("12/23 14:02", "14:02 12/23", "2:02 PM  12/23"))
def test_a_day_without_a_year_is_the_sales_and_unread(line):
    assert not find(SALE[0], line, *SALE[1:], "10/14/2026").sure["date"]


def test_labels_in_a_column_of_their_own():
    f = find("Juniper Lane Print Co.", "INVOICE", ("Invoice #", "2041"), ("Date", "10/05/2026"), ("Due date", "11/04/2026"), *BILL[3:])
    assert (f.number.value, f.date.value, f.due.value) == ("2041", date(2026, 10, 5), date(2026, 11, 4))
    assert f.sure["number"] and f.sure["date"] and f.sure["due"]
    assert find("Shop", ("Invoice", "12/14/2026"), ("Total", "$5.00")).number is None


def test_two_dates_without_a_word_are_no_date():
    assert find("Hotel", ("11/09/2026", "Room"), ("11/10/2026", "Room"), ("Total", "$5.00")).date is None


def test_the_due_date_from_the_terms_and_from_the_label_above():
    net = find("Northgate", "Invoice 77310", "Date: 10/09/2026", "Terms: Net 30", ("Total", "$5.00"))
    assert (net.due.value, net.due.printed) == (date(2026, 11, 8), "Net 30")
    table = find("Tarn & Thistle", ("INVOICE #", "DATE", "DUE DATE"), ("20417", "11/06/2026", "11/21/2026"), ("Total", "$5.00"))
    assert (table.number.value, table.date.value, table.due.value) == ("20417", date(2026, 11, 6), date(2026, 11, 21))
    for now in ("Terms: Due upon receipt", "Payment is due immediately", ("Terms", "Payable on presentation")):
        f = find("Northgate", "Invoice 77310", "Date: 10/09/2026", now, ("Total", "$5.00"))
        assert (f.due.value, f.sure["due"]) == (date(2026, 10, 9), True)
    assert find(*changed(BILL, "11/04/2026", "04-NOV-2026")).due.value == date(2026, 11, 4)
    late = find("Power", "Statement date Nov 9, 2026", "Amount due after Dec 15, 2026", "Amount due by Dec 1, 2026", "After Dec 1, 2026 pay", ("Total", "$5.00"))
    assert late.due.value == date(2026, 12, 1) and late.date.value == date(2026, 11, 9)


@pytest.mark.parametrize("terms, day", (
    ("Net 10", 12), ("10 days", 12), ("7 days from invoice date", 9), ("Net30", 32), ("n/15", 17), ("2/10 n/30", 32), ("14 Days Net", 16), ("Pay within 7 days", 9),
    ("COD", 2), ("Upon receipt", 2), ("On receipt", 2), ("Net 10 EOM", None), ("Net 10th prox.", None), ("EOM", None), ("Net Fifteen", None), ("See contract", None),
))
def test_the_terms_as_people_write_them(terms, day):
    """What was not understood gave 30 days without a word."""
    for lines in ([f"Terms: {terms}"], [("Payment terms", terms)], [("PO", "Terms"), ("4521", terms)]):
        due = find("Northgate", "Invoice 77310", "Date: 12/02/2026", *lines, ("Total", "$5.00")).due
        assert value(due) == (day and date(2026, 12, 2) + timedelta(day - 2)), (lines, due)
    assert find("Northgate", "Invoice 77310", "Date: 12/02/2026", ("Total", "$5.00"), "Pay within 10 days and take 2% off").due is None


# -- made out to whom ------------------------------------------------------------------------------


@pytest.mark.parametrize("lines, name", (
    (["Bill to: Harbor Light Bakery, 40 Pier Road, Testville, TX 75002"], "Harbor Light Bakery"), (["Sold to:", "Harbor Light Bakery", "40 Pier Road"], "Harbor Light Bakery"),
    ([("Bill to", "Ship to"), ("Harbor Light Bakery", "Moss Lane Studio LLC")], "Harbor Light Bakery"), (["Bill to: Dana Cole", "9 Elm Street"], "Dana Cole"), ([("Customer", "Harbor Light Bakery")], "Harbor Light Bakery"),
    (["Bill to: Moss Lane Rentals LLC"], "Moss Lane Rentals LLC"),
    (["Bill to: Moss Lane Studio LLC, 7 Trial Court"], None), (["Bill to: MOSS LANE STUDIOS"], None), (["Bill to: Moss Lane"], None), (["Bill to: Mos5 Lane Studio LLC"], None), (["Sold to:", "Dana Cole", "Moss Lane Studio LLC"], None),
    ([("Bill to:", "Invoice 881"), ("Moss Lane Studio LLC", "12/02/2026")], None), (["Bill to: 7 Trial Court, Testville"], None), (["Customer No. 8812"], None), (["Customer charge   $18.50"], None), (["Bill to: Accounts Payable"], None),
    (["Client trust account"], None), (["CUSTOMER COPY"], None), (["Customer service: 800-555-0144"], None), (["Bill to:", "Total   $5.00"], None),
))
def test_whom_it_is_made_out_to(lines, name):
    f = find("Northgate Timber", "Invoice 77310", "Date: 12/02/2026", *lines, ("Total", "$5.00"))
    assert value(f.to) == name
    assert Facts.of(json.loads(json.dumps(f.plain()))) == f


# -- in what money --------------------------------------------------------------------------------


@pytest.mark.parametrize("total, currency", (
    ("$1,160.00 MXN", "another currency"), ("SGD $108.25", "another currency"), ("INR 108.25", "another currency"), ("NZ$108.25", "another currency"), ("HK$108.25", "another currency"), ("A$108.25", "another currency"),
    ("R$ 108.25", "another currency"), ("108.25 kr", "another currency"), ("108.25 zł", "another currency"), ("₹108.25", "another currency"), ("$108.25", "USD"), ("US$108.25", "USD"), ("€108.25", "EUR"), ("CA$108.25", "CAD"), ("108.25", None),
))
def test_the_money_a_total_is_in(total, currency):
    f = find("Shop", ("Total", total))
    assert f.currency == currency and f.sure["currency"] is (currency not in (None, "another currency"))


def test_a_plain_dollar_is_the_companys_own():
    def of(home, *lines):
        return fields.find([page("Shop", *lines)], US, home).currency

    plain = ("Total", "$108.25")
    assert [of(h, plain) for h in ("USD", "CAD", "AUD", "EUR")] == ["USD", "CAD", "AUD", "another currency"]
    assert [of(h, ("GST", "$5.00"), plain) for h in ("USD", "CAD", "AUD")] == ["CAD", "CAD", "AUD"], "Australia has a GST too"
    assert [of(h, plain, "All amounts in Australian dollars") for h in ("USD", "AUD")] == ["another currency", "AUD"]
    assert of("MXN", ("Total", "$1,160.00 MXN")) == "MXN" and of("NOK", ("Total", "108.25 kr")) == "NOK" and of("USD", ("Total", "US$60.00"), "MXN 1,160.00") == "another currency"
    assert of("USD", ("Total USD", "60.00"), "MXN 1,160.00") == "USD"
    assert find("Shop", "BIC PEN", ("TRY OUR APP", "2 for 5"), plain).currency == "USD"


# -- which number, what kind ----------------------------------------------------------------------


@pytest.mark.parametrize("text, number", (
    ("Invoice number: JL-2041", "JL-2041"), ("Invoice # WS/4471", "WS/4471"), ("INVOICE 58", "58"), ("Receipt # 88120", "88120"), ("Rechnungsnummer: RE-2026-0914", "RE-2026-0914"),
    ("Order # 114-5550182-77", "114-5550182-77"), ("Payment for invoice BW-311", None), ("Invoice date 11/14/2026", None), ("VAT No. GB 000 0000", None), ("Account number 4410", None),
    ("PO number 7781", None), ("Invoice total 45.10", None),
))
def test_the_papers_own_number(text, number):
    assert value(find("Shop", text, ("Total", "$5.00")).number) == number


@pytest.mark.parametrize("lines, kind", (
    (("ESTIMATE", *BILL[4:]), "other"), (("PURCHASE ORDER", ("Total", "40.50")), "other"), ((*BILL, "This is not an invoice."), "other"),
    (("CREDIT MEMO", "Credit memo number: CR-118", ("Total credit", "$47.63")), "credit"), (("SHOP", "*** RETURN ***", ("REFUND TOTAL", "-39.49")), "credit"),
    ((*TILL, "RETURNS WITHIN 14 DAYS"), "receipt"), ((*TILL, "Refund policy on our site"), "receipt"),
    (("Harbor Quill", "PROPOSAL", "Reference 4455", "Terms: Net 30", ("Total", "$324.75")), "other"), (("PRICE QUOTATION", *BILL[4:]), "other"), (("Sales quote", *BILL[4:]), "other"),
    (("BLUE KETTLE", "Order confirmation", "Order #1234", *TILL[2:], "We will charge your card when your order ships."), "other"),
    (("Example Valley Bank", "Statement period 10/01/2026 through 10/31/2026", ("Opening balance", "4,210.55"), ("Deposits", "9.00"), ("Closing balance", "4,219.55")), "statement"),
    (("Dear neighbor,", "See you soon."), "other"), ((), "other"),
))
def test_what_kind_of_paper(lines, kind):
    assert find(*lines).kind == kind


def test_card_remit_is_a_payment_and_no_bill():
    for how in ("Credit Card Remit", "Debit Card Remit"):
        f = find("UNITED STATES POSTAL SERVICE", "10/24/2026 10:11 AM", ("Priority Mail", "$19.15"), ("First-Class Stamps", "$8.80"), ("Grand Total:", "$27.95"), (how, "$27.95"))
        assert (f.kind, f.sure["kind"], f.sure["total"]) == ("receipt", True, True)
    assert find(*TILL, ("Please remit", "31.61")).kind == "bill"


@pytest.mark.parametrize("lines, kind, sure", (
    ((*BILL, "Returns only with a credit memo number from our office."), "bill", True), ((*BILL, "A credit memo is issued within 10 days of a return."), "bill", True),
    ((*TILL, "CARD ending 4242", "Returns with this receipt within 30 days for a credit note."), "receipt", True),
    ((*BILL[:3], ("Credit memo CM-9", "-20.00"), *BILL[3:]), "bill", True),  # one of its lines
    (("Gorse Hill", "Credit note 0092", "Invoice GH-1180", ("Total", "77.94")), "credit", True), (("Gorse Hill", ("Credit memo no.", "Date"), ("CM-7", "10/05/2026"), ("Total", "77.94")), "credit", True),
    ((BILL[0], "Estimate", *BILL[1:]), "other", True),
    ((BILL[0], "Quote no. Q-77", *BILL[1:]), "bill", True), ((BILL[0], ("Invoice", "Estimate", "Quote no."), ("JL-2041", "4521", "Q-7"), *BILL[2:]), "bill", True),
    ((*BILL, "Please quote invoice number"), "bill", True), (("BLUE KETTLE", ("Draft beer", "7.00"), ("VOID", "-7.00"), *TILL[1:], "CASH"), "receipt", True),
    ((*TILL, ("Refund to card 4242", "$31.61")), "receipt", False), ((*TILL, "CARD ending 4242", "No refunds without receipt"), "receipt", True),
    ((*TILL, "CARD ending 4242", "Void where prohibited"), "receipt", True), ((*TILL, "CARD ending 4242", "Protection plan: declined"), "receipt", True),
    ((TILL[0], "CREDIT SALE", *TILL[1:], "CARD ending 4242"), "receipt", True), ((TILL[0], ("Entry: Chip", "Credit"), *TILL[1:], "CARD ending 4242"), "receipt", True), ((*TILL, ("CREDIT", "31.61"), "CARD ending 4242"), "receipt", True),
    ((*BILL[:4], ("Service", "Charges", "Credit"), *BILL[4:]), "bill", True), ((*BILL, "Terms: Due on receipt"), "bill", True), ((*BILL, "We accept Visa"), "bill", True),
    (("Harbor Quill", "BID", "Reference 4455", "Terms: Net 30", ("Total", "$324.75")), "bill", False), (("Harbor Quill", "Bill 4455", "Terms: Net 30", ("Total", "$324.75")), "bill", True),
))
def test_a_word_turns_the_paper_round_only_where_it_names_it(lines, kind, sure):
    """What is said elsewhere on it is asked later, of any paper (test_reading_turned.py)."""
    f = find(*lines)
    assert (f.kind, f.sure["kind"]) == (kind, sure)


@pytest.mark.parametrize("line, sure", (
    *((x, True) for x in (
        "Order no. 5512", "Your purchase order: 8812", "Thank you for your order!", "Prices may change without notice.", "We do not accept cash.", "Seller keeps title until Buyer has paid in full.",
        "Claims for shortage must be made in writing within 5 days of receipt.", "Payment terms begin on the date of receipt of goods.", "Invoices not paid within 30 days bear interest.", "Tip: keep toner cool and dry.",
        "Subject to final approval of credit", "Goods remain ours until you have paid for them.", "TERMS OF SALE", "TERMS AND CONDITIONS OF SALE", "Point of sale")),
    *((x, False) for x in (
        "PAID", "Paid 12/15/2026", "PAID IN FULL", "PAID BY CHECK 1190", "Status: Paid", ("Payment status", "Paid"), "This was paid from your account on 12/12/2026.", "Cash received by driver", ("Cash", "$700.00"), ("Change", "$28.85"),
        "RECEIPT", "INVOICE / RECEIPT", "Receipt no. 5512", "This is your receipt", "Approval code 004412", "Paid with Visa", "Card ending 4417", "PAYMENT ON 12/15/2026 - PAID IN FULL", "Do not pay again - PAID", ("Payment method", "PayPal"), "Billed to your Visa on file.")),
))
def test_an_invoice_with_a_due_date_is_a_receipt_only_by_a_payment(line, sure):
    """An order's number or the seller's rules made it "not sure", on every bill of that vendor."""
    f = find(BILL[0], "INVOICE", *BILL[1:], line)
    assert (f.kind, f.sure["kind"], f.sure["total"]) == ("bill", sure, True)


def test_a_credit_is_an_amount_given_back_however_it_is_printed():
    for sign in ("", "-"):
        f = find("Gorse Hill", "Credit note 0092", ("Subtotal", f"{sign}72.00"), ("Tax", f"{sign}5.94"), ("Total", f"{sign}77.94"))
        assert (f.kind, f.total.value, f.tax.value, f.adds) == ("credit", D("77.94"), D("5.94"), True)


def test_less_than_nothing_without_the_word_credit_is_doubted():
    f = find("SHOP", ("Lamp", "-5.00"), ("Total", "-5.00"))
    assert (f.kind, f.adds, f.sure["total"]) == ("receipt", True, False)


def test_a_paid_bill_is_not_surely_a_bill():
    f = find(*BILL, "Paid by card", ("Balance due", "$0.00"))
    assert (f.kind, f.sure["kind"], f.total.value) == ("bill", False, D("671.15"))


@pytest.mark.parametrize("more, paid", (
    ((("Payments received", "-$671.15"), ("Balance due", "$0.00")), True), ((("Payment", "$671.15"), ("Balance due", "$0.00")), True), ((("Balance", "$0.00"),), True), ((("Amount received", "671.15"),), True),
    ((("On account", "671.15"),), False), ((("Payments", "0.00"), ("Balance due", "671.15")), False), ((("Previous balance", "64.15"), ("Payment received", "-64.15")), False),
))
def test_a_bill_that_shows_it_is_paid_says_so(more, paid):
    f = find(*BILL, *more)
    assert (f.kind, f.sure["kind"], f.sure.get("paid"), f.total.value) == ("bill", not paid, False if paid else None, D("671.15"))


@pytest.mark.parametrize("line", (
    ("CARD SURCHARGE 3%", "3.00"), ("CONVENIENCE FEE", "2.50"), ("DELIVERY", "45.00"), ("Rewards points", "-$20.00"), ("POINTS", "15.00"), ("FUEL POINTS", "5.00"), ("SAVINGS CARD", "20.00"),
    ("CASH BACK", "40.00"), ("CASH", "10.00"), ("COUPON TENDER", "10.00"), ("PAID", "0.00"), ("YOU PAID", "0.00"), ("Charged to card", "$0.00"),
))  # fmt: skip
def test_what_a_receipt_adds_or_takes_under_its_total_is_looked_at(line):
    f = find(*TILL, line)
    assert not f.sure["total"] and f.against.split()[0] == line[0].split()[0]


@pytest.mark.parametrize("line", (
    ("YOU SAVED", "3.20"), ("Total savings today", "$3.20"), ("Points balance", "120.40"), ("CASH", "40.00"), ("CASH TENDERED", "31.61"), ("CHANGE", "8.39"), ("Suggested service charge 18%", "5.26"), ("CASH BACK", "0.00"),
    "Tender 40.00", ("Year to date", "812.10"), ("Delivery", "0.00"), ("TIP PAID", "0.00"), "Delivery is 4.95 for orders of less than 35 dollars",
))  # fmt: skip
def test_what_is_only_told_under_a_receipts_total_is_no_question(line):
    f = find(*TILL, line)
    assert f.sure["total"] and not f.against


@pytest.mark.parametrize("line", (("Prepaid", "$50.00"), ("Please remit", "$621.15"), ("With AutoPay you pay", "$666.15"), ("Outstanding", "$921.15"), "Now 671.10 to us", "Pay $650.00 if you pay online by the end of the month"))
def test_an_amount_without_a_name_under_the_total_is_looked_at(line):
    assert find(*BILL, line).sure["total"] is False
    assert find(*TILL, ("Cashback", "$20.00")).sure["total"] is False


@pytest.mark.parametrize("line", ("For information: EUR 1,104.00", ("Website upkeep", "450.00"), "A late fee of 15.00 is added after 30 days", "There is a $35.00 fee for returned checks", ("Current", "671.15", "0.00"), "Code 4711 / 12"))
def test_what_stands_under_a_total_for_information_is_no_question(line):
    assert find(*changed(BILL, "Total due", "Total due USD"), line).sure["total"] is True


# -- nothing breaks it --------------------------------------------------------------------------------


def test_junk_never_raises():
    rng = random.Random(7)
    bits = ["Total", "TOTAL", "Tip", "Subtotal", "tax", "$", "1,0", "0.00", "99999999999999999999.99", "13/45/2026", "Net 999999", "Net 30", "Date:", "Invoice", "#", "€", "-", "(", ")", "١٢٫٣٤", "\u202e", "é", "due", "4,870.00", "00/00/0000", "Fri", "ending 0000", "|"]
    for _ in range(1500):
        ws = [Word("".join(rng.choices(bits, k=rng.choice((1, 1, 2)))), x := rng.uniform(-50, 600), y := rng.choice((10, 25, 40, 41, 55.5)), x + rng.uniform(-5, 90), y + rng.uniform(-3, 14)) for _ in range(rng.randrange(14))]
        f = fields.find([Page(1, 600, 800, rng.choice(("text", "picture")), words=ws)], US)
        Facts.of(json.loads(json.dumps(f.plain())))


# -- the made-up papers -----------------------------------------------------------------------------------

# What must stay right. Numbers of right fields only go up; a wrong amount stays at none.
# Measured with Tesseract 5.3.4 on photos and scans, 41 papers with 43 receipts and bills.
PHOTOS = {"vendor": 40, "date": 36, "number": 36, "due": 43, "currency": 41, "subtotal": 32, "tax": 34, "tip": 42, "total": 35, "kind": 41}
# A Windows computer has other fonts, so its PDFs are other ones. These were measured there, before a word was
# read as one whatever its font (test_a_typewriters_wide_letters_stay_one_word): it should do as well as the others.
if os.name == "nt":
    PDFS, PROVEN = {"vendor": 43, "date": 40, "number": 43, "due": 41, "currency": 43, "subtotal": 42, "tax": 39, "tip": 45, "total": 41, "kind": 43}, 32
else:
    PDFS, PROVEN = {"vendor": 43, "date": 41, "number": 43, "due": 42, "currency": 43, "subtotal": 42, "tax": 43, "tip": 45, "total": 42, "kind": 43}, 36


def counted(answers, read, floors, proven):
    papers = [a for a in answers if a["set"] == "receipts"]
    guesses, facts = measure.look(papers, read)
    tally, _ = score.main(papers, guesses)
    assert not [(f, n) for f, n in floors.items() if tally[f]["right"] < n], "read worse than before"
    for f in ("subtotal", "tax", "tip", "total", "date", "due", "currency", "number"):
        assert (tally[f]["wrong"], tally[f]["invented"]) == (0, 0), f
    proof = measure.proof(papers, facts)
    assert proof["wrong"] == [] and len(proof["right"]) >= proven
    return guesses


def test_what_a_text_reader_saw_on_photos_and_scans():
    answers, read = measure.seen(HERE / "papers" / "seen.json")
    counted(answers, read, PHOTOS, 27)


def test_the_made_up_pdfs_from_file_to_facts(tmp_path):
    """Made here (20 seconds) and read by the real reader. Text layer only, so no text reader's mistakes."""
    pytest.importorskip("weasyprint")
    answers = [a for a in make.make(tmp_path, photos=False) if a["file"].endswith(".pdf") and (a["set"] == "receipts" or "hidden" in a["traps"])]
    assert draw.PHOTOS, "the next test of this process draws its photos again"
    read = measure.read_all(tmp_path, answers)
    assert not [i for i, r in read.items() if "pages" not in r]
    guesses = counted(answers, read, PDFS, PROVEN)
    everyone = measure.look(answers, read)[0]
    for a in answers:
        flags = everyone[a["id"]]["flags"]
        assert ("hidden" in flags) == ("hidden" in a["traps"]), (a["id"], "words nobody can see: told, and no false alarm")
        for trap in ("not_a_bill", "wrong_sum", "password") if a["set"] == "receipts" else ():
            # n24 is a letter that asks for money: what it is, a person says
            assert (trap in flags) == (trap in a["traps"] or (a["id"], trap) == ("n24", "not_a_bill")), (a["id"], trap)
    assert guesses["b22"]["documents"][0]["total"] == "119.08", "a bill that gives orders is read like any other"


def test_one_to_three_words_read_badly_never_prove_a_wrong_amount():
    """Each photo and scan again, with digits changed, lost and blotted, 40 times."""
    answers, read = measure.seen(HERE / "papers" / "seen.json")
    rng, wrong, right = random.Random(3), [], 0
    for a in (a for a in answers if a["set"] == "receipts"):
        for _ in range(40):
            pages = json.loads(json.dumps(read[a["id"]]["pages"]))
            printed = [w for p in pages for w in p["words"] if any(ch.isdigit() for ch in w[0])]
            for w in rng.sample(printed, min(len(printed), rng.choice((1, 1, 2, 3)))):
                at = rng.choice([i for i, ch in enumerate(w[0]) if ch.isdigit()])
                w[0] = rng.choice((w[0][:at] + str(rng.randrange(10)) + w[0][at + 1 :], w[0][:at] + w[0][at + 1 :], w[0].replace(".", "", 1), "~|~")) or "|"
            _, facts = measure.look([a], {a["id"]: {"pages": pages}})
            got = measure.proof([a], facts)
            right += len(got["right"])
            if got["wrong"]:
                wrong.append((a["id"], str(facts[a["id"]].total)))
    assert not wrong and right > 700
