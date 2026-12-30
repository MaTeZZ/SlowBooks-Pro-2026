"""A recurring invoice set up from the Inbox: the card of a POST to
upstream's /api/recurring, its checks, and the rule it starts with.

The yes makes the schedule through upstream's own function. In the same
write that notes the yes it gets our rule "ask me" (schedules.py), so that
each invoice becomes a card. No body, no word and no AI can ask for another
rule here: to let invoices go out by themselves is the choice of a signed-in
person, with their password, on the Recurring Invoices page.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

import sqlalchemy as sa

from app import database
from app.edition import rhythm, store
from app.models.contacts import Customer
from app.models.invoices import Invoice, InvoiceStatus
from app.models.recurring import RecurringInvoice

ASKS = "It will ask you each time. You can change that under Recurring Invoices."
PAGE = {"text": "Recurring Invoices", "hash": "#/recurring"}
R, P, T = store.schedule_rules, store.proposals, store.steps


# -- the card ------------------------------------------------------------------


def priced(books, step) -> dict:
    """cards.Money of it. Raises what upstream's create_recurring raises."""
    from app.edition.cards import day, money_text, percent
    from app.routes.invoices.helpers import refuse_zero_total, resolve_line_taxable
    from app.routes.recurring import _refuse_end_before_start
    from app.services import whole_quantities
    from app.services.accounting import compute_line_totals, taxed_copy_lines
    from app.services.payment_terms import due_date_for, picked_term_id
    from app.services.settings_service import default_sales_tax_rate
    from app.services.tax_exemption import default_tax_exempt

    db, data = books.db, books.parsed(step)
    customer = books.get(Customer, data.customer_id)
    _refuse_end_before_start(data.start_date, data.end_date)
    for ln in data.lines:  # one made by an earlier step is not there to be asked
        if ln.is_taxable is None and (books.id(ln.item_id) or 0) < 0:
            from app.models.items import Item

            ln.is_taxable = books.get(Item, ln.item_id).is_taxable
    resolve_line_taxable(db, data.lines, customer)
    whole_quantities.refuse_fractional_lines(db, data.lines)
    unsaid = data.tax_rate is None
    rate = float(default_sales_tax_rate(db)) if unsaid else data.tax_rate
    refuse_zero_total(compute_line_totals(data.lines, rate)[2], "recurring invoice")
    picked_term_id(db, data.terms, data.payment_term_id)
    lines = taxed_copy_lines(data.lines, customer, default_tax_exempt(db, customer, data.job_id))
    _subtotal, tax, total = compute_line_totals(lines, rate)
    notes = []
    if tax:
        notes.append(f"Sales tax of {percent(rate)} is in it ({money_text(tax)}){': no tax was stated' if unsaid else ''}.")
    if not any((ln.description or "").strip() for ln in data.lines) and not any(ln.item_id for ln in data.lines):
        notes.append("It does not say what it is for: your customer reads the amount alone.")
    if data.frequency not in ("daily", "weekly") and data.start_date.day > 28:
        notes.append(f"In a month without a day {data.start_date.day} it is the last day of that month.")
    notes.append(f"The first one is to be paid by {day(due_date_for(db, data.start_date, data.terms))} ({data.terms}).")
    notes += [_mail(books, customer), ASKS]
    return {"total": Decimal(total), "notes": notes}


def _mail(books, customer) -> str:
    """As schedules.mail_for will find it when the first one is due."""
    from app.services.contacts import send_addresses
    from app.services.email_service import _get_smtp_settings

    to = send_addresses(books.db, customer, "invoice")[0] if customer is not None else ""
    if to and not _get_smtp_settings(books.db).get("smtp_host"):
        return "Email is not set up yet (Settings, Email), so its invoices are made and not emailed."
    if to:
        return f"Your yes to an invoice also emails it to {to}."
    return f"There is no email address for {books.party_name(customer)}, so its invoices are made and not emailed."


def effect(books, step) -> list:
    from app.edition.cards import day, money_text

    money = books.priced(step)
    if not money.total:  # the checks say what is wrong with it
        return []
    data = books.parsed(step)
    out = [f"Prepares an invoice of {money_text(money.total)} for {books.party_name(books.party(step))} {rhythm.OFTEN[data.frequency]}, from {day(data.start_date)} on"]
    if data.end_date:
        on = rhythm.days(data.start_date, data.frequency, data.end_date)
        if len(on) < rhythm.MOST:
            out.append(f"{_many(len(on))} in all, {money_text(money.total * len(on))} together, the last one on {day(on[-1])}")
        else:
            out.append(f"It ends on {day(data.end_date)}")
    if words := [str(w) for w in books.for_the_customer({k: v for k, v in (step["body"] or {}).items() if k != "terms"}) if w]:
        out.append(f"Your customer reads: {'; '.join(words)}")
    alone = all(books.kind(s) in ("schedule", "customer") for s in books.steps)
    out.append("No invoice is made and nothing is sent by this yes" if alone else "The recurring invoice itself makes and sends nothing yet")
    return out


def _many(n: int) -> str:
    return "1 invoice" if n == 1 else f"{n}{' or more' if n >= rhythm.MOST else ''} invoices"


# -- the checks ----------------------------------------------------------------


def check(on_it, step) -> None:
    """`on_it`: the checks._Check at work."""
    from app.edition.cards import day, money_text
    from app.services.closing_date import get_closing_date
    from app.services.jobs_service import refuse_other_customers_jobs

    say, db, books = on_it.say, on_it.db, on_it.books
    data, total = books.parsed(step), books.money(step).total
    customer, today = books.get(Customer, data.customer_id), date.today()
    name = books.party_name(customer)
    if customer.id:
        on_it.refuses("refused", refuse_other_customers_jobs, db, customer.id, data.job_id, (), "recurring invoice", step=step, field="body.job_id")
    first, closed = data.start_date, get_closing_date(db)
    if closed and first <= closed:
        say("stop", "closed", f"{day(first)} is in a closed period: the books are closed through {day(closed)}.", step, "body.start_date")
    elif first < today:
        due = rhythm.days(first, data.frequency, min(today, data.end_date or today))
        say("look", "past", f"The first one is dated {day(first)}, which is past. {'It is' if len(due) == 1 else f'{_many(len(due))} are'} due at once{'' if len(due) == 1 else f', {money_text(total * len(due))} together'}.", step, "body.start_date")
    elif first > today + timedelta(days=366):
        say("look", "far", f"The first one, {day(first)}, is more than a year away.", step, "body.start_date")
    if data.end_date and len(rhythm.days(first, data.frequency, data.end_date, 2)) == 1:
        say("look", "only_one", "It ends before the second one, so it makes one invoice.", step, "body.end_date")
    if on_it.origin in ("ai", "document") and (note := " ".join((data.notes or "").split())):
        say("look", "note", f"The AI wrote a note your customer will read: \"{note[:120]}{'…' if len(note) > 120 else ''}\"", step, "body.notes")
    if customer.id:
        _there_already(on_it, step, customer, name, data, total)
        on_it.same_document(step, Invoice, Invoice.total, Invoice.status != InvoiceStatus.VOID, customer.id, first, total, "invoices")
    _waits_already(on_it, step, name, data, total)
    if not any(c["code"] == "running" or c["level"] == "look" and c["code"] == "in_inbox" for c in on_it.found):
        say("ok", "running", f"{name} has no other recurring invoice.")


def _there_already(on_it, step, customer, name, data, total) -> None:
    """The schedules this customer has: a second one bills them twice."""
    from app.edition import cards, schedules
    from app.edition.cards import day, money_text

    others, texts = [], {" ".join((ln.description or "").casefold().split()) for ln in data.lines} - {""}
    for rec in on_it.db.query(RecurringInvoice).filter(RecurringInvoice.customer_id == customer.id, RecurringInvoice.is_active).order_by(RecurringInvoice.id):
        if rec.end_date and rec.next_due > rec.end_date:
            continue
        books = cards.Books(on_it.db, [schedules.generate(rec.id, rec.next_due.isoformat())])
        comes_to = books.priced(books.main).total
        said = f"{money_text(comes_to)} {rhythm.OFTEN.get(rec.frequency, rec.frequency)}, next on {day(rec.next_due)}"
        if comes_to == total and rec.frequency == data.frequency:
            on_it.say("look", "running", f"{name} has this already: {said}. Is a second one wanted?", links=[PAGE])
            return
        others.append((said, comes_to != total and texts and not texts & {" ".join((ln.description or "").casefold().split()) for ln in rec.lines}))
    if others and all(another for _, another in others):
        on_it.say("ok", "running", f"{name} has another recurring invoice: {'; '.join(o for o, _ in others[:3])}. This one is for something else, and comes on top of it.", links=[PAGE])
        return
    others = [said for said, _ in others]
    if others:
        on_it.say("look", "running", f"{name} has a recurring invoice already: {'; '.join(others[:3])}. This one comes on top of it.", links=[PAGE])


def _waits_already(on_it, step, name, data, total) -> None:
    from app.edition.cards import money_text
    from app.services.possible_duplicates import similar_payees

    mine = [s["id"] for s in on_it.books.steps if s.get("id")]
    with store.read() as c:
        if c is None:
            return
        q = sa.select(P.c.ref, P.c.kind, P.c.card, P.c.amount).where(P.c.state.in_(store.OPEN), P.c.kind.in_(("schedule", "invoice")))
        if mine:
            q = q.where(~P.c.id.in_(sa.select(T.c.proposal_id).where(T.c.id.in_(mine))))
        rows = c.execute(q.order_by(P.c.id)).all()
    for row in rows:
        card = json.loads(row.card or "{}")
        if not similar_payees(name, card.get("party")):
            continue
        if row.kind == "invoice" and (row.amount != f"{total:.2f}" or not card.get("date") or abs(date.fromisoformat(card["date"]) - data.start_date) > timedelta(days=7)):
            continue
        title = card.get("title") or row.ref
        text = f"Another recurring invoice for {name} waits in the Inbox: {title}." if row.kind == "schedule" else f"An invoice of {money_text(total)} for {name} waits in the Inbox too: {title}."
        on_it.say("look", "in_inbox", text, links=[{"text": title, "hash": f"#/inbox/{row.ref}"}])
        return


# -- after the yes, and after an undo ------------------------------------------


def asks(c, card, actor: str | None) -> None:
    """In the transaction that says what became of the card: each schedule it
    made asks the person each time. Also after a crash in between, and once
    only: what a person chose on the page since then stays."""
    for step in c.execute(sa.select(T).where(T.c.proposal_id == card.id, T.c.state == "applied", T.c.template == "/api/recurring")).all():
        made = (json.loads(step.answer or "null") or {}).get("id")
        if made is None:
            continue
        rule = c.execute(sa.select(R.c.set_at).where(R.c.recurring_id == made)).first()
        if rule is not None and (rule.set_at or "") >= (step.started_at or ""):
            continue
        c.execute(sa.delete(R).where(R.c.recurring_id == made))  # of one that was deleted, and had this number
        since = c.execute(sa.select(sa.func.max(P.c.id))).scalar() or 0
        who = card.decided_by or actor
        c.execute(sa.insert(R).values(recurring_id=made, mode="ask", since=since, set_by=who, set_at=store.now(), company_rate=_company_rate(c, made, step)))
        store.note(c, "schedule_rule", card.ref, who, recurring_id=made, mode="ask")


def _company_rate(c, made: int, step) -> str | None:
    """The company's sales tax rate when the schedule was made: a new one is
    asked about later (schedules.other_tax). Where no rate was said, upstream
    took the company's; after a crash that can be another one by now."""
    from app.edition import schedules

    if (json.loads(step.body or "null") or {}).get("tax_rate") is None:
        rate = c.execute(sa.select(RecurringInvoice.tax_rate).where(RecurringInvoice.id == made)).scalar()
    else:
        with database.SessionLocal() as db:
            rate = schedules.company_rate(db)
    return None if rate is None else str(rate)


def gone(c, steps) -> None:
    """In the transaction of an undo: the choice goes with its schedule."""
    for step in steps:
        if step.template == "/api/recurring" and step.state == "undone" and (made := (json.loads(step.answer or "null") or {}).get("id")):
            c.execute(sa.delete(R).where(R.c.recurring_id == made, R.c.set_at >= (step.started_at or "")))


def why_keep(record_id: int, says: list | None) -> str | None:
    """Why undo leaves the schedule alone."""
    db = database.SessionLocal()
    try:
        rec = db.get(RecurringInvoice, record_id)
        if rec is None or says and says != [str(rec.created_at), rec.customer_id]:
            return "This recurring invoice is not there any more."
        if db.query(Invoice.id).filter(Invoice.recurring_invoice_id == rec.id).first():
            return "It has made an invoice already, so it stays. To stop it, open Recurring Invoices and give it an end date."
        return None
    finally:
        db.close()
