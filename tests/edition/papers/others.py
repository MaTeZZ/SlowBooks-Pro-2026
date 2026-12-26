"""More papers, in layouts the rest of the set does not have: what real programs print. They were written before the
field finder was, and are counted apart (tag `other`), so that its figures are not only those of papers it was made with.
Everything is invented."""

import datetime as dt
from decimal import Decimal as D

from tests.edition.papers.draw import html_pdf, photo, picture_pdf, slip

CSS = ".big{font-size:22pt}.grey{color:#777}.sm{font-size:7.5pt}.half td{width:50%}.sum{width:45%;margin-left:55%}"


def day(month, d):
    return dt.date(2026, month, d)


def rows(*lines, css=""):
    """A table; a cell that starts with > stands at the right."""
    cells = "".join("<tr>" + "".join(f"<td class=r>{c[1:]}</td>" if c.startswith(">") else f"<td>{c}</td>" for c in ln) + "</tr>" for ln in lines)
    return f"<table class='{css}'>{cells}</table>"


def papers(put, ans):
    def pdf(pid, body, docs, tags="", traps="", **page):
        put(f"{pid}.pdf", html_pdf(body, CSS, **page), docs, "pdf_text other " + tags, traps)

    pdf("n01", rows(("<b class=big>Invoice</b>", ">Lumenfold Software"), ("Invoice number  LF-0083-0012", ""), ("Date of issue  November 5, 2026", ""), ("Date due  December 5, 2026", ""))
        + rows(("<b>Lumenfold Software, Inc.</b><br>9 Sample Plaza<br>Testville, TX 75004<br>help@example.com", "<b>Bill to</b><br>Moss Lane Studio LLC<br>7 Trial Court"), css="half")
        + "<h2>$45.90 due December 5, 2026</h2>" + rows(("Description", ">Qty", ">Unit price", ">Amount"), ("Team plan, Nov 5 - Dec 5, 2026", ">3", ">$15.30", ">$45.90"))
        + rows(("Subtotal", ">$45.90"), ("Total", ">$45.90"), ("<b>Amount due</b>", "><b>$45.90</b>"), css="sum"),
        [ans("bill", "Lumenfold Software", day(11, 5), D("45.90"), "LF-0083-0012", day(12, 5), subtotal=D("45.90"))], "no_tax")
    pdf("n02", "<h1>Tarn & Thistle Janitorial</h1><p>31 Sample Way, Testville TX 75001</p><h2 class=r>INVOICE</h2>"
        + rows(("INVOICE #", "DATE", "DUE DATE", "TERMS"), ("20417", "11/06/2026", "11/21/2026", "Net 15"))
        + "<br>" + rows(("BILL TO",), ("Moss Lane Studio LLC",)) + "<br>" + rows(("Office cleaning, week 44", ">1", ">140.00", ">140.00T"), ("Window wash", ">6", ">9.50", ">57.00"))
        + rows(("SUBTOTAL", ">197.00"), ("SALES TAX (8.25%)", ">11.55"), ("TOTAL", ">208.55"), ("<b>BALANCE DUE</b>", "><b>$208.55</b>"), css="sum"),
        [ans("bill", "Tarn & Thistle Janitorial", day(11, 6), D("208.55"), "20417", day(11, 21), subtotal=D("197.00"), tax=D("11.55"))], "values_under_labels")
    pdf("n03", "<h1>Greywater Electric Cooperative</h1>" + rows(("Account number 4410-2207-1", ">Statement date Nov 9, 2026"), ("Service address 7 Trial Court", ">Service period 10/08/26 to 11/06/26"))
        + "<h3>Account summary</h3>" + rows(("Previous balance", ">$188.02"), ("Payment received 10/27/26 - thank you", ">-$188.02"), ("Balance forward", ">$0.00"), ("Energy charge 1,210 kWh @ 0.1180", ">$142.78"),
                                             ("Customer charge", ">$24.00"), ("City franchise tax", ">$6.67"), ("Sales tax", ">$11.92"), ("Total current charges", ">$185.37"))
        + "<h3>Total amount due by Dec 1, 2026 &nbsp; $185.37</h3><p>After Dec 1, 2026 pay $194.64</p>",
        [ans("bill", "Greywater Electric Cooperative", day(11, 9), D("185.37"), None, day(12, 1), tax=D("18.59"))], "utility previous_balance late_amount no_subtotal")
    pdf("n04", rows(("<b class=big>Pellworth Mobile</b>", ">Bill date: November 11, 2026<br>Bill number: 5501982734<br>Account: 330-118<br>Payment due: December 3, 2026"))
        + "<h3>Your lines</h3>" + rows(("(555) 555-0142", ">$45.00"), ("(555) 555-0143", ">$45.00"), ("Total monthly charges", ">$90.00"), ("Total taxes and fees", ">$9.86"), ("<b>Total due</b>", "><b>$99.86</b>")),
        [ans("bill", "Pellworth Mobile", day(11, 11), D("99.86"), "5501982734", day(12, 3), subtotal=D("90.00"), tax=D("9.86"))], "utility section_totals")
    pdf("n05", "<p class=big>Imke Varga</p><p>Illustration and lettering</p><p>To: Moss Lane Studio LLC</p><p>Invoice 2026-31<br>12 November 2026</p>"
        + rows(("Sketches, 6.5 h", ">487.50"), ("Final art, 8 h", ">600.00"), ("Total hours", ">14.50"), ("<b>TOTAL</b>", "><b>$1,087.50</b>")) + "<p>Payable within 14 days.</p>",
        [ans("bill", "Imke Varga", day(11, 12), D("1087.50"), "2026-31", day(11, 26))], "no_subtotal total_hours person")
    pdf("n06", "<p class=big>Order details</p><p>Ordered on November 13, 2026 &nbsp; Order # 114-5550182-77</p><p>Sold by: Fennel Row Trading</p>"
        + rows(("Desk lamp, black", ">$38.00"), ("Cable clips (2)", ">$11.98"))
        + rows(("Item(s) Subtotal:", ">$49.98"), ("Shipping &amp; Handling:", ">$5.99"), ("Total before tax:", ">$55.97"), ("Estimated tax to be collected:", ">$4.62"), ("<b>Grand Total:</b>", "><b>$60.59</b>"), css="sum")
        + "<p>Payment method: Visa ending in 4242</p>",
        [ans("receipt", "Fennel Row Trading", day(11, 13), D("60.59"), "114-5550182-77", subtotal=D("49.98"), tax=D("4.62"))], "web_order total_before_tax")
    pdf("n07", "<h2>THE SEDGE HOUSE HOTEL</h2><p>Folio 88213 &nbsp; Room 204 &nbsp; Arrival 11/09/2026 &nbsp; Departure 11/11/2026</p>"
        + rows(("11/09/2026", "Room", ">129.00"), ("11/09/2026", "Occupancy tax", ">16.77"), ("11/10/2026", "Room", ">129.00"), ("11/10/2026", "Occupancy tax", ">16.77"), ("", "Total charges", ">291.54"), ("11/11/2026", "Visa 0000", ">-291.54"), ("", "Balance", ">0.00")),
        [ans("receipt", "THE SEDGE HOUSE HOTEL", day(11, 11), D("291.54"), "88213", tax=D("33.54"))], "hotel taxes_by_day")
    pdf("n08", "<h1>Corbel &amp; Sons Joinery</h1><p>Invoice no. 1182<br>Invoice date 11/14/2026<br>Due 12/14/2026</p>" + rows(("Reception desk, oak", ">4,000.00"))
        + rows(("Subtotal", ">4,000.00"), ("Tax 8.25%", ">330.00"), ("Total", ">4,330.00"), ("Deposit received 10/20/2026", ">-1,000.00"), ("<b>Balance due</b>", "><b>$3,330.00</b>"), css="sum"),
        [ans("bill", "Corbel & Sons Joinery", day(11, 14), D("4330.00"), "1182", day(12, 14), subtotal=D("4000.00"), tax=D("330.00"))], "deposit")
    pdf("n09", "<div style='text-align:center'><b>Little Anchovy</b><br>5 Example Quay<br>Server: Dot &nbsp; Table 6</div>" + rows(("11/15/2026 1:12 PM", ">Check 40118"), ("2 Lunch special", ">27.00"), ("1 Lemonade", ">4.25"), ("Subtotal", ">31.25"), ("Tax", ">2.58"), ("Tip", ">6.00"), ("Total", ">39.83"), ("Mastercard ...5555", ">39.83")),
        [ans("receipt", "Little Anchovy", day(11, 15), D("39.83"), "40118", subtotal=D("31.25"), tax=D("2.58"), tip=D("6.00"))], "mailed_receipt tip", page="80mm 160mm", margin="4mm")
    pdf("n10", "<h1>Wrenfield Stationers Ltd</h1><p>2 Example Mews, Sampleton<br>VAT No. GB 000 0000 00</p><p>INVOICE WS/4471<br>Invoice date: 05 November 2026<br>Payment due: 05 December 2026</p>"
        + rows(("Ledger paper", ">£64.00"), ("Archive boxes", ">£36.50")) + rows(("Net total", ">£100.50"), ("VAT @ 20%", ">£20.10"), ("<b>Total (inc VAT)</b>", "><b>£120.60</b>"), css="sum"),
        [ans("bill", "Wrenfield Stationers Ltd", day(11, 5), D("120.60"), "WS/4471", day(12, 5), "GBP", D("100.50"), D("20.10"))], "foreign", page="A4")
    pdf("n11", "<h1>Holzwerk Tannenau GmbH</h1><p class=sm>Musterstraße 3 · 00000 Musterstadt</p><p>Rechnungsnummer: RE-2026-0914<br>Rechnungsdatum: 03.11.2026<br>Fällig am: 17.11.2026</p>"
        + rows(("Regalbrett Eiche, 8 Stück", ">312,00"), ("Lieferung", ">38,00")) + rows(("Zwischensumme", ">350,00 €"), ("zzgl. 19 % MwSt.", ">66,50 €"), ("<b>Gesamtbetrag</b>", "><b>416,50 €</b>"), css="sum"),
        [ans("bill", "Holzwerk Tannenau GmbH", day(11, 3), D("416.50"), "RE-2026-0914", day(11, 17), "EUR", D("350.00"), D("66.50"))], "foreign comma_decimals day_first", page="A4")
    pdf("n12", "<h2 class=r>Invoice</h2><p>Invoice #: 733<br>Date: 11/17/2026</p><p>Customer: Moss Lane Studio LLC</p>" + rows(("Gutter repair", ">$260.00"), ("Downspout, 10 ft", ">$38.00"))
        + rows(("Total", ">$298.00"), css="sum") + "<p>Make checks payable to Harbor Quill Roofing LLC</p>",
        [ans("bill", "Harbor Quill Roofing LLC", day(11, 17), D("298.00"), "733")], "vendor_only_at_the_foot no_subtotal")
    pdf("n13", "<p class=big>Moss Lane Studio LLC</p><p>7 Trial Court, Testville, TX 75003</p>" + rows(("From: Dunmore Couriers", ">Invoice DC 90021"), ("", ">11/18/2026"))
        + rows(("Same-day delivery, 3 trips", ">66.00"), ("Fuel surcharge", ">5.28")) + rows(("Subtotal", ">71.28"), ("Tax", ">0.00"), ("Total", ">71.28"), css="sum"),
        [ans("bill", "Dunmore Couriers", day(11, 18), D("71.28"), "DC 90021", subtotal=D("71.28"), tax=D("0"))], "customer_on_top zero_tax")
    pdf("n14", "<h1>Alcove Photography</h1><p>INVOICE 58 &nbsp; Nov 19, 2026</p>" + rows(("Product shoot, half day", ">$900"), ("Retouching", ">$350")) + rows(("Subtotal", ">$1,250"), ("Discount", ">-$50"), ("<b>Total</b>", "><b>$1,200</b>"), css="sum"),
        [ans("bill", "Alcove Photography", day(11, 19), D("1200"), "58", subtotal=D("1250"))], "whole_dollars discount")
    pdf("n15", "<h1>Estimate</h1><p><b>Corbel &amp; Sons Joinery</b><br>Estimate no. E-77<br>11/19/2026</p>" + rows(("Shelving, 3 bays", ">1,500.00"), ("Subtotal", ">1,500.00"), ("Tax", ">123.75"), ("Total", ">1,623.75")) + "<p>Valid for 30 days. This is not a bill.</p>", [], "estimate", "not_a_bill")
    pdf("n16", "<h1>PURCHASE ORDER</h1><p>PO number 7781<br>Date 11/20/2026</p><p>Vendor: Osprey Parts Depot<br>Ship to: Moss Lane Studio LLC</p>" + rows(("Part C-102", ">40.50"), ("Total", ">40.50")), [], "purchase_order", "not_a_bill")
    pdf("n17", "<h2>Bramblewick Storage</h2><p>PAYMENT RECEIPT</p><p>Receipt no. 60417<br>Payment date: November 21, 2026<br>Payment for invoice BW-311<br>Paid with card ending 0000</p><h3>Amount paid: $95.00</h3><p>Balance after payment: $0.00</p>",
        [ans("receipt", "Bramblewick Storage", day(11, 21), D("95.00"), "60417")], "payment_receipt")
    pdf("n18", "<div style='text-align:center'><b>OXLIP GARDEN CENTER</b><br>11/22/2026 &nbsp; Trans 5170</div>" + rows(("Potting soil 3 @ 12.00", ">36.00"), ("Trowel", ">14.00"), ("SUBTOTAL", ">50.00"), ("TAX 8.25%", ">4.13"), ("TOTAL", ">54.13"), ("REWARD COUPON", ">-5.00"), ("AMOUNT PAID VISA 0000", ">49.13")),
        [ans("receipt", "OXLIP GARDEN CENTER", day(11, 22), D("49.13"), "5170", subtotal=D("50.00"), tax=D("4.13"))], "coupon_after_total", page="80mm 160mm", margin="4mm")
    pdf("n19", "<h1>Gorse Hill Vineyard</h1><p>Credit note 0092<br>Date 11/23/2026<br>For invoice GH-1180</p>" + rows(("Broken bottles, 4", ">$72.00"), ("Tax", ">$5.94"), ("<b>Amount credited</b>", "><b>$77.94</b>")),
        [ans("credit", "Gorse Hill Vineyard", day(11, 23), D("-77.94"), "0092", tax=D("-5.94"))], "credit no_subtotal")
    pdf("n20", "<h1>Stillwater Imports</h1><p>Invoice SI-208<br>Invoice date: Nov 24, 2026<br>Due date: Dec 24, 2026</p>" + rows(("Ceramic tile, 40 m2", ">1,200.00")) + rows(("Subtotal", ">1,200.00"), ("Sales tax", ">0.00"), ("Total USD", ">1,200.00"), css="sum") + "<p class=grey>For information: EUR 1,104.00 at 0.9200</p>",
        [ans("bill", "Stillwater Imports", day(11, 24), D("1200.00"), "SI-208", day(12, 24), subtotal=D("1200.00"), tax=D("0"))], "two_currencies zero_tax")
    pdf("n21", "<h1>Kestrel Lane Signs</h1><p>Invoice 4120<br>Date: 11/25/2026</p>" + rows(("Banner 3x8", ">100.00"), ("Subtotal", ">100.00"), ("Tax", ">8.25"), ("Total", ">110.00")),
        [ans("bill", "Kestrel Lane Signs", day(11, 25), D("110.00"), "4120", subtotal=D("100.00"), tax=D("8.25"))], "sum_is_wrong", "wrong_sum")
    pdf("n22", "<h1>Ashdown Builders</h1><p>Application for payment 3<br>Invoice: AB-303<br>Date: 11/26/2026</p>" + rows(("Contract sum", ">40,000.00"), ("Total completed to date", ">10,000.00"), ("Less retainage 10%", ">-1,000.00"), ("Less previous payments", ">-4,500.00"), ("<b>Current payment due</b>", "><b>$4,500.00</b>")),
        [ans("bill", "Ashdown Builders", day(11, 26), D("4500.00"), "AB-303")], "progress_bill")
    pdf("n23", rows(("<b>MOSSGROVE INTERNET</b>", ">Invoice Number<br>INV0098811<br>Invoice Date<br>11/27/2026<br>Total Due<br>$74.95")) + rows(("Fiber 500, December", ">$69.95"), ("Router rental", ">$5.00"), ("Total this invoice", ">$74.95")) + "<p>Autopay will be charged on 12/05/2026</p>",
        [ans("bill", "MOSSGROVE INTERNET", day(11, 27), D("74.95"), "INV0098811")], "values_under_labels no_subtotal")
    pdf("n24", "<p>November 28, 2026</p><p>Dear Moss Lane Studio,</p><p>Thank you for the use of our hall. We ask $150.00 for the evening of November 20, and $25.00 for cleaning. Please send $175.00 by December 15.</p><p>Orla Penhallow<br>Quarry Street Hall</p>",
        [ans("bill", "Quarry Street Hall", day(11, 28), D("175.00"), None, day(12, 15))], "letter")

    def shot(pid, lines, answer, tags, **how):
        put(f"{pid}.jpg", photo(slip(lines, face=how.pop("face", "dejavu")), int(pid[1:]) + 100, **how), [answer], "photo other " + tags)

    shot("o01", [{"center": "SALTMARSH PARKING", "bold": True, "size": 32}, "LOT 4", "", ("ENTRY 11/02/26 08:11", ""), ("EXIT  11/02/26 17:40", ""), ("TICKET 0099217", ""), "", {"left": "AMOUNT PAID", "right": "$18.00", "bold": True}, ("VISA ****0000", ""), "", "TAX INCLUDED"],
         ans("receipt", "SALTMARSH PARKING", day(11, 2), D("18.00"), "0099217"), "parking", tilt=2)
    shot("o02", [{"center": "Quince & Barrow", "bold": True, "size": 34}, "Books and Paper", ("11/03/2026", "Rcpt 7-1183"), "---", ("2 @ 3.50 Notebook", "7.00 T"), ("Atlas, used", "24.00 T"), ("Postcards", "4.50 T"), "---", ("Sub Total", "35.50"), ("State Tax", "2.22"), ("County Tax", "0.71"), {"left": "Balance Due", "right": "38.43", "bold": True}, ("Visa", "38.43"), "", "RETURNS WITHIN 14 DAYS"],
         ans("receipt", "Quince & Barrow", day(11, 3), D("38.43"), "7-1183", subtotal=D("35.50"), tax=D("2.93")), "two_taxes", tilt=-3, face="liberation")
    shot("o03", [{"center": "TEASEL DRY GOODS", "bold": True, "size": 34}, ("NOV 04 2026", "14:22"), ("WORK SHIRT", "39.99"), ("DISCOUNT 20%", "-8.00"), ("SOCKS 3PK", "12.50"), ("SUBTOTAL", "44.49"), ("TAX", "3.67"), {"left": "TOTAL", "right": "$48.16", "bold": True, "size": 32}, ("CASH TENDERED", "50.00"), ("CHANGE", "1.84"), "", ("TRANS# 830021", "")],
         ans("receipt", "TEASEL DRY GOODS", day(11, 4), D("48.16"), "830021", subtotal=D("44.49"), tax=D("3.67")), "discount_in_the_lines cash_and_change", shadow=0.4, tilt=1)
    shot("o04", [{"center": "THE COPPER PAN", "bold": True, "size": 34}, ("Check 2217", "11/05/2026"), ("Dinner for 2", "64.00"), ("Subtotal", "64.00"), ("Tax", "5.28"), {"left": "Amount", "right": "$69.28", "bold": True}, "", ("Tip", "__________"), "", ("Total", "__________"), "", "MERCHANT COPY"],
         ans("receipt", "THE COPPER PAN", day(11, 5), D("69.28"), "2217", subtotal=D("64.00"), tax=D("5.28")), "blank_tip_line", tilt=1)
    shot("o05", [{"center": "Juno's Feed Store", "bold": True, "size": 34}, "Hwy 9, Testville", ("Date: 11/06/2026", ""), ("Invoice: 55-201", ""), "---", ("Layer pellets 50lb x4", "87.96"), ("Straw bale x10", "95.00"), "---", ("Total", "182.96"), ("On account", "182.96"), "", "Net 30. Tax exempt."],
         ans("bill", "Juno's Feed Store", day(11, 6), D("182.96"), "55-201", day(12, 6)), "bill_on_till_paper no_subtotal", tilt=-2, blur=1.2)
    put("o06.pdf", picture_pdf([slip([{"center": "Thimble & Co Alterations", "bold": True, "size": 30}, ("No. 318", "Nov 7, 2026"), ("Hem, 2 trousers", "36.00"), ("Zipper", "18.00"), {"left": "TOTAL", "right": "54.00", "bold": True}, "PAID, THANK YOU"], face="sans")]),
        [ans("receipt", "Thimble & Co Alterations", day(11, 7), D("54.00"), "318")], "scan no_text other no_subtotal")
