"""What a person typed to the assistant, and how a card compares with it.

A wish is what they typed, the answer to one question back included. Every
card the assistant prepares for it is held against those words here, by code:
an amount, a name or a date that is not the person's own, or that stands
beside another name there, makes the card one to look at. The model that
prepared it has no say in this, and a text in the books it obeyed has none
either.

    asked, from_books, not_said   whose figure it is
    mixed                         a given figure in what may be the wrong place
    not_named, namesake, guessed  whom it is for
    account_guess                 which account paid
    wrote                         a text the customer reads
    ai_changed                    a waiting card the assistant changed

These cannot be worked out again later, without the words: proposals.py keeps
them with the card (CARRIED).
"""

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

import sqlalchemy as sa
from fastapi import HTTPException

from app import database
from app.edition import ask_tools, cards, names, new_schedule, rhythm, store
from app.edition.cards import day, money_text
from app.edition.names import in_full, names_it, nearly, said_words, telling, words_of
from app.edition.said import HOUR, MEASURES, MINUTE, Said, hence

W, P, T = store.wishes, store.proposals, store.steps
FINISHED = "That request is finished. Type it again as a new one."
MOST_WORDS = 2000  # of one text; the route takes no more
_COUNTS = ("money", "plain", "quantity", "percent")

# Words that ask for something else than a new entry. The box has no tool for
# them, so a card beside them may be a model making do.
_ANOTHER_THING = re.compile(
    r"\b(?:void(?:ed)?|cancel(?:led)?|delete|remove|undo|reverse|refund(?:ed|s)?|return(?:ed|s)?|(?:money|got|get|gave|give|sent)\b[^;\n]{0,25}\bback|reimburse(?:d|ment)?|credit(?:ed)? (?:memo|note|me|us|him|her|them)"
    r"|estimate|quote|transfer(?:red)?|payroll|pay ?che(?:ck|que)|wages?|salary|payslip|journal|reconcile|write[ -]?off|loan|opening balance"
    r"|cash ?back|bounced|nsf|(?:every|each) (?:other )?(?:day|week|month|quarter|year)"
    r"|not (?:before|until|till)|hold off|(?<!had to )(?<!have to )wait(?: until| till)?|(?:if|once|when|after) (?:the|it|he|she|they|we|you|i)"
    r"|forget (?:it|that|this|about)|ignore|never ?mind|scratch that|not ours|by mistake"
    r"|correct|fix|edit|instead of|wrong|(?:do not|don['\u2019]?t|never) (?:enter|invoice|bill|pay|record|add|charge(?!\s+(?:\w+\s+){0,2}tax)|book|make|prepare|send|count)|already (?:entered|paid|invoiced|billed|sent))\b",
    re.I,
)
_A_QUESTION = re.compile(r"\s*(?:how|what|when|who|whom|whose|why|which|where|did|does|do|is|are|was|were|has|have|should|(?:(?:please|can you|could you|would you)\s+)?(?:check|tell|show|look|find|list|search|compare|explain|remind))\b", re.I)
# where a day stands among the words about a recurring invoice
_ITS_END = re.compile(r"(?:\b(?:until|till|through|thru|to|ending|ends?|stop(?:s|ping)?|last one|last invoice)(?:\s+on)?(?:\s+the)?|[-\u2013\u2014])\s*$", re.I)
_ITS_DUE = re.compile(r"\b(?:due|payable|pay(?:ment)?)(?:\s+(?:by|on|within|in))?(?:\s+the)?\s*$", re.I)
_STILL_OWED = re.compile(r"\b(?:invoice|bill)\s+from\b|\b(?:billed|invoiced)\s+(?:us|me)\b", re.I)
_PAID_BY = re.compile(r"\b(?:paid|card|cash|check|cheque|visa|mastercard|amex|debit)\b", re.I)
_ONCE = re.compile(r"\b(?:once|one[- ]?time|one[- ]?off|single payment|setup|set-up)\b", re.I)
_LONGER = {"daily": 1, "weekly": 7, "semimonthly": 15, "monthly": 30, "quarterly": 91, "yearly": 365, "week": 7, "month": 30, "quarter": 91, "half-year": 182, "year": 365}
_ON_RECEIPT = re.compile(r"\b(?:due|payable|pay(?:ment)?)\s+(?:up)?on\s+receipt\b|\bdue\s+(?:immediately|at once|right away)\b", re.I)
# {kind: words that speak of another one, and what this one is}
_ANOTHER_KIND = {
    "invoice": (re.compile(r"\b(?:we|i) (?:still )?owe\b|\b(?:invoice[sd]?|bill(?:s|ed)?|charge[sd]?) (?:us|me)\b|\b(?:paid|pays|payment|received|deposit(?:ed)?|sent us|gave us|bought|spent|purchased?)\b", re.I), "This is an invoice, which asks for money that is still owed to you."),
    "schedule": (re.compile(r"\b(?:we|i) (?:still )?owe\b|\b(?:invoice[sd]?|bill(?:s|ed)?|charge[sd]?) (?:us|me)\b|^\s*(?:please\s+)?pay\b|\b(?:paid|pays|payment|received|deposit(?:ed)?|sent us|gave us|bought|spent|purchased?)\b", re.I), "This makes invoices, which ask for money that is still owed to you."),
    "expense": (re.compile(r"\b(?:unpaid|not (?:yet )?paid|(?:still )?to (?:be )?pa(?:y|id)|owe[sd]?|received|income|sold|earned|deposit(?:ed)?|due|(?:gave|paid|pays|sent) (?:us|me))\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is money you spent already."),
    "payment": (re.compile(r"\b(?:not|never|un)[ -]?(?:yet\s+)?(?:paid|pay|received)\b|n['\u2019]t\s+(?:\w+\s+)?(?:paid|pay|received)\b|\bstill\b|\bowes?\b|\b(?:will|wants? to|going to|promised?s? to|has to|should|must|can|cannot)\s+(?:\w+\s+)?pay\b|\bpromise[ds]?\b|\bsays?\b|\b(?:we|i|we've|i've)\s+(?:have\s+|just\s+)?paid\b|\b(?:spent|bought|purchased?)\b|^\s*(?:please\s+)?(?:invoice|charge|pay)\b", re.I), "This is money a customer paid you."),
    "bill_payment": (re.compile(r"\b(?:not|never|un)[ -]?(?:yet\s+)?(?:paid|pay)\b|n['\u2019]t\s+(?:\w+\s+)?(?:paid|pay)\b|\bstill\b|\b(?:will|wants? to|going to|have to|should|must|can|cannot)\s+(?:\w+\s+)?pay\b|\b(?:schedule|plan|promise)\w*\b|\b(?:paid|pays?|gave|sent)\s+(?:us|me)\b|\b(?:received|earned|sold|income)\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is money you paid out."),
    "bill": (re.compile(r"(?<!un)(?<!not )(?<!yet )(?<!be )\b(?:paid|bought|spent|received|income|sold|earned|deposit(?:ed)?)\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is a bill you still owe."),
}
# {kind: more words that make an entry of it wrong}
_NO_ENTRY = re.compile(
    r"\bnot?\b(?!\.?\s*[:#]?\s*[\w-]*\d)|\bnever\b|n['\u2019]t\b|\b(?:free|gratis|private(?:ly)?|personal(?:ly)?|quoted?|wants?|wanted|declined?|rejected|disputed?|overcharg\w+|budget(?:ed)?|plan(?:ned|ning|s)?"
    r"|will|going to|gonna|would|might|could|should|promise[ds]?|lent|lend|borrow(?:ed)?|invest(?:ed|ment)?|stocks?|shares?|gift ?card|already|in the books|duplicate|again|replac\w+|statement|usual|as always|myself|my own|own pocket"
    r"|paid by (?!(?:the )?(?:card|check|cheque|cash|credit|debit|visa|master|amex|bank|wire|transfer|me|us)\b)\w+)\b",
    re.I,
)
# what the person said that no card of a sale can hold
_ON_US = re.compile(r"\bon (?:us|me|the house)\b|\bat\s+(?:the|our|an?|my)\s+(?!(?:hourly|list|full|standard)\s)(?:\w+\s+){1,2}(?:rates?|prices?)\b(?!\s*(?:of|is|:|=)?\s*[$\u20ac\u00a3]?\d)", re.I)
_OWN_RATE = re.compile(r"\b(?:his|her|their|its|(?:(?:the|an?|our|my)\s+)?(?:old|new|usual|special|regular|normal|agreed|double|half|better|reduced|lower|higher|friends?|family))\s+(?:\w+\s+)?(?:rates?|prices?|discounts?|terms?)\b", re.I)
_TAX = r"(?:sales\s+)?(?:tax(?:es)?|vat)"
_TAX_IN = re.compile(rf"\b(?:incl(?:uding|usive(?:\s+of)?|udes?|\.)?|with|after|all in with)\s+(?:the\s+)?{_TAX}\b|\b{_TAX}\s+(?:is\s+|are\s+)?(?:already\s+)?(?:incl(?:uded|uding|usive|\.)?|in it|in there)", re.I)
_TAX_NONE = re.compile(rf"\b(?:no|without(?:\s+any)?|excl(?:uding|usive of|\.)?|zero|minus|less|free of|not?\s+charge\s+(?:any\s+)?|(?:do not|don['\u2019]?t)\s+(?:charge|add)\s+(?:any\s+)?)\s*{_TAX}\b|\b{_TAX}[- ](?:exempt|free)\b|\b(?:exempt|untaxed|non-?taxable|not taxable)\b", re.I)
_TAX_ON_TOP = re.compile(rf"(?:\b(?:plus|and|add(?:ing)?|before)|\+)\s+(?:the\s+|\d+(?:\.\d+)?\s?%\s+)?{_TAX}\b", re.I)
_ANY_TAX = re.compile(rf"\b(?:{_TAX}|taxable|untaxed|exempt)\b", re.I)
_MORE_TO_PAY = re.compile(rf"(?:\b(?:plus|and|before|without|excl(?:uding|\.)?|not including)|\+)\s+(?:the\s+|a\s+)?(?:{_TAX}|tip|gratuity|fees?|shipping|delivery)\b", re.I)
# the price of one, by what stands before the figure. "The price is $500" and
# "= $400" say what all of it comes to as often as not
_AT = re.compile(r"(?:\bat|@|\b\u00e0|\d\s?[x\u00d7*]|\b(?:rate|unit price)(?:\s+(?:of|is))?)\s*(?:only|just|a rate of|a price of|my rate of|our rate of)?\s*$", re.I)
_FOR_ALL = re.compile(r"\s*(?:usd\s+)?(?:in total|total|in all|altogether|all together|for (?:all|both|them|everything|the lot|the whole)|all in)\b", re.I)
_FOR_THE_SET = re.compile(r"\s*(?:usd\s+)?(?:together|for the (?:pair|set|job|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d+))\b", re.I)
_ALL_BEFORE = re.compile(r"\b(?:in total|total(?:\s+(?:of|is))?|in all|altogether|comes? to|makes)[\s:,]*$", re.I)
_A_RANGE = re.compile(r"[-\u2013\u2014]\s?[$\u20ac\u00a3]?\d+(?:[.,]\d\d)?(?![\d/-])|\s(?:to|or)\s[$\u20ac\u00a3]?\d+(?:[.,]\d\d)?(?![\d/])|[ ]\d+(?:[.,]\d+)?(?![\w/.,-])", re.I)  # also "$1 200", "42 dollars 50"
_ONE_OF = frozenset("each apiece piece pc unit item x one".split())
_STILL_TO_PAY = re.compile(r"\b(?:(?:not|never|un)[ -]?(?:been\s+)?(?:yet\s+)?(?:paid|pay)(?:\s+yet)?|(?:have|has|is|was|do|did)n['\u2019]t\s+(?:been\s+)?(?:yet\s+)?(?:paid|pay)|will pay|going to pay|to be paid|wants?)\b", re.I)
_ASKS_MONEY = re.compile(r"\b(?:how much|amounts?|prices?|costs?|totals?|rates?|charged?|fees?|pay|paid|spen[dt]|sum|dollars?|worth|value)\b|[$\u20ac\u00a3]", re.I)
# a question about something that is no money: "How much gas", "Which day did you pay"
_NO_MONEY = re.compile(r"\bhow much\s+(?!(?:was|is|were|are|did|does|do|should|shall|will|would|to|for|money|in|total|each|per|it|i|you|we|they|the|a|an|tax|tip|cash)\b)[a-z]+|\b(?:which|what)\s+(?:day|date|card|account|month|year)\b|\bwhen\b|\bhow many\b|\bending in\b|\bin (?:gallons|liters|litres|pounds|minutes|hours|days)\b", re.I)
_ASKS_ONE = re.compile(r"\b(?:each|apiece|per|one|single)\b", re.I)
_ASKS_ALL = re.compile(r"\b(?:all|both|total|together|altogether|whole)\b", re.I)
_YES = frozenset("yes yeah yep yup ya sure ok okay correct right exactly".split())
_NO = frozenset("no nope nah not none neither".split())
# an answer of these words alone says something only beside its question
_SHORT = _YES | _NO | frozenset(
    "both all each apiece per either one first second third last former latter other it is isnt that this the of for in by me us them him her i we do did does please thanks thank you total altogether together only included".split()
)
_IS_IT_SO = re.compile(r"\bmean\b|\bcorrect\b|\bright\b|\bis (?:this|that|it)\b|\bshould\b", re.I)
_NOTHING_MORE = re.compile(r"\balready (?:in|entered|billed|invoiced|recorded)\b|\bdiscount\b|\b(?:anything|something|what) else\b|\bmore (?:to|items|lines)\b|\banything (?:to|more)\b", re.I)
_ASKS_IF_PAID = re.compile(r"\b(?:paid|pay|pays|already)\b", re.I)
_ASKS_NUMBER = re.compile(r"\b(?:numbers?|no|ref(?:erence)?|checks?|cheque|which (?:invoice|bill|one)|code)\b|#", re.I)
_HOW_LONG = re.compile(r"\bhow long\b(?!\s+ago)|\bhours\b", re.I)
_NUMBERS = ("bill_number", "ref_number", "reference", "check_number", "po_number")
_SOMEBODY_OF = re.compile(r"[^\W\d_]+['\u2019]s\s+(?:son|daughter|wife|husband|brother|sister|mother|father|partner|boss|neighbou?r|friend|tenant|landlord|cousin|kids?|family)\b", re.I)
_BEFORE_A_RANGE = re.compile(r"\d\s?(?:-|\u2013|\u2014|\sto|\sor)\s?[$\u20ac\u00a3]?$", re.I)
_NOT_SURE = re.compile(r"\b(?:about|around|roughly|approximately|approx|maybe|perhaps|probably|not sure|i think|i guess|or so|more or less|ish|something like|twice|double|half of|split)\b|~|\d\s?\?", re.I)
_LESS_OR_MORE = re.compile(r"\b(?:off|discount|less|minus|deduct|deposit|down ?payment|already paid|tip|tax|shipping|plus|extra|on top|total|altogether|in all|only)\b", re.I)
_TO_EACH = re.compile(r"\b(?:each|both|apiece|every one|twice)\b", re.I)
_AT_SOMEBODY = re.compile(r"\b(?:at|to|from|with)\s+[^\W\d_]", re.I)
_INVOICE = re.compile(r"\W*(?:(?:and|then|also|please)\W+)*invoice\s+[^\W\d_]", re.I)
_CARD = re.compile(r"(?<!gift )(?<!business )(?<!debit )\b(?:credit )?card\b", re.I)
_BRAND = re.compile(r"\b(?:visa|master ?card|amex|american express|discover)\b(?! debit)", re.I)
# beside one of these a bare number is part of the amount: "42.50 but I only paid 40"
_CORRECTED = re.compile(r"\b(?:but|only|actually|instead|rather|minus|less|off|back|no)\b", re.I)
_CASH = re.compile(r"\bcash\b(?! ?back)", re.I)
_SEND = re.compile(r"\b(?:e-?mail(?:ed)?|mail(?:ed)?|send|sent|forward)\b", re.I)
_A_DAYS_NAME = re.compile(r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.I)
_BETWEEN = frozenset("for of at on in the a an and to with from by per x each hour hours hr hrs h".split())
# nothing a customer should read on an invoice
_NOT_FOR_THEM = re.compile(r"(?i)\b(?:he|she|they|him|them|his|their|hers?|we|us|our|i|me|my|because|since|hurry|please|invoice[sd]?|charge[sd]?|enter|not|never|don['\u2019]?t)\b|[$\u20ac\u00a3]\s?\d")
_SHORTENED = re.compile(r"(?i)\b(incl|excl|approx|inst|no|nr|st|ave)\.")  # no end of a sentence
_PAY_THIS_WAY = re.compile(r"(?i)\b(?:iban|swift|bic|routing|aba|wire|bank|account|zelle|paypal|venmo|cash ?app|pay to|send (?:the )?(?:money|payment))\b|https?:|www\.|@|\d[\d -]{6,}\d")
_OTHER_WAY = re.compile(r"\b(?:paypal|venmo|zelle|cash ?app|apple ?pay|google ?pay|klarna|gift ?card|petty cash|(?:my|his|her|their) own (?:money|pocket|account|card)|own pocket|out of pocket|myself)\b", re.I)
# what is bought, and no part of a shop's name typed in small letters
_GOODS = frozenset("groceries diesel gasoline petrol snacks snack coffee breakfast drinks meal tickets ticket toner stamps receipts run fill up visit purchase trip parking tolls supplies materials".split())
# In a card that bills somebody, or settles what somebody owes, every other
# word stands for something: "no charge", "at the old price", "for the garden
# job". What is not one of these, a name, a figure, a day or on the card, the
# person did not say for nothing.
# "because their plumber did not show up", "sorry for the delay": no part of a bill,
# unless it holds a figure or speaks of the price
_A_REASON = re.compile(r"(?i)(?:,\s*|\b)(?:because|cause|cuz|sorry)\b(?:(?!\d|\b(?:free|charge|charged|price|prices|rate|half|double|discount|deal|less|more|extra|cheap\w*|paid|pay|pays|tax|usd|dollars?|cancel\w*|refund\w*|wrong|mistake|already|instead|only|gift|favou?r)\b)[^.;\n])*$")
_SAYS_NOTHING = frozenset(
    "a an and at by for from in of on to with per x the as is are was were it its this that these those them be been being am i we you my our your us me his her their s "
    "owes owed invoice invoices invoiced invoicing bill bills billed billing charge charged make made create created prepare prepared draft write enter add record put set new next up do does did done performed completed "
    "please kindly thanks thank hi hello hey dear can could would want need like let lets have has had just also then ok okay now here there today "
    "send sent email emailed mail mailed e get gets got give gave "
    "hour hours hr hrs h hourly rate rates price prices priced each piece apiece total altogether all sum amount only one usd dollar dollars buck bucks cent cents "
    "customer client company vendor supplier mr mrs ms dr number nr num due terms net day days date dated within payable upon receipt "
    "work works worked job service services item items line lines".split()
)
_OF_A_PAYMENT = frozenset("paid pays pay payment payments received receive check checks cheque chk cash card credit debit visa deposited into account bank transfer ach wire mark marked settle settled full balance zelle they he she customer's via towards".split())
_OF_A_SCHEDULE = frozenset("start starts starting begin begins beginning first last recurring repeating repeat schedule scheduled automatic automatically ongoing regular regularly standing subscription time times until till end ends ending stop stops after that month months monthly week weekly year yearly quarter quarterly every on".split())
# what stands before a name without being part of it
_BEFORE_A_NAME = frozenset(
    "invoice bill to for at from with charge send pay paid enter and the customer vendor client new email figures mr mrs ms dr our my an a of by on in "
    "add record book spent bought prepare make create please also then plus owes customer's shop store expense receipt payment card invoices bills "
    "january february march april may june july august september october november december monday tuesday wednesday thursday friday saturday sunday today yesterday "
    "hours hour consulting work that is was i we you he she they lunch dinner fuel gas put note log do give write draft start let have need hi hello get got ask tell".split()
)


# -- the row -------------------------------------------------------------------


def begin(by: str, words: str | list) -> str:
    """Only when the first card is made, or a question is asked back."""
    ref = store.new_ref()
    with store.write() as c:
        c.execute(sa.insert(W).values(ref=ref, at=store.now(), by=by, words=json.dumps([words] if isinstance(words, str) else words), known="{}", asked=0))
    return ref


def go_on(ref: str, by: str, words: str) -> str:
    """The person's answer to the question that was asked back. A wish takes
    nothing else: a figure of an hour ago is not one that was given now."""
    row = _row(ref)
    if row is None or row.by != by or datetime.fromisoformat(row.at).astimezone().date() != date.today():
        raise HTTPException(404, FINISHED)
    said = json.loads(row.words)
    if len(said) > 1 and said[-1] == words:
        return ref  # the same answer, sent again
    if len(said) > row.asked:
        raise HTTPException(404, FINISHED)
    with store.write() as c:
        done = c.execute(sa.update(W).where(W.c.ref == ref, W.c.words == row.words).values(words=json.dumps([*said, words])))
    if done.rowcount != 1:
        raise HTTPException(404, FINISHED)
    return ref


def _row(ref: str | None):
    with store.read() as c:
        return c.execute(sa.select(W).where(W.c.ref == ref)).first() if c is not None and ref else None


def asked_for(refs) -> dict:
    """{ref: {"by", "words"}} for the cards of these wishes."""
    refs, out = sorted({r for r in refs if r}), {}
    with store.read() as c:
        for n in range(0, len(refs) if c is not None else 0, 500):
            for row in c.execute(sa.select(W.c.ref, W.c.by, W.c.words).where(W.c.ref.in_(refs[n : n + 500]))):
                out[row.ref] = {"by": row.by, "words": json.loads(row.words)}
    return out


def cards_of(refs) -> list[dict]:
    """These cards as the page lists them, in the order given."""
    from app.edition import proposals

    out = []
    for ref in refs:
        try:
            item = proposals.get(ref)
        except proposals.Refused:
            continue
        out.append({"ref": ref, "title": item["card"].get("title") or "An entry", **{k: item[k] for k in ("amount", "state", "reason", "tier")}})
    return out


def cards_with(ref: str | None) -> list[dict]:
    """All cards of a wish that nobody has turned down."""
    with store.read() as c:
        refs = [] if c is None or not ref else c.execute(sa.select(P.c.ref).where(P.c.wish == ref, P.c.state != "rejected").order_by(P.c.id)).scalars().all()
    return cards_of(refs)


def numbers_on(refs) -> set:
    """The figures on these cards: what they come to, and what was sent."""
    from app.edition import proposals

    out = set()

    def walk(value) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if not k.endswith("id"):
                    walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif not isinstance(value, bool) and value is not None and (found := _number(value)) is not None:
            out.add(found)

    for ref in refs:
        try:
            item = proposals.get(ref)
        except proposals.Refused:
            continue
        walk(item["amount"])
        for step in item["steps"]:
            walk(step["body"])
    return out


def _on_no_card(words: list, refs: list) -> list[str]:
    """The pieces of the words with a figure or a name that none of these
    cards has."""
    from app.edition import proposals

    items = []
    for ref in refs:
        try:
            items.append(proposals.get(ref))
        except proposals.Refused:
            continue
    if any(i["origin"] == "schedule" for i in items):
        return []  # "the recurring invoices": which ones is not in the words
    words = [w for n, w in enumerate(words) if n == 0 or not all(own in _SHORT or own.isdigit() for own in words_of(w))]  # not "90" to "How many minutes?"
    there, repeats = numbers_on(refs), any(i["kind"] == "schedule" for i in items)
    spent = all(i["kind"] in ("expense", "bill", "vendor_credit") for i in items)
    texts = {w for i in items for s in i["steps"] for v in _texts(s["body"]) for w in words_of(v)}  # "3 hours of consulting" in one line
    parties = [i["card"].get("party") or "" for i in items]
    db = database.SessionLocal()
    try:
        called = [own for kind in ("customer", "vendor") for _, _, own in names.every(db, kind)]
        if any(_TAX_IN.search(w) for w in words):  # "$540 including tax" stands there as $500
            from app.services.settings_service import default_sales_tax_rate

            with_it = 1 + Decimal(str(default_sales_tax_rate(db)))
            lines = [ln for i in items for s in i["steps"] for _, _, ln in cards.lines_of(s["body"] or {})]
            rates = [(rate, _number(ln.get("quantity")) or 1) for ln in lines if (rate := _number(ln.get("rate")))]
            there |= {(rate * times * with_it).quantize(Decimal("0.01")) for rate, many in rates for times in (1, many)}
    finally:
        db.close()
    said = Said(rhythm.read(words).text.split("\n") if repeats else words, [n for own in called for n in own], who={w for own in called for n in own for w in telling(n)}, spent=spent)

    def on_a_card(f) -> bool:
        if f.kind == "quantity" and any(_Compare._rounded(n, f) for n in there):
            return True
        if (f.values | f.bare) & there or f.kind == "quantity" and words_of(f.text)[:1] and words_of(f.text)[0] in texts:
            return True
        return repeats and any(v and n and v % n == 0 for v in f.values for n in there)  # "$6,000 over 12 months"

    out, paid = [], spent and any(f.kind == "money" and on_a_card(f) for f in said.figures)
    for p in said.pieces:
        figures = [f for f in p.figures if f.kind in ("money", "plain", "quantity") and not (paid and f.kind == "quantity")]  # "12.8 gallons" beside its $42.50
        named = [own for own in called if any(in_full(p.words, n) for n in own)]
        with_a_card = [own for own in named if any(names_it(set(words_of(party)), n) or names_it(said_words(party), n) for n in own for party in parties)]
        if figures and not any(map(on_a_card, figures)) or named and not with_a_card and figures and not any(names_it(p.words, party) for party in parties if party):
            out.append(re.sub(r"(?i)^(?:and|then|also|enter|add|please)\s+", "", p.quoted.strip()))
        elif _TO_EACH.search(p.text):
            out += [own[0] for own in named if own not in with_a_card]
    return out


def _texts(value, key: str = "") -> list:
    """What is written on a card, without its dates and numbers."""
    if isinstance(value, dict):
        return [t for k, v in value.items() for t in _texts(v, k)]
    if isinstance(value, list):
        return [t for v in value for t in _texts(v, key)]
    return [value] if isinstance(value, str) and key in ("description", "memo", "notes") else []


NO_CARD = "Nothing was prepared just now: there is no new card in your Inbox."
_DONE = r"prepared|drafted|voided|invoiced|billed|entered|recorded"
_SAYS_I_DID = re.compile(
    rf"\bI(?:['\u2019]ve)?(?: (?:have|just|already|also|now|then))* (?:{_DONE}|"
    r"(?:made|created|added|saved|marked|set up)(?: up)? (?:a|an|the|this|that|your|it|both|two)\b(?: [\w.,'\u2019$-]+){0,4} (?:bill|invoice|expense|entry|payment|receipt|card|schedule|void\w*))\b", re.I)
_SAYS_IT_IS = re.compile(r"\b(?:has|have|is|are)(?: now| just| already)?(?: been)?(?: now| just| already)? (?:prepared|drafted|marked (?:for|as) void\w*)\b", re.I)


def says_it_prepared(answer: str, words: str) -> bool:
    """An answer that claims a card. One to a plain question ("Have the
    invoices been prepared?") speaks of something else."""
    if words.rstrip().endswith("?") and not re.search(r"(?i)\b(?:can|could|would|will) you\b|\bplease\b", words):
        return False
    return bool(_SAYS_I_DID.search(answer) or _SAYS_IT_IS.search(answer) or _ORDER.search(words) and _IT_WAS_DONE.search(answer))


def asks_to_undo(words: str) -> bool:
    return bool(_ASKS_TO_UNDO.search(words)) and not re.match(r"(?i)\s*(?:how|what|which|who|when|why|where|did|do|does|is|are|was|were|has|have)\b", words)


# "Void the last bill": never done from here, whatever the answer says of it
_ASKS_TO_UNDO = re.compile(r"(?i)(?:^\s*|[.;,]\s*|\b(?:please|and|then|now|also|to|can you|could you|will you|would you)\s+)(?:void|delete|cancel|undo|reverse|remove)\b")
BY_HAND = "To void, delete or change an entry, open the entry itself."
_ORDER = re.compile(r"(?i)^\s*(?:(?:please|now|then|and|also|can you|could you|will you|would you)\s+)*(?:enter|invoice|bill|add|record|create|make|book|put|charge|prepare|draft|write|set up|post|pay|send)\b")
_IT_WAS_DONE = re.compile(r"(?i)\b(?:(?:has|have)(?: now| just| already)* been|is|was|were)(?: now| just| already| successfully)* (?:entered|recorded|created|added|posted|saved|invoiced|billed|set up|sent|paid)\b")


class Wish:
    """One request, while it is being worked on. Its row is written with the
    first card or question, and by nothing else."""

    def __init__(self, by: str, words: str, ref: str | None = None):
        self.by, self.ref, self.known, self.asked, self.asked_what = by, None, {}, 0, None
        self.words = [words]
        if ref is not None:
            self.ref = go_on(ref, by, words)
            row = _row(ref)
            self.words, self.known, self.asked, self.asked_what = json.loads(row.words), json.loads(row.known or "{}"), row.asked, row.question
        self.made: list[str] = []  # the refs of the cards of this talk
        self.single = 0  # those made by a call of their own
        self.question: dict | None = None  # {question, choices}
        self.tried: list[tuple] = []  # (whom a call named, whether a card came of it)

    def cards(self) -> list[dict]:
        return cards_of(self.made)

    def there(self) -> int:
        """How many cards it has in all."""
        with store.read() as c:
            return 0 if c is None or self.ref is None else c.execute(sa.select(sa.func.count()).where(P.c.wish == self.ref)).scalar()

    def start(self) -> bool:
        """Whether its row was written now."""
        if self.ref is not None:
            return False
        self.ref = begin(self.by, self.words)
        return True

    def forget(self) -> None:
        with store.write() as c:
            c.execute(sa.delete(W).where(W.c.ref == self.ref))
        self.ref = None

    def has(self, ref: str) -> None:
        if ref not in self.made:
            self.made.append(ref)

    def left_out(self, answer: str = "") -> str | None:
        """What the person asked for that is on no card, by code: an answer
        can say "I prepared both" after one of them was refused, or forgotten,
        or without any call at all."""
        if self.question is not None:
            return None
        said = self._not_prepared(answer)
        if not asks_to_undo(self.words[-1]):
            return said
        # by what was asked, not by how the answer puts it: it is never done from here
        return f"{said} Nothing was voided or deleted. {BY_HAND}" if said and not said.startswith("Nothing was prepared") else f"Nothing was {'voided or deleted' if self.made else 'prepared, voided or deleted'}. {BY_HAND}"

    def _not_prepared(self, answer: str) -> str | None:
        if not self.made and not self.there():
            return "Nothing was prepared." if self.tried else NO_CARD if says_it_prepared(answer, self.words[-1]) else None
        if not self.tried and not self.made:
            return None
        missed = _on_no_card(self.words, [c["ref"] for c in cards_with(self.ref)] or self.made)
        done = [set(words_of(name)) for name, made in self.tried if made]
        for name, made in self.tried:
            own = set(words_of(name))
            if not made and own and not any(own & d for d in done) and not any(own <= set(words_of(m)) for m in missed):
                missed.append(name)
        return f"Not prepared: {', '.join(f'\"{_quote(m)}\"' for m in dict.fromkeys(missed))}." if missed else None

    def ask(self, question: str, choices: list) -> None:
        self.start()
        self.asked_what = question
        self.question = {"question": question, "choices": choices}
        self.asked += 1
        with store.write() as c:
            c.execute(sa.update(W).where(W.c.ref == self.ref).values(asked=self.asked, question=question))

    def keep(self) -> None:
        """The numbers that were looked up, for the answer to the question."""
        if self.ref is not None:
            with store.write() as c:
                c.execute(sa.update(W).where(W.c.ref == self.ref).values(known=json.dumps(dict(list(self.known.items())[:3000]))))

    def looked_up(self, tool: str, answer) -> None:
        for value, where in numbers_in(tool, answer):
            self.known.setdefault(value, where)

    def checks(self, steps: list, document: str | None = None, guessed: dict | None = None) -> list:
        found = compare(steps, self.words, self.known, paper=bool(document), guessed=guessed, question=self.asked_what)
        return found + self._twice(steps, found) + _prices_of_items(steps)

    def _twice(self, steps: list, found: list) -> list:
        """One figure, and two cards for it."""
        if self.ref is None or any(c["code"] == "mixed" for c in found):
            return []
        db = database.SessionLocal()
        try:
            books = cards.Books(db, steps)
            kind, body = books.kind(books.main), books.main["body"] or {}
            amount, name = books.priced(books.main).amount, books.party_name(books.party(books.main))
        finally:
            db.close()
        if kind not in ("expense", "bill", "payment", "bill_payment") or amount is None or body.get("lines") and len(body["lines"]) > 1:
            return []
        said = Said(self.words, spent=True)
        times = sum(amount in f.values for f in said.figures if f.kind in ("money", "plain"))
        if not times or _TO_EACH.search(said.whole):
            return []
        with store.read() as c:
            rows = c.execute(sa.select(P.c.card).where(P.c.wish == self.ref, P.c.kind.in_(("expense", "bill", "payment", "bill_payment")), P.c.state != "rejected", P.c.amount == f"{amount:.2f}")).all()
        if len(rows) < times:
            return []
        other = json.loads(rows[0].card or "{}").get("party") or "another card"
        return [_check(books.main, "mixed", f"You gave {money_text(amount)} {'once' if times == 1 else f'{times} times'}, and it is on the card for {other} already. Check that it belongs to {name}.", _amount_key(body), amount=money_text(amount), party=name)]


# -- the numbers that were looked up -------------------------------------------


def numbers_in(tool: str, answer) -> list:
    """[(value, where it is from)] of a look-up's answer, its own numbers
    only: a number in a text is somebody else's writing."""
    out = []

    def walk(value, about: dict, key: str = "") -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            if key not in ("id", "account_id", "count", "quantity"):
                out.append((_canon(Decimal(str(abs(value)))), _whence(tool, about)))
        elif foreign := ask_tools.in_another_currency(key, value):
            out.append((_canon(foreign[1]), _whence(tool, about)))
        elif isinstance(value, dict):
            for k, v in value.items():
                walk(v, value if "date" in value or "code" in value else about, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, about, key)

    walk(answer, {})
    return out


def _whence(tool: str, about: dict) -> str:
    try:
        on = day(str(about["date"])[:10])
    except (KeyError, ValueError):
        on = None
    if tool == "waiting_in_inbox":
        return "another card in your Inbox"
    if tool == "items_and_prices":
        return "your list of items"
    if tool == "late_customers":
        return "what customers owe"
    return f"your entry of {on}" if on else "what was looked up in your books"


def _canon(value: Decimal) -> str:
    return f"{value.normalize():f}"


# -- a card against the words --------------------------------------------------


def _check(step, code: str, text: str, key: str | None = None, **more) -> dict:
    out = {"level": "look", "code": code, "text": cards.one_stop(text)}
    if key:
        out["field"] = f"{step['position']}.{key}"
    return out | more


def _amount_key(body: dict) -> str:
    if "amount" in body or not body.get("lines"):
        return "body.amount"
    return "body.lines.0.amount" if "amount" in body["lines"][0] else "body.lines.0.rate"


def _number(value) -> Decimal | None:
    try:
        found = Decimal(str(value))
    except InvalidOperation:
        return None
    return found if found.is_finite() else None


def shown(value: Decimal) -> str:
    return money_text(value) if value == value.quantize(Decimal("0.01")) else f"${value.normalize():f}"


def rounded(value: Decimal, exact: Decimal) -> bool:
    places = Decimal(1).scaleb(max(value.as_tuple().exponent, -4))
    return places <= Decimal("0.01") and exact < 10**9 and exact.quantize(places) == value


def _plain(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _quote(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= 80 else f"{text[:80].rstrip()}…"


def mixed_text(amount: str, party: str) -> str:
    return f"You gave several amounts. Check that {amount} belongs to {party}."


def _prices_of_items(steps: list) -> list:
    """Which prices are the item's own: as_it_is_now looks whether they still
    are, for a card that waits."""
    out = []
    with database.SessionLocal() as db:
        books = cards.Books(db, steps)
        if books.kind(books.main) not in ("invoice", "schedule"):
            return []
        for name, n, ln in cards.lines_of(books.main["body"] or {}):
            item, rate = ln.get("item_id") is not None and books.get(cards.Item, ln["item_id"]), _number(ln.get("rate"))
            if item and item.id and rate and _number(item.rate) == rate:
                out.append(_check(books.main, "item_price", f"{shown(rate)} is your price for {item.name}.", f"body.{name}.{n}.rate", item=item.id, price=_canon(rate)) | {"level": "ok"})
    return out


def as_it_is_now(item: dict, kept: list) -> list:
    """The checks a waiting card carries, where what they rest on is another
    now: the price of an item, or a second customer of that name."""
    out = []
    with database.SessionLocal() as db:
        for check in kept:
            if check["code"] == "item_price":
                own = db.get(cards.Item, check.get("item"))
                now, then = own is not None and _number(own.rate), Decimal(check["price"])
                same = now == then or not now
                text = f"{shown(then)} is your price for {own.name}." if same and own else check["text"] if same else f"{own.name} costs {shown(now)} now. This bills {shown(then)}."
                check = {**check, "level": "ok" if same else "look", "text": text}
            out.append(check)
        if not any(c["code"] in ("namesake", "not_named", "guessed") for c in out) and (row := _row(item["wish"])) is not None:
            look = _Compare(db, item["steps"], json.loads(row.words), {}, False, {}, None)
            look.newer_than = datetime.fromisoformat(item["made_at"])
            if look.sells or not item["document"]:
                look.whom()
                out += [c for c in look.found if c["code"] == "namesake"]
    return out


def compare(steps: list, words, known: dict, *, paper: bool = False, guessed: dict | None = None, today: date | None = None, question: str | None = None) -> list:
    """[check], every one a "look". `known`: {number: where it was looked up}.
    `paper`: it was made from one, and paper.compare holds the amounts, the
    dates, the number, the account and the vendor against that. `guessed`:
    {field: what the model wrote} where names.find had to guess. `question`:
    the one that the last of the words answers."""
    db = database.SessionLocal()
    try:
        return _Compare(db, steps, [words] if isinstance(words, str) else list(words), known or {}, paper, guessed or {}, today, question).all()
    finally:
        db.close()


def price_of_one(said: Said, f) -> bool:
    """Whether a figure is the price of one: "$9 each", "at $150"."""
    after = said.whole[f.b :]
    return not _FOR_ALL.match(after) and not _FOR_THE_SET.match(after) and (f.each or bool(_AT.search(said.whole[: f.a])))


class _Compare:
    def __init__(self, db, steps, words, known, paper, guessed, today, question=None):
        from app.services.currency import home_currency

        self.db, self.known, self.paper, self.guessed, self.found = db, known, paper, guessed, []
        self.books = cards.Books(db, steps)
        self.step = self.books.main
        self.kind, self.body = self.books.kind(self.step), self.step["body"] or {}
        self.bills = self.kind in ("invoice", "schedule")
        self.sells = self.bills or self.kind == "payment"
        self.who = names.every(db, "customer" if self.sells else "vendor")
        self.items = names.every(db, "item") if self.sells else []
        called = [n for rows in (self.who, self.items) for _, _, own in rows for n in own]
        self.party = self.books.party(self.step)
        self.name = self.books.party_name(self.party)
        if self.name:
            called.append(self.name)
        self.today = today or date.today()
        who = {w for _, _, own in self.who for n in own for w in telling(n)} | set(telling(self.name))
        self.again = rhythm.read(words) if self.kind == "schedule" else None
        # of a recurring invoice, how often and how long are read apart: the 6
        # of "for 6 months" is no quantity
        self.said = Said(self.again.text.split("\n") if self.again else words, called, home_currency(db), self.today, who, spent=self.kind in ("expense", "bill", "vendor_credit"))
        self.typed = [str(w or "") for w in words]
        self.question = question if len(self.typed) > 1 else None
        self.short, self.tax_answer, self.priced, self.unit_asked = None, None, None, False
        if self.question:
            self._hear()
        self.times = self._times()
        self.lines = self._lines()
        self.piece = None  # where the words speak of this card, when they speak of more
        self._everybody, self.tax_said = None, False
        self.newer_than = None  # a namesake counts only when it was added since

    def say(self, code, text, key=None, **more):
        self.found.append(_check(self.step, code, text, key, **more))

    def _hear(self) -> None:
        """What the answer says beside its question: "No" to "Is there tax on
        it?", "both" to "Each, or for both?", 6 to "How many days?"."""
        said, asked = self.said, self.question
        self.answer_at = at = len(said.whole) - len(said.texts[-1])
        words, got = words_of(self.typed[-1]), [f for f in said.figures if f.a >= at and f.kind != "one"]
        if words and all(w in _SHORT for w in words) and not any(d.a >= at for d in said.days):
            self.short, got = words, []
            said.figures = [f for f in said.figures if f.a < at]
            for p in said.pieces:
                p.figures = [f for f in p.figures if f.a < at]
            said.pieces = [p for p in said.pieces if p.figures or not all(a >= at for a, _ in p.spans)]
        yes, no = (bool(self.short) and self.short[0] in ways for ways in (_YES, _NO))
        if self.short and _ANY_TAX.search(asked):
            about = "none" if _TAX_NONE.search(asked) else "inside" if re.search(r"(?i)\binclu|\binside\b|\bin (?:it|there)\b", asked) else "top"
            if "included" in self.short:
                self.tax_answer = None if no else "inside"
            elif (yes or no) and not re.search(r"(?i)\bor\b", asked):
                self.tax_answer = about if yes else "none" if about == "top" else "top"
        one, whole = bool(_ASKS_ONE.search(asked)), bool(_ASKS_ALL.search(asked))
        if (one or whole) and (one and whole or _ASKS_MONEY.search(asked)):
            told = set(self.short or ())
            if told & {"each", "apiece", "per", "one"}:
                self.priced = "one"
            elif told & {"both", "all", "total", "together", "altogether"}:
                self.priced = "all"
            elif one != whole and (yes or no or got):
                self.priced = "one" if one != no else "all"
        self.priced_from = 0 if self.short else at
        if self.bills:  # "How many days did you work?" 6: of days, and not of what the item's price is for
            asks = None if re.search(r"(?i)\bago\b", asked) else re.search(r"(?i)\b(?:how many|in)((?:\s+[^\W\d_]+){1,3})", asked)
            unit = next((w for w in words_of(asks[1]) if names.one_of(w) in MEASURES), "") if asks else ""
            for f in got if unit else ():
                if f.kind == "plain" and re.fullmatch(r"[\d.,\s]+", f.text):
                    f.kind, f.unit, self.unit_asked = "quantity", unit, True
                    if (times := {"minute": Decimal(1) / 60, "min": Decimal(1) / 60, "dozen": Decimal(12)}.get(names.one_of(unit))) is not None:
                        f.bare, f.values = f.values, frozenset(v * times for v in f.values)

    def all(self) -> list:
        if self.kind not in ("expense", "bill", "vendor_credit", "invoice", "schedule", "payment", "bill_payment", "journal"):
            return []
        if not self.paper:
            self.amounts()
            self.asks_for_this()
        self.whom()
        if not self.paper and not any(c["code"] == "not_named" for c in self.found):
            self.places()
        if not self.paper:
            self.another_kind()
            self.taxed()
            self.answered()
        else:
            self.of_this_paper()
        self.which_items()
        if self.again:
            self.repeats()
        elif not self.paper:
            self.dates()
            self.numbers()
            self.pays()
            self.account()
        self.read_by_the_customer()
        self.emailed()
        if not self.paper:
            self.passed_over()
        return self.found

    # -- figures

    def _lines(self) -> list[dict]:
        """Each line's figures: {"key", "item", "text", "qty", "money": {key: value}}."""
        out = []
        for name, n, ln in cards.lines_of(self.body):
            at = f"body.{name}.{n}."
            item = self.books.get(cards.Item, ln.get("item_id")) if ln.get("item_id") is not None else None
            money = {f"{at}{k}": v for k in ("amount", "rate", "debit", "credit", "discount") if (v := _number(ln.get(k))) is not None and (v or k == "rate")}
            if self.bills and f"{at}rate" not in money:
                money[f"{at}rate"] = Decimal(0)
            qty = _number(ln.get("quantity"))
            if qty is None and any(k.endswith("rate") for k in money):
                qty = Decimal(1)
            out.append({"at": at, "item": item, "text": ln.get("description") or "", "qty": qty, "money": money})
        if (whole := _number(self.body.get("amount"))) is not None:
            total = sum((v for line in out for v in line["money"].values()), Decimal(0))
            if not out or name_of_list(self.body) == "allocations" or whole != total:
                out.insert(0, {"at": "body.", "item": None, "text": "", "qty": None, "money": {"body.amount": whole}})
        return out

    def _given(self, value: Decimal, quantity: bool = False) -> list:
        kinds = ("quantity", "plain") if quantity else ("money", "plain")
        return [f for f in self.said.figures if f.kind in kinds and not f.foreign and (value in f.values or quantity and (value in f.bare or self._rounded(value, f)))]

    @staticmethod
    def _rounded(value: Decimal, f) -> bool:
        """20 minutes are 0.33 of an hour."""
        return any(rounded(value, v) for v in f.values)

    def amounts(self) -> None:
        whole = _number(self.body.get("amount"))
        inside = 1 + self._tax_rate() if self.bills and (_TAX_IN.search(self.said.whole) or self.tax_answer == "inside") and self._total()[1] > 0 else None
        for line in self.lines:
            line["given"], line["told"] = [], {}
            for key, value in line["money"].items():
                if "allocations" in key and (value == whole or value == self._owed(key)):
                    continue  # the whole of it, which was looked at, or all that is owed there
                qty, one = line["qty"], key.endswith("rate")
                if inside and one and self._taxable(line["item"]) and not self._given(value):
                    # "$540 including tax" stands on the card as $500 and the tax
                    with_it = (value * inside).quantize(Decimal("0.01"))
                    if self._given(with_it) or self._given((value * inside * (qty or 0)).quantize(Decimal("0.01"))):
                        line["told"][key] = value = with_it
                if one and qty not in (None, 0, 1) and not self._its_price(line, key, value) and (given := [f for f in self._given(qty * value) if not self._of_one(f)]):
                    line["given"].append((qty * value, False))  # "$500 for 2 signs"
                    line["figure"] = given[0]
                elif self.times and not self._given(value) and (given := self._given(value * self.times)):
                    line["given"].append((value * self.times, False))  # "$6,000 over 12 months"
                    line["figure"] = given[0]
                elif given := self._given(value):
                    line["given"].append((value, False))
                    line["figure"] = f = next((f for f in given if f.marked), given[0])
                    if len(f.values) > 1 or f.each and not self.bills:  # "1.200", and "$9 each"
                        self.say("not_said", f"You wrote \"{_quote(self._around(f, 1))}\". Check that {shown(value)} is right.", key)
                    elif f.kind == "money" and (range_ := _A_RANGE.match(self.said.whole[f.b :])) or _BEFORE_A_RANGE.search(self.said.whole[: f.a]):
                        before = re.search(r"\S+(?:\s(?:to|or))?\s?$", self.said.whole[: f.a])[0] if not (range_ := _A_RANGE.match(self.said.whole[f.b :])) else ""
                        self.say("not_said", f"You wrote \"{_quote(before + self.said.whole[f.a : f.b] + (range_[0] if range_ else ''))}\". Check that {shown(value)} is right.", key)
                    elif one and qty in (None, 1) and all(self._of_one(x) for x in given) and (many := self._counted_in(line["text"])):
                        self.say("mixed", f"You wrote \"{self._both(f, many)}\". This bills {shown(value)} in all.", key)
                    elif one and qty not in (None, 1) and not any(self._of_one(x) for x in given):
                        self.say("mixed", f"You wrote \"{self._both(f, qty)}\". This bills {shown(value)} each, {money_text(qty * value)} in all.", key)
                elif one and len(self.lines) == 1 and _TAX_IN.search(self.said.whole) and (given := self._given(self._total()[0])):
                    line["given"].append((self._total()[0], False))  # "$540 including tax"
                    line["figure"] = given[0]
                elif not self._its_price(line, key, value):
                    text = self._whose(value)
                    if key == "body.amount" and name_of_list(self.body) == "allocations" and len(self.body["allocations"]) == 1 and value == self._owed("body.allocations.0"):
                        text = f"You did not say how much. {money_text(value)} is what {self.books.name(self._paid_there(0)[0])} still owes."
                    self.say("not_said" if _canon(value) not in self.known else "from_books", text, key)
            qty = line["qty"]
            if qty is None or (many := self._given(qty, True)):
                if qty is not None:
                    if not (qty == 1 and len(self.lines) > 1 and line.get("figure") is not None and not self._of_one(line["figure"])):  # the 1 of "1 hour labor" is not that of "45.60 for parts"
                        line["given"].append((qty, True))
                    if not any(self._counted_so(f, qty, line) for f in many):
                        self.say("not_said", f"{self._counted(many[0], line)}.", f"{line['at']}quantity")
                    elif exact := self._to_the_cent(many, qty, line):
                        self.say("not_said", f"{self._counted(many[0], line)}, which comes to {money_text(exact[0])} in place of {money_text(exact[1])}.", f"{line['at']}quantity")
            elif qty == 1 and self._one(line):
                pass
            else:
                text = "You did not say how many. 1 is a guess." if qty == 1 else f"You did not say {_plain(qty)}. Check how many it is."
                self.say("not_said", text, f"{line['at']}quantity")

    def _of_one(self, f) -> bool:
        """Whether a figure is the price of one: "$9 each", "at $150"."""
        if self.priced and f.a >= self.priced_from:
            return self.priced == "one"
        return price_of_one(self.said, f)

    def _counted(self, f, line: dict) -> str:
        """"You wrote "90 minutes". This bills 90 of Consulting", and with a
        price "per hundred" that one, which is what does not fit."""
        price, what = line.get("figure"), getattr(line["item"], "name", None) or line["text"]
        this = f"This bills {_plain(line['qty'])}{f' of {_quote(what)}' if what else ''}"
        if self.unit_asked and f.a >= self.answer_at:
            return f"You answered {f.text} to \"{_quote(self.question)}\". {this}"
        if price is not None and price.per and (one := re.match(r"\s*/?\s*(?:(?:per|an?)\s+)?\w+", self.said.whole[price.b :])):
            return f"You wrote \"{_quote(price.text + one[0])}\". {this} at {shown(next(iter(price.values)))} each"
        return f"You wrote \"{_quote(self._around(f, -1 if f.text[-1:].isalpha() else 1))}\". {this}"

    def _counted_in(self, text: str) -> Decimal | None:
        """The 3 of "3 signs at $500", where the line says "3 signs" and bills one."""
        own = words_of(text)
        for f in self.said.figures:
            if f.kind in ("quantity", "plain") and words_of(f.text)[:1] and words_of(f.text)[0] in own and not any(v == 1 for v in f.values):
                return next(iter(f.values), None)
        return None

    @staticmethod
    def _to_the_cent(many: list, qty: Decimal, line: dict) -> tuple | None:
        """(what 0.33 of an hour comes to, what 20 minutes do), where a
        rounded number makes another sum."""
        rate = next((v for k, v in line["money"].items() if k.endswith("rate")), None)
        if rate is None or any(qty in f.values | f.bare for f in many):
            return None
        got, right = (qty * rate).quantize(Decimal("0.01")), min((v * rate).quantize(Decimal("0.01")) for f in many for v in f.values)
        return None if abs(got - right) <= Decimal("0.01") else (got, right)  # a third of an hour has no end

    def _tax_rate(self) -> Decimal:
        from app.services.settings_service import default_sales_tax_rate

        own = _number(self.body.get("tax_rate"))
        return own if own is not None else Decimal(str(default_sales_tax_rate(self.db)))

    def _taxable(self, item) -> bool:
        from app.services.settings_service import new_lines_taxable

        return item.is_taxable is not False if item is not None else bool(new_lines_taxable(self.db))

    def _both(self, f, qty: Decimal) -> str:
        """The words from the figure to the quantity: "$400 for 3 hours"."""
        near = min((q for q in self._given(qty, True) if q is not f), key=lambda q: abs(q.a - f.a), default=f)
        a, b = min(f.a, near.a), max(f.b, near.b)
        if near.a > f.a and not near.text[-1:].isalpha():  # "2" of "2 signs"
            b += len(re.match(r"\s?[^\W\d_]*", self.said.whole[near.b :])[0])
        return _quote(self.said.whole[a:b] if b - a < 60 else self._around(f))

    def _counted_so(self, f, qty: Decimal, line: dict) -> bool:
        """Whether the number stands for that many of what the line bills,
        and not for "90 minutes" or "2 dozen" of it."""
        price, unit = line.get("figure"), names.one_of(f.unit)
        per = names.one_of(price.per) if price is not None else ""
        if per.isdigit() or per in ("hundred", "thousand"):
            return False  # "$20 per 100": 200 of them are two of these
        if f.kind == "plain":
            return True
        same = bool(per) and (per == unit or {per, unit} <= MINUTE)
        if unit == "dozen" or unit in MINUTE:
            if same:
                return qty in f.bare  # "2 dozen at $30 a dozen"
            if qty in f.bare and qty not in f.values:
                return False
        if price is not None and per:
            return per in _ONE_OF or same or {per, unit} <= HOUR | MINUTE or {per, unit} <= {"person", "people", "head"} or per in self._own(line)
        return price is not None or unit not in MEASURES or unit in MINUTE or unit == "dozen" or unit in self._own(line, False)

    @staticmethod
    def _own(line: dict, text: bool = True) -> set:
        """What the line's item is called, and what its text says it bills."""
        item = line["item"]
        return {names.one_of(w) for t in (getattr(item, "name", ""), getattr(item, "description", ""), line["text"] if text else "") for w in words_of(t)}

    def _paid_there(self, n: int):
        """The bill or the invoice of one allocation, and the field it is in."""
        key, model = ("bill_id", cards.Bill) if self.kind == "bill_payment" else ("invoice_id", cards.Invoice)
        return self.books.get(model, self.body["allocations"][n].get(key)), f"body.allocations.{n}.{key}"

    def _owed(self, key: str) -> Decimal | None:
        doc, _ = self._paid_there(int(key.split(".")[2]))
        return _number(getattr(doc, "balance_due", None))

    def pays(self) -> None:
        """Which bill or invoice a payment settles, where there are several."""
        if name_of_list(self.body) != "allocations":
            return
        for n in range(len(self.body["allocations"])):
            doc, key = self._paid_there(n)
            if doc is None or not getattr(doc, "id", None):
                continue
            number = str(doc.bill_number if self.kind == "bill_payment" else doc.invoice_number)
            if self._stands_there(number, "bill_number"):
                continue
            model, status = type(doc), type(doc.status)
            if self._just_this(doc, model, status):
                continue
            mine = model.vendor_id == doc.vendor_id if self.kind == "bill_payment" else model.customer_id == doc.customer_id
            if self.db.query(model.id).filter(mine, model.balance_due > 0, model.id != doc.id, model.status.notin_((status("void"), status("draft")))).first():
                self.say("not_said", f"You did not say which {'bill' if self.kind == 'bill_payment' else 'invoice'}. Check that it pays {_quote(self.books.name(doc))}.", key)

    def _just_this(self, doc, model, status) -> bool:
        """The one open bill or invoice of theirs that comes to what was
        paid, and no other number was given."""
        paid = _number(self.body.get("amount"))
        if len(self.body["allocations"]) != 1 or paid != _number(doc.balance_due) or not self._given(paid) or self._its_number():
            return False
        mine = model.vendor_id == doc.vendor_id if self.kind == "bill_payment" else model.customer_id == doc.customer_id
        return self.db.query(model.id).filter(mine, model.balance_due == doc.balance_due, model.id != doc.id, model.status.notin_((status("void"), status("draft")))).first() is None

    def _its_price(self, line: dict, key: str, value: Decimal) -> bool:
        return key.endswith("rate") and line["item"] is not None and value > 0 and _number(line["item"].rate) == value

    def _one(self, line: dict) -> bool:
        """"A jar of honey", and "$500 for the sign", where the amount is all
        of it. Of a price for one hour, "a" says how many only before the hour."""
        ones = [f for f in self.said.figures if f.kind == "one"]
        if not self.said.priced_each:
            return bool(ones) or line.get("figure") is not None
        if self.again and line["item"] is None and line.get("figure") and _TO_EACH.search(self.said.whole) and self._others(self.said.words):
            return True  # "Miller and Jones $500 each"
        about = {*words_of(line["text"]), *words_of(getattr(line["item"], "name", "")), "hour", "day", "piece"} - _BETWEEN | {"hour"}
        return any((m := re.match(r"\s+(\w+)", self.said.whole[f.b :])) and m[1].lower() in about for f in ones)

    def _whose(self, value: Decimal) -> str:
        if where := self.known.get(_canon(value)):
            return f"{shown(value)} is from {where}, not from you."
        for f in self.said.figures:
            if value in f.values and f.foreign:
                return f"You wrote \"{f.text}\". This entry is in your own currency. Check the amount."
            if value in f.values and f.kind != "one":
                return f"You wrote \"{_quote(self._around(f))}\". Check that {shown(value)} is right."
        return f"Nobody gave {shown(value)}. Check it."

    def _around(self, f, more: int = 0) -> str:
        after = re.match(rf"(?:[ /]*[^\W\d_]+){{0,{1 + more}}}", self.said.whole[f.b :])
        before = re.search(r"[^\W\d_]*[ #]*$", self.said.whole[: f.a]) if f.kind == "number" else None
        return f"{before[0] if before else ''}{self.said.whole[f.a : f.b]}{after[0]}"

    # -- a new entry, or something else?

    def asks_for_this(self) -> None:
        first = self.said.texts[0]
        # "Miller $500 every month, and Jones $300 for the sign": Jones's is one
        near = [p.text for p in self.said.pieces if self._is_party(p.words)] if self._others(self.said.words) else []
        if self.kind == "invoice" and (many := rhythm.again_and_again("\n".join(near) or self.said.whole)):
            self.say("mixed", f"You wrote \"{_quote(many)}\". This is one invoice, and no more. One that comes again and again is set up under Recurring Invoices.", self._first_key())
        elif self.again and self.again.changes:
            self.say("mixed", f"You wrote \"{_quote(self.again.changes[0].text)}\". This is a new recurring invoice, and it changes none that you have. Those are under Recurring Invoices.", self._first_key())
        elif other := _ANOTHER_THING.search(rhythm.read([self.said.whole]).text if self.kind == "invoice" else self.said.whole):
            self.say("mixed", f"You wrote \"{_quote(other[0])}\". This is a new entry. Check that it is what you want.", self._first_key())
        elif _A_QUESTION.match(first):
            self.say("mixed", "You asked a question. Check that you want this entered.", self._first_key())

    def another_kind(self) -> None:
        """"Miller paid $500" is no invoice to Miller."""
        text = self.piece.text if self.piece else self.said.whole
        if (found := _ANOTHER_KIND.get(self.kind)) and (word := found[0].search(text)):
            begins = re.search(r"[^\W\d_]*$", text[: word.start()])[0]  # "hasn't paid", and not "n't paid"
            self.say("mixed", f"You wrote \"{_quote(begins + word[0])}\". {found[1]} Check that it is what you want.", self._first_key())
        elif self.bills and (theirs := self._comes_from_them(text)):
            self.say("mixed", f"You wrote \"{_quote(theirs)}\". {found[1]} Check that it is what you want.", self._first_key())
        elif word := _NOT_SURE.search(text):
            self.say("not_said", f"You wrote \"{word[0]}\". Check the amount.", self._first_key())
        elif self.kind in ("expense", "bill", "vendor_credit"):
            if self.kind == "bill":
                text = _STILL_TO_PAY.sub(" ", text)
            if word := _MORE_TO_PAY.search(text) or _NO_ENTRY.search(text):
                self.say("mixed", f"You wrote \"{_quote(self._phrase(text, word))}\". Check that this is right as it stands here.", self._first_key())
            elif word := re.search(r"(?<![^\s(])\+\s?[$\u20ac\u00a3]?\d[\d.,]*", text):
                self.say("mixed", f"You wrote \"{word[0].rstrip('.,')}\". This is money you spent. Check that it did not come in.", self._first_key())
            elif word := re.search(r"\bminus\s+[$\u20ac\u00a3]?\d[\d.,]*|(?<![^\s(])[-\u2212]\s?[$\u20ac\u00a3]?\d[\d.,]*|\(\s?-?[$\u20ac\u00a3]?\d[\d.,]*\s?\)", re.sub(r"[-\u2212] ", "  ", text)):
                self.say("mixed", f"You wrote \"{word[0].rstrip('.,')}\". This is money you spent. Check that it did not come back to you.", self._first_key())
            elif self.kind == "expense" and (word := _STILL_OWED.search(text)) and not _PAID_BY.search(text):
                self.say("mixed", f"You wrote \"{_quote(word[0])}\". This is money you spent already. If you still owe it, it is a bill.", self._first_key())

    def _comes_from_them(self, text: str) -> str | None:
        """"The invoice from Miller" and "Miller billed $500": theirs, to us."""
        own = sorted({re.escape(w) for n in self._called() for w in telling(n) or words_of(n)}, key=len, reverse=True)
        if not own:
            return None
        name = rf"(?:{'|'.join(own)})\b(?:['\u2019]s)?(?:[\s&,.]+(?:and\s+)?(?:{'|'.join(sorted({re.escape(w) for n in self._called() for w in words_of(n)}, key=len, reverse=True))})\b)*"
        amount = r"\s+[$\u20ac\u00a3]?\d[\d.,]*\b(?!\s*(?:invoice|bill|hours?|hrs?|h|x)\b)"
        theirs = re.search(rf"(?i)\bfrom\s+(?:the\s+)?{name}|\b{name}\s+(?:(?:has|have|had|just)\s+)?(?:billed|bills|invoiced|invoices|charged|charges|sent|sends|gets(?!\s+(?:an?|the|his|her|their|another)\s+(?:invoice|bill)\b))\b(?!\s*:)|\b{name}\s+(?:wants|asks(?:\s+for)?)\s+[$\u20ac\u00a3]|\b(?:billed|charged|invoiced|invoice|bill)\s+by\s+{name}|\b(?:give|send|gave|pay)\s+{name}{amount}", text)
        return theirs and theirs[0]

    @staticmethod
    def _phrase(text: str, m) -> str:
        """What was found with the rest of its clause, cut to a few words."""
        a = max((text.rfind(c, 0, m.start()) for c in ",.;:\n("), default=-1) + 1
        b = min((n for c in ",.;:\n)" if (n := text.find(c, m.end())) >= 0), default=len(text))
        whole = " ".join(text[a:b].split())
        return whole if len(whole) <= 40 else " ".join([m[0].strip(), *text[m.end() : b].split()[:3]])

    def _total(self) -> tuple:
        """(what a sale comes to, how much of it is tax)."""
        total = self.books.priced(self.step).total
        parts = sum(((line["qty"] or 0) * v for line in self.lines for k, v in line["money"].items() if k.endswith("rate")), Decimal(0))
        return total, total - parts.quantize(Decimal("0.01")) if total is not None else Decimal(0)

    def taxed(self) -> None:
        """"$500 including tax" is not $500 and the tax on top."""
        from app.services.settings_service import default_sales_tax_rate

        self.tax_said = False
        if not self.bills:
            return
        text = self._mine()
        total, tax = self._total()
        if total is None:
            return
        comes = f"This card adds {money_text(tax) if tax > 0 else 'no'} tax and comes to {money_text(total)}."
        found, answer = _ANY_TAX.search(text), self.tax_answer
        if found or answer:
            inside, none, top = _TAX_IN.search(text), _TAX_NONE.search(text), _TAX_ON_TOP.search(text)
            if answer:
                inside, none, top = (answer == way for way in ("inside", "none", "top"))
            part = self._for_a_part(text, none) if none and not answer else None
            as_said = bool(self._given(total)) or all(line["told"] or not self._taxable(line["item"]) for line in self.lines) and any(line["told"] for line in self.lines)
            # an item that is never taxed has no tax in its price
            untaxed = self._tax_rate() > 0 and not any(self._taxable(line["item"]) for line in self.lines)
            fine = tax == 0 and not part if none else as_said and tax > 0 or untaxed if inside else tax > 0 if top else False
            if not fine:
                wrote = f"You answered \"{_quote(self.typed[-1])}\" to \"{_quote(self.question)}\"." if answer else f"You wrote \"{_quote(part or (none or inside or top or found)[0])}\"."
                self.say("mixed", f"{wrote} {'This card adds no tax to anything.' if part and tax == 0 else comes}", self._first_key())
            self.tax_said = fine
            return
        rate, usual = _number(self.body.get("tax_rate")), Decimal(str(default_sales_tax_rate(self.db)))
        if rate is not None and rate != usual:
            what = "no tax" if not rate else f"{cards.percent(rate)} tax"
            self.say("not_said", f"You did not say \"{what}\". Your sales tax is {cards.percent(usual)}, and this card adds {'none' if not rate else money_text(tax)}.", "body.tax_rate")
        if self.kind == "invoice" and not any(c["code"] == "mixed" for c in self.found):
            for f in self._my_figures():
                if f.kind == "money" and total not in f.values and (_FOR_ALL.match(self.said.whole[f.b :]) or _ALL_BEFORE.search(self.said.whole[: f.a])) and not any(v * (line["qty"] or 0) in f.values and (line["qty"] or 0) > 1 and len(self.lines) > 1 for line in self.lines for v in line["money"].values()):
                    self.say("mixed", f"You wrote that {f.text} is all of it. {comes}", self._first_key())
                    return

    def _for_a_part(self, text: str, none) -> str | None:
        """"No tax on the delivery" is not said of the sign."""
        if len(self.lines) < 2:
            return None
        if on := re.match(r"(?i)\s+(?:on|for)\s+(?:the\s+|a\s+)?(?!(?:it|this|that|them|these|those|any|anything|all|both|either|everything|invoice|whole)\b)[^\W\d_]+", text[none.end() :]):
            return none[0] + on[0]
        a = max(text.rfind(c, 0, none.start()) for c in ",.;:\n(") + 1
        b = min((n for c in ",.;:\n)" if (n := text.find(c, none.end())) >= 0), default=len(text))
        clause = set(words_of(text[a:b]))
        here = [bool({w for w in words_of(line["text"]) + words_of(getattr(line["item"], "name", "")) if w not in _BETWEEN} & clause) for line in self.lines]
        return self._phrase(text, none) if any(here) and not all(here) else None

    def _my_pieces(self) -> list:
        """What of the words can be about this card: not what names somebody
        else and not whom this is for."""
        if self._everybody is None:
            self._everybody = [own for kind in ("customer", "vendor") for i, _, own in names.every(self.db, kind)]
        mine = self._called()
        def others(p):  # noqa: E306
            return any(in_full(p.words, n) for own in self._everybody for n in own if n not in mine)

        out = [p for p in self.said.pieces if self._is_party(p.words) or not others(p)]
        return out or self.said.pieces

    def _my_figures(self) -> list:
        return [f for p in self._my_pieces() for f in p.figures]

    def _mine(self) -> str:
        return "\n".join(p.quoted for p in self._my_pieces()) or self.said.whole

    def answered(self) -> None:
        """A bare number says what the question asked for, and nothing else."""
        if not self.question:
            return
        start = len(self.said.whole) - len(self.said.texts[-1])
        asked = self.question

        def bare(f) -> bool:
            return f.a >= start and not f.unit and (f.kind == "plain" or re.fullmatch(r"[\d.,\s]+", f.text) is not None)

        def only(found: list) -> list:
            return found if found and all(bare(f) for f in found) else []

        if self.short:
            if not self._settled():
                self.say("mixed", f"You answered \"{_quote(self.typed[-1])}\" to \"{_quote(asked)}\". Check that this card is right.", self._first_key())
            return
        for line in self.lines:
            for key, value in line["money"].items():
                if (value, False) in line["given"] and (f := only(self._given(value))) and (_NO_MONEY.search(asked) or not _ASKS_MONEY.search(asked)):
                    self._answer(f[0], f"{shown(value)} is the amount", key)
            if (qty := line["qty"]) is not None and (qty, True) in line["given"] and not self.unit_asked and (f := only(self._given(qty, True))) and not self._asks_how_many(asked, line, qty):
                self._answer(f[0], f"{_plain(qty)} is how many", f"{line['at']}quantity")
        for key in _NUMBERS:
            value = str(self.body.get(key) or "").strip()
            if value and self._stands_there(value) and value.casefold() not in "\n".join(self.said.texts[:-1]).casefold() and not _ASKS_NUMBER.search(asked):
                self._answer(None, f"{_quote(value)} is its number", f"body.{key}", value)

    def _answer(self, f, what: str, key: str, value: str = "") -> None:
        self.say("not_said", f"You answered {f.text if f else value} to \"{_quote(self.question)}\". Check that {what}.", key)

    def _settled(self) -> bool:
        """Whether a "yes" or a "both" changes nothing, or is on this card."""
        asked, yes, no = self.question, self.short[0] in _YES, self.short[0] in _NO
        if self.tax_answer or self.priced:
            return True  # taxed and amounts go by it
        if re.search(r"(?i)\bor\b|\bnot\b|n['\u2019]t\b", asked) or not (yes or no):
            return False
        steps = {self.books.kind(s) for s in self.books.steps}
        if _SEND.search(asked):
            return ("invoice_email" in steps) == yes
        if re.search(r"(?i)\bnew (?:customer|vendor|one)\b", asked):
            return bool(steps & {"customer", "vendor"}) == yes
        if _ASKS_IF_PAID.search(asked) and not _NOTHING_MORE.search(asked):
            return no if self.bills or self.kind == "bill" else yes and self.kind in ("expense", "payment", "bill_payment")
        if no:
            return bool(_NOTHING_MORE.search(asked))
        if not _IS_IT_SO.search(asked):
            return False
        # "Do you mean Miller & Sons?", "Is it for today?"
        there, said = Said([asked], [self.name] if self.name else [], today=self.today), said_words(asked)
        on, money = self.books.dated(self.step), self._used()[0]
        figures = [f for f in there.figures if f.kind in ("money", "plain")]
        if figures or there.days:
            return all(f.values & money for f in figures) and all(on is not None and d.fits(on) for d in there.days)
        return any(in_full(said, n) for n in self._called()) or any(line["item"] is not None and in_full(said, line["item"].name) for line in self.lines)

    @staticmethod
    def _asks_how_many(asked: str, line: dict, qty: Decimal) -> bool:
        if re.search(r"(?i)\bhow long\b(?!\s+ago)", asked) and not re.search(r"(?i)\bhours\b", asked):
            return qty <= 12  # 90 are minutes
        if _HOW_LONG.search(asked):
            return True
        m = re.search(r"(?i)\bhow many\b\s*([^\W\d_]+)?\s*([^\W\d_]+)?", asked)
        if not m or re.search(r"(?i)\bago\b", asked):
            return bool(re.search(r"(?i)\bquantity\b", asked))
        own = {names.one_of(w) for t in (line["text"], getattr(line["item"], "name", ""), getattr(line["item"], "description", "")) for w in words_of(t)}
        what = {names.one_of(w.lower()) for w in m.groups() if w}
        return bool(what & (own | {"hour", "hr", "unit", "piece", "item", "of", "did", "do", "should", "were", "are", "in"} | _ONE_OF))

    def of_this_paper(self) -> None:
        """A paper's figures are held against the paper, by paper.compare. The
        person's words can still be about another purchase."""
        priced = self.books.priced(self.step)
        amounts = {v for v in (priced.total, priced.amount) if v is not None} | {v for line in self.lines for v in line["money"].values()}
        said = [f for f in self.said.figures if f.kind == "money" and not f.each and not f.foreign]
        others = [] if self.sells else self._others(self.said.words)
        other_name = others and not self._is_party(self.said.words)
        if other_name or said and not any(f.values & amounts for f in said):
            wrote = said[0].text if said and not other_name else others[0]
            here = f"{self.name}, {money_text(priced.total)}" if self.name and priced.total is not None else self.name or "another one"
            self.say("mixed", f"You wrote \"{_quote(wrote)}\". This card is for the paper of {here}. Check that it is the one you mean.", self._first_key())

    def passed_over(self) -> None:
        """What this card takes no notice of. Of a card that bills somebody, or
        settles what somebody owes, each word has to be accounted for: "no
        charge" and "at the old price" change it, in any words."""
        if self.kind not in ("invoice", "schedule", "payment", "bill_payment") or any(c["code"] == "mixed" for c in self.found):
            return
        fine = set(_SAYS_NOTHING)
        fine |= _OF_A_SCHEDULE if self.again else _OF_A_PAYMENT if not self.bills else set()
        for n in self._called():
            fine |= set(words_of(n))
        for line in self.lines:
            for t in (line["text"], getattr(line["item"], "name", ""), getattr(line["item"], "description", "")):
                fine |= set(words_of(t))
        for step in self.books.steps:
            for key, value in (step["body"] or {}).items():
                if isinstance(value, str):
                    fine |= set(words_of(value))
                if key in ("paid_from_account_id", "pay_from_account_id", "deposit_to_account_id") and value is not None:
                    fine |= set(words_of(self.books.name(self.books.get(cards.Account, value))))
        for n in range(len(self.body.get("allocations") or [])):
            for ln in getattr(self._paid_there(n)[0], "lines", None) or ():
                fine |= set(words_of(ln.description or ""))
        for text in (*self.guessed.values(), *(c["text"] for c in self.found)):  # said already
            fine |= set(words_of(text))
        for line in self.lines:
            # the measure of a quantity is said with it, but the item's own
            # price is for a jar, and may not be for a tray
            own = self._own(line) | _ONE_OF | HOUR
            fine |= {f.unit for q in (line["qty"],) if q is not None for f in self._given(q, True) if line.get("figure") is not None or names.one_of(f.unit) in own | MINUTE | {"dozen"}}
        if self.tax_said:
            fine |= {"tax", "taxes", "sales", "vat", "including", "included", "incl", "include", "includes", "inclusive", "without", "excluding", "exempt", "plus", "free", "add", "adding", "untaxed", "after", "before", "already", "no", "not", "dont"}
        if _TO_EACH.search(self.said.whole) or any(c["code"] == "not_named" for c in self.found):  # "Miller and Jones, 2 jars each"
            fine |= {w for name in self._others(self.said.words) for w in words_of(name)}
        fine |= {names.one_of(w) for w in fine}
        if rate := _OWN_RATE.search(self._mine()) or _ON_US.search(self._mine()):
            self.say("mixed", f"You also wrote \"{_quote(rate[0])}\", which is not on this card.", self._first_key())
            return
        numbers = {f.a for f in self.said.figures if f.kind == "number" and self._on_card(f.text)}
        sorry = next((m.start() for m in _A_REASON.finditer(self.said.whole)), len(self.said.whole))
        for p in self._my_pieces():
            for a, b in sorted(p.spans):
                if a < sorry and (phrase := self._strange(a, min(b, sorry), fine, numbers)):
                    self.say("mixed", f"You also wrote \"{_quote(phrase)}\", which is not on this card.", self._first_key())
                    return

    def _on_card(self, number: str) -> bool:
        def walk(value) -> bool:
            if isinstance(value, dict):
                return any(walk(v) for k, v in value.items() if not k.endswith("_id"))
            if isinstance(value, list):
                return any(map(walk, value))
            return value is not None and words_of(number) == words_of(value)

        papers = [str(getattr(doc, "bill_number", None) or getattr(doc, "invoice_number", "")) for n in range(len(self.body.get("allocations") or [])) for doc in [self._paid_there(n)[0]] if doc is not None]
        return any(walk(s["body"]) for s in self.books.steps) or any(words_of(number) == words_of(p) for p in papers)

    def _strange(self, a: int, b: int, fine: set, numbers: set) -> str | None:
        """The words of one span that nothing on the card stands for, from the
        first to the last of a clause."""
        whole, left = self.said.whole, self.said.left
        for clause in re.finditer(r"[^,;:\n()!?]+", whole[a:b]):
            at = a + clause.start()
            first = last = None
            for m in re.finditer(r"[^\W_]+(?:['\u2019][^\W_]+)*", clause[0]):
                s, e = at + m.start(), at + m.end()
                known = left[s] == "\x01" and not any(f.a <= s < f.b and f.kind == "number" and f.a not in numbers for f in self.said.figures)
                known = known or m[0].lower() == "no" and re.match(r"\.?\s*[:#]?\s*\w*\d", whole[e:]) is not None
                words = {w for w in words_of(m[0])}
                if not known and not all(w in fine or names.one_of(w) in fine for w in words):
                    if len(m[0]) > 4 and m[0][0] in "iI" and SequenceMatcher(None, m[0].lower(), "invoice").ratio() >= 0.8:  # "invoce"
                        continue
                    first, last = first if first is not None else s, e
            if first is not None:
                if "\x01" not in left[at : a + clause.end()] and len(clause[0]) < 60:
                    return clause[0].strip(" .")
                back = re.search(r"[^\W_]+\s+$", whole[at:first])
                return " ".join(whole[first - len(back[0]) if back else first : last].split())
        return None

    def _first_key(self) -> str:
        return next((k for line in self.lines for k in line["money"]), "body.amount")

    # -- figures in the right place

    def _used(self) -> tuple:
        """(the amounts the card has, with those code works out from them; its quantities)."""
        money, many = {self.books.priced(self.step).total}, set()
        for line in self.lines:
            money |= set(line["money"].values()) | set(line.get("told", {}).values())
            if (qty := line["qty"]) is not None:
                many.add(qty)
                money |= {(qty * v).quantize(Decimal("0.01")) for k, v in [*line["money"].items(), *line.get("told", {}).items()] if k.endswith("rate")}
        if self.times:
            money |= {v * self.times for v in money}
        return money, many

    def _not_used(self, figures, used: tuple) -> list:
        """The figures of a piece that this card leaves out. What is counted
        beside money that was spent ("lunch for 4") is no part of the entry."""
        money, many = used
        marked = any((f := line.get("figure")) is not None and f.marked for line in self.lines) and not _CORRECTED.search(self.said.whole)
        out = []
        for f in figures:
            has = {"money": money, "quantity": many, "plain": money | many}.get(f.kind, set())
            if f.kind not in _COUNTS or (f.values | f.bare) & has and not f.foreign or f.kind == "quantity" and any(self._rounded(q, f) for q in many):
                continue
            if f.kind == "quantity" and any(_holds(list(words_of(line["text"])), [w for w in words_of(f.text) if w not in _BETWEEN]) or {_plain(v) for v in f.values} & set(words_of(line["text"])) for line in self.lines if line["text"]):
                continue  # "3 hours of consulting" as one line of $400
            if not self.bills and f.kind != "percent" and not re.search(r"(?i)\dx\b|\bx\d|\btimes\b|\d x\b", self._around(f)) and (f.kind == "quantity" or marked and not f.marked):
                continue
            out.append(f)
        return out

    def _is_party(self, words: set) -> bool:
        return any(names_it(words, n) for n in self._called())

    def _called(self) -> list:
        """Every name of whom it is for."""
        own = next((own for i, _, own in self.who if i == getattr(self.party, "id", None)), None)
        return own or ([self.name] if self.name else [])

    def _others(self, words: set) -> list:
        """Those named in full there whom this card is not for."""
        mine = {w for n in self._called() for w in words_of(n)}
        return [name for i, name, own in self.who if i != getattr(self.party, "id", None) and any(in_full(words, n) and not set(telling(n) or words_of(n)) <= mine for n in own)]

    def _line_is_in(self, line: dict, words: set) -> bool:
        """Whether a piece names what this line is for."""
        if line["item"] is not None:
            return names_it(words, line["item"].name)
        return any(w in words for w in words_of(line["text"]) if w not in _BETWEEN and not w.isdigit())

    def places(self) -> None:
        said, used = self.said, self._used()
        settles = name_of_list(self.body) == "allocations"
        lines = [line for line in self.lines if (line["at"] == "body.") is settles or len(self.lines) == 1]
        others, left = self._others(said.words), self._not_used(said.figures, used)
        items = [name for _, name, own in self.items if any(in_full(said.words, n) for n in own)]
        if not left and len(lines) < 2 and not others and len(items) < 2:
            return
        apart = [line for line in lines if not self._in_one_piece(line, lines, used, others)]
        if len(lines) > 1:
            apart += [line for n, line in enumerate(lines) if line not in apart and self._used_before(line, lines[:n])]
        for line in apart:
            key = next((k for k, v in line["money"].items() if (line["told"].get(k, v), False) in line["given"]), None) or next(iter(line["money"]), "body.amount")
            amount = shown(line["money"][key]) if key in line["money"] else "it"
            if more := self._beside(line, used):
                self.say("mixed", f"You also wrote \"{_quote(self._around(more))}\", which is not on this card. Check that {amount} belongs to {self.name or 'it'}.", key, amount=amount, party=self.name)
            else:
                self.say("mixed", mixed_text(amount, self.name or "it"), key, amount=amount, party=self.name)
        if not apart and (more := self._forgotten(used)):
            self.say("mixed", f"You also wrote \"{_quote(more)}\", which is not on this card.", self._first_key())

    def _fits(self, piece, line: dict, lines: list, others: list) -> bool:
        """Whether this piece of the words can be the one about this line."""
        for value, quantity in line["given"]:
            if not any(f in piece.figures for f in self._given(value, quantity)):
                return False
        named, own = self._is_party(piece.words), self._line_is_in(line, piece.words)
        if not named and (others or not own):
            return False
        if self._others(piece.words) and not _TO_EACH.search(piece.text):
            return False
        if len(lines) > 1 and own and self._nearer_to_another(piece, line, lines):
            return False
        # what the line is for, when the words say it anywhere, they say it here
        if not own and self._line_is_in(line, self.said.words):
            return False
        return not (len(lines) > 1 and not own and any(self._line_is_in(o, piece.words) for o in lines if o is not line))

    def _nearer_to_another(self, piece, line: dict, lines: list) -> bool:
        """"Sign $500 door $300" in one piece: a line's amount has to stand
        next to its own name, with no other line's in between."""
        def spots(of: dict) -> list:  # noqa: E306
            told = {w for w in words_of(of["text"]) + words_of(getattr(of["item"], "name", "")) if w not in _BETWEEN and not w.isdigit()}
            return [a + m.start() for a, b in piece.spans for m in re.finditer(r"[^\W_]+", self.said.whole[a:b]) if said_words(m[0]) & told]

        money = [f.a for f in piece.figures if f.kind in ("money", "plain") and any(f.values & {*o["money"].values(), *o["told"].values()} for o in lines)]
        mine = [f.a for value, quantity in line["given"] if not quantity for f in self._given(value) if f in piece.figures]
        others = [n for o in lines if o is not line and o["text"] != line["text"] for n in spots(o)]
        own = [n for n in spots(line) if n not in others]
        if len(set(money)) < 2 or not mine or not own or not others:
            return False

        def beside(a: int, b: int) -> bool:
            a, b = sorted((a, b))
            return not any(a < n < b for n in (*others, *money))

        return not any(beside(f, n) for f in mine for n in own)

    def _in_one_piece(self, line, lines, used, others) -> bool:
        if not line["given"] and line["item"] is None and not line["text"]:
            return True  # its figure is not the person's, which was said
        fine = [p for p in self.said.pieces if self._fits(p, line, lines, others) and not self._not_used(p.figures, used)]
        line["piece"] = fine[0] if fine else None
        if fine and self.piece is None:
            self.piece = fine[0]
        return bool(fine)

    def _used_before(self, line, earlier: list) -> bool:
        """The same figures of the same piece, on a second line."""
        for value, quantity in line["given"]:
            there = sum(f in line["piece"].figures for f in self._given(value, quantity)) if line.get("piece") else 1
            if sum((value, quantity) in e["given"] and e.get("piece") is line.get("piece") for e in earlier) >= there:
                return True
        return False

    def _beside(self, line, used):
        """A figure that stands where this line's does, and is left out."""
        for p in self.said.pieces:
            if any(value in f.values for value, _ in line["given"] for f in p.figures) and self._is_party(p.words) and (left := self._not_used(p.figures, used)):
                return left[0]
        return None

    def _forgotten(self, used) -> str | None:
        """Something with a figure that belongs to nobody else, and may well
        belong here: "and take 10% off"."""
        for p in self.said.pieces:
            left = self._not_used(p.figures, used)
            if p is self.piece or not left or self._others(p.words):
                continue
            if _LESS_OR_MORE.search(p.text) or any(f.kind == "percent" for f in left):
                return p.quoted
            if self._is_party(p.words):
                if self.bills:
                    return p.quoted
                continue  # a second visit to the same shop
            if not self.sells and self._bills_somebody(p):
                continue  # "and invoice Miller 3 hours at $95": the invoice's own card
            elsewhere = _AT_SOMEBODY.search(p.text) if not self.sells else re.search(r"\bto\s+[^\W\d_]|(?:^ +|[^\n.:!?] +)[A-Z][a-z]", _A_DAYS_NAME.sub("", p.text))  # "and $600 in June" is nobody else's
            if not elsewhere:
                return p.quoted
        return None

    def _bills_somebody(self, piece) -> bool:
        """The verb, and a customer there is: "invoice 77" is no such order."""
        return bool(_INVOICE.match(piece.text)) and any(names_it(piece.words, n) for _, _, own in names.every(self.db, "customer") for n in own)

    # -- names

    def whom(self) -> None:
        new = next((s for s in self.books.steps if self.books.kind(s) == ("customer" if self.sells else "vendor") and s is not self.step), None)
        if self.kind == "journal" or not self.name:
            return
        if self.paper and not self.sells:
            return  # paper.compare's, a new vendor's too
        noun = "customer_id" if self.sells else "vendor_id" if self.body.get("vendor_id") is not None else "payee"
        step, key = (new, "body.name") if new is not None else (self.step, f"body.{noun}")
        self._named(step, key, self._called(), self.name, self.who, getattr(self.party, "id", None))

    def _named(self, step, key, called, name, rows, record_id) -> None:
        said, words = self.said.words, self.said.whole
        typed = self.guessed.get(f"{step['position']}.{key}")
        if typed and all(w in said for w in words_of(typed)):
            self.found.append(_check(step, "guessed", f"You wrote {_quote(typed)}. This is for {name}.", key))
            return
        if not any(names_it(said, n) for n in called) or record_id is None and not all(w in said for w in names._all_of(name)):
            near = next((w for n in called if (w := nearly(said, n))), None)
            if near and record_id is not None:
                self.found.append(_check(step, "guessed", f"You wrote {near.capitalize()}. This is for {name}.", key))
            else:
                self.found.append(_check(step, "not_named", f"You did not name {name}.", key))
            return
        mine = max(self._fit(said, n) for n in called)
        spelled = {w for n in called for w in words_of(n)} & said  # "Costco" beside "Shell" is another card's
        alike = [(n, i) for i, n, own in rows if i != record_id and any(spelled & set(words_of(o)) and self._fit(said, o) >= mine for o in own)]
        if self.newer_than is not None:
            alike = [(n, i) for n, i in alike if self._added_since(i)]
        if record_id is not None and alike:
            other = alike[0][0]
            text = f"You have more than one {name}. Check which one this is for." if words_of(other) == words_of(name) else f"You also have {other}. This is for {name}."
            self.found.append(_check(step, "namesake", text, key))
        elif record_id is not None and (longer := self._longer_name(words, called)):
            self.found.append(_check(step, "guessed", f"You wrote {_quote(longer)}. This is for {name}.", key))
        elif not self.sells and (elsewhere := self._somewhere_else(words, called)):
            self.found.append(_check(step, "guessed", f"You wrote \"{_quote(elsewhere)}\". This is for {name}.", key))

    def _somewhere_else(self, text: str, called: list) -> str | None:
        """"$30 at Zorba for parking" is not Parking Authority's: the words
        say who was paid, and have this name only in what it was for."""
        tell = {w for n in called for w in telling(n) or words_of(n)}
        text = "\n".join(p.quoted for p in self.said.pieces if self._is_party(p.words)) or text
        spots = [m for m in re.finditer(r"[^\W_]+", text) if said_words(m[0]) & tell]
        behind = [re.search(r"(?i)\b(for|on|of|about)\s+(?:(?:the|a|an|my|our|some|new)\s+)?(?:[^\W\d_]+\s+)?$", text[: m.start()]) for m in spots]
        if not spots or not all(behind):
            return None
        if len(spots) < 2 and not any(in_full(said_words(text), n) for n in called):
            return " ".join(text[behind[0].start() : spots[0].end()].split())
        accounts = {w for _, _, own in names.every(self.db, "bank") for n in own for w in words_of(n)} | {"card", "cash", "check", "savings", "checking", "bank", "account", "my", "our", "the", "a", "an", "today", "least", "work", "home", "lunch", "noon", "night"}
        for m in re.finditer(r"(?i)\b(?:at|from|to|with)\s+(?:the\s+)?([^\W\d_]+)", text):
            if self.said.left[self.said.whole.find(m[0]) + m.start(1) - m.start()] != "\x01" and not said_words(m[1]) & (tell | accounts):
                return " ".join(text[m.start() : spots[-1].end()].split()) if m.start() < spots[-1].start() else m[0]
        return None

    def _added_since(self, record_id: int) -> bool:
        made = getattr(self.db.get(cards.Customer if self.sells else cards.Vendor, record_id), "created_at", None)
        if made is None:
            return False
        made = made if made.tzinfo else made.replace(tzinfo=timezone.utc)
        return made >= self.newer_than.replace(microsecond=0)  # the database keeps whole seconds

    @staticmethod
    def _fit(said: set, name: str) -> tuple:
        """(whether all of the name is there, or how many words of it are)."""
        own = [w for w in words_of(name) if w not in names._DROPPED]
        there = sum(w in said for w in own)
        return (there, bool(own) and there == len(own)) if names_it(said, name) else (0, False)

    def _longer_name(self, text: str, called: list) -> str | None:
        """"Ann Miller", where only Bob Miller is in the books."""
        tell = {w for n in called for w in telling(n)}
        fine = {w for n in called for w in words_of(n)} | _BEFORE_A_NAME
        fine |= {w for line in self.lines for t in (line["text"], getattr(line["item"], "name", "")) for w in words_of(t)}

        def strange(word: str) -> bool:
            return word.isalpha() and len(word) > 1 and not set(words_of(word)) & fine

        tokens = [(re.sub(r"['\u2019].*", "", m[0]), m.start(), m.end()) for m in re.finditer(r"[^\W_]+(?:['\u2019][a-z]+)?", text)]
        tokens = [t for t in tokens if self.said.left[t[1]] != "\x01"]  # "three" of "three hours"
        for n, (token, a, b) in enumerate(tokens):
            if not said_words(token) & tell:
                continue
            if its := _SOMEBODY_OF.match(text[a:]):
                return its[0]
            before = tokens[n - 1] if n and re.fullmatch(r"[ -]", text[tokens[n - 1][2] : a]) else None
            if before and strange(before[0]):
                begins = not text[: before[1]].rstrip(" ") or text[: before[1]].rstrip(" ")[-1] in ".\n:!?"
                if before[0][0].isupper() if begins or token[0].isupper() else True:
                    return f"{before[0]} {token}"
            after = tokens[n + 1] if n + 1 < len(tokens) and re.fullmatch(r"[ /-]|['\u2019]s ", text[b : tokens[n + 1][1]].replace(text[b:b], "")) else None
            if after is None or not strange(after[0]):
                continue
            glued = text[b : after[1]] in ("-", "/")
            # "Shell diesel" is what was bought there; typed in small letters
            # it cannot be told from a longer name, unless it is goods
            if glued or after[0][0].isupper() or not token[0].isupper() and set(words_of(after[0])).isdisjoint(_GOODS):
                return f"{token}{text[b : after[1]]}{after[0]}"
        return None

    def which_items(self) -> None:
        for line in self.lines:
            item = line["item"]
            if item is None or not item.id:
                continue
            called = next((own for i, _, own in self.items if i == item.id), [item.name])
            key, said = f"{line['at']}item_id", self.said.words
            if not any(names_it(said, n) for n in called):
                near = next((w for n in called if (w := nearly(said, n))), None)
                if not near and self._by_the_hour(line):
                    continue
                price = next((v for k, v in line["money"].items() if k.endswith("rate")), None)
                hours = any(names.one_of(f.unit) in HOUR | MINUTE for f in self._given(line["qty"] or 0, True)) and self._its_price(line, "rate", price or Decimal(0)) and not self._other_item(item)
                missing = f"You did not say what an hour costs. This bills {_plain(line['qty'])} of {item.name} at {shown(price)}." if hours else f"You did not name {item.name}."
                self.say("guessed" if near else "not_named", f"You wrote {near}. This is {item.name}." if near else missing, key)
                continue
            mine = max(self._fit(said, n) for n in called)
            on_card = {ln["item"].id for ln in self.lines if ln["item"] is not None}
            alike = [n for i, n, own in self.items if i not in on_card and max(self._fit(said, o) for o in own) >= mine and set(words_of(n)) & set(words_of(item.name)) - _BETWEEN]
            if alike:
                self.say("namesake", f"You also have {alike[0]}. This is {item.name}.", key)

    def _other_item(self, item) -> bool:
        return any(names_it(self.said.words, n) for i, _, own in self.items for n in own if i != item.id)

    def _by_the_hour(self, line: dict) -> bool:
        """"Miller 3 hours for the door": the item their last invoices bill,
        and no other one is named."""
        if not any(names.one_of(f.unit) in ("hour", "hr", "h", "minute", "min") for f in self._given(line["qty"] or 0, True)) or self._other_item(line["item"]):
            return False
        from app.models.invoices import InvoiceLine as Ln

        Inv = cards.Invoice
        q = self.db.query(Ln.item_id).join(Inv, Inv.id == Ln.invoice_id).filter(Inv.customer_id == getattr(self.party, "id", None), Ln.item_id.isnot(None), Inv.status.notin_(("void", "draft")))
        return {i for (i,) in q.order_by(Inv.date.desc(), Inv.id.desc()).limit(3)} == {line["item"].id}

    # -- days, numbers, the account

    def dates(self) -> None:
        days = self.said.days
        plain, due = [d for d in days if not d.due], [d for d in days if d.due]
        if (on := self.books.dated(self.step)) is not None:
            fits, alone = self._days_of_this(plain)
            if self.kind == "invoice" and on == self.today:  # "the service call on monday" is on the card
                fits = [d for d in fits if not any(_holds(list(words_of(line["text"])), list(words_of(d.text))) for line in self.lines if line["text"])]
            fine = on == self.today if not fits else alone and any(d.fits(on) for d in fits)
            if not fine:
                wrote = f"You wrote \"{_quote(fits[0].text)}\". Check that {day(on)} is right." if fits else f"Nobody gave {day(on)}. Check the date."
                self.say("not_said", wrote, "body.date")
        if self.piece and any(d.due for d in self.piece.days):
            due = [d for d in self.piece.days if d.due]
        given = self.body.get("due_date")
        if given:
            if not any(d.fits(date.fromisoformat(given)) or self._after(d, on, given) for d in due or plain) and not (date.fromisoformat(given) == on and _ON_RECEIPT.search(self.said.whole)):
                self.say("not_said", f"Nobody gave {day(given)} as the day it is due. Check it.", "body.due_date")
        elif self.kind in ("invoice", "bill") and not due and (said := re.search(r"(?i)\b(?:due|payable)\b(?:\s+[^\s,.;:]+){0,3}", self.piece.text if self.piece else self.said.whole)) and on is not None:
            receipt = _ON_RECEIPT.search(said[0])
            if not (receipt and self._due_day() == on):
                self.say("not_said", f"You wrote \"{_quote(said[0])}\", and this card does not say when it is due.", "body.due_date")
        elif due and self.kind in ("invoice", "bill"):
            self.say("not_said", f"You wrote \"{_quote(due[0].text)}\", and this card does not say when it is due.", "body.due_date")

    def _due_day(self) -> date | None:
        """When it is due by its terms."""
        from app.services.payment_terms import main_days

        on, days = self.books.dated(self.step), main_days(self.body.get("terms") or "Net 30")
        return on + timedelta(days=days) if on is not None and days is not None else None

    def _days_of_this(self, plain: list) -> tuple[list, bool]:
        """(the days that can be this card's, whether they can be no other's).
        One said between two figures is of the entry beside it; one before
        them all, or behind them all, can be of every one."""
        near = [d for d in self.piece.days if not d.due] if self.piece else []
        if near:
            return near, len(near) == 1
        at = [f.a for f in self.said.figures if f.kind in _COUNTS] or [0]
        if self.piece:
            plain = [d for d in plain if not min(at) < d.a < max(at)]
        return plain, len(plain) == 1 or len(self.said.pieces) < 2

    def _after(self, d, on, given: str) -> bool:
        """"Net 15" counts from the entry's own date."""
        m = re.search(r"\d+", d.text)
        return bool(m) and on is not None and re.match(r"(?i)net|due|in|within", d.text) is not None and (date.fromisoformat(given) - on).days == (hence(d.got) if d.how == "hence" else int(m[0]))

    def numbers(self) -> None:
        for key in _NUMBERS:
            value = str(self.body.get(key) or "").strip()
            if value and not self._stands_there(value, key):
                other = self._its_number() if key == "bill_number" else None
                if other and words_of(other) != words_of(value):
                    self.say("not_said", f"You wrote {other}. This card says {_quote(value)}.", f"body.{key}")
                else:
                    self.say("not_said", f"You did not give the number {_quote(value)}. Check it.", f"body.{key}")
        if self.kind == "bill" and not self.body.get("bill_number") and (other := self._its_number()):
            # the check against paying twice goes by it
            self.say("not_said", f"You wrote {other}, and this card has no number.", "body.bill_number")

    def _its_number(self) -> str | None:
        """The number that stands behind "bill" or "invoice"."""
        text = self.piece.text if self.piece else self.said.whole
        for m in re.finditer(r"(?i)\b(?:bill|invoice|inv)\b\s*(?:no\.?|number|nr\.?|#)?\s*[:#]?\s*(?=[\w/-]*\d)([\w/-]*\w)", text):
            at = self.said.whole.find(m[0]) + m.start(1) - m.start()
            if any(f.kind == "number" and f.a <= at < f.b for f in self.said.figures):
                return m[1]
        return None

    def _stands_there(self, value: str, key: str = "") -> bool:
        parts = re.findall(r"[^\W_]+", value.casefold())
        if not parts or not any(c.isdigit() for c in value):
            return False
        where = r"(?<![\w$€£])(?<!\w-)" + r"[\W_]{0,2}".join(map(re.escape, parts)) + r"(?![\w%]|[.,]\d|\s+of\s+\d)"
        taken = [f for f in self.said.figures if f.kind in ("money", "quantity", "percent")] + self.said.days
        if self.piece and not re.search(where, self.piece.text.casefold()):
            return False  # it is another card's
        whole = self.said.whole
        return any(not any(f.a < m.end() and m.start() < f.b for f in taken) and not self._numbers_else(whole[: m.start()], key) for m in re.finditer(where, whole.casefold()))

    @staticmethod
    def _numbers_else(before: str, key: str) -> bool:
        """Whether the number behind these words is one of something else:
        "our account 4477", "check 1002" for the number of an invoice."""
        if not key or key in ("reference", "ref_number"):
            return bool(re.search(r"(?i)\b(?:phone|tel|fax|zip)\.?\s*[:#]?\s*$", before))
        other = {"bill_number": "checks?|chk|cheques?|", "check_number": "invoices?|inv|bills?|", "po_number": "checks?|chk|cheques?|invoices?|inv|bills?|"}[key]
        order = "" if key == "po_number" else r"orders?|p\.?o|"
        return bool(re.search(rf"(?i)(?:\b(?:{other}{order}accounts?|acct|customers?|cust|clients?|members?|phone|tel|fax|zip|ticket|route|room|suite|unit|replac\w+|instead of|not)\b\.?\s*(?:no\.?|numbers?|num\.?|nr\.?)?\s*[:#]?\s*|\d\s+of\s+)$", before))

    def account(self) -> None:
        key = {"expense": "paid_from_account_id", "bill_payment": "pay_from_account_id", "payment": "deposit_to_account_id"}.get(self.kind)
        if key is None or self.body.get(key) is None:
            return
        chosen = self.books.get(cards.Account, self.body[key])
        if chosen is None:
            return
        rows, at, text = names.every(self.db, "bank"), f"body.{key}", self.said.whole
        name, named = self.books.name(chosen), []
        for words in (*([self.piece.words] if self.piece else []), self.said.words):  # beside the amount, else anywhere
            fits = {i: max(self._fit(words, n) for n in own) for i, _, own in rows}
            if named := [i for i, f in fits.items() if f[0]]:
                break
        if (other := _OTHER_WAY.search(self.piece.text if self.piece else text)) and not set(words_of(other[0])) & set(words_of(name)):
            self.say("account_guess", f"You wrote \"{_quote(other[0])}\". This is {'paid from' if self.kind != 'payment' else 'put into'} {name}.", at)
            return
        if chosen.id in named:
            alike = [n for i, n, _ in rows if i != chosen.id and fits[i] >= fits[chosen.id]]
            if alike:
                self.say("account_guess", f"You also have {alike[0]}. This is paid from {name}.", at)
            return
        paid = "paid from" if self.kind != "payment" else "put into"
        if named:
            self.say("account_guess", f"You wrote {next(n for i, n, _ in rows if i == named[0])}. This is {paid} {name}.", at)
            return
        kinds = {a.id: a.bank_kind for a in self.db.scalars(sa.select(cards.Account).where(cards.Account.id.in_([i for i, _, _ in rows])))}
        plastic = [i for i, k in kinds.items() if k == "credit_card"]
        # "Visa" is the card, unless a card in the books is called after another maker
        card = _CARD.search(text) or (None if any(_BRAND.search(n) for i, n, _ in rows if i in plastic) else _BRAND.search(text))
        if _CASH.search(text) and "cash" not in words_of(name) or card and chosen.id not in plastic:
            self.say("account_guess", f"You wrote \"{(_CASH.search(text) or card)[0]}\". This is {paid} {name}.", at)
            return
        if len(rows) == 1 or card and plastic == [chosen.id]:
            return
        if self.kind == "expense" and set(last_accounts(self.db, self.party)) == {chosen.id}:
            return
        self.say("account_guess", f"You did not say {'what paid for this' if self.kind != 'payment' else 'where the money went'}. {name} is a guess.", at)

    # -- a recurring invoice: how often, from when, until when

    def _times(self) -> int | None:
        """How many invoices it makes, where it has an end."""
        try:
            self.first, self.often = date.fromisoformat(self.body["start_date"]), self.body["frequency"]
            last = self.body.get("end_date")
            return len(rhythm.days(self.first, self.often, date.fromisoformat(last))) if last else None
        except (KeyError, TypeError, ValueError):
            self.first = self.often = None
            return None

    def _here(self, found: list) -> list:
        """Those that stand with this card's figure; all of them, when none does."""
        spans = self.piece.spans if self.piece else ()
        return [f for f in found if any(a <= f.a < b for a, b in spans)] or found

    def repeats(self) -> None:
        if self.first is None:
            return
        self.how_often()
        days = {"start": [], "end": [], "due": []}
        for d in self.said.days:
            before = self.said.whole[: d.a]
            role = "end" if _ITS_END.search(before) else "due" if _ITS_DUE.search(before) or re.match(r"(?i)net|due|within", d.text) else "start"
            days[role].append(d)
        self.starts(self._here(self._latest(days["start"])))
        self.ends(self._here(self._latest(days["end"])))
        self.due_in(self._here(days["due"]))
        self.once_only()
        if self.again.but:
            self.say("mixed", f"You wrote \"{_quote(self.again.but[0].text)}\". Every invoice of this is the same, and none is left out.", self._first_key())
        if self.again.alone:
            self.say("mixed", f"You wrote \"{_quote(self.again.alone[0].text)}\". {new_schedule.ASKS}")

    def _latest(self, days: list) -> list:
        """What the answer to the question says counts for more."""
        at = len(self.said.whole) - len(self.said.texts[-1])
        return [d for d in days if d.a >= at] or days

    def how_often(self) -> None:
        said, words = self._here(self.again.often), rhythm.OFTEN.get(self.often, self.often)
        if not said:
            self.say("not_said", f"You did not say how often. {words.capitalize()} is a guess.", "body.frequency")
        elif other := next((f for f in said if f.often != self.often), None):
            self.say("not_said", f"You wrote \"{_quote(other.text)}\". This is {words}. Check that it is right.", "body.frequency")
        elif self.often == "semimonthly" and (two := next((p for p in self._here(self.again.pattern) if len(p.days) == 2), None)):
            one = self.first.day - 15 if self.first.day > 15 else self.first.day
            if sorted(two.days) != [one, one + 15]:
                self.say("not_said", f"You wrote \"{_quote(two.text)}\". This is on day {one} and day {one + 15} of each month.", "body.start_date")

    def _dated(self, d) -> tuple | None:
        """(year or None, month, day) of a day that names its month."""
        if d.how not in ("iso", "us", "dots", "named"):
            return None
        month, on, year = d.got.get("month"), int(d.got["d"]), d.got.get("year")
        month = rhythm._month(month) if month else int(d.got["m"])
        if month > 12:
            month, on = on, month
        return year and int(year) + (2000 if len(year) == 2 else 0), month, on

    def _can_be(self, d) -> list[date]:
        """The days a first invoice "from March 1" or "from Friday" can have."""
        now, dated = self.today, self._dated(d)
        if dated:
            year, month, on = dated
            years = [year] if year else [now.year, now.year + 1]
            found = [x for y in years if (x := _a_date(y, month, on)) and (year or x >= now - timedelta(days=45))]
            return found[:1]
        if d.how == "weekday" and (d.got.get("which") or "").lower() not in ("last", "past"):
            wanted = rhythm._which(d.got["day"])
            first = now + timedelta(days=(wanted - now.weekday()) % 7)
            return [first, first + timedelta(days=7)] if first == now else [first]
        return [x for n in range(-45, 366) if d.fits(x := now + timedelta(days=n))]

    def starts(self, days: list) -> None:
        on, again = self.first, self.again
        patterns = list(self._here(again.pattern))
        # "every month on the 1st": which day it is, and not which month
        patterns += [rhythm.Found(d.a, d.b, d.text, days=(int(d.got["d"]),)) for d in days if d.how == "nth"]
        patterns += [rhythm.Found(d.a, d.b, d.text, days=(rhythm.LAST_DAY,)) for d in days if d.how == "end"]
        named = [d for d in days if d.how not in ("nth", "end")]
        floors = self._here(again.floors)
        if named:
            bases = [x for d in named for x in self._can_be(d)]
        elif floors:
            bases = [f.floor(self.today) for f in floors]
        else:
            bases = [self.today] if patterns or again.now else []
        if patterns:
            right = {rhythm.first_on(patterns, x, self.often) for x in bases}
            if not named and not floors and self.today in right:  # today, or the next one
                right.add(rhythm.first_on(patterns, self.today + timedelta(days=1), self.often))
        else:
            right = set(bases) if named or not floors else set()
        if on in right:
            return
        wrote = next((x.text for x in (*named, *patterns, *floors, *again.now)), None)
        if wrote is None:
            self.say("not_said", f"You did not say from when. Check that the first one is right: {day(on)}.", "body.start_date")
        elif any(p.days == (rhythm.LAST_DAY,) for p in patterns) and on.day < 31 and (on + timedelta(days=1)).day == 1:
            self.say("not_said", f"You wrote \"{_quote(wrote)}\". From {day(on)} on, it is on day {on.day} of each month.", "body.start_date")
        else:
            self.say("not_said", f"You wrote \"{_quote(wrote)}\". Check that the first one is right: {day(on)}.", "body.start_date")

    def ends(self, days: list) -> None:
        runs, last = self._here(self.again.runs), self.body.get("end_date")
        wrote = next((x.text for x in (*runs, *days)), None)
        if not last:
            if wrote or not self.again.no_end and (wrote := next((x.text for x in self._here(self.again.vague_end)), None)):
                self.say("not_said", f"You wrote \"{_quote(wrote)}\", and this card does not say when it ends.", "body.end_date")
            elif self.again.in_all and not self.times:
                self._not_each_time()
            return
        shown_ = f"Check that {day(last)} is right as its end."
        if wrote is None:
            self.say("not_said", f"You did not say when it ends. {shown_}", "body.end_date")
            return
        for run in runs:
            if not run.sure or rhythm.last_by(run, self.first, self.often) != self.times:
                self.say("not_said", f"You wrote \"{_quote(run.text)}\". {shown_}", "body.end_date")
                return
        for d in days:
            if (dated := self._dated(d)) is None:
                fits = d.fits(date.fromisoformat(last))
            else:
                year, month, on = dated
                stop = _a_date(year or self.first.year, month, on)
                if stop and stop < self.first and not year:
                    stop = _a_date(self.first.year + 1, month, on)
                fits = stop is not None and len(rhythm.days(self.first, self.often, stop)) == self.times
            if not fits:
                self.say("not_said", f"You wrote \"{_quote(d.text)}\". {shown_}", "body.end_date")
                return
        # "$3,000 in total for 6 months", and a card that bills $3,000 each time
        whole = self.books.priced(self.step).total
        if self.again.in_all and self.times > 1 and self._not_each_time():
            return
        if self.again.in_all and self.times > 1 and not self._given(whole * self.times) and not any(self._given(v * self.times) for line in self.lines for v in line["money"].values()):
            each = next((v for line in self.lines for v in line["money"].values()), None)
            if self._given(whole) and (whole == each or not each):
                self.say("mixed", f"You wrote \"{_quote(self.again.in_all[0].text)}\". This is {money_text(whole)} each time, and {money_text(whole * self.times)} in all.", self._first_key())

    def _not_each_time(self) -> bool:
        """"$1,500 for the quarter, monthly", and a card that bills $1,500 every month."""
        if (part := next((f for f in self.again.in_all if f.unit), None)) is None or _LONGER.get(self.often, 0) >= _LONGER.get(f"{part.unit}", 0):
            return False
        whole = self.books.priced(self.step).total
        self.say("mixed", f"You wrote \"{_quote(part.text)}\". This is {money_text(whole)} {rhythm.OFTEN.get(self.often, self.often)}.", self._first_key())
        return True

    def once_only(self) -> None:
        """What is billed once stands in every invoice of this."""
        if word := _ONCE.search(self.said.whole):
            self.say("mixed", f"You wrote \"{_quote(word[0])}\". Every invoice of this bills the same.", self._first_key())

    def due_in(self, days: list) -> None:
        """When each invoice is due: by the customer's terms, or as was said."""
        from app.services.payment_terms import main_days

        given = self.body.get("terms") or "Net 30"
        receipt = _ON_RECEIPT.search(self.said.whole)
        if not days and not receipt:
            own = (getattr(self.party, "terms", None) or "").strip() or "Net 30"
            if main_days(given) != main_days(own) or main_days(given) is None and given.strip().casefold() != own.casefold():
                self.say("not_said", f"You did not say when each invoice is due. Check the terms: {_quote(given)}.", "body.terms")
            return
        wrote = receipt[0] if receipt else days[0].text
        wanted = 0 if receipt else hence(days[0].got) if days[0].how == "hence" else None
        if wanted is None or main_days(given) != wanted:
            self.say("not_said", f"You wrote \"{_quote(wrote)}\". Each invoice is due by these terms: {_quote(given)}. Check them.", "body.terms")

    # -- what the customer gets to read

    def read_by_the_customer(self) -> None:
        if not self.bills:
            return
        for line in self.lines:
            text = " ".join(str(line["text"]).split())
            if text and not self._own_words(text, line["item"]):
                self.say("wrote", f"The assistant wrote, and your customer reads: \"{_quote(text)}\"", f"{line['at']}description")
        customer = self.party if isinstance(self.party, cards.Customer) else None
        for key, value in self.body.items():
            if key in cards._PRINTED and value and key not in ("notes", "po_number", *(("terms",) if self.again else ())) and value != getattr(customer, key, None) and not self._own_words(str(value), None):
                self.say("wrote", f"The assistant wrote, and your customer reads: \"{_quote(value)}\"", f"body.{key}")

    def _own_words(self, text: str, item) -> bool:
        """Made of the person's words, in their order, or of the item's own
        description. A way to pay is looked at whoever wrote it."""
        text = _SHORTENED.sub(r"\1", text)
        own = [t for t in (getattr(item, "description", None), getattr(item, "name", None)) if t]
        if any(" ".join(t.split()).casefold() == text.casefold() for t in own):
            return True
        if _PAY_THIS_WAY.search(text):
            return False
        # "3 x Signs" is how PraxeumBooks writes "$700 for three signs" (prepare._priced_in_all)
        if (some := re.fullmatch(r"(\d+(?:\.\d+)?) x (.+)", text)) and self._given(Decimal(some[1]), True):
            return self._own_words(some[2], item)
        if _NOT_FOR_THEM.search(text) or self.name and any(in_full(set(words_of(text)), n) for n in self._called()):
            return False
        # one piece of the words; "3 hours of consulting" may be turned round
        parts = [run for part in re.split(r"[^\w\s'\u2019./-]|\.(?!\d)", text) if (run := [w for w in words_of(part) if w not in _BETWEEN])]
        places = [self._piece_of(run) for run in parts]
        whole = [n for n, run in enumerate(parts) if any(_holds([w for w in words_of(t) if w not in _BETWEEN], run) for t in own)]
        rest = {places[n] for n in range(len(parts)) if n not in whole}
        return None not in rest and len({p for p in rest if p[1]} or rest) < 2

    def _piece_of(self, run: list) -> tuple | None:
        """(which clause of the words holds this run without a break, whether
        it does more than count). Not one that says what it is not for."""
        n = 0
        for t in (_SHORTENED.sub(r"\1", t) for t in self.typed):
            for clause in re.split(r"[,;:\n()!?\"]|\.(?=\s|$)|(?:(?<=\s)|^)(?:and|plus)(?=\s+(?:[$\u20ac\u00a3]?\d|an?\s))", t):
                n += 1
                words = [w for w in words_of(clause) if w not in _BETWEEN]
                for at in range(len(words) - len(run) + 1):
                    if _holds(words[at : at + len(run)], run) and not (at and words[at - 1] in ("not", "without", "no", "except", "never", "don't", "dont")):
                        return n, not all(w.isdigit() for w in run)
        return None

    def emailed(self) -> None:
        for step in self.books.steps:
            if self.books.kind(step) != "invoice_email":
                continue
            if not _SEND.search(self.said.whole) and not (self.short and self.short[0] in _YES and _SEND.search(self.question)):
                self.found.append(_check(step, "not_said", "You did not ask to email it.", "body.recipient"))
            for key in ("subject", "message", "bcc"):
                if (step["body"] or {}).get(key):
                    self.found.append(_check(step, "wrote", f"The assistant wrote, and your customer reads: \"{_quote(step['body'][key])}\"", f"body.{key}"))


def _a_date(year: int, month: int, on: int) -> date | None:
    try:
        return date(year, month, on)
    except ValueError:
        return None


def name_of_list(body: dict) -> str | None:
    return next((k for k in ("lines", "allocations") if isinstance(body.get(k), list) and body[k]), None)


def _holds(source: list, run: list) -> bool:
    def same(a, b):
        return a == b or a == b + "s" or b == a + "s"

    return any(all(map(same, source[n : n + len(run)], run)) for n in range(len(source) - len(run) + 1))


def last_accounts(db, party) -> list[int]:
    """What paid for the last three expenses at this vendor, or payee."""
    from app.edition import paper
    from app.models.transactions import Transaction
    from app.services.voids import voided_transaction_ids

    if getattr(party, "id", None):
        return paper._sources(db, party.id, 3) or [a for (a,) in db.query(cards.BillPayment.pay_from_account_id).filter(cards.BillPayment.vendor_id == party.id, cards.BillPayment.pay_from_account_id.isnot(None), cards.BillPayment.is_voided.isnot(True)).order_by(cards.BillPayment.date.desc(), cards.BillPayment.id.desc()).limit(3)]
    if not isinstance(party, str) or not party.strip():
        return []
    q = db.query(Transaction).filter(Transaction.source_type == "expense", Transaction.source_id.is_(None), sa.func.lower(Transaction.description) == f"expense: {party}".lower())
    rows = q.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(9).all()
    void = voided_transaction_ids(db, [t.id for t in rows])
    paid = [next((ln.account_id for ln in t.lines if ln.credit > 0 and ln.account.bank_kind), None) for t in rows if t.id not in void]
    return [a for a in paid if a is not None][:3]
