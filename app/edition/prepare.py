"""What the assistant behind the question box may prepare: cards in the Inbox,
and nothing else.

Each tool is flat and takes names in place of ids, and one call makes one
card. Code finds the vendor, the category and the account in the books, the
gate checks the entry (gatekeeper.take), and wishes.compare holds it against
the person's own words. Nothing here writes to the books or sends anything:
that is the person's yes.

There is on purpose no tool that takes a recipient, a message to send or the
figure of a total, and none for payroll, bank details, tax numbers, users,
settings, voids, journal entries or a new account. The one for a recurring
invoice makes one that asks each time, and has no argument for another. An
argument no tool has is refused, so that a model hears of it instead of
believing that it counted.
"""

import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import partial

import anyio

from app import database
from app.edition import ask_tools, cards, gatekeeper, masking, names, new_schedule, paper, policy, proposals, rhythm, schedules, wishes
from app.edition.ask_tools import BadRequest
from app.edition.gatekeeper import _TURNS_TEXT
from app.models.bills import Bill, BillStatus
from app.models.contacts import Customer, Vendor
from app.models.invoices import Invoice, InvoiceStatus
from app.models.items import Item

log = logging.getLogger("praxeumbooks.edition")

SINGLE = 10  # cards by calls for one card each, in one talk
IN_ALL = 25  # cards of one request
CHANGED = 25  # waiting cards changed by one call
LINES = 30
QUESTION, CHOICE, CHOICES = 200, 80, 4
KEPT_FOR = ("expense", "bill", "vendor_credit")
ENOUGH = "That is enough for one request. Tell the person to go through these cards first."


def _said(kind: str, text: str, **more) -> dict:
    return {"type": kind, "description": text, **more}


_DATE = "YYYY-MM-DD. Left out: today."
_PAPER = _said("string", "The code of the paper it is from (waiting_in_inbox).")
_CATEGORY = _said("string", "The name of the category (expense account). Leave it out unless the person said it: PraxeumBooks takes the usual one.")

_ITEM = {
    "item": _said("string", "The item's name (items_and_prices), if there is one."),
    "description": _said("string", "What the customer reads, in the person's own words."),
    "quantity": _said("number", "How many."),
    "rate": _said("number", "The price of one. Left out: the item's price."),
    "price_for_all": _said("number", "In place of rate, when the person gave one price for the whole quantity ($400 for 3 hours: 400)."),
}
_TAX = _said("string", "none, or included (the person's amounts have the tax in them). Only when the person said so. Left out: PraxeumBooks adds the usual sales tax.")
# as the model writes them: what the books call them
HOW_OFTEN = {"every week": "weekly", "twice a month": "semimonthly", "every month": "monthly", "every 3 months": "quarterly", "every year": "yearly"}

# name: (description, arguments, which are needed). The run is _<name> below.
TOOLS = {
    "propose_expense": ("Prepare one expense that is paid already (cash, card or bank). One call for each purchase.", {
        "payee": _said("string", "Who was paid, as the person wrote it."),
        "amount": _said("number", "What was paid, as the person gave it."),
        "date": _said("string", _DATE),
        "category": _CATEGORY,
        "paid_from": _said("string", "The bank account or card that paid. Leave it out unless the person said it."),
        "reference": _said("string", "A check or receipt number the person gave."),
        "memo": _said("string", "A short note, if the person gave one."),
        "paper": _PAPER,
        "new_vendor": _said("boolean", "true: add the payee to the vendors."),
    }, ["payee", "amount"]),
    "propose_bill": ("Prepare one vendor's bill that is still to be paid.", {
        "vendor": _said("string", "Who sent it, as the person wrote it."),
        "amount": _said("number", "What the vendor charges in all."),
        "date": _said("string", "The bill's own date, YYYY-MM-DD."),
        "due_date": _said("string", "YYYY-MM-DD, if the person gave one."),
        "bill_number": _said("string", "The vendor's number, if the person gave it. Never make one up."),
        "category": _CATEGORY,
        "description": _said("string", "What it is for, if the person said it."),
        "paper": _PAPER,
        "new_vendor": _said("boolean", "true: add the vendor, who is not in the books yet."),
    }, ["vendor", "amount", "date"]),
    "propose_invoice": ("Prepare one invoice to a customer. Totals and sales tax are worked out by PraxeumBooks.", {
        "customer": _said("string", "Whom it is for, as the person wrote it."),
        "date": _said("string", _DATE),
        "due_date": _said("string", "YYYY-MM-DD, if the person gave one. Left out: the customer's terms."),
        "lines": {"type": "array", "description": "What is sold, one line each.", "items": {"type": "object", "properties": _ITEM, "required": ["description", "quantity"]}},
        "tax": _TAX,
        "email": _said("boolean", "true only when the person asked to send it: it then goes to the customer's address with the company's own text, once the person says yes."),
        "new_customer": _said("boolean", "true: add the customer, who is not in the books yet."),
    }, ["customer", "lines"]),
    "propose_schedule": (
        "Set up a new recurring invoice: the same invoice to a customer again and again (every month, weekly, from now on, for 6 months). "
        "It asks the person each time an invoice is due and never sends one without asking: if they want that, say that they can change it under Recurring Invoices. "
        "One call for each customer. It changes and stops none that is there.", {
        "customer": _said("string", "Whom it is for, as the person wrote it."),
        "how_often": _said("string", f"One of: {', '.join(HOW_OFTEN)}. There is nothing else: for every 2 weeks, every 2 months and the like, ask the person which of these they want."),
        "first_date": _said("string", "The day of the first invoice, YYYY-MM-DD. Leave it out if the person did not say from when."),
        "last_date": _said("string", "YYYY-MM-DD, if the person said until when."),
        "times": _said("number", "How many invoices in all, if the person said so (for 6 months, every month: 6)."),
        "lines": {"type": "array", "description": "What each invoice bills, one line each. Leave the description out if the person did not say what it is for.", "items": {"type": "object", "properties": _ITEM, "required": []}},
        "amount_for_all": _said("number", "Only when the person gave one amount for all invoices together: that amount. Then give one line without a rate, and times or last_date. PraxeumBooks divides it."),
        "tax": _TAX,
        "due_in_days": _said("number", "In how many days each invoice is due, if the person said so; 0: on receipt."),
        "new_customer": _said("boolean", "true: add the customer, who is not in the books yet."),
    }, ["customer", "how_often", "lines"]),
    "propose_payment_received": ("Record money a customer paid: it is in the person's hands already. No money moves.", {
        "customer": _said("string", "Who paid, as the person wrote it."),
        "amount": _said("number", "What was paid, as the person gave it."),
        "date": _said("string", _DATE),
        "invoices": {"type": "array", "description": "The numbers of the invoices it pays, if the person named them.", "items": {"type": "string"}},
        "account": _said("string", "The account it went into. Leave it out unless the person said it."),
        "check_number": _said("string", "The customer's check number, if the person gave it."),
    }, ["customer", "amount"]),
    "propose_bill_payment": ("Record that the person paid a vendor's bill that is in the books. No money moves. Money spent without a bill is propose_expense.", {
        "vendor": _said("string", "Who was paid, as the person wrote it."),
        "amount": _said("number", "What was paid, as the person gave it."),
        "date": _said("string", _DATE),
        "bills": {"type": "array", "description": "The vendor's numbers of the bills it pays, if the person named them.", "items": {"type": "string"}},
        "account": _said("string", "The account that paid. Leave it out unless the person said it."),
        "check_number": _said("string", "The check's number, if the person gave it."),
    }, ["vendor", "amount"]),
    "prepare_recurring_invoices": ("Prepare the invoices of the recurring schedules that are due.", {
        "through": _said("string", f"The last day (YYYY-MM-DD), at most {ask_tools.AHEAD} days ahead. Left out: today."),
    }, []),
    "change_waiting_cards": ("Change the category, class or job of cards that wait in the Inbox. Their codes are in waiting_in_inbox.", {
        "cards": {"type": "array", "description": "The codes of the cards.", "items": {"type": "string"}},
        "category": _said("string", "The new category's name."),
        "class": _said("string", "The new class's name."),
        "job": _said("string", "The new job's name."),
    }, ["cards"]),
    "ask_the_person": ("Ask the person one short question, when a name or an amount is missing or could mean several. This ends your turn: prepare first what is clear.", {
        "question": _said("string", "The question, in one sentence."),
        "choices": {"type": "array", "description": f"The answers to choose from, at most {CHOICES}, if they are known.", "items": {"type": "string"}},
    }, ["question"]),
}  # fmt: skip
PAYMENTS = {"propose_payment_received", "propose_bill_payment"}
FOR_ONE = {"propose_expense", "propose_bill", "propose_invoice", "propose_schedule", *PAYMENTS}  # one call, one card
# What an AI on the person's own computer is given: a small model gets lost in more
LOCAL = frozenset({*FOR_ONE - PAYMENTS - {"propose_schedule"}, "prepare_recurring_invoices", "change_waiting_cards", "ask_the_person"})


def offered(may: bool, local: bool = False, ask: bool = True) -> dict:
    """The tools as call_with_tools takes them. `ask`: whether a question may
    still be asked back."""
    if not may:
        return {}
    return {
        name: {"name": name, "description": words, "parameters": {"type": "object", "properties": takes, "required": needs}}
        for name, (words, takes, needs) in TOOLS.items()
        if (ask or name != "ask_the_person") and (not local or name in LOCAL)
    }


def run(name: str, args: dict, who: dict, wish) -> dict:
    """The answer for the model. It never raises: what is wrong is said, and
    the model can then ask rightly. `wish`: wishes.Wish."""
    try:
        if not who.get("may"):
            raise BadRequest(who.get("why_not") or "Nothing can be prepared here.")
        if name == "ask_the_person" and wish.asked:
            raise BadRequest("You asked once already. Prepare what is clear, and say in your answer what is still missing.")
        if name in FOR_ONE and wish.single >= SINGLE or name != "ask_the_person" and wish.there() >= IN_ALL:
            raise BadRequest(ENOUGH)
        given = check(TOOLS[name][1], TOOLS[name][2], args)
        told = RUN[name](given, who, wish)
    except (BadRequest, cards.BadField) as exc:
        told = {"error": str(exc)}
    except proposals.Refused as exc:
        told = {"error": str(exc)}
    except Exception as exc:
        log.warning("The assistant's tool %s failed (%s)", name, type(exc).__name__, exc_info=True)
        told = {"error": "This could not be prepared. Tell the person, and do not try it again."}
    if name != "ask_the_person":
        whom = next((args[k] for k in ("customer", "payee", "vendor") if isinstance(args.get(k), str)), "")
        wish.tried.append((whom, "error" not in told))
    return masking.hide(json.loads(json.dumps(told, default=str)))


# -- what a call may hold ------------------------------------------------------


def check(takes: dict, needs: list, given: dict, where: str = "") -> dict:
    """The arguments, or BadRequest in words for the model."""
    out = {}
    for key, value in given.items():
        if key not in takes:
            raise BadRequest(f"There is no argument {str(key)[:60]}{where}. This takes: {', '.join(takes)}.")
        if value is None or value == "" or value == []:
            continue  # some models send every argument, filled in or not
        out[key] = _one(key, takes[key], value)
    for key in needs:
        if key not in out:
            raise BadRequest(f"{key} is needed{where}. If the person did not give it, ask them.")
    return out


_LONGEST = {"memo": 300, "description": 300, "question": QUESTION, "reference": 60, "bill_number": 60, "check_number": 60, "invoices": 60, "bills": 60}


def _one(key: str, takes: dict, value):
    kind = takes["type"]
    if kind == "array":
        if isinstance(value, str) and value.lstrip()[:1] == "[":  # a list some models write as a text
            try:
                value = json.loads(value)
            except (ValueError, RecursionError):
                pass
        if not isinstance(value, list) or len(value) > LINES:
            raise BadRequest(f"{key} is a list of at most {LINES}.")
        if takes["items"]["type"] == "string":
            return [_text(key, v) for v in value]
        if not all(isinstance(v, dict) for v in value):
            raise BadRequest(f"{key} is a list of objects with {', '.join(takes['items']['properties'])}.")
        return [check(takes["items"]["properties"], takes["items"]["required"], v, f" in {key} {n}") for n, v in enumerate(value, 1)]
    if kind == "boolean":
        said = str(value).strip().lower()
        if said not in ("true", "false", "yes", "no"):
            raise BadRequest(f"{key} is true or false.")
        return said in ("true", "yes")
    if kind == "number":
        return _number(key, value) if key not in ("times", "due_in_days") else _whole(key, value)
    text = _text(key, value)
    return ask_tools._day(text, key).isoformat() if key == "date" or key.endswith("_date") or key == "through" else text


def _text(key: str, value) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and key in ("bill_number", "reference", "cards", "check_number", "invoices", "bills"):
        value = str(value)
    if not isinstance(value, str):
        raise BadRequest(f"{key} is a text.")
    text, most = " ".join(value.split()), _LONGEST.get(key, 200)
    try:
        text.encode("utf-8")
        fine = not re.search(r"[\x00-\x1f\x7f]", text) and not _TURNS_TEXT.search(text)
    except UnicodeEncodeError:
        fine = False
    if not text or not fine:
        raise BadRequest(f"{key} is no text that can be read. Write it in plain characters.")
    if len(text) > most:
        raise BadRequest(f"{key} is too long: at most {most} characters.")
    return text


def _whole(key: str, value) -> int:
    """How many: 0 is a number of days, and no number of invoices."""
    plain = str(value).strip()
    if isinstance(value, bool) or not re.fullmatch(r"\d{1,3}(\.0+)?", plain) or key == "times" and not int(float(plain)):
        raise BadRequest(f"{key} is a whole number, such as {'6' if key == 'times' else '15'}.")
    return int(float(plain))


def _number(key: str, value) -> Decimal:
    wrong = f"{key} is a number above 0, such as 42.50."
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise BadRequest(wrong)
    plain = str(value).strip().removeprefix("$").strip()
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", plain):
        plain = plain.replace(",", "")
    try:
        number = Decimal(plain)
    except InvalidOperation:
        raise BadRequest(wrong) from None
    places = 2 if key.startswith(("amount", "price")) else 4
    if not number.is_finite() or number <= 0 or number >= Decimal(10) ** 12:
        raise BadRequest(wrong)
    if number != number.quantize(Decimal(1).scaleb(-places)):
        raise BadRequest(f"{key} has at most {places} places after the point.")
    return number


# -- names into records --------------------------------------------------------


def _party(db, kind: str, text: str, new: bool) -> names.Found:
    found = names.find(db, kind, text)
    if new and found.how in ("guess", "none"):
        return names.Found(None, text, "new")
    if found.how == "several":
        raise BadRequest(f"Several {kind}s could be meant: {', '.join(found.others)}. Ask the person which one, unless their words say it.")
    if found.how == "none" and kind == "customer":
        raise BadRequest(f"There is no customer called {text}. If the person wants a new one, send new_customer true, or ask them.")
    return found


def _named(db, kind: str, text: str, what: str) -> names.Found:
    found = names.find(db, kind, text)
    if found.how == "several":
        raise BadRequest(f"Several could be meant by {what} {text}: {', '.join(found.others)}. Ask the person which one.")
    if found.id is None:
        there = [n for _, n, _ in names.every(db, "spending" if kind == "account" else kind)][:40]
        raise BadRequest(f"There is no {what} called {text}. There are: {', '.join(there) or 'none'}.")
    return found


def _category(db, given: str | None, vendor, payee: str, amount: Decimal) -> int:
    if given:
        return _named(db, "account", given, "category").id
    if account := paper.category(db, vendor, payee, amount):
        return account
    there = [n for _, n, _ in names.every(db, "spending")][:40]
    raise BadRequest(
        f"No category is known for {payee}: there is no earlier entry and no rule. Ask the person, or choose one and send it as category; "
        f"the card then says that you chose it. There are: {', '.join(there)}."
    )


def _paid_from(db, given: str | None, party) -> int:
    """What the person said; else what paid here before; else the only
    account there is; else the usual one, and the card says it is a guess."""
    from app.edition import wishes

    if given:
        return _named(db, "bank", given, "bank account or card").id
    before = wishes.last_accounts(db, party)
    if before:
        return max(before, key=before.count)
    banks = [i for i, _, _ in names.every(db, "bank")]
    if len(banks) == 1:
        return banks[0]
    usual = [i for i in paper._sources(db, None, 20) if i in banks]
    if usual:
        return max(usual, key=usual.count)
    raise BadRequest(f"Which account paid is not known. Ask the person. There are: {', '.join(n for _, n, _ in names.every(db, 'bank')) or 'none'}.")


def _step(path: str, body: dict | None) -> dict:
    return {"path": path, "body": None if body is None else {k: v for k, v in body.items() if v is not None}}


def _guess(steps: list, found: names.Found, typed: str, key: str) -> dict:
    return {f"{len(steps)}.body.{key}": typed} if found.how == "guess" else {}


# -- the tools -----------------------------------------------------------------


def _propose_expense(given: dict, who: dict, wish) -> dict:
    with database.SessionLocal() as db:
        found = _party(db, "vendor", given["payee"], given.get("new_vendor", False))
        vendor = db.get(Vendor, found.id) if found.id else None
        name, steps, body = vendor.name if vendor else given["payee"], [], {"date": given.get("date") or date.today().isoformat()}
        if vendor:
            body["vendor_id"] = vendor.id
        elif found.how == "new":
            steps.append(_step("/api/vendors", {"name": name}))
            body["vendor_id"] = "$1.id"
        else:
            body["payee"] = name
        steps.append(_step("/api/expenses", body | {
            "amount": f"{given['amount']:.2f}",
            "expense_account_id": _category(db, given.get("category"), vendor, name, given["amount"]),
            "paid_from_account_id": _paid_from(db, given.get("paid_from"), vendor or name),
            "reference": given.get("reference"),
            "memo": given.get("memo"),
        }))  # fmt: skip
    return _take(steps, who, wish, given.get("paper"), _guess(steps, found, given["payee"], "vendor_id"))


def _propose_bill(given: dict, who: dict, wish) -> dict:
    if given.get("due_date") and given["due_date"] < given["date"]:
        raise BadRequest("due_date is before date.")
    with database.SessionLocal() as db:
        found = _party(db, "vendor", given["vendor"], given.get("new_vendor", False))
        if found.how == "none":
            raise BadRequest(f"There is no vendor called {given['vendor']}. If the person wants a new one, send new_vendor true, or ask them.")
        vendor = db.get(Vendor, found.id) if found.id else None
        steps = [] if vendor else [_step("/api/vendors", {"name": given["vendor"]})]
        line = {
            "account_id": _category(db, given.get("category"), vendor, vendor.name if vendor else given["vendor"], given["amount"]),
            "description": given.get("description"), "amount": f"{given['amount']:.2f}",
        }  # fmt: skip
        steps.append(_step("/api/bills", {
            "vendor_id": vendor.id if vendor else "$1.id", "date": given["date"], "due_date": given.get("due_date"), "bill_number": given.get("bill_number"),
            "terms": vendor and (vendor.terms or "").strip() or None, "lines": [{k: v for k, v in line.items() if v is not None}],
        }))  # fmt: skip
    return _take(steps, who, wish, given.get("paper"), _guess(steps, found, given["vendor"], "vendor_id"))


def _billed(db, given: list, place: str, guessed: dict, wish) -> list:
    """The lines of an invoice, or of each one of a recurring invoice."""
    from app.edition.said import Said

    lines, said = [], Said(wish.words)
    for n, ln in enumerate(given):
        text = ln.get("description")
        if ln.get("price_for_all"):
            its = [f for f in said.figures if f.kind in ("money", "plain") and ln["price_for_all"] in f.values]
            if len(wish.words) == 1 and ln.get("quantity", 1) != 1 and its and all(wishes.price_of_one(said, f) for f in its):
                raise BadRequest(f"The person gave {cards.money_text(ln['price_for_all'])} as the price of one. Send it as rate, with the quantity.")
            ln = _priced_in_all(db, ln)
            text = ln.get("description")
        item = names.find(db, "item", ln.get("item") or (text if ln.get("rate") is None else ""))
        if ln.get("item") and item.how == "several":
            raise BadRequest(f"Several items could be meant by {ln['item']}: {', '.join(item.others)}. Ask the person which one.")
        if ln.get("item") and item.id is None and ln.get("rate") is None:
            raise BadRequest(f"There is no item called {ln['item']}. Look with items_and_prices, or give a rate, or ask the person for the price.")
        if ln.get("rate") is None and item.how == "several":
            raise BadRequest(f"Several items could be meant by {text}: {', '.join(item.others)}. Name one as item, or ask the person.")
        own = db.get(Item, item.id) if item.id else None
        rate = ln.get("rate") or (own and own.rate) or None
        if not rate:
            raise BadRequest(f"There is no price for \"{text}\". Ask the person what one costs." if text else "There is no amount. Ask the person how much each invoice is.")
        if own is not None and item.how == "guess":
            guessed[f"{place}.lines.{n}.item_id"] = ln.get("item") or text
        line = {"item_id": own.id if own else None, "description": text, "quantity": f"{_to_the_minute(ln.get('quantity') or Decimal(1), said).normalize():f}", "rate": f"{Decimal(str(rate)).normalize():f}"}
        lines.append({k: v for k, v in line.items() if v is not None})
    return lines


def _to_the_minute(many: Decimal, said) -> Decimal:
    """20 minutes are not 0.33 of an hour: at $150 that is fifty cents short."""
    counted = [v for f in said.figures if f.kind == "quantity" for v in f.values]
    exact = next((v for v in counted if wishes.rounded(many, v)), many)
    return many if many in counted else exact.quantize(Decimal("0.0001"))


def _priced_in_all(db, ln: dict) -> dict:
    """"$400 for 3 hours" is not $400 an hour. Where the price of one does not
    come out even, it is one line of $400 that says for how much."""
    whole, many = ln["price_for_all"], ln.get("quantity") or Decimal(1)
    if ln.get("rate") is not None:
        raise BadRequest("Send rate (the price of one) or price_for_all (the price of the whole quantity), not both.")
    ln = {k: v for k, v in ln.items() if k != "price_for_all"}
    each = (whole / many).quantize(Decimal("0.0001"))
    if each * many == whole:
        return ln | {"rate": each}
    item, text = names.find(db, "item", ln.get("item") or ""), ln.get("description") or ln.get("item") or ""
    if item.id and db.get(Item, item.id).track_inventory:
        raise BadRequest(f"{cards.money_text(whole)} cannot be divided by {many.normalize():f} to the cent, and the stock of {item.name} is counted. Ask the person for the price of one.")
    number = f"{many.normalize():f}"
    return ln | {"quantity": Decimal(1), "rate": whole, "description": text if number in names.words_of(text) else f"{number} x {text}"}


def _taxed(db, said: str | None, customer, lines: list) -> Decimal | None:
    """The tax rate to send, where the person spoke of tax; the lines' rates
    without what is in them already, when they said it is."""
    from app.services.accounting import compute_line_totals
    from app.services.settings_service import default_sales_tax_rate

    if said is None:
        return None
    if said not in ("none", "included"):
        raise BadRequest("tax is none or included. Leave it out when the person said nothing of tax.")
    if said == "none":
        return Decimal(0)
    rate = Decimal(str(default_sales_tax_rate(db)))
    if not rate or customer is not None and customer.is_taxable is False:
        return None  # the card then says that it adds none
    from types import SimpleNamespace

    from app.routes.invoices.helpers import resolve_line_taxable

    made = [SimpleNamespace(item_id=ln.get("item_id"), is_taxable=None, quantity=Decimal(ln["quantity"])) for ln in lines]
    resolve_line_taxable(db, made, customer)
    if not any(one.is_taxable for one in made):
        return None  # nothing here is taxed, so there is no tax in it
    whole = sum(Decimal(ln["quantity"]) * Decimal(ln["rate"]) for ln in lines).quantize(Decimal("0.01"))
    for ln, one in zip(lines, made):
        if one.is_taxable:
            ln["rate"] = f"{(Decimal(ln['rate']) / (1 + rate)).quantize(Decimal('0.0001')).normalize():f}"
        one.rate = Decimal(ln["rate"])
    if compute_line_totals(made, rate)[2] != whole:
        raise BadRequest(f"The tax in {cards.money_text(whole)} cannot be taken out to the cent. Ask the person for the amount without tax.")
    return None


def _propose_invoice(given: dict, who: dict, wish) -> dict:
    from app.services.contacts import send_addresses

    on = given.get("date") or date.today().isoformat()
    if given.get("due_date") and given["due_date"] < on:
        raise BadRequest("due_date is before date.")
    guessed, said = {}, None
    with database.SessionLocal() as db:
        found = _party(db, "customer", given["customer"], given.get("new_customer", False))
        customer = db.get(Customer, found.id) if found.id else None
        steps = [] if customer else [_step("/api/customers", {"name": given["customer"]})]
        at = len(steps) + 1
        lines = _billed(db, given["lines"], f"{at}.body", guessed, wish)
        tax = _taxed(db, given.get("tax"), customer, lines)
        steps.append(_step("/api/invoices", {
            "customer_id": customer.id if customer else "$1.id", "date": on, "due_date": given.get("due_date"),
            # the app's own form starts with the customer's terms, and its API with Net 30
            "terms": customer and (customer.terms or "").strip() or None,
            "tax_rate": tax if tax is None else str(tax),
            "lines": lines,
        }))  # fmt: skip
        if given.get("email"):
            to, copies = send_addresses(db, customer, "invoice")
            if to:
                steps.append(_step(f"/api/invoices/${at}.id/email", {"recipient": to, "cc": ", ".join(copies) or None}))
                steps.append(_step(f"/api/invoices/${at}.id/send", None))
            else:
                said = f"There is no email address on file for {customer.full_name if customer else given['customer']}, so the card does not email it. Tell the person: they can add one on the customer's page."
    if found.how == "guess":
        guessed[f"{at}.body.customer_id"] = given["customer"]
    told = _take(steps, who, wish, None, guessed)
    return {**told, "not_emailed": said} if said and "error" not in told else told


def _propose_schedule(given: dict, who: dict, wish) -> dict:
    often = _how_often(given["how_often"], wish)
    _said_when(given, wish)
    first = date.fromisoformat(given.get("first_date") or date.today().isoformat())
    last = given.get("last_date") and date.fromisoformat(given["last_date"])
    if last and last < first:
        raise BadRequest("last_date is before first_date.")
    if times := given.get("times"):
        its_days = rhythm.days(first, often, most=times)
        if last and len(rhythm.days(first, often, last)) != times:
            raise BadRequest(f"times and last_date do not say the same: by {last} there are {len(rhythm.days(first, often, last))} invoices. Send one of them, as the person said it.")
        last = its_days[-1]
    guessed, lines = {}, given["lines"]
    if whole := given.get("amount_for_all"):
        lines = _shared(lines, whole, len(rhythm.days(first, often, last)) if last else 0)
    with database.SessionLocal() as db:
        found = _party(db, "customer", given["customer"], given.get("new_customer", False))
        customer = db.get(Customer, found.id) if found.id else None
        steps = [] if customer else [_step("/api/customers", {"name": given["customer"]})]
        at, days = len(steps) + 1, given.get("due_in_days")
        lines = _billed(db, lines, f"{at}.body", guessed, wish)
        tax = _taxed(db, given.get("tax"), customer, lines)
        steps.append(_step("/api/recurring", {
            "customer_id": customer.id if customer else "$1.id", "frequency": often, "start_date": first.isoformat(), "end_date": last and last.isoformat(),
            "terms": (f"Net {days}" if days else "Due on Receipt") if days is not None else customer and (customer.terms or "").strip() or None,
            "tax_rate": tax if tax is None else str(tax), "lines": lines,
        }))  # fmt: skip
    if found.how == "guess":
        guessed[f"{at}.body.customer_id"] = given["customer"]
    told = _take(steps, who, wish, None, guessed)
    return {**told, "note": f"Nothing is billed yet. {new_schedule.ASKS} Tell the person this in your own words."}


def _how_often(given: str, wish) -> str:
    """What the books call it, or BadRequest: also when the person asked for
    something there is not, and the model took the nearest by itself."""
    there = ", ".join(HOW_OFTEN)
    often = HOW_OFTEN.get(given.lower().strip()) or next((v for v in HOW_OFTEN.values() if v == given.lower().strip()), None)
    if often is None:
        raise BadRequest(f"PraxeumBooks has no recurring invoice for \"{given}\". There are: {there}. Ask the person which of these they want.")
    said = rhythm.read(wish.words).often
    if said and not _answered(wish) and all(f.often is None for f in said):
        raise BadRequest(f"The person wrote \"{said[0].text}\", and PraxeumBooks has no recurring invoice for that. There are: {there}. Ask the person which of these they want.")
    return often


def _answered(wish) -> bool:
    """Whether the one question was asked and answered. While it is on its
    way, a card made with a guess would only be made again with the answer."""
    return bool(wish.asked) and wish.question is None


def _said_when(given: dict, wish) -> None:
    """How often and from when are the person's to say. Asked once; what is
    still missing then is a guess, and the card says so."""
    if _answered(wish):
        return
    from app.edition.said import Said

    again = rhythm.read(wish.words)
    missing = [] if again.often else ["how often (choices: Every month, Every week, Every 3 months, Every year)"]
    if not (again.pattern or again.floors or again.now or Said(again.text.split("\n")).days):
        missing.append("from when (choices: Today, and the 1st of next month)")
    elif not given.get("first_date"):
        raise BadRequest("first_date is needed: the day of the first invoice, by what the person wrote.")
    if missing:
        raise BadRequest(f"The person did not say {' and '.join(missing)}. Ask them that in one short question with ask_the_person, and prepare nothing before.")


def _shared(lines: list, whole: Decimal, times: int) -> list:
    """One amount for all of them, divided to the cent or not at all."""
    if not times:
        raise BadRequest("To divide amount_for_all, times or last_date is needed. If the person did not say how long, ask them.")
    if len(lines) != 1 or lines[0].get("rate") is not None or (lines[0].get("quantity") or 1) != 1:
        raise BadRequest("With amount_for_all give one line without a rate, and quantity 1.")
    each = (whole / times).quantize(Decimal("0.01"))
    if each * times != whole:
        raise BadRequest(f"{cards.money_text(whole)} cannot be divided into {times} equal invoices to the cent. Ask the person what each one should be.")
    return [{**lines[0], "rate": each}]


def _propose_payment_received(given: dict, who: dict, wish) -> dict:
    with database.SessionLocal() as db:
        found = _party(db, "customer", given["customer"], False)
        name = found.name
        parts = _settles(db, _open_ones(db, Invoice, found.id), given["amount"], given.get("invoices"), "invoice", name)
        body = {"customer_id": found.id, "deposit_to_account_id": _named(db, "bank", given["account"], "bank account").id if given.get("account") else None}
    return _paid("/api/payments", body, parts, given, found, "customer", who, wish)


def _propose_bill_payment(given: dict, who: dict, wish) -> dict:
    with database.SessionLocal() as db:
        found = _party(db, "vendor", given["vendor"], False)
        there = _open_ones(db, Bill, found.id) if found.id else []
        if not there:
            raise BadRequest(f"There is no open bill of {found.name or given['vendor']}. What was paid without a bill is an expense: use propose_expense. If the person named a bill, tell them that it is not in the books, or is paid already.")
        parts = _settles(db, there, given["amount"], given.get("bills"), "bill", found.name)
        body = {"vendor_id": found.id, "pay_from_account_id": _named(db, "bank", given["account"], "bank account or card").id if given.get("account") else None}
    return _paid("/api/bill-payments", body, parts, given, found, "vendor", who, wish)


def _paid(path: str, body: dict, parts: list, given: dict, found: names.Found, party: str, who: dict, wish) -> dict:
    check = given.get("check_number")
    steps = [_step(path, body | {
        "date": given.get("date") or date.today().isoformat(), "amount": f"{given['amount']:.2f}",
        "method": "check" if check else None, "check_number": check, "allocations": parts,
    })]  # fmt: skip
    return _take(steps, who, wish, None, _guess(steps, found, given[party], f"{party}_id"))


def _open_ones(db, model, party_id: int) -> list:
    """What is still owed, the oldest first; a customer's with those of the
    ones that are billed through them."""
    mine, ids = model.vendor_id if model is Bill else model.customer_id, [party_id]
    if model is Invoice:
        ids += [i for (i,) in db.query(Customer.id).filter(Customer.parent_customer_id == party_id, Customer.bill_with_parent.is_(True))]
    shut = (BillStatus.VOID, BillStatus.DRAFT) if model is Bill else (InvoiceStatus.VOID, InvoiceStatus.DRAFT)
    return db.query(model).filter(mine.in_(ids), model.balance_due > 0, model.status.notin_(shut)).order_by(model.due_date, model.date, model.id).all()


def _settles(db, there: list, amount: Decimal, numbers: list | None, noun: str, name: str) -> list:
    """Which of them it pays, and how much of each: the ones named; else the
    one, or all, that come to just this amount; else the only one there is.
    Several and none of this: a person has to say. wishes.compare points out
    what the person did not say themselves."""
    from app.services.currency import home_currency

    def number(doc) -> str:
        return str(doc.bill_number if noun == "bill" else doc.invoice_number)

    def owes(doc) -> Decimal:
        return Decimal(str(doc.balance_due)).quantize(Decimal("0.01"))

    listed = "; ".join(f"{number(doc)}, {cards.money_text(owes(doc))}" for doc in there[:10])
    if numbers:
        chosen = []
        for wanted in dict.fromkeys(numbers):
            fits = [doc for doc in there if names.words_of(number(doc)) == names.words_of(wanted)]
            if len(fits) != 1:
                raise BadRequest(f"{name} has no open {noun} {wanted}. Open are: {listed or 'none'}.")
            chosen += [doc for doc in fits if doc not in chosen]
    elif exact := [doc for doc in there if owes(doc) == amount]:
        chosen = exact[:1]
    elif len(there) < 2 or sum(map(owes, there)) == amount:
        chosen = there
    else:
        raise BadRequest(f"{name} has several open {noun}s, and none is just {cards.money_text(amount)}: {listed}. Ask the person which one it pays, and send its number.")
    home, parts, left = home_currency(db), [], amount
    for doc in chosen:
        if (getattr(doc, "currency", None) or home) != home:
            raise BadRequest(f"{noun.capitalize()} {number(doc)} is in {doc.currency}. The person records a payment in another currency themselves, under {'Pay Bills' if noun == 'bill' else 'Payments'}.")
        if (part := min(left, owes(doc))) > 0:
            parts.append({f"{noun}_id": doc.id, "amount": f"{part:.2f}"})
            left -= part
    return parts


def _prepare_recurring_invoices(given: dict, who: dict, wish) -> dict:
    _ask_the_gate()
    due = schedules.ahead(ask_tools.through_day(given.get("through")))
    made, left = [], []
    room = IN_ALL - wish.there()
    for r in due:
        row = {"customer": r["customer"], "date": r["occurrence"], "amount": float(r["amount"])}
        if r["why"] or len(made) >= room:
            left.append(row | {"why": r["why"] or ENOUGH})
            if r["ref"]:
                wish.has(r["ref"])
            continue
        new = wish.start()
        again = True
        try:
            ref, again = schedules.make_one(r["recurring_id"], r["occurrence"], who["actor"], wish.ref)
        finally:
            if new and again:
                wish.forget()
        wish.has(ref)
        made.append(row | {"code": ref, "reason": proposals.get(ref)["reason"] or "Ready for the person's yes"})
    if not due:
        return {"prepared": [], "message": "No recurring invoice is due by then."}
    return {"prepared": made, "not_prepared": left, "message": f"{len(made)} saved to the Inbox. Nothing has been posted or emailed: a person approves each."}


def _change_waiting_cards(given: dict, who: dict, wish) -> dict:
    wanted = {k: given[k] for k in ("category", "class", "job") if k in given}
    if not wanted:
        raise BadRequest("Say what to change: category, class or job.")
    _ask_the_gate()
    with database.SessionLocal() as db:
        new = {}
        if "category" in wanted:
            new["category"] = _named(db, "account", wanted["category"], "category")
        if "class" in wanted:
            new["class"] = _named(db, "class", wanted["class"], "class")
        if "job" in wanted:
            new["job"] = _named(db, "job", wanted["job"], "job")
    changed, left = [], []
    for code in dict.fromkeys(c.upper() for c in given["cards"][:CHANGED]):
        try:
            title = _change_one(code, new, who)
            changed.append({"code": code, "title": title})
            wish.has(code)
        except (BadRequest, proposals.Refused) as exc:
            left.append({"code": code, "why": str(exc)})
    left += [{"code": c, "why": ENOUGH} for c in given["cards"][CHANGED:]]
    return {"changed": changed, "not_changed": left, "message": "The person looks at each of them before anything is entered."}


def _change_one(code: str, new: dict, who: dict) -> str:
    item = proposals.get(code)
    title = item["card"].get("title") or code
    if item["kind"] not in KEPT_FOR:
        raise BadRequest(f"{title}: only expenses, bills and vendor credits can be changed here. The person can change it in the Inbox.")
    if item["state"] not in ("ready", "needs_you") or any(s["state"] != "waiting" for s in item["steps"]):
        raise BadRequest(f"{title}: it does not wait any more.")
    at = next(n for n, s in enumerate(item["steps"]) if policy.of_step(s["method"], s["template"]).kind in KEPT_FOR)
    steps = [{**s, "body": json.loads(json.dumps(s["body"]))} for s in item["steps"]]
    body, extra = steps[at]["body"], []
    lines = [ln for ln in body.get("lines") or [] if isinstance(ln, dict)]
    with database.SessionLocal() as db:
        books = cards.Books(db, item["steps"])

        def put(holder: dict, key: str, place: str, what: str, found: names.Found) -> None:
            was = holder.get(key)
            earlier = next((c for c in item["checks"] if c["code"] == "ai_changed" and c.get("field") == place), {})
            old = earlier.get("was") or (books.shown(key, was) if was not in (None, "") else "nothing")
            holder[key] = found.id
            if str(was) != str(found.id):
                extra.append({"level": "look", "code": "ai_changed", "field": place, "was": old, "text": f"The assistant changed the {what} from {old} to {found.name}."})

        if found := new.get("category"):
            if len(lines) > 1:
                raise BadRequest(f"{title}: it has several categories. The person can change them in the Inbox.")
            if lines and (lines[0].get("item_id") or lines[0].get("cost_code_id")):
                raise BadRequest(f"{title}: its category comes from its item. The person can change it in the Inbox.")
            if lines:
                put(lines[0], "account_id", f"{at + 1}.body.lines.0.account_id", "category", found)
            else:
                put(body, "expense_account_id", f"{at + 1}.body.expense_account_id", "category", found)
        for what, key in (("class", "class_id"), ("job", "job_id")):
            if found := new.get(what):
                put(body, key, f"{at + 1}.body.{key}", what, found)
                for ln in lines:
                    if key in ln:
                        ln[key] = found.id
    if not extra:
        raise BadRequest(f"{title}: it is like that already.")
    checked = []
    for n, s in enumerate(steps):
        # the answers a person gave on the card stay: nothing but these fields is new
        step, bad = anyio.from_thread.run(partial(gatekeeper.check_step, who["request"].app, s["method"], s["path"], [tuple(q) for q in s["query"]], s["body"], None, before=n, person=True))
        if bad is not None:
            raise BadRequest(f"{title}: {_refusal(bad)}")
        checked.append(step)
    done = proposals.change(code, proposals.seen_hash(item), checked, f"Assistant, for {who['actor']}", extra=extra)
    return done["card"].get("title") or code


def _ask_the_person(given: dict, who: dict, wish) -> dict:
    choices = list(dict.fromkeys(c[:CHOICE] for c in given.get("choices") or []))[:CHOICES]
    wish.ask(given["question"], choices)
    return {"asked": True}


RUN = {name: globals()[f"_{name}"] for name in TOOLS}


# -- into the Inbox ------------------------------------------------------------


def _ask_the_gate() -> None:
    if (bad := gatekeeper.closed(ours=True)) is not None:
        raise BadRequest(_refusal(bad))


def _refusal(answer) -> str:
    """The gate's refusal as one text."""
    detail = json.loads(answer.body)["detail"]
    if isinstance(detail, list):
        return " ".join(f"{'.'.join(str(p) for p in d.get('loc', []) if p != 'body')}: {d.get('msg')}." for d in detail)
    return str(detail)


def _take(steps: list, who: dict, wish, document: str | None, guessed: dict) -> dict:
    ask = partial(
        gatekeeper.take, who["request"].app, {"steps": steps}, proposer=f"Assistant, for {who['actor']}",
        document=document and document.upper(), wish=wish, guessed=guessed,
    )  # fmt: skip
    answer, bad = anyio.from_thread.run(ask)
    if bad is not None:
        raise BadRequest(_refusal(bad))
    wish.has(answer["item"])
    wish.single += 1
    return {**answer, **told(answer["item"])}


def told(ref: str) -> dict:
    """What PraxeumBooks made of it, for the model to answer from."""
    item = proposals.get(ref)
    card, amount = item["card"], item["amount"]
    asks = {level: [c["text"] for c in item["checks"] if c["level"] == level][:6] for level in ("stop", "look")}
    return {
        "title": card.get("title"),
        **({"amount": float(amount)} if amount is not None else {}),
        **({"date": card["date"]} if card.get("date") else {}),
        "does": [str(text)[:200] for text in (card.get("lines") or [])[:6]],
        **({"cannot_be_approved_until": asks["stop"]} if asks["stop"] else {}),
        **({"the_person_is_asked_to_look_at": asks["look"]} if asks["look"] else {}),
    }
