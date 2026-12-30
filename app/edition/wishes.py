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
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa
from fastapi import HTTPException

from app import database
from app.edition import cards, names, new_schedule, rhythm, store
from app.edition.cards import day, money_text
from app.edition.names import in_full, names_it, nearly, said_words, telling, words_of
from app.edition.said import Said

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
    r"|not (?:before|until|till)|hold off|wait(?: until| till)?|(?:if|once|when|after) (?:the|it|he|she|they|we|you|i)"
    r"|forget (?:it|that|this|about)|ignore|never ?mind|scratch that|not ours|by mistake"
    r"|correct|fix|edit|instead of|wrong|(?:do not|don['\u2019]?t|never) (?:enter|invoice|bill|pay|record|add|charge|book|make|prepare|send|count)|already (?:entered|paid|invoiced|billed|sent))\b",
    re.I,
)
_A_QUESTION = re.compile(r"\s*(?:how|what|when|who|whom|whose|why|which|where|did|does|do|is|are|was|were|has|have|should|(?:(?:please|can you|could you|would you)\s+)?(?:check|tell|show|look|find|list|search|compare|explain|remind))\b", re.I)
# where a day stands among the words about a recurring invoice
_ITS_END = re.compile(r"(?:\b(?:until|till|through|thru|to|ending|ends?|stop(?:s|ping)?|last one|last invoice)(?:\s+on)?(?:\s+the)?|[-\u2013\u2014])\s*$", re.I)
_ITS_DUE = re.compile(r"\b(?:due|payable|pay(?:ment)?)(?:\s+(?:by|on|within|in))?(?:\s+the)?\s*$", re.I)
_ON_RECEIPT = re.compile(r"\b(?:due|payable|pay(?:ment)?)\s+(?:up)?on\s+receipt\b|\bdue\s+(?:immediately|at once|right away)\b", re.I)
# {kind: words that speak of another one, and what this one is}
_ANOTHER_KIND = {
    "invoice": (re.compile(r"\b(?:paid|pays|payment|received|deposit(?:ed)?|sent us|gave us|bought|spent|purchased?)\b", re.I), "This is an invoice, which asks for money that is still owed to you."),
    "schedule": (re.compile(r"\b(?:paid|pays|payment|received|deposit(?:ed)?|sent us|gave us|bought|spent|purchased?)\b", re.I), "This makes invoices, which ask for money that is still owed to you."),
    "expense": (re.compile(r"\b(?:unpaid|not (?:yet )?paid|(?:still )?to (?:be )?pa(?:y|id)|owe[sd]?|received|income|sold|earned|deposit(?:ed)?|due|(?:gave|paid|pays|sent) (?:us|me))\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is money you spent already."),
    "payment": (re.compile(r"\b(?:we|i|we've|i've)\s+(?:have\s+|just\s+)?paid\b|\b(?:spent|bought|purchased?)\b|^\s*(?:please\s+)?(?:invoice|charge|pay)\b", re.I), "This is money a customer paid you."),
    "bill_payment": (re.compile(r"\b(?:paid|pays?|gave|sent)\s+(?:us|me)\b|\b(?:received|earned|sold|income)\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is money you paid out."),
    "bill": (re.compile(r"(?<!un)(?<!not )(?<!yet )(?<!be )\b(?:paid|bought|spent|received|income|sold|earned|deposit(?:ed)?)\b|^\s*(?:please\s+)?(?:invoice|charge)\b", re.I), "This is a bill you still owe."),
}
_NOT_SURE = re.compile(r"\b(?:about|around|roughly|approximately|approx|maybe|perhaps|probably|not sure|i think|i guess|or so|more or less|ish|something like|twice|double|half of|split)\b|~", re.I)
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
_PAY_THIS_WAY = re.compile(r"(?i)\b(?:iban|swift|bic|routing|aba|wire|bank|account|zelle|paypal|venmo|cash ?app|pay to|send (?:the )?(?:money|payment))\b|https?:|www\.|@|\d[\d -]{6,}\d")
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


class Wish:
    """One request, while it is being worked on. Its row is written with the
    first card or question, and by nothing else."""

    def __init__(self, by: str, words: str, ref: str | None = None):
        self.by, self.ref, self.known, self.asked = by, None, {}, 0
        self.words = [words]
        if ref is not None:
            self.ref = go_on(ref, by, words)
            row = _row(ref)
            self.words, self.known, self.asked = json.loads(row.words), json.loads(row.known or "{}"), row.asked
        self.made: list[str] = []  # the refs of the cards of this talk
        self.single = 0  # those made by a call of their own
        self.question: dict | None = None  # {question, choices}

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

    def ask(self, question: str, choices: list) -> None:
        self.start()
        self.question = {"question": question, "choices": choices}
        self.asked += 1
        with store.write() as c:
            c.execute(sa.update(W).where(W.c.ref == self.ref).values(asked=self.asked))

    def keep(self) -> None:
        """The numbers that were looked up, for the answer to the question."""
        if self.ref is not None:
            with store.write() as c:
                c.execute(sa.update(W).where(W.c.ref == self.ref).values(known=json.dumps(dict(list(self.known.items())[:3000]))))

    def looked_up(self, tool: str, answer) -> None:
        for value, where in numbers_in(tool, answer):
            self.known.setdefault(value, where)

    def checks(self, steps: list, document: str | None = None, guessed: dict | None = None) -> list:
        found = compare(steps, self.words, self.known, paper=bool(document), guessed=guessed)
        return found + self._twice(steps, found)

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
        said = Said(self.words)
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


def _plain(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _quote(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= 80 else f"{text[:80].rstrip()}…"


def mixed_text(amount: str, party: str) -> str:
    return f"You gave several amounts. Check that {amount} belongs to {party}."


def compare(steps: list, words, known: dict, *, paper: bool = False, guessed: dict | None = None, today: date | None = None) -> list:
    """[check], every one a "look". `known`: {number: where it was looked up}.
    `paper`: it was made from one, and paper.compare holds the amounts, the
    dates, the number, the account and the vendor against that. `guessed`:
    {field: what the model wrote} where names.find had to guess."""
    db = database.SessionLocal()
    try:
        return _Compare(db, steps, [words] if isinstance(words, str) else list(words), known or {}, paper, guessed or {}, today).all()
    finally:
        db.close()


class _Compare:
    def __init__(self, db, steps, words, known, paper, guessed, today):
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
        self.said = Said(self.again.text.split("\n") if self.again else words, called, home_currency(db), self.today, who)
        self.typed = [str(w or "") for w in words]
        self.times = self._times()
        self.lines = self._lines()
        self.piece = None  # where the words speak of this card, when they speak of more

    def say(self, code, text, key=None, **more):
        self.found.append(_check(self.step, code, text, key, **more))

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
        return [f for f in self.said.figures if f.kind in kinds and value in f.values and not f.foreign]

    def amounts(self) -> None:
        whole = _number(self.body.get("amount"))
        for line in self.lines:
            line["given"] = []
            for key, value in line["money"].items():
                if "allocations" in key and (value == whole or value == self._owed(key)):
                    continue  # the whole of it, which was looked at, or all that is owed there
                if self.times and not self._given(value) and (given := self._given(value * self.times)):
                    line["given"].append((value * self.times, False))  # "$6,000 over 12 months"
                    line["figure"] = given[0]
                elif given := self._given(value):
                    line["given"].append((value, False))
                    line["figure"] = f = next((f for f in given if f.marked), given[0])
                    if len(f.values) > 1 or f.each and not self.bills:  # "1.200", and "$9 each"
                        self.say("not_said", f"You wrote \"{_quote(self._around(f, 1))}\". Check that {shown(value)} is right.", key)
                elif not self._its_price(line, key, value):
                    self.say("not_said" if _canon(value) not in self.known else "from_books", self._whose(value), key)
            qty = line["qty"]
            if qty is None or self._given(qty, True):
                line["given"] += [] if qty is None else [(qty, True)]
            elif qty == 1 and self._one(line):
                pass
            else:
                text = "You did not say how many. 1 is a guess." if qty == 1 else f"You did not say {_plain(qty)}. Check how many it is."
                self.say("not_said", text, f"{line['at']}quantity")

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
            if self._stands_there(number):
                continue
            model, status = type(doc), type(doc.status)
            mine = model.vendor_id == doc.vendor_id if self.kind == "bill_payment" else model.customer_id == doc.customer_id
            if self.db.query(model.id).filter(mine, model.balance_due > 0, model.id != doc.id, model.status.notin_((status("void"), status("draft")))).first():
                self.say("not_said", f"You did not say which {'bill' if self.kind == 'bill_payment' else 'invoice'}. Check that it pays {_quote(self.books.name(doc))}.", key)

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
            self.say("mixed", f"You wrote \"{_quote(word[0])}\". {found[1]} Check that it is what you want.", self._first_key())
        elif word := _NOT_SURE.search(text):
            self.say("not_said", f"You wrote \"{word[0]}\". Check the amount.", self._first_key())

    def _first_key(self) -> str:
        return next((k for line in self.lines for k in line["money"]), "body.amount")

    # -- figures in the right place

    def _used(self) -> tuple:
        """(the amounts the card has, with those code works out from them; its quantities)."""
        money, many = {self.books.priced(self.step).total}, set()
        for line in self.lines:
            money |= set(line["money"].values())
            if (qty := line["qty"]) is not None:
                many.add(qty)
                money |= {(qty * v).quantize(Decimal("0.01")) for k, v in line["money"].items() if k.endswith("rate")}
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
            if f.kind not in _COUNTS or f.values & has and not f.foreign:
                continue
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
            key = next((k for k, v in line["money"].items() if (v, False) in line["given"]), None) or next(iter(line["money"]), "body.amount")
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
        # what the line is for, when the words say it anywhere, they say it here
        if not own and self._line_is_in(line, self.said.words):
            return False
        return not (len(lines) > 1 and not own and any(self._line_is_in(o, piece.words) for o in lines if o is not line))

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
        if record_id is not None and alike:
            other = alike[0][0]
            text = f"You have more than one {name}. Check which one this is for." if words_of(other) == words_of(name) else f"You also have {other}. This is for {name}."
            self.found.append(_check(step, "namesake", text, key))
        elif record_id is not None and (longer := self._longer_name(words, called)):
            self.found.append(_check(step, "guessed", f"You wrote {_quote(longer)}. This is for {name}.", key))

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
        for n, (token, a, b) in enumerate(tokens):
            if not said_words(token) & tell:
                continue
            before = tokens[n - 1] if n and re.fullmatch(r"[ -]", text[tokens[n - 1][2] : a]) else None
            if before and strange(before[0]):
                begins = not text[: before[1]].rstrip(" ") or text[: before[1]].rstrip(" ")[-1] in ".\n:!?"
                if before[0][0].isupper() if begins or token[0].isupper() else True:
                    return f"{before[0]} {token}"
            after = tokens[n + 1] if n + 1 < len(tokens) and text[b : tokens[n + 1][1]] == " " else None
            if after and token[0].isupper() and after[0][0].isupper() and strange(after[0]):
                return f"{token} {after[0]}"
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
                self.say("guessed" if near else "not_named", f"You wrote {near}. This is {item.name}." if near else f"You did not name {item.name}.", key)
                continue
            mine = max(self._fit(said, n) for n in called)
            on_card = {ln["item"].id for ln in self.lines if ln["item"] is not None}
            alike = [n for i, n, own in self.items if i not in on_card and max(self._fit(said, o) for o in own) >= mine and set(words_of(n)) & set(words_of(item.name)) - _BETWEEN]
            if alike:
                self.say("namesake", f"You also have {alike[0]}. This is {item.name}.", key)

    # -- days, numbers, the account

    def dates(self) -> None:
        days = self.said.days
        plain, due = [d for d in days if not d.due], [d for d in days if d.due]
        if (on := self.books.dated(self.step)) is not None:
            fits, alone = self._days_of_this(plain)
            fine = on == self.today if not fits else alone and any(d.fits(on) for d in fits)
            if not fine:
                wrote = f"You wrote \"{_quote(fits[0].text)}\". Check that {day(on)} is right." if fits else f"Nobody gave {day(on)}. Check the date."
                self.say("not_said", wrote, "body.date")
        if self.piece and any(d.due for d in self.piece.days):
            due = [d for d in self.piece.days if d.due]
        given = self.body.get("due_date")
        if given:
            if not any(d.fits(date.fromisoformat(given)) or self._after(d, on, given) for d in due or plain):
                self.say("not_said", f"Nobody gave {day(given)} as the day it is due. Check it.", "body.due_date")
        elif due and self.kind in ("invoice", "bill"):
            self.say("not_said", f"You wrote \"{_quote(due[0].text)}\", and this card does not say when it is due.", "body.due_date")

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
        return bool(m) and on is not None and re.match(r"(?i)net|due|in|within", d.text) is not None and (date.fromisoformat(given) - on).days == int(m[0])

    def numbers(self) -> None:
        for key in ("bill_number", "ref_number", "reference", "check_number", "po_number"):
            value = str(self.body.get(key) or "").strip()
            if value and not self._stands_there(value):
                self.say("not_said", f"You did not give the number {_quote(value)}. Check it.", f"body.{key}")

    def _stands_there(self, value: str) -> bool:
        parts = re.findall(r"[^\W_]+", value.casefold())
        if not parts or not any(c.isdigit() for c in value):
            return False
        where = r"(?<![\w$€£])" + r"[\W_]{0,2}".join(map(re.escape, parts)) + r"(?![\w%]|[.,]\d)"
        taken = [f for f in self.said.figures if f.kind in ("money", "quantity", "percent")] + self.said.days
        if self.piece and not re.search(where, self.piece.text.casefold()):
            return False  # it is another card's
        return any(not any(f.a < m.end() and m.start() < f.b for f in taken) for m in re.finditer(where, self.said.whole.casefold()))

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
            if wrote:
                self.say("not_said", f"You wrote \"{_quote(wrote)}\", and this card does not say when it ends.", "body.end_date")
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
        if self.again.in_all and self.times > 1 and not self._given(whole * self.times) and not any(self._given(v * self.times) for line in self.lines for v in line["money"].values()):
            each = next((v for line in self.lines for v in line["money"].values()), None)
            if self._given(whole) and (whole == each or not each):
                self.say("mixed", f"You wrote \"{_quote(self.again.in_all[0].text)}\". This is {money_text(whole)} each time, and {money_text(whole * self.times)} in all.", self._first_key())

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
        wanted = 0 if receipt else int(days[0].got["n"]) if days[0].how == "hence" else None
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
        own = [t for t in (getattr(item, "description", None), getattr(item, "name", None)) if t]
        if any(" ".join(t.split()).casefold() == text.casefold() for t in own):
            return True
        if _PAY_THIS_WAY.search(text):
            return False
        run, runs = [], []
        for part in re.split(r"[^\w\s'\u2019.]|\.(?!\d)", text):
            for w in words_of(part):
                if w in _BETWEEN:
                    runs.append(run)
                    run = []
                else:
                    run.append(w)
            runs.append(run)
            run = []
        sources = [list(words_of(t)) for t in (*self.typed, *own)]
        return all(any(_holds(s, r) for s in sources) for r in runs if r)

    def emailed(self) -> None:
        for step in self.books.steps:
            if self.books.kind(step) != "invoice_email":
                continue
            if not _SEND.search(self.said.whole):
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
        return paper._sources(db, party.id, 3)
    if not isinstance(party, str) or not party.strip():
        return []
    q = db.query(Transaction).filter(Transaction.source_type == "expense", Transaction.source_id.is_(None), sa.func.lower(Transaction.description) == f"expense: {party}".lower())
    rows = q.order_by(Transaction.date.desc(), Transaction.id.desc()).limit(9).all()
    void = voided_transaction_ids(db, [t.id for t in rows])
    paid = [next((ln.account_id for ln in t.lines if ln.credit > 0 and ln.account.bank_kind), None) for t in rows if t.id not in void]
    return [a for a in paid if a is not None][:3]
