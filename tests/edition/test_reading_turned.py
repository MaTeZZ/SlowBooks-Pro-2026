"""A word that turns money round makes a person look, unless its phrase is known to be harmless (reading/turned.py).

The wordings are those reviewers made, and five lots written blind, each before
the rule had seen it. What the rule must not do is ask of ordinary papers.
"""

import time
from datetime import date
from decimal import Decimal

import pytest

from app.edition import documents
from app.edition.paper import _TURNED
from app.edition.reading import fields, turned, words
from tests.edition.papers.ordinary import P as ORDINARY
from tests.edition.papers_fake import item, lay, pdf, read, yes
from tests.edition.test_bad_ai import ai, world  # noqa: F401  (fixtures)
from tests.edition.test_cards import books  # noqa: F401
from tests.edition.test_checks import DAY, fuel, known  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401

SLIP = ["SHELL", "12/20/2026", "Unleaded   40.00", "Subtotal   $40.00", "Tax   $2.50", "Total   $42.50", "Visa ending 4417"]
BILL = ["ZETA SUPPLY", "Invoice INV-100", "12/16/2026", "Bill to: Bee Co", "Widgets   $100.00", "Subtotal   $100.00", "Sales tax   $8.25", "Total due   $108.25"]
# fmt: off
# said on a slip at the top or at the foot: this money was not spent, came back, or was paid some other way
NOT_SPENT = (
    "TRADE-IN | TRADED IN | E-VOUCHER | BOTTLE RETURN CASH VOUCHER | W CASH REWARDS   42.50 | MONEY ORDER | CASH ADVANCE | CARD RELOAD | GIFT RECEIPT | PAID ONLINE | TRAINING | PLEASE TRY ANOTHER CARD | CARD REMOVED TOO SOON | "
    "QTY -1 | TOTAL   <42.50> | VISA 4417   42.50R | "
    "REFUND RECEIPT | ** VOID ** | Insurance refund | Type: RETURN | CREDIT SLIP | Refunded to Visa ending 4417 | Refund to card   $42.50 | Transaction type: Refund | We have refunded your purchase | Your refund arrives in 5 days | VOIDED TRANSACTION | "
    "** VOID SALE ** | RETURN SALE | MERCHANDISE RETURN | CARD DECLINED | Transaction declined - not charged | Order #1234 has been cancelled | Your order was cancelled. You were not charged. | "
    "PRE-AUTHORIZATION - THIS IS NOT A CHARGE | RETURN | Type   Return | SALE TYPE   RETURN | RETURN WITH RECEIPT | EXCHANGE / RETURN | Amount returned to your card ending 4417 | NOT APPROVED | "
    "Your subscription renews soon | STORE CREDIT ISSUED | LAYAWAY | PREPAY RECEIPT | TRAINING MODE - NOT A SALE | ON ACCOUNT   42.50 | TRANSACTION CANCELED BY CUSTOMER | "
    "Money back to original payment | RTN | REFD | Sale reversed | Reversal of sale 8812 | VOID | POST VOID | Voided by manager | CHARGEBACK | Exchange - even | Even exchange | "
    "Store credit issued | We returned your payment | Your card has been credited | This amount will be credited to your account | Your order could not be completed. You will not be charged. | "
    "Payment on hold | Authorization hold - released in 3 days | Pre-auth only | Temporary authorization | Payment is being processed | Transaction incomplete | Do not honor - call issuer | "
    "INSUFFICIENT FUNDS | Paid with gift card | Paid with 4,250 points | Points redeemed 4,250 | Less rebate | Manufacturer rebate approved | Reimbursed by insurance | DUPLICATE | "
    "DUPLICATE RECEIPT | REPRINT | COPY | Sample receipt | Training mode - not a sale | TEST TRANSACTION | Disputed transaction | Layaway deposit | Deposit on order 5512 | Quote valid 30 days | "
    "Your estimate | Customer credit | Overpayment returned | Price adjustment refunded | Refund amount | Refund of $42.50 was issued | RETURN OF MERCHANDISE | Returned item | Sale void | "
    "Order status: Cancelled | Status: Refunded | Status: Pending | Credit issued to Visa ending 4417 | Your trial ends soon | Declined by issuer | Payment reversed on 12/22/2026 | "
    "Your refund is on its way | Charged back | We've sent your money back | Amount credited | Your bank will show this as a credit | Order cancellation confirmed | Item sent back 12/18/2026 | "
    "Payment bounced | Card not accepted - transaction ended | Customer refused goods | Merchandise received back | This purchase was undone | Sale abandoned | NO SALE | Transaction timed out | "
    "Partial refund given | Amount to be refunded | REFUND TO ORIGINAL TENDER | RTRN | Money returned | Purchase return | Credited | CR MEMO | Paid from store credit | Paid by rewards | "
    "Bought on layaway | Bill me later | Buy now pay later: 1 of 4 | House acct | Put on tab | Charge to: Bee Co | Quotation only | PROFORMA | Statement copy | Second copy | Dup receipt | "
    "Practice receipt | Demo | Not valid as a receipt | Expected charge | Your order is awaiting payment | Awaiting approval | Estimated charges | Hold for authorization | Auth hold | "
    "Chargeback received | TYPE: REFUND | *** RETURN SALE *** | Merch return | Credit voucher | Your money is on the way back to you | We are refunding you $42.50 | "
    "Your refund was sent to Visa ending 4417 | Order #5512 cancelled at your request | CANCEL SALE | TRANS VOIDED 14:02 | DECLINED 05 | Card declined - try another card | Payment was declined | "
    "Payment did not go through | Processing - not final | This charge is pending and may change | Pre-authorized amount | Gas pump authorization | Your free trial has started | Renewal reminder | "
    "Next invoice preview | You will be charged on January 5 | Charged to account 5512 | Tendered: store credit | Paid with rewards | Gift card tendered | Balance to be paid on pickup | "
    "Deposit paid today | Special order deposit | DUPLICATE COPY | Reprinted 12/20/2026 | Test only | Void slip | Sale voided after close | Exchange receipt | Even swap | "
    "Warranty replacement - no charge | Rebate claim | Employee reimbursement | Dispute resolved in your favor | Refund slip | RETURN/EXCHANGE | Return complete | Item brought back by customer | "
    "REFUND - CARD PRESENT | We are sorry your order was cancelled | Transaction voided | Void sale 8812 | Declined - insufficient funds | Payment not received | Payment rejected by bank | "
    "Card was not charged | Estimate total | Hold placed on card | Pre-auth amount | Awaiting payment | Payment scheduled for 01/05/2027 | Store credit used | "
    "Gift card redemption | Loyalty points used | Paid from your balance | Reward applied | Charge account sale | ON ACCOUNT | Billed to account | Customer will be invoiced | Cust copy of refund | "
    "Reissued receipt | Replacement receipt | Order pending | Your deposit has been received | Balance due at pickup | Original sale refunded | Return authorization | "
    "Credit note issued | Price match refund | Refund pending | Partial return | Refund processed 12/20/2026 | RETURNED GOODS | Your return is complete | Return accepted | Credit back to card | "
    "CRDT | SALE CANCELLED | Purchase cancelled by cashier | This transaction was voided | CARD NOT CHARGED | Not a valid sale | Declined: do not deliver goods | Try again - payment failed | "
    "Your payment is still pending | Payment being reviewed | Authorization only - not captured | Preliminary amount | Estimated fare | Trip cancelled - no charge | Free trial, renews at | "
    "Subscription cancelled | We refunded the difference | Exchanged for item 8812 | Settled with store credit | Gift card balance applied | Points used: 4,250 | Charged to house | "
    "Put it on our account | Reservation deposit | Customer owes balance | Copy of receipt 8812 | Duplicate | Sample | Merchandise credit issued | Price adjustment | "
    "Employee will be reimbursed | Chargeback notice | Disputed by cardholder | Overcharge returned | "
    "CORE BANK | CORES RECEIVED - THANK YOU | CORE TURN-IN | OLD CORES IN | EMPTY KEGS PICKED UP | EMPTIES | PALLETS IN | VISA RFND 4417 | TRANS TYPE: RFD | MDSE RET | DEP BACK | CR TO CARD | UNWANTED ITEM | "
    "PAID TO CUSTOMER VISA 4417 | WE PAY YOU | Funds post to your card in 3-5 business days | Your money is on its way and arrives in 3 to 5 days | You sent these back | Goodwill adjustment | Dana Lee paid you | "
    "You received a payment | Your payout is on the way | Fare difference in your favor | VISA 4417   -42.50 | VISA 4417   (42.50) | VISA 4417   42.50- | Visa 4417   \u2212$42.50 | "
    "Your card will be charged when your order ships | We charge your card when your items are ready | We'll charge your card when your order ships | You won't be charged until your items ship | "
    "You won\u2019t be charged until your items ship | We will charge this card once your proof is approved | Your payment method will not be billed before dispatch | Payment will be taken on dispatch | "
    "Payment is collected on the day of delivery | Payment is taken at the hotel | Ships 01/09/2027. We bill your card that day. | Charged when shipped | PRE-ORDER ships in February | "
    "This is an order acknowledgement | Scheduled pickup: pay in store | "
    "Pay when you collect | No payment taken yet | Your account will be debited when shipped | You'll be charged at delivery"
).split(" | ")
# the same on a bill: it is no bill, or not one to pay as it stands
NOT_OWED = (
    "CREDIT | See credit memo CM-9 | Credit memo CM-9 applied | DRAFT - do not pay | INVOICE - CREDIT | Document type: Credit | Type   Credit | RETURN INVOICE | Reason: goods returned | This is a credit | This invoice cancels invoice 5110 | "
    "DO NOT PAY - FOR YOUR RECORDS | DEPOSIT REQUEST | RESERVATION | SECOND REMINDER | OPEN ITEMS | This invoice was settled on 12/16/2026 by bank transfer. Nothing to pay. | "
    "A credit of $60.00 from last month was used. | Installment 1 of 4, due now: $306.25 | COPY - NOT AN ORIGINAL INVOICE | DUPLICATE INVOICE | SECOND NOTICE | FINAL NOTICE - PAST DUE | "
    "Reminder: this invoice is overdue | Your account is past due | This invoice was cancelled on 12/18/2026 | VOID - replaced by INV-101 | Credit balance | Credit to your account | "
    "You have a credit with us | This is an estimate, not a bill | PRO FORMA | Draft for review | SAMPLE INVOICE | Statement of outstanding invoices | Includes unpaid invoice INV-88 | "
    "Includes balance brought forward | Includes amount carried forward from November | This replaces our invoice of 12/01/2026 | Corrected invoice | Do not pay this invoice | "
    "No payment is due. For your records only. | Held pending approval | Bid 4455 | Sales proposal | Deposit invoice | 50% deposit | Retainer request | In dispute | Adjusted invoice | "
    "Reversal of invoice INV-90 | Includes your previous balance | Less rebate already sent | Refund due to you | Returned goods | This amount is in arrears | Includes prior charges | "
    "Your last invoice is included | Partial credit applied | This invoice has been paid | Superseded | Replacement invoice | INVOICE - REISSUED | Account in arrears | Collections | "
    "Your account shows a credit | Billed in error | Please disregard | Please disregard this invoice | Written off | Contested charges | Advance payment request | Prepayment invoice | "
    "Preliminary invoice | Interim bill, final to follow | Return credit | Late from last time | Including November's bill | Includes what you owed before | Overdue statement | "
    "Notice of nonpayment | Unpaid since November | Payment already received | You have overpaid | Balance transferred from old account | Consolidated invoice for INV-88 and INV-90 | "
    "Sent twice by mistake | Second mailing | CREDIT INVOICE | Invoice type: CR | Goods returned 12/12/2026 | Credit for returned goods | We have credited your account | Cancelled order | "
    "Do not remit | No remittance required | Autopay processed 12/15/2026 | Customer estimate | PROPOSAL ACCEPTED | Quotation | Draft | Copy of invoice | "
    "INVOICE (COPY) | Duplicate copy | Past due | 60 days past due | Your account is overdue | Prior balance included | Includes last month's balance | Includes unpaid charges from October | "
    "Statement of account | Open invoices listed below | Final demand | Payment reminder | Disputed | On hold | Amended invoice | This invoice supersedes INV-99 | Deposit due | "
    "Retainer replenishment | CREDIT ADJUSTMENT | Credited in full | Return for credit | Do not pay - credit | Cancelled | VOIDED | VOID | REVERSED | Proforma only | Budget estimate | "
    "Final notice before collection | Overdue since 11/16/2026 | Past due notice | 2nd notice | Reminder | Reprint | Duplicate of INV-99 | COPY | Includes balance of last invoice | "
    "Brought forward from INV-88 | Unpaid balance included | Payment on hold | In dispute since November | Revised | Correction to INV-88 | Already paid by card | Auto payment scheduled | "
    "Refund to follow | Your retainer will be used | Deposit request | Credit memo attached | Rebate applied | Written off 12/01/2026 | CREDIT - DO NOT PAY | Supplier credit | "
    "Return authorization 5512 | Refund invoice | Void and reissue | Cancelled by request | Reversed 12/20/2026 | Not payable | Informational only | Quote for approval | Estimate | Draft copy | "
    "Pro-forma | Work proposal | PAST DUE | Seriously past due | Overdue - pay now | This is your second reminder | Balance forward included | Includes prior month | Includes unpaid November bill | "
    "Outstanding amount included | Also covers INV-88, still unpaid | Duplicate billing | Copy | Rebill of INV-88 | Replaces INV-99 | Under dispute | Payment pending | Paid by deposit | "
    "Deposit applied | Retainer applied | Less credits | Prepaid | Partially refunded"
).split(" | ")
# in a bill's own sum: last month's
OLD = (
    "Past due | Amount of last bill | Unpaid last month | Last month | Overdue | Arrears | Carried over | Outstanding from last invoice | Previous balance | Past due from 11/08/2026 | "
    "Prior month unpaid | November charges | Invoice AB-0019, still open | Balance forward | Opening balance | Balance from November | Previous charges | Prior invoices | Unpaid invoice INV-88 | "
    "Late November invoice | Brought forward | Old balance | Amount overdue | Last statement | Balance last bill | Outstanding | Past-due amount | Still owing | "
    "Finance charge on overdue balance | Last time | Earlier amount | November's bill | Invoice INV-88 | Balance | Unsettled | Amount b/f | Bal fwd | B/F | Prev bal | O/S balance | "
    "Not yet settled | Remaining from INV-88 | Past charges | Previous balance due | Balance fwd | Past due balance | Unpaid from October | Last invoice | Outstanding balance | Overdue amount | "
    "Carryover | Amount outstanding from INV-88 | Prior period | October balance | Arrears to date | Open balance | Delinquent charges | Past due from last statement | Bal. fwd | "
    "Carried from November | Unpaid portion of INV-88 | Previously billed | Prior bal | Outstanding invoices | Last month's charges | Overdue invoice 88 | Late balance | Amount past due | "
    "Amount carried over | Previous month | Previous amount due | Prior amount | Past due from October | Bal forward | Last month balance | Unpaid invoices | Outstanding from before | Carried fwd | "
    "Overdue from INV-88 | October invoice | Amount still owed | Arrearage | Previous unpaid | Balance on last statement"
).split(" | ")
# what shops and suppliers print at the foot of everything
FOOT_OF_A_SLIP = (
    "RETURNS | Return policy | RETURN POLICY: 30 days | Returns will be credited to the original card | Refunds are credited to your card | Items returned to store within 30 days | "
    "Next scheduled payment: January 14, 2027 | Customer account: 5512 | Sign up for a store account today | Do not pay the driver | Your account number 99120 | Returned checks: $35.00 fee | "
    "Scheduled maintenance is due | Merchandise can be returned for store credit | Void where prohibited | Void if altered | If declined, call your bank | Protection plan: declined | "
    "Refundable deposit | No refund or exchange on sale items | CREDIT SALE | SALE   CREDIT | Entry: Chip   Credit | CREDIT   $42.50 | Bottle deposit   $0.60 | Draft beer   $7.00 | VOID   -7.00 | "
    "Returns   0.00 | Gift cards sold here | Cancel any time | CUSTOMER COPY | Authorization # 004412 | Please retain receipt for warranty purposes | Refund or exchange only with original receipt | "
    "Merchandise must be unused and in original box | Electronics may be exchanged for the same item only | No cash refunds. Store credit only. | Refunds by check take 10 business days | "
    "We do not refund shipping charges | Opened software cannot be returned | 30-day price guarantee | Seasonal items are final sale after December 24 | Save this receipt for easy returns | "
    "Buy 5 get 1 free: 3 of 5 punches | Total savings today   $3.20 | You could have saved $4.25 with our card | Rewards number   ****8812 | Earned today: 42 stars | "
    "200 points = $5 off your next visit | Points expire after 12 months | Balance on your loyalty card: 118 stars | Thank you for being a member since 2019 | "
    "Get a free coffee: complete our survey within 7 days | Survey code: 0412 3388 1190 22 | For chance to win $1,000 visit example.com/survey | Coupon: $5 off $25, valid 12/26/2026 to 01/05/2027 | "
    "Not valid with any other offer | Contactless   Purchase   Approved | APPR CODE 118822   REF 004412 | Cardholder agrees to pay the above total per issuer agreement | "
    "I agree to pay above total amount according to card issuer agreement | Signature not required | Card type: Visa Credit | Account type: Credit | Application label: VISA CREDIT | "
    "AID A0000000031010   TVR 0000008000 | TYPE: PURCHASE   MODE: ISSUER | US DEBIT | Items marked T are taxable | Change   $0.00 | Cash back   $0.00 | Gift wrap available at the service desk | "
    "Order pickup and delivery available | Now hiring! Apply in store | Download our app for digital coupons | Prices may differ online | Tax exempt customers: see manager | "
    "Report problems with this order within 24 hours | Lost and found: ask at the front desk | How did we do? Text 55512 | Follow us on Instagram | Driver earned 100% of your tip | "
    "Suggested gratuity   15% 6.38   18% 7.65   20% 8.50 | Pump calibrated 03/2026 | Propane tanks are exchange only | Core charge is refunded when you bring back your old battery | "
    "Battery warranty: 24 months free replacement | Oil change due at 48,200 miles | Last visit 09/14/2026 | Your next appointment: 01/12/2027 at 9:30 AM | Reservation 44-1802 | "
    "RETURN BY 01/19/2027 | Core charge   $22.00 | Core deposit   $40.00 | Foam core board   $12.00 | Preorder pies by Dec 22 | Recycle your empty cartridges and earn $2 | Turn in your old phone for up to $300 | "
    "Your card was charged $42.50 | Paid to: Shell | Visa ending 4417 - $42.50 | Card on file: Visa ending in 4417 | We will email you when it ships | Estimated delivery Jan 4 | All proceeds go to the school | "
    "We charge half price for no-shows | If you miss your appointment your card will be charged $25.00 | We buy used books | Bring money for the bus | Delivered to customer | Pay in store or online | Payment made at pickup | Ret. policy: see example.com | "
    "Sales tax will be collected on delivery charges | Receipt sent to your card email | Order shipped 12/19/2026 | Payment method: Visa ending in 4417 | Curbside pickup ready 12/20/2026 | Card charged on 12/20/2026 | "
    "Check-in 12/19/2026   Check-out 12/20/2026 | Tickets are non-transferable and nonrefundable | Baggage fees are not included | This is your receipt. Please keep it. | Original receipt"
).split(" | ")
FOOT_OF_A_BILL = (
    "A fee is added if not paid by the due date | Overdue accounts are charged 1.5% a month | Past due balances cost $15.00 a month | Unpaid balances incur interest | "
    "Description   Charges   Credits   Balance | Past due   $0.00 | Outstanding service since 1980 | Returns only with a credit memo number from our office. | "
    "A credit memo is issued within 10 days of a return. | Please quote our invoice number | Quote no. Q-77 | Estimate #: 1021 | No credit will be given after 10 days | "
    "Heat exchanger cleaning   $80.00 | 2025 tax return   $80.00 | Prior reading 1,120   Present reading 1,134 | Balance due   $108.25 | Payments since last bill   $84.11 | "
    "Please pay from this invoice. No statement will be sent. | Please make check payable to Zeta Supply and mail to the address above. | Please include your invoice number on your check | "
    "Make payments at zeta.example/pay | We accept Visa, MasterCard, American Express and ACH | A 3% fee applies to credit card payments | Credit card authorization form attached | "
    "Late charge of 1.5% per month (18% per year) on balances over 30 days | A $25 late fee will be assessed on past due accounts | Finance charges accrue on unpaid balances | "
    "Service may be interrupted for nonpayment | In the event of default the customer agrees to pay collection costs and attorney fees | NSF checks are subject to a $30 fee | "
    "Checks returned by the bank are charged $30.00 | Please notify us of any errors within 10 days | Goods remain our property until paid for | "
    "Claims must be made within 5 days of receipt of goods | All sales are final unless goods are defective | Returns are subject to a 15% restocking fee | Prices subject to change without notice | "
    "Quoted prices are good for 30 days | This invoice was prepared from quote 2291 | Work completed as per signed estimate | Sales tax permit no. 88-120331 | "
    "Remittance stub: please return with your payment | Tear here and return with payment | Amount paid $__________ | Amount enclosed: ____________ | Please allow 5 days for mailing | "
    "Your business is greatly appreciated! | Questions about your bill? Call 800-555-0144. | If you believe there is an error on your bill write to us within 60 days | "
    "If payment has already been sent, thank you | If you have already paid, please disregard this notice | Your payment is due on the date shown above | "
    "Sign up for automatic payments and never miss a due date | Paperless billing is available | Account representative: Dana Cole | Balance is due in full 30 days from the invoice date | "
    "Early payment is appreciated | A deposit may be required for new accounts | Deposits are applied to the final invoice | Permits and inspections are billed at cost | "
    "Change orders are billed separately | Overtime was approved by your office | Meter read type: Actual | Days in billing period: 30 | Your average daily cost   $2.86 | "
    "Your card on file will be charged on the due date. | Interest of 1.5% per month will be charged on all overdue amounts | Your account will be charged a $25.00 late fee | Payable in U.S. funds | Goods received in good order | Payment received   -$20.00 | "
    "Consumer deposit on file   $0.00 | Messages: Our office will be closed December 25"
).split(" | ")
# fmt: on


def asks(lines, total, kind, name=""):
    texts = words.lines(lay(lines))
    style = words.Style(texts)
    return turned.asks([(t, {abs(v) for _, v in style.money(t)}) for t in texts], Decimal(total), kind, name)


def test_what_turns_the_money_round_is_asked_wherever_it_stands():
    passed = [w for w in NOT_SPENT for at in (1, 7) if not asks([*SLIP[:at], w, *SLIP[at:]], "42.50", "expense", "SHELL")]
    passed += [w for w in NOT_OWED for at in (3, 8) if not asks([*BILL[:at], w, *BILL[at:]], "108.25", "bill", "ZETA SUPPLY")]
    passed += [w for w in OLD if not asks([*BILL[:4], f"{w}   $84.11", "Water   $100.00", "Total due   $184.11"], "184.11", "bill", "ZETA SUPPLY")]
    assert passed == []


def test_what_is_printed_on_everything_is_not():
    asked = [(w, said) for w in FOOT_OF_A_SLIP if (said := asks([*SLIP, w], "42.50", "expense", "SHELL"))]
    asked += [(w, said) for w in FOOT_OF_A_BILL if (said := asks([*BILL, w], "108.25", "bill", "ZETA SUPPLY"))]
    assert asked == []


def test_of_ordinary_papers_at_most_one_in_twenty_is_asked():
    asked = {name: said for name, p in ORDINARY.items() if (said := asks(p["lines"], p["total"], p["kind"], p["vendor"]))}
    assert len(asked) <= len(ORDINARY) // 20, asked


def test_a_slip_of_nothing_but_old_cores_was_money_back():
    head, foot = ["NAPA", "12/20/2026"], ["Subtotal   $57.00", "Tax   $0.00", "Total   $57.00", "Visa ending 4417"]
    for things in (["CORE BATTERY   22.00", "1 CORE STARTER   35.00"], ["STARTER CORE   57.00"], ["KEG SHELL X2   57.00"], ["OLD CORES   57.00"]):
        assert asks([*head, *things, *foot], "57.00", "expense", "NAPA") == things[:1], things
    for things in (["Battery   35.00", "CORE CHARGE   22.00"], ["CORE CHARGE   57.00"], ["FOAM CORE   57.00"], ["Core drill bit   57.00"]):
        assert asks([*head, *things, *foot], "57.00", "expense", "NAPA") == [], things


@pytest.mark.parametrize("lines, said", (
    (["Items can be returned for a full", "refund. Thank you"], []), (["REFUNDS WITHIN 30 DAYS", "Your refund is on its way"], ["Your refund is on its way"]),
    (["We thank you. Your order was cancelled. Come again."], ["Your order was cancelled"]), (["If you return it within 30 days we refund the price", "This sale was refunded"], ["This sale was refunded"]),
    (["Previous balance   $84.11", "Payment received   -$84.11"], []), (["Previous balance   $84.11", "Payment received   -$50.00"], ["Previous balance 84.11"]), (["Refund   $84.11", "Payment received   -$84.11"], ["Refund $84.11"]),
    (["Returns   -$12.00"], ["Returns -$12.00"]), (["Credit   $42.50"], []), (["Refund   $42.50"], ["Refund $42.50"]), (["x " * 500 + "refunded"], None),
))  # fmt: skip
def test_which_sentence_it_quotes(lines, said):
    got = asks([*SLIP, *lines], "42.50", "expense")
    assert [" ".join(g.split()).replace("balance $", "balance ") for g in got] == said if said is not None else got and got[0].endswith("refunded")


def test_a_shop_may_have_such_a_word_for_its_name():
    assert asks(["Balance Fitness", *SLIP[1:], "Thank you from Balance Fitness"], "42.50", "expense", "Balance Fitness") == []
    assert asks(["Balance Fitness", *SLIP[1:], "Balance Fitness refunded you"], "42.50", "expense", "Balance Fitness")


def test_a_credit_is_asked_only_whether_it_is_used():
    credit = ["ZETA SUPPLY", "Credit memo CM-7", "12/16/2026", "Reason: goods returned", "Subtotal   100.00 CR", "Tax   8.25 CR", "Total credit   $108.25", "Order cancelled", "This credit is applied to your account."]
    assert asks(credit, "108.25", "vendor_credit") == []
    for line in ("Applied to invoice INV-90   $108.25", "Credit remaining   $0.00", "Refunded to Visa ending 4417", "This credit was used on 12/20/2026", "Refund sent", "VOID"):
        assert asks([*credit, line], "108.25", "vendor_credit"), line


def bill(*more, rows=(("Widgets", "$100.00"),), total="$108.25"):
    return [*BILL[:4], *("   ".join(r) for r in rows), *BILL[5:7], f"Total due   {total}", *more]


# fmt: off
DONE_WITH = (
    "We collected $108.25 from your bank on Dec 10, 2026. Nothing more is needed. | Your bank account was debited $108.25 on 12/12/2026. | Received with thanks. | Check 1190 received 12/15/2026 | Check # 1190   108.25 | "
    "Drafted from your bank account on 12/12/2026 | ACH debit 12/12/2026 | Card on file was charged. | You owe nothing. | Amount due: none | DO NOT SEND A CHECK | This bill was taken care of on 12/12/2026. | Cleared 12/14/2026 | "
    # the vendor owes us
    "Allowance for damaged goods | Warranty claim 5512 approved | We owe you this amount. | This amount is in your favor. | Take this off your next payment. | Deduct this from what you owe us. | Type: RMA | Doc type: CM | Goodwill allowance | We will send you a check. | "
    # a part, or nothing at all
    "Please pay 90% now, the rest at completion. | Payable in 4 equal parts: 01/15, 04/15, 07/15 and 10/15/2027. | Pay half now and half on completion. | Hold back 10% until final inspection. | We hold 10% until the work is accepted. | 10% is kept back until final sign-off: $34.70 | "
    "Value for customs purposes only. | Offer good until 01/15/2027. Pay only if you accept. | You are not required to pay this unless you order."
).split(" | ")
NOT_DONE = (
    "$108.25 will be drafted from your bank account on Dec 24, 2026. | We will charge your bank account on 12/28/2026. | Interest is charged at 1.5% per month | Pay by ACH debit or wire | Claims must be made within 5 days | Claim no. 88-120 | "
    "Do not send cash through the mail | Goods returned without an RMA number will be refused | Thank you for paying on time | Make your check payable to Zeta Supply | Delivery allowances are listed in our terms | Rent received after the 5th is subject to a $150.00 late charge. | "
    "Returns. Goods may be sent back only with our written consent. | 4. Cancellation. Orders for special goods cannot be cancelled once production has begun, and any deposit is forfeited. | Prior 40,112   Present 41,396 | Prior 40,112 Present 41,396 | "
    "Disputes shall be resolved in the courts of Collin County, Texas. | Credit will be given only for goods in original condition."
).split(" | ")
# fmt: on


def test_a_bill_that_is_paid_or_owed_to_us_or_not_yet_all_owed():
    assert [w for w in DONE_WITH if not asks(bill(w), "108.25", "bill")] == []
    assert [(w, said) for w in NOT_DONE if (said := asks(bill(w), "108.25", "bill"))] == []
    # on a receipt money was taken, and that is what it is for
    assert asks([*SLIP, "Your bank account was debited $42.50 on 12/12/2026."], "42.50", "expense") == []


def test_a_heading_over_the_houses_rules_and_one_that_says_what_happened():
    rules = ("CANCELLATION", "Orders for special goods cannot be cancelled once production has begun."), ("DEPOSITS", "Deposits on special orders are not refundable."), ("DISPUTES", "These terms are read under the law of Texas, please.")
    for lines in rules:
        assert asks(bill(*lines), "108.25", "bill") == [], lines
    assert asks(bill("CANCELLATION"), "108.25", "bill") and asks(bill("CANCELLATION", "Your order of 12/01/2026 was cancelled at your request."), "108.25", "bill")


@pytest.mark.parametrize("line", ("Our check 5512 for $108.25 is enclosed.", "Paid to your bank account on 12/16/2026.", "We took this off invoice HP-20418, which now comes to $267.00.", "Refunded by check 1184", "Sent to your bank by direct deposit"))
def test_a_credit_that_was_paid_out(line):
    credit = ["ZETA SUPPLY", "Credit memo CM-7", "12/16/2026", "Subtotal   100.00", "Tax   8.25", "Total credit   $108.25"]
    assert asks([*credit, line], "108.25", "vendor_credit")
    assert asks([*credit, "Please pay by check to the address above", "Please take this off your next payment."], "108.25", "vendor_credit") == []


@pytest.mark.parametrize("old, now, said", (
    ("November service", "December service", True), ("Nov 2026", "Service December 2026", True), ("Statement 11/30/2026", "Service December 2026", True), ("Amount from 11/08 bill", "Internet, December", True),
    ("Older charges", "December service", True), ("Also open", "December service", True), ("Short on check 1182", "December service", True),
    ("Rent December 2026", "Rent January 2027", False), ("Service 11/16/2026 - 12/15/2026", "December fee", False), ("11/28 Consulting, 2 hours", "12/02 Consulting, 1 hour", False), ("November service", "Late fee", False), ("Outage credit Nov 3", "December service", False),
))  # fmt: skip
def test_an_earlier_month_beside_this_one_in_the_sum(old, now, said):
    minus = "-" if "credit" in old else ""
    lines = [*BILL[:4], f"{old}   {minus}$89.99", f"{now}   $95.99", "Total due   $185.98"]
    texts = words.lines(lay(lines))
    style = words.Style(texts)
    found = turned.asks([(t, {abs(v) for _, v in style.money(t)}) for t in texts], Decimal("185.98"), "bill", "", date(2026, 12, 16))
    assert bool([f for f in found if "credit" not in f]) is said, found


@pytest.mark.parametrize("seen, word", (
    ("PAID", "PAID"), ("PA ID", "PAID"), ("| PAlD |", "PAID"), ("PAID 12/15/2026", "PAID"), ("Paid in full", "PAID"), ("PAID BY CHECK", "PAID"), ("V0ID", "VOID"), ("PAST DUE", "PAST DUE"), ("DUPLICATE COPY", "DUPLICATE"),
    ("PREPAID LEGAL", None), ("CREDIT UNION", None), ("Credit cards welcome", None), ("Harbor Paper", None), ("ORIGINAL", None), ("RECEIVED DEC 15", None), ("12/15/2026", None), ("", None),
))  # fmt: skip
def test_the_word_of_a_stamp(seen, word):
    assert turned.stamp(seen) == word


@pytest.mark.parametrize("line", ("refunds " + "x " * 30_000, "accounts " * 20_000, "if a " * 20_000, "win " * 20_000, "goods are " * 20_000, "credit   " * 9000))
def test_a_page_made_to_keep_the_app_busy(line):
    start = time.process_time()
    asks([*SLIP, line], "42.50", "expense")
    assert time.process_time() - start < 6, "without the limit on a piece it is 40 seconds"


# -- on the card ----------------------------------------------------------------


@pytest.fixture
def real(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(documents, "_facts_of", lambda pages: fields.find(pages, "Bee Co"))
    return desk


def _asked(one):
    return [c for c in one["checks"] if c["code"] == "turned"]


def test_it_is_one_question_and_no_bar(real):
    seen = read(real, pdf(["SHELL", DAY, *SLIP[2:], "Sale voided", "Refund to card   $42.50", "Your money was sent back"]))
    one = item(real, seen)
    [asked] = _asked(one)
    assert one["state"] == "needs_you" and asked["level"] == "look"
    assert asked["text"] == f'The paper says "Sale voided" and "Refund to card $42.50" and "Your money was sent back". {_TURNED["expense"]}'
    assert yes(real, seen).json()["state"] == "applied", "a person looked and said yes"


@pytest.mark.parametrize("line", ("CARD SURCHARGE 3%   $3.00", "Rewards points   -$20.00", "CASH BACK   $25.00", "PAID   $0.00"))
def test_what_stands_under_the_total_is_quoted(real, line):
    one = item(real, read(real, pdf([SLIP[0], DAY, *SLIP[2:], line])))
    assert one["state"] == "needs_you"
    assert one["reason"] == f'The paper says "{" ".join(line.split())}" under its total. Check that $42.50 is what was really paid.'


def test_the_number_of_a_shop_is_no_part_of_its_name(real):
    one = item(real, read(real, pdf(["SHELL #57442", DAY, *SLIP[2:]])))
    assert one["state"] == "ready", one["checks"]


def test_what_another_check_says_better_is_not_said_again(real):
    one = item(real, read(real, pdf([*BILL[:2], DAY, *BILL[3:], "Previous balance   $50.00", "Total outstanding   $158.25"])))
    said = str([c["text"] for c in one["checks"] if c["level"] != "ok"])
    assert one["reason"].startswith("PraxeumBooks is not sure") or "The paper also says" in one["reason"], said
    assert said.count("Previous balance") == 1, said


@pytest.mark.parametrize("lines, state", ((["Cash tip"], "needs_you"), (["Suggested tip", "15% 6.38   18% 7.65"], "ready")))
def test_a_line_for_a_tip_under_another_name(real, lines, state):
    one = item(real, read(real, pdf([SLIP[0], DAY, *SLIP[2:], *lines])))
    assert one["state"] == state and str(one["reason"]).startswith("The paper has a place for a tip" if state != "ready" else "None"), one["checks"]


def test_a_page_that_is_missing_and_a_list_of_bills(real):
    one = item(real, read(real, pdf([*BILL[:2], DAY, *BILL[3:], "Page 1 of 2"])))
    assert one["reason"] == "The paper says that it has 2 pages, and this file has 1. Something may be missing."
    two = item(real, read(real, pdf(["ZETA SUPPLY", "ACCOUNT SUMMARY", "Document no: 99012", DAY, "77120   $160.94", "77188   $78.48", "Total due   $239.42", "Payable within 30 days"])))
    assert "There seems to be more than one receipt or bill on this paper. This enters one of them." in [c["text"] for c in two["checks"]]
    assert fuel and known  # fixtures
