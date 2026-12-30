"""Recurring invoices, as the person chose for each schedule:

    press  nothing until someone presses Generate, as upstream (no rule at all)
    ask    a card in the Inbox for each invoice that is due
    auto   made, emailed and marked as sent; any doubt makes it a card instead

An invoice of an ask or auto schedule that was made in another way (Enter All
Due, the server's cron, Generate) gets a card too, which offers to email it.

An installment is made once: that is upstream's own claim on its date. That it
is emailed once is the ledger's work: one row for each installment, written
before the invoice is made and again before the email goes, by a card and by
the unattended run alike. An email that may have gone out is never sent again
unless a person says so.
"""

import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from urllib.parse import urlsplit

import sqlalchemy as sa
from fastapi import HTTPException
from sqlalchemy.orm import Session
from starlette.requests import Request

from app import database
from app.edition import cards, checks, daily, proposals, replay, store

log = logging.getLogger("praxeumbooks.edition")

P, L, R = store.proposals, store.sent_ledger, store.schedule_rules
A_DAY = 50  # emails that go out by themselves in one company
OLDEST = 7  # days; what is due longer waits for a person
MOST = 25  # installments of one schedule looked at together
LEFT_BEHIND = 10  # minutes
OF_A_LEASE = (
    "This schedule bills a lease, and what it comes to follows the lease from month to month. "
    "Press Generate on the Recurring Invoices page when it is due."
)
NOT_EMAILED = "The invoice is made, but not emailed."
STOPPED = "Stopped: the email with invoice "  # and its number: what _go_on may lift again
PAUSED = "All automation is paused. To start it again, open the Inbox and untick \"Pause all automation\"."


def key_of(recurring_id: int, occurrence: str) -> str:
    return f"recurring:{recurring_id}:{occurrence}"


# -- what would be made --------------------------------------------------------


@contextmanager
def dry_run():
    """A session whose work, commits included, is thrown away."""
    conn = database.current_engine().connect()
    outer = conn.begin()
    try:
        if conn.dialect.name == "sqlite":
            # Python's driver begins no transaction by itself before a
            # SAVEPOINT: without this one there is nothing to roll back, and
            # the preview would be a real invoice.
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            if not conn.connection.dbapi_connection.in_transaction:
                raise RuntimeError("no transaction, no preview")
        db = Session(bind=conn, autoflush=False, join_transaction_mode="create_savepoint")
        try:
            yield db
        finally:
            db.close()
    finally:
        outer.rollback()
        conn.close()


def preview(recurring_id: int, occurrence: str) -> dict:
    """The invoice upstream's own generator would make for this installment,
    the ones due before it made first. Raises what the generator raises."""
    from app.models.invoices import Invoice
    from app.models.recurring import RecurringInvoice
    from app.routes.recurring import generate_one

    wanted = date.fromisoformat(occurrence)
    with dry_run() as db:
        for _ in range(MOST):
            rec = db.get(RecurringInvoice, recurring_id)
            step = min(rec.next_due, wanted) if rec else wanted
            made = generate_one(recurring_id, dated=None, occurrence=step, data=None, db=db)
            if step == wanted:
                invoice = db.get(Invoice, made["invoice_ids"][0])
                return {
                    "number": invoice.invoice_number,  # as of now; another invoice may take it first
                    "date": invoice.date.isoformat(),
                    "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
                    "tax": str(invoice.tax_amount),
                    "total": str(invoice.total),
                }
    raise HTTPException(409, f"More than {MOST} earlier invoices of this schedule come first.")


def installments(rec, through: date | None = None) -> list[str]:
    """The dates that are due (by `through`), oldest first, stepped by upstream's own rule."""
    from app.services.recurring_service import _advance_next_due, anchor_day_of

    out, day, through = [], rec.next_due, through or date.today()
    while rec.is_active and day <= through and len(out) < MOST and not (rec.end_date and day > rec.end_date):
        out.append(day.isoformat())
        day = _advance_next_due(day, rec.frequency, anchor_day_of(rec))
    return out


# -- what a card or the run asks about -----------------------------------------


def owed_by(db, rec, on: date) -> date:
    """The day an invoice of this schedule is due, when it is dated `on`."""
    from app.services.payment_terms import due_for

    return due_for(db, on, rec.payment_term_id, rec.terms)


def late_already(dated: date, due: date) -> str:
    return f"This invoice is dated {cards.day(dated)} and due {cards.day(due)}, so it is late already when your customer gets it."


def company_rate(db) -> Decimal:
    from app.services.settings_service import default_sales_tax_rate

    return default_sales_tax_rate(db)


def other_tax(db, rule, rec) -> str | None:
    """The company's sales tax rate is another one now than the schedule was
    chosen with, and the schedule still bills the old one. One that never
    billed the company's rate has a rate of its own: nothing is said of it.
    A choice of an older version does not know, so a person is asked, once."""
    from app.services.accounting import compute_line_totals, taxed_copy_lines
    from app.services.tax_exemption import default_tax_exempt

    now, bills = company_rate(db), Decimal(str(rec.tax_rate or 0))
    if rule is None or bills == now or rule.company_rate is not None and Decimal(rule.company_rate) != bills:
        return None
    lines = taxed_copy_lines(rec.lines, rec.customer, default_tax_exempt(db, rec.customer, rec.job_id))
    if compute_line_totals(lines, bills)[1] == compute_line_totals(lines, now)[1]:
        return None  # nothing on it is taxed
    said = f"Your sales tax rate is {cards.percent(now)} now. This schedule "
    if rule.company_rate is None:
        return f"{said}bills {cards.percent(bills)}. Is that right for this customer? A yes keeps it, and you are not asked again."
    return f"{said}still bills {cards.percent(bills)}. Change the schedule, or save its choice again to keep {cards.percent(bills)}."


def _same_rate(db, rule, rec) -> None:
    """Written down while the schedule bills the company's rate, also after it
    was changed to a new one: the next change is then asked about."""
    now = company_rate(db)
    if Decimal(str(rec.tax_rate or 0)) == now and (rule.company_rate is None or Decimal(rule.company_rate) != now):
        with store.write() as c:
            c.execute(sa.update(R).where(R.c.recurring_id == rule.recurring_id, R.c.set_at == rule.set_at).values(company_rate=str(now)))


def family(db, customer_id: int | None) -> set:
    """The customer, whoever is billed for them, and those they are billed
    for: an invoice to the one can be the other's. Two stores of one owner are
    not each other's: they may well pay the same."""
    from app.models.contacts import Customer

    one = customer_id and db.get(Customer, customer_id)
    if not one:
        return {customer_id}
    under = {i for (i,) in db.query(Customer.id).filter(Customer.parent_customer_id == one.id, Customer.bill_with_parent.is_(True))}
    return {one.id} | under | ({one.parent_customer_id} if one.bill_with_parent and one.parent_customer_id else set())


def running_for(db, customer_id: int | None, amount, besides: int | None = None) -> list:
    """The schedules that go on billing this customer just this amount, the
    next one first."""
    from app.models.recurring import RecurringInvoice

    out = []
    if not amount:
        return out
    for rec in db.query(RecurringInvoice).filter(RecurringInvoice.customer_id.in_(family(db, customer_id)), RecurringInvoice.is_active.is_(True), RecurringInvoice.id != (besides or 0)).order_by(RecurringInvoice.next_due, RecurringInvoice.id):
        books = cards.Books(db, [generate(rec.id, rec.next_due.isoformat())])
        if not (rec.end_date and rec.next_due > rec.end_date) and books.priced(books.main).total == amount:
            out.append(rec)
    return out


def runs(found: list, amount) -> str:
    many = f"{len(found)} recurring invoices" if len(found) > 1 else "a recurring invoice"
    return f"{found[0].customer.full_name} has {many} of {cards.money_text(amount)}, next on {cards.day(found[0].next_due)}. Do you want both?"


def since_the_one_before(rec, on: date) -> date:
    """The first day after the installment before the one of `on`: an invoice
    made by hand since then can be this one."""
    from app.services.recurring_service import _advance_next_due, anchor_day_of

    # from its first one on: any day of a month leads to the same next date
    last, d = None, rec.start_date
    for _ in range(4000):
        if d >= on:
            break
        last, d = d, _advance_next_due(d, rec.frequency, anchor_day_of(rec))
    last = last or on - (_advance_next_due(on, rec.frequency, anchor_day_of(rec)) - on)
    return min(last + timedelta(days=1), on - checks.NEAR)


def other_one_sent(rec) -> bool:
    """Whether a person has said yes to an invoice of this schedule that lay
    beside one of another: from then on they are known to be two."""
    with store.read() as c:
        q = sa.select(P.c.id).where(P.c.subject.like(f"recurring:{rec.id}:%"), P.c.state == "applied", P.c.decided_by.is_not(None), P.c.checks.contains('"other_schedule"'))
        return c is not None and c.execute(q).first() is not None


def beside_a_schedule(customer_id: int, amount: Decimal, besides: int | None = None) -> str | None:
    """Asked while somebody saves an invoice they typed, or copies one:
    whether a schedule bills this customer the same, or has just done so.
    `besides`: asked for this schedule itself, which is not counted."""
    from app.models.invoices import Invoice, InvoiceStatus

    with database.SessionLocal() as db:
        found, near = running_for(db, customer_id, amount, besides), timedelta(days=OLDEST)
        made = None if besides else (
            db.query(Invoice)
            .filter(Invoice.customer_id.in_(family(db, customer_id)), Invoice.recurring_invoice_id.is_not(None), Invoice.total == amount, Invoice.status != InvoiceStatus.VOID)
            .filter(Invoice.date.between(date.today() - near, date.today() + near)).order_by(Invoice.date.desc(), Invoice.id.desc()).first()
        )
        if made is None:
            return runs(found, amount) if found else None
        return f"{made.customer.full_name} already has invoice {made.invoice_number} for {cards.money_text(amount)}, dated {cards.day(made.date)}, from a recurring invoice. Do you want both?"


# -- who gets it ---------------------------------------------------------------


@dataclass
class Mail:
    to: str
    cc: str
    problem: str | None  # why it cannot be emailed at all
    test: str | None  # the address everything goes to in upstream's test mode


_NO_CHOICE = SimpleNamespace(recipient=None, cc=None)


def mail_for(db, rule, rec) -> Mail:
    """`rule`: the schedule's choice, or None where none was made."""
    from app.services import contacts, email_service

    rule = rule or _NO_CHOICE
    to, copies = contacts.send_addresses(db, rec.customer, "invoice")
    to = rule.recipient or to
    cc = rule.cc if rule.cc is not None else ", ".join(a for a in copies if a.lower() != to.lower())
    bad = email_service.bad_addresses(to) + email_service.bad_addresses(cc)
    problem = None
    if not to:
        problem = f"There is no email address for {rec.customer.name}."
    elif bad:
        problem = f"This is not an email address: {bad[0]}."
    else:
        smtp = email_service._get_smtp_settings(db)
        if not smtp.get("smtp_host") or not (smtp.get("smtp_from_email") or smtp.get("smtp_user")):
            problem = "Email is not set up yet: Settings, Email (SMTP)."
    return Mail(to, cc, problem, email_service.email_test_address(db))


def _set_of(addresses) -> set:
    from app.services.email_service import parse_addresses

    return {a.lower() for a in parse_addresses(addresses)[0]}


def _drop_own(db, rule, rec) -> None:
    """The customer's own addresses are not kept with the choice: it follows
    them, and moved() sees when they change. Kept is only what was typed."""
    from app.services import contacts

    to, copies = contacts.send_addresses(db, rec.customer, "invoice")
    if _set_of(rule.recipient) == _set_of(to):
        rule.recipient = None
    main = _set_of(rule.recipient or to)
    if rule.cc and _set_of(rule.cc) - main == _set_of(copies) - main:
        rule.cc = None


def _pair(to, cc) -> str:
    return json.dumps([to or "", cc or ""])


def moved(rule, mail: Mail) -> str | None:
    """What is different from the addresses the person agreed to."""
    to, cc = json.loads(rule.agreed or _pair("", ""))
    said = []
    if to.lower() != mail.to.lower():
        said.append(f"The customer's email address changed from {to or 'none'} to {mail.to} after this was allowed.")
    if _set_of(cc) != _set_of(mail.cc):
        said.append(f"The copies went to {cc or 'nobody'} when this was allowed, and go to {mail.cc or 'nobody'} now.")
    return " ".join(said) or None


def content_of(rec) -> str:
    """What the person agreed to when they chose "auto", the addresses apart.
    created_at, because a deleted schedule's number is used again."""
    import hashlib

    said = [
        str(getattr(rec, k))
        for k in ("created_at", "customer_id", "frequency", "start_date", "end_date", "terms", "payment_term_id",
                  "tax_rate", "notes", "class_id", "job_id", "no_online_payment")
    ]
    said += [[str(getattr(line, k)) for k in ("item_id", "description", "quantity", "rate", "is_taxable")] for line in rec.lines]
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


def standing(db, rule, rec, mail: Mail) -> str | None:
    """Why this schedule cannot run by itself until a person has seen to it."""
    if daily.off():
        return daily.OFF
    if rule.suspended:
        return rule.suspended
    if _person(db, rule.set_by) is None:
        return f"{rule.set_by or 'Whoever'} allowed this and can no longer approve entries. Someone else has to choose it again."
    if rule.content_hash != content_of(rec):
        return "The schedule changed after this was allowed. Look at it and choose it again."
    if rule.ends_on and rec.next_due.isoformat() > rule.ends_on:
        return f"This was allowed until {cards.day(rule.ends_on)}."
    if mail.problem:
        return mail.problem
    if why := moved(rule, mail):
        return why
    if mail.test is not None:
        return "Email test mode is on (Settings, Email), so nothing would reach the customer."
    return other_tax(db, rule, rec)


def _person(db, username):
    from app.models.users import User

    user = db.query(User).filter(User.username == username).first()
    if user is None or not user.is_active or user.role not in ("admin", "bookkeeper"):
        return None
    return None if user.expires_on is not None and date.today() > user.expires_on else user


# -- the choice ----------------------------------------------------------------


def _schedule(db, recurring_id: int, lock: bool = False):
    from app.models.recurring import RecurringInvoice

    q = db.query(RecurringInvoice).filter(RecurringInvoice.id == recurring_id)
    rec = (q.with_for_update() if lock else q).first()
    if rec is None:
        raise proposals.Refused("There is no such recurring invoice.", 404)
    return rec


def rules() -> dict:
    """{recurring id: the choice made for it}, with why "auto" asks for now,
    and where its invoices go. One without a choice waits for a press."""
    from app.models.recurring import RecurringInvoice
    from app.services import contacts

    with store.read() as c:
        chosen = {} if c is None else {r.recurring_id: r for r in c.execute(sa.select(R))}
        last = {} if c is None else {r.recurring_id: r for r in c.execute(sa.select(L).order_by(L.c.started_at))}
    held = daily.OFF if daily.off() else PAUSED if store.setting("paused") == "1" else None
    out = {}
    with database.SessionLocal() as db:
        for rec in db.query(RecurringInvoice):
            rule = chosen.get(rec.id)
            if rule is None:
                rule = SimpleNamespace(recurring_id=rec.id, mode="press", max_amount=None, ends_on=None, recipient=None, cc=None, set_by=None, set_at=None)
            if rec.customer is not None:
                mail = mail_for(db, rule, rec)
                own_to, copies = contacts.send_addresses(db, rec.customer, "invoice")
                sent = last.get(rec.id)
                out[rule.recurring_id] = {
                    **{k: getattr(rule, k) for k in ("mode", "max_amount", "ends_on", "recipient", "cc", "set_by", "set_at")},
                    "suspended": None if rule.mode == "press" else held or (standing(db, rule, rec, mail) if rule.mode == "auto" else None),
                    "off": held is not None,  # for every schedule, whatever was chosen for it
                    # of the last invoice, when it went out: a copy the mail server refused
                    "note": sent.detail if sent is not None and sent.state == "sent" and sent.started_at >= (rule.set_at or "") else None,
                    "sends_to": mail.to,
                    "sends_cc": mail.cc,
                    "own_to": own_to,
                    "own_cc": ", ".join(copies),
                }
    return out


def choose(recurring_id: int, wanted: dict, actor: str) -> dict:
    """Save the choice. Cards that wait for this schedule are taken back, to
    be made anew under it, and an earlier "not now" no longer counts."""
    from app.services import email_service

    if wanted["mode"] != "press" and daily.off():
        raise proposals.Refused(daily.OFF)
    rule = SimpleNamespace(**wanted, recurring_id=recurring_id, set_by=actor, set_at=store.now(), suspended=None, content_hash=None, agreed=None, asked=None)
    bad = email_service.bad_addresses(rule.recipient) + email_service.bad_addresses(rule.cc)
    if bad:
        raise proposals.Refused(f"This is not an email address: {bad[0]}.", 422)
    if len(email_service.parse_addresses(rule.recipient)[0]) > 1:
        raise proposals.Refused("Give one address here. The others are copies.", 422)
    with database.SessionLocal() as db:
        rec = _schedule(db, recurring_id)
        if rec.lease_id is not None and rule.mode != "press":
            raise proposals.Refused(OF_A_LEASE)
        rule.company_rate = str(company_rate(db))  # whoever saves it has seen what it bills
        _drop_own(db, rule, rec)
        if rule.mode == "auto":
            if not rule.max_amount:
                raise proposals.Refused("Say the most an invoice may come to and still go out by itself.", 422)
            mail = mail_for(db, rule, rec)
            rule.content_hash, rule.agreed = content_of(rec), _pair(mail.to, mail.cc)
            why = standing(db, rule, rec, mail)
            if why:
                raise proposals.Refused(why, 422)
    _made_elsewhere(recurring_id)  # since the choice that is replaced here: the new one would not count them
    with store.write() as c:
        made = sa.select(L.c.key).where(L.c.key == P.c.subject).exists()  # its invoice exists: the card is about the email
        _take_back(c, P.c.subject.like(f"recurring:{recurring_id}:%") & ~made, "The choice for this schedule was saved again.")
        rule.since = c.execute(sa.select(sa.func.max(P.c.id))).scalar() or 0
        c.execute(sa.delete(R).where(R.c.recurring_id == recurring_id))
        c.execute(sa.insert(R).values(**vars(rule)))
        store.note(c, "schedule_rule", None, actor, recurring_id=recurring_id, **{**wanted, "recipient": rule.recipient, "cc": rule.cc, "agreed": rule.agreed})
    daily.wake()
    return rules()[recurring_id]


def skip(recurring_id: int, occurrence: str, actor: str) -> str:
    """The schedule moves on without this invoice; the next date. Upstream
    has no such thing: its next_due is moved by the generator alone."""
    from app.services.recurring_service import _advance_next_due, anchor_day_of

    with database.SessionLocal() as db:
        rec = _schedule(db, recurring_id, lock=True)
        if rec.next_due.isoformat() != occurrence:
            raise proposals.Refused(f"Only the next one can be skipped, and that is {cards.day(rec.next_due)}.")
        rec.next_due = _advance_next_due(rec.next_due, rec.frequency, anchor_day_of(rec))
        following = rec.next_due.isoformat()
        db.commit()
    with store.write() as c:
        _take_back(c, P.c.subject == key_of(recurring_id, occurrence), "You skipped this one.")
        store.note(c, "schedule_skipped", None, actor, recurring_id=recurring_id, occurrence=occurrence)
    proposals.look_at_the_others(f"recurring:{recurring_id}")
    daily.wake()
    return following


def _take_back(c, which, why: str) -> None:
    """Close waiting cards. Nobody decided it, so decided_by stays empty:
    that tells it from a person's "not now"."""
    for row in c.execute(sa.select(P.c.id, P.c.ref).where(which, P.c.state.in_(proposals.WAITING))).all():
        c.execute(sa.update(P).where(P.c.id == row.id).values(state="rejected", reason=why, open_hash=None, decided_at=store.now(), decided_by=None))
        store.note(c, "taken_back", row.ref, "system", why=why)


# -- cards a person asked the assistant for -----------------------------------

AT_ONCE = 25  # cards of one request


def ahead(through: date) -> list[dict]:
    """Each installment due by that day, by schedules, the first ones first:
    {recurring_id, occurrence, customer, amount, frequency, why}. `why`: why
    no card is made for it, or None."""
    from app.models.recurring import RecurringInvoice
    from app.services.recurring_service import frequency_label

    with store.read() as c:
        modes = {} if c is None else dict(c.execute(sa.select(R.c.recurring_id, R.c.mode)).all())
        begun = set() if c is None else {k for (k,) in c.execute(sa.select(L.c.key))}
        waiting = {} if c is None else dict(c.execute(sa.select(P.c.subject, P.c.ref).where(P.c.subject.like("recurring:%"), P.c.state.in_(store.OPEN))).all())
    out = []
    with database.SessionLocal() as db:
        for rec in db.query(RecurringInvoice).order_by(RecurringInvoice.next_due, RecurringInvoice.id):
            if rec.customer is None:
                continue
            for occurrence in installments(rec, through):
                key, why, there = key_of(rec.id, occurrence), None, None
                if rec.lease_id is not None:
                    why = OF_A_LEASE
                elif modes.get(rec.id) == "auto":
                    why = "It goes out by itself on that day."
                elif there := waiting.get(key):
                    why = "It waits in the Inbox already."
                elif key in begun:
                    why = "It was made already."
                books = cards.Books(db, [generate(rec.id, occurrence)])
                out.append({
                    "recurring_id": rec.id, "occurrence": occurrence, "customer": rec.customer.full_name, "amount": books.priced(books.main).total,
                    "frequency": frequency_label(rec.frequency), "why": why, "ref": there,
                })
    return sorted(out, key=lambda r: (r["occurrence"], r["recurring_id"]))


def make_one(recurring_id: int, occurrence: str, actor: str, wish: str) -> tuple[str, bool]:
    """The card of an installment, as the 15-minute run would make it, but
    also for one that has no choice, or is not due yet."""
    from app.models.recurring import RecurringInvoice

    with store.read() as c:
        rule = c and c.execute(sa.select(R).where(R.c.recurring_id == recurring_id)).first()
        restored = c is not None and store._get(c, "restored_at") or None
    restored = datetime.fromisoformat(restored).astimezone().date().isoformat() if restored else ""
    with database.SessionLocal() as db:
        mail = mail_for(db, rule, db.get(RecurringInvoice, recurring_id))
    note = None
    if occurrence <= restored:
        note = store.MAY_HAVE_IT
    elif mail.problem:
        note = f"{mail.problem} {NOT_EMAILED}"
    elif mail.test is not None:
        note = f"Email test mode is on: this goes to {mail.test or 'nobody'}, not to the customer."
    together = rule is not None and rule.mode == "ask" and occurrence <= date.today().isoformat() and note is None
    return proposals.save(
        steps_for(recurring_id, occurrence, mail),
        origin="schedule", proposer=actor, note=note, subject=key_of(recurring_id, occurrence), tier="batch" if together else "single", wish=wish,
    )


# -- a card, approved ----------------------------------------------------------


def _step(path: str, template: str, body) -> dict:
    return {"method": "POST", "template": template, "path": path, "query": [], "body": body}


def _mail_steps(invoice, mail: Mail) -> list[dict]:
    """The addresses the card shows are the ones it sends to."""
    return [
        _step(f"/api/invoices/{invoice}/email", "/api/invoices/{invoice_id}/email", {"recipient": mail.to, "cc": mail.cc}),
        _step(f"/api/invoices/{invoice}/send", "/api/invoices/{invoice_id}/send", None),
    ]


def generate(recurring_id: int, occurrence: str) -> dict:
    return _step(f"/api/recurring/{recurring_id}/generate", "/api/recurring/{rec_id}/generate", {"occurrence": occurrence})


def steps_for(recurring_id: int, occurrence: str, mail: Mail) -> list[dict]:
    return [generate(recurring_id, occurrence)] + ([] if mail.problem else _mail_steps("$1.invoice_ids.0", mail))


def claim(c, item: dict) -> None:
    """In the transaction that marks a schedule's card as being approved:
    from here on nothing else makes or emails this installment."""
    from app.services.auth import BOOT_ID

    key = item["subject"] or ""
    if not key.startswith("recurring:"):
        return
    _, recurring_id, occurrence = key.split(":")
    now = {"boot_id": BOOT_ID, "started_at": store.now(), "finished_at": None, "origin": "card"}
    row = c.execute(sa.select(L).where(L.c.key == key)).first()
    if row is None:
        due = c.execute(sa.text("SELECT next_due FROM recurring_invoices WHERE id = :id"), {"id": int(recurring_id)}).scalar()
        if due is not None and str(due) < occurrence:
            raise proposals.Refused(f"The one due {cards.day(str(due))} comes first. Approve it, or skip it on the Recurring Invoices page.")
        c.execute(
            sa.insert(L).values(
                key=key, recurring_id=int(recurring_id), occurrence=occurrence, state="making",
                day=date.today().isoformat(), amount=item["amount"], **now,
            )
        )
    elif row.state in ("making", "sending"):
        raise proposals.Refused("PraxeumBooks is sending this one just now. Look again in a few minutes.")
    elif row.state == "sent" and any(s["template"].endswith("/email") and s["state"] != "applied" for s in item["steps"]):
        raise proposals.Refused("This invoice has been emailed already.")
    elif row.state != "sent":
        if row.origin == "stopped":  # still the one that stopped them all
            now["origin"] = row.origin
        c.execute(sa.update(L).where(L.c.key == key).values(state="sending", **now))


def concluded(c, card) -> None:
    """In the transaction that says what became of a card: the same, for the
    ledger."""
    if not (card.subject or "").startswith("recurring:"):
        return
    T = store.steps
    steps = {s.template.rsplit("/", 1)[1]: s for s in c.execute(sa.select(T).where(T.c.proposal_id == card.id))}
    make, mail = steps.get("generate"), steps.get("email")
    here = L.c.key == card.subject
    if make is not None and make.state in ("waiting", "failed"):
        c.execute(sa.delete(L).where(here))  # nothing was made: it can be tried again
        return
    said = {"waiting": "made", "applied": "sent", "failed": "failed"}
    values = {"finished_at": store.now(), "state": said.get(mail.state, "unclear") if mail is not None else "made"}
    if mail is not None:
        values.update(recipient=(json.loads(mail.body) or {}).get("recipient"), detail=mail.error)
    if make is not None:
        if make.state != "applied":
            values["state"] = "unclear"
        values["invoice_id"] = ((json.loads(make.answer or "null") or {}).get("invoice_ids") or [None])[0]
        if values["state"] == "sent":
            # the yes to the new address that this card asked about: the
            # schedule goes on with it by itself
            went = json.loads(mail.body) or {}
            asked = (R.c.recurring_id == int(card.subject.split(":")[1])) & (R.c.asked == _pair(went.get("recipient"), went.get("cc")))
            c.execute(sa.update(R).where(asked).values(agreed=R.c.asked, asked=None))
        if make.state == "applied" and (rate := next((x["rate"] for x in json.loads(card.checks or "[]") if x["code"] == "tax_rate"), None)):
            # the one question about a choice of an older version. A rate that
            # changed since is asked about until the choice is saved again.
            c.execute(sa.update(R).where(R.c.recurring_id == int(card.subject.split(":")[1]), R.c.company_rate.is_(None)).values(company_rate=rate))
    c.execute(sa.update(L).where(here).values(**values))
    if values["state"] == "sent" and c.execute(sa.select(L.c.origin).where(here)).scalar() in _BY_ITSELF:
        _go_on(c)


# -- the unattended run --------------------------------------------------------


def run(stopping=lambda: False) -> None:
    """Everything due in the company this is called for, one thing at a time,
    each asked about anew: a pause or a restore stops it between two."""
    with store.read() as c:
        if c is None:
            return
        ids = [i for (i,) in c.execute(sa.select(R.c.recurring_id).where(R.c.mode.in_(("ask", "auto"))).order_by(R.c.recurring_id))]
    for job in (_recover, *(partial(_look_after, i) for i in ids), _made_elsewhere, _offer_unsent):
        if stopping() or not _may_run():
            return
        try:
            job()
        except Exception:
            log.exception("A recurring invoice could not be looked after")


def _may_run() -> bool:
    from app.services import accountants_copy, auth

    if store.setting("paused") == "1" or auth.restore_under_way():
        return False
    with database.SessionLocal() as db:
        # the gate keeps these for a request; nothing keeps them for us
        return accountants_copy.mode_of(db) is None


def _look_after(recurring_id: int) -> None:
    from app.models.recurring import RecurringInvoice
    from app.services import auth

    with store.read() as c:
        rule = c.execute(sa.select(R).where(R.c.recurring_id == recurring_id)).first()
        restored = store._get(c, "restored_at")
        # as a day here, which is what a due date is: it is noted in UTC
        restored = datetime.fromisoformat(restored).astimezone().date().isoformat() if restored else ""
        by_itself = (L.c.origin == "auto") & ~L.c.key.contains(":invoice-")  # those were made elsewhere
        today = c.execute(sa.select(sa.func.count()).where(by_itself, L.c.day == date.today().isoformat())).scalar()
        no = P.c.subject.like(f"recurring:{recurring_id}:%") & (P.c.state == "rejected") & P.c.decided_by.is_not(None)
        refused = {s for (s,) in c.execute(sa.select(P.c.subject).where(no))}
    if rule is None:  # taken away a moment ago
        return
    with database.SessionLocal() as db:
        rec = db.get(RecurringInvoice, recurring_id)
        due = installments(rec) if rec is not None else []
        _take_back_stale(recurring_id, due, rec and rec.next_due.isoformat())
        if rec is None:
            with store.write() as c:
                c.execute(sa.delete(R).where(R.c.recurring_id == recurring_id))
        if rec is not None:
            _same_rate(db, rule, rec)
        if not due:
            return
        mail = mail_for(db, rule, rec)
        asked_before = _take_back_unmailed(recurring_id, mail)
        why = standing(db, rule, rec, mail) if rule.mode == "auto" else None
        new_address = bool(why) and why == moved(rule, mail)
        late = None  # it waits for a person, but nothing about it is unusual
        if due[0] <= restored:
            new_address = False  # this comes first, and a yes to it says nothing about the next ones
            why = store.MAY_HAVE_IT
        elif rule.mode == "auto" and not why:
            if key_of(recurring_id, due[0]) in refused:  # a choice saved again is no yes to it
                why = f"You said not this to the one due {cards.day(due[0])} before, so you are asked again."
            elif len(due) > 1:
                late = f"{len(due)} invoices of this schedule are due, so they wait for you."
            elif due[0] < (date.today() - timedelta(days=OLDEST)).isoformat():
                late = f"This has been due since {cards.day(due[0])}, so it waits for you."
            elif asked_before:
                late = "This one can be emailed now. You were asked about it before, so it still waits for you."
            elif today >= A_DAY:
                late = f"{A_DAY} invoices went out by themselves today. The others wait for you."
            elif auth.password_is_set(db) and not daily.someone_signed_in():
                return  # as upstream's own run: not before someone has signed in
            elif (owed := owed_by(db, rec, rec.next_due)) < date.today():
                why = late_already(rec.next_due, owed)
            else:
                role = _person(db, rule.set_by).role
    if rule.mode == "auto" and not why and not late:
        total, why = _within_limit(rule, due[0])
        if not why:
            # the same checks as on a card, which the person would have seen
            found = proposals.looked_at(steps_for(recurring_id, due[0], mail), "schedule")[1]
            if any(f["code"] == "not_next" for f in found):  # someone made it a moment ago
                return
            why = proposals.judge("batch", found)[1]
        why = why or _send_by_itself(rule, role, due[0], total, mail)
        if not why:
            return
    if mail.problem:
        why = f"{mail.problem} {NOT_EMAILED}"
    elif mail.test is not None and not why:
        why = f"Email test mode is on: this goes to {mail.test or 'nobody'}, not to the customer."
    elif new_address:
        why += " If you say yes, the next ones go there by themselves."
        asked = _pair(mail.to, mail.cc)
        if rule.asked != asked:
            with store.write() as c:
                c.execute(sa.update(R).where(R.c.recurring_id == recurring_id, R.c.set_at == rule.set_at).values(asked=asked))
    _make_cards(rule, due, mail, why or late, "single" if why else "batch")


def _not_now(rule):
    """A person's "not this" holds until the choice is saved again."""
    return (P.c.state == "rejected") & P.c.decided_by.is_not(None) & (P.c.id > (rule.since or 0))


def _make_cards(rule, due: list[str], mail: Mail, note: str | None, tier: str) -> None:
    for occurrence in due:
        key = key_of(rule.recurring_id, occurrence)
        with store.read() as c:
            if c.execute(sa.select(L.c.key).where(L.c.key == key)).first():
                continue
            if c.execute(sa.select(P.c.id).where(P.c.subject == key, P.c.state.in_(store.OPEN) | _not_now(rule))).first():
                continue
        proposals.save(
            steps_for(rule.recurring_id, occurrence, mail),
            origin="schedule", proposer=rule.set_by, note=note, subject=key, tier=tier,
        )


def _take_back_stale(recurring_id: int, due: list[str], next_due: str | None = None) -> None:
    """Cards whose invoice was made on the Recurring Invoices page meanwhile,
    or whose schedule was paused or ended. One that a person asked the
    assistant for ahead of its day waits for that day, or for their yes."""
    with store.read() as c:
        made = sa.select(L.c.key).where(L.c.key == P.c.subject).exists()
        which = P.c.subject.like(f"recurring:{recurring_id}:%") & P.c.state.in_(proposals.WAITING) & ~made
        waiting = c.execute(sa.select(P.c.subject, P.c.wish).where(which)).all()
    old = [s for s, wish in waiting if (on := s.rsplit(":", 1)[1]) not in due and not (wish and next_due and on >= next_due)]
    if old:
        why = "This invoice has been made already, or its schedule was stopped."
        with store.write() as c:
            _take_back(c, P.c.subject.in_(old) & ~made, why)


def _take_back_unmailed(recurring_id: int, mail: Mail) -> bool:
    """Cards that make the invoice without an email, for a reason that is
    gone: _make_cards makes them anew, as things are now."""
    # what a person asked for is not made anew by itself, so it stays
    which = P.c.subject.like(f"recurring:{recurring_id}:%") & P.c.note.contains(NOT_EMAILED) & P.c.wish.is_(None)
    if mail.problem:
        which &= ~P.c.note.contains(mail.problem, autoescape=True)
    with store.read() as c:
        if c.execute(sa.select(P.c.id).where(which, P.c.state.in_(proposals.WAITING))).first() is None:
            return False
    with store.write() as c:
        _take_back(c, which, "It said why the invoice could not be emailed, and that has changed.")
    return True


def _within_limit(rule, occurrence: str) -> tuple[str | None, str | None]:
    """(what the invoice comes to, why a person has to look)."""
    try:
        total = preview(rule.recurring_id, occurrence)["total"]
    except HTTPException as exc:
        return None, str(exc.detail)
    except sa.exc.OperationalError:  # the file is busy: the next look will do
        raise
    except Exception:
        log.exception("Recurring invoice %s could not be worked out", rule.recurring_id)
        return None, "PraxeumBooks could not work out this invoice. Open the schedule and look at it."
    if Decimal(total) > Decimal(rule.max_amount):
        return total, f"This invoice comes to {cards.money_text(total)}, over your limit of {cards.money_text(rule.max_amount)}."
    return total, None


def _send_by_itself(rule, role: str, occurrence: str, total: str, mail: Mail) -> str | None:
    """Make, email and mark one invoice. The answer is why a person has to do
    it instead; None when it is done, is someone else's, or has become
    _offer_unsent's."""
    from app.models.invoices import Invoice
    from app.routes.recurring import generate_one
    from app.services.auth import BOOT_ID
    from app.services.recurring_service import InstallmentBusy, InstallmentTaken

    key, since = key_of(rule.recurring_id, occurrence), store.now()
    with store.write() as c:
        if c.execute(sa.select(P.c.id).where(P.c.subject == key, P.c.state.in_(store.OPEN) | _not_now(rule))).first():
            return None
        if c.execute(sa.select(L.c.key).where(L.c.key == key)).first():
            return None
        c.execute(
            sa.insert(L).values(
                key=key, recurring_id=rule.recurring_id, occurrence=occurrence, state="making", origin="auto",
                day=date.today().isoformat(), recipient=mail.to, amount=total, boot_id=BOOT_ID, started_at=since,
            )
        )
    with database.SessionLocal() as db:
        # the change log names who allowed it, and that they were not there
        db.info["acting_username"] = f"{rule.set_by} (schedule)"
        try:
            made = generate_one(rule.recurring_id, dated=None, occurrence=date.fromisoformat(occurrence), data=None, db=db)
            invoice = db.get(Invoice, made["invoice_ids"][0])
            invoice_id, number, came_to = invoice.id, invoice.invoice_number, invoice.total
        except Exception as exc:
            db.rollback()
            # someone pressed Generate, so it is theirs; or the file is busy,
            # and the next look will do
            if isinstance(exc, (InstallmentTaken, InstallmentBusy)):
                with store.write() as c:
                    c.execute(sa.delete(L).where(L.c.key == key, L.c.state == "making", L.c.started_at == since))
                return None
            if not isinstance(exc, HTTPException):
                log.exception("Recurring invoice %s could not be made", rule.recurring_id)
            if _was_it_made(key, rule.recurring_id, occurrence):
                return None
            return str(exc.detail) if isinstance(exc, HTTPException) else "PraxeumBooks could not make this invoice. Open the schedule and look at it."
        if not _write_down(key, was="making", since=since, state="made", invoice_id=invoice_id, amount=str(came_to)):
            return None
        if came_to != Decimal(total):
            _write_down(key, detail=f"It came to {cards.money_text(came_to)}, not the {cards.money_text(total)} worked out before.")
            return None
        if not _write_down(key, was="made", since=since, state="sending"):
            return None
        state, error = _email(db, invoice_id, mail, rule, role)
        _emailed(db, key, invoice_id, number, state, error, rule.set_by)
    return None


def _write_down(key: str, was: str | None = None, since: str | None = None, **values) -> bool:
    """With `was`: only a row still as this run left it. False when it took
    so long that it was seen to as left behind (_recover); then the email is
    a card's matter, and sending it here as well could send it twice."""
    here = L.c.key == key
    if was is not None:
        here &= (L.c.state == was) & (L.c.started_at == since) & (L.c.origin == "auto")
    with store.write() as c:
        return c.execute(sa.update(L).where(here).values(**values)).rowcount == 1


def _email(db, invoice_id: int, mail: Mail, rule, role: str) -> tuple[str, str | None]:
    """The route's own function, called directly: there is no sign-in to send
    a request with, and one must not be made up."""
    from app.routes.invoices.documents import _EmailInvoiceRequest, email_invoice

    at = urlsplit(rule.base_url)  # where the link to pay leads
    request = Request(
        {
            "type": "http", "method": "POST", "scheme": at.scheme, "path": "/", "root_path": at.path.rstrip("/"), "query_string": b"",
            "headers": [(b"host", at.netloc.encode("latin-1"))], "server": (at.hostname, at.port or (443 if at.scheme == "https" else 80)),
            "client": ("127.0.0.1", 0), "session": {"authenticated": True, "username": rule.set_by, "role": role}, "state": {},
        }
    )
    before = checks.last_email()
    try:
        status, said = 200, email_invoice(invoice_id, _EmailInvoiceRequest(recipient=mail.to, cc=mail.cc), request, db)
    except HTTPException as exc:
        status, said = exc.status_code, {"detail": exc.detail}
    except Exception:
        log.exception("Invoice %s: the email ended in an error", invoice_id)
        status, said = 500, {}
    db.rollback()
    answer = replay.Answer(status, [], json.dumps(said, default=str).encode())
    return checks.email_outcome(f"/api/invoices/{invoice_id}/email", before, answer)


def _emailed(db, key: str, invoice_id: int, number, state: str, error: str | None, actor) -> None:
    """Write down what became of the email. Anything but "sent" stops every
    schedule of this company: the next one would meet the same trouble."""
    from app.models.invoices import Invoice, InvoiceStatus
    from app.routes.invoices.lifecycle import mark_invoice_sent
    from app.services.email_errors import note_for_last_send

    if state == "applied":
        with store.write() as c:
            c.execute(sa.update(L).where(L.c.key == key).values(state="sent", detail=None, finished_at=store.now()))
            store.note(c, "sent_by_itself", None, actor, key=key, invoice_id=invoice_id, number=number)
        if db.get(Invoice, invoice_id, populate_existing=True).status == InvoiceStatus.OPEN:
            mark_invoice_sent(invoice_id, db)
        if refused := note_for_last_send(db, "invoice", invoice_id):  # a copy; shown with the schedule
            _write_down(key, detail=refused)
        return
    how = "did not go out" if state == "failed" else "may or may not have gone out"
    with store.write() as c:
        c.execute(sa.update(L).where(L.c.key == key).values(state=state, detail=error, finished_at=store.now()))
        _stop_all(c, f"{STOPPED}{number} {how}. Send it from its own card, or void the invoice, and the others go on by themselves.")


_BY_ITSELF = ("auto", "stopped")


def _go_on(c) -> None:
    """An email that stopped them all has gone out by a person's yes, or its
    invoice is void: what each schedule was allowed to do counts again. Not
    while another one is open. One that failed before a choice was saved was
    known to whoever saved it."""
    open_ones = c.execute(sa.select(L.c.finished_at, L.c.started_at).where(L.c.origin.in_(_BY_ITSELF), L.c.state.in_(("failed", "unclear")))).all()
    last = max((r.finished_at or r.started_at for r in open_ones), default="")
    if c.execute(sa.update(R).where(R.c.mode == "auto", R.c.suspended.startswith(STOPPED), R.c.set_at > last).values(suspended=None)).rowcount:
        # what became a card meanwhile stays one, but not for that reason
        waiting = P.c.subject.like("recurring:%") & P.c.state.in_(proposals.WAITING) & P.c.note.startswith(STOPPED)
        c.execute(sa.update(P).where(waiting).values(note="This one came due while the emails were stopped, so it waits for you."))
        store.note(c, "schedules_go_on", None, "system")


def _stop_all(c, why: str) -> None:
    c.execute(sa.update(R).where(R.c.mode == "auto", R.c.suspended.is_(None)).values(suspended=why))
    store.note(c, "schedules_stopped", None, "system", why=why)


# -- what an earlier run left behind -------------------------------------------


def _was_it_made(key: str, recurring_id: int, occurrence: str) -> bool:
    """A claim whose end is not known. The schedule has moved on exactly when
    the invoice was made: upstream commits both together."""
    from app.models.invoices import Invoice
    from app.models.recurring import RecurringInvoice

    day = date.fromisoformat(occurrence)
    with database.SessionLocal() as db:
        rec = db.get(RecurringInvoice, recurring_id)
        made = rec is not None and rec.next_due > day
        ids = [i for (i,) in db.query(Invoice.id).filter(Invoice.recurring_invoice_id == recurring_id, Invoice.date == day)] if made else []
    with store.write() as c:
        here = L.c.key == key
        if not made:
            c.execute(sa.delete(L).where(here))
        elif len(ids) == 1:
            c.execute(sa.update(L).where(here).values(state="made", invoice_id=ids[0]))
        else:
            c.execute(sa.update(L).where(here).values(state="unclear", finished_at=store.now()))
            _stop_all(c, f"Stopped: it is not clear whether the invoice due {cards.day(day)} was made. Look for it under Invoices, then save this choice again.")
    return made


def _recover() -> None:
    """Rows the unattended run began and did not end: the app was stopped, or
    the company file was too busy to write down what came of it. (A card's are
    settled with the card, proposals.settle.)"""
    from app.models.invoices import Invoice

    with store.read() as c:
        left = c.execute(
            sa.select(L).where(
                L.c.origin == "auto", L.c.state.in_(("making", "sending")),
                L.c.started_at < proposals._minutes_ago(LEFT_BEHIND),
            )
        ).all()
    for row in left:
        if row.state == "making":
            _was_it_made(row.key, row.recurring_id, row.occurrence)
            continue
        state, error = checks.email_outcome(f"/api/invoices/{row.invoice_id}/email", None, None, since=row.started_at)
        with database.SessionLocal() as db:
            invoice = db.get(Invoice, row.invoice_id)
            db.info["acting_username"] = "system"
            _emailed(db, row.key, row.invoice_id, invoice.invoice_number if invoice else "?", state, error, "system")


def _made_elsewhere(only: int | None = None) -> None:
    """Invoices of these schedules (or of one) that Enter All Due, the server's cron or a
    press on Generate made since the choice, and nobody has sent: a row for
    each, so that _offer_unsent asks about it, once."""
    from app.models.invoices import Invoice, InvoiceStatus

    with store.read() as c:
        if c is None:
            return
        chosen = c.execute(sa.select(R).where(R.c.mode.in_(("ask", "auto")), sa.true() if only is None else R.c.recurring_id == only)).all()
        known = {i for (i,) in c.execute(sa.select(L.c.invoice_id).where(L.c.invoice_id.is_not(None)))}
    for rule in chosen:
        with database.SessionLocal() as db:
            unsent = db.query(Invoice).filter(Invoice.recurring_invoice_id == rule.recurring_id, Invoice.status == InvoiceStatus.OPEN)
            new = [
                {
                    # by its own number: its date need not be the installment's
                    "key": f"recurring:{rule.recurring_id}:invoice-{i.id}", "occurrence": i.date.isoformat(),
                    "invoice_id": i.id, "recipient": mail_for(db, rule, i).to, "amount": str(i.total), "started_at": made,
                }
                for i in unsent
                if i.id not in known and i.created_at and (made := _utc(i.created_at)) >= rule.set_at
            ]
        for row in new:
            with store.write() as c:
                # an invoice a run or a card is making now, or may have made,
                # has a row that does not name it yet
                theirs = (L.c.recurring_id == rule.recurring_id) & L.c.invoice_id.is_(None)
                theirs &= L.c.state.in_(("making", "sending")) | (L.c.occurrence == row["occurrence"])
                if c.execute(sa.select(L.c.key).where((L.c.invoice_id == row["invoice_id"]) | theirs)).first() is None:
                    c.execute(sa.insert(L).values(**row, recurring_id=rule.recurring_id, state="made", origin="auto", day=date.today().isoformat()))


def _utc(moment: datetime) -> str:
    """As store.now() writes it. SQLite gives a time back without its zone."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")


def _offer_unsent() -> None:
    """An invoice that was made but not surely emailed: a card to send it, or
    to leave it. Not when somebody has emailed it to the customer meanwhile,
    or voided it."""
    from app.models.email_log import EmailLog
    from app.models.invoices import Invoice, InvoiceStatus
    from app.services import contacts

    with store.read() as c:
        rows = c.execute(sa.select(L).where(L.c.state.in_(("made", "failed", "unclear")), L.c.invoice_id.is_not(None))).all()
        carded = {s for (s,) in c.execute(sa.select(P.c.subject).where(P.c.state.in_(proposals.WAITING)))}
        copies = dict(c.execute(sa.select(R.c.recurring_id, R.c.cc)).all())
        restored = store._get(c, "restored_at") or ""
    for row in rows:
        if row.origin not in _BY_ITSELF and row.key not in carded:
            continue
        with database.SessionLocal() as db:
            invoice = db.get(Invoice, row.invoice_id)
            gone = invoice is None or invoice.status == InvoiceStatus.VOID
            # a test, or a copy the owner sent to themselves, is not the customer's
            theirs = _set_of(row.recipient) | _set_of(invoice and contacts.send_addresses(db, invoice.customer, "invoice")[0])
            log_rows = db.query(EmailLog.recipient, EmailLog.subject).filter_by(entity_type="invoice", entity_id=row.invoice_id, status="sent")
            real = [_set_of(to) for to, subject in log_rows if not (subject or "").startswith("[Test mode, for ")]
            # with no address to compare with, or once a person marked it as sent, any other counts
            sent = any(real) if not theirs or (not gone and invoice.status != InvoiceStatus.OPEN) else any(to & theirs for to in real)
            if not gone and not sent and row.origin == "auto":
                rule = SimpleNamespace(recipient=row.recipient, cc=copies.get(row.recurring_id))
                mail = mail_for(db, rule, invoice)
                number = invoice.invoice_number
        if gone or sent:
            with store.write() as c:
                c.execute(sa.update(L).where(L.c.key == row.key).values(state="sent" if sent else "void", detail=None, finished_at=store.now()))
                if row.origin in _BY_ITSELF and row.state != "made":
                    _go_on(c)
                _take_back(c, P.c.subject == row.key, "This invoice was emailed or voided meanwhile.")
        elif row.origin == "auto":
            what = {
                "made": "was made, but not emailed.",
                "failed": "was made, but its email did not go out.",
                "unclear": "was made, but its email may or may not have gone out. Ask the customer before sending it again.",
            }[row.state]
            note = f"Invoice {number} {what} {row.detail or ''}".strip()
            if row.started_at <= restored:
                note += f" {store.MAY_HAVE_IT}"
            proposals.save(_mail_steps(row.invoice_id, mail), origin="schedule", note=note, proposer="schedule", subject=row.key, tier="single")
            _write_down(row.key, origin="card" if row.state == "made" else "stopped")  # from here on it is the card's matter


# -- what the Inbox says of them (routes.MORE) ---------------------------------

SHOWN = 20  # rows of one of these, at most
_kept: dict = {}  # (company, which) -> (what it was made from, the answer)


def _as_long_as_nothing_changed(which: str, work):
    """Every open window asks once a minute. All it depends on is in the change
    log, in our own evidence, or is an email, a run of upstream's or a new day."""
    from app.models.audit import AuditLog
    from app.models.email_log import EmailLog
    from app.services import scheduler

    with store.read() as c:
        ours = 0 if c is None else c.execute(sa.select(sa.func.max(store.evidence.c.id))).scalar()
    with database.SessionLocal() as db:
        newest = tuple(db.query(sa.func.max(column)).scalar() for column in (AuditLog.id, EmailLog.id))
        of = (date.today(), ours, newest, (scheduler.last_run() or {}).get("ran_at"), scheduler.enabled(db), daily.off())
        at = (database.served_company(), which)
        if _kept.get(at, (None,))[0] != of:
            _kept[at] = of, work(db)
        return _kept[at][1]


def waiting_for_you(request=None) -> dict | None:
    return _as_long_as_nothing_changed("due", _waiting_for_you)


def _waiting_for_you(db) -> dict | None:
    """What is due, and nothing makes a card for it or enters it: recurring
    invoices without a choice, bills and journal entries that only remind,
    and those that could not be entered by themselves."""
    from app.edition import memorized
    from app.services import memorized_service, scheduler

    with store.read() as c:
        cared_for = set() if c is None else {i for (i,) in c.execute(sa.select(R.c.recurring_id).where(R.c.mode.in_(("ask", "auto"))))}
        carded = set() if c is None else {s for (s,) in c.execute(sa.select(P.c.subject).where(P.c.subject.like("recurring:%"), P.c.state.in_(store.OPEN)))}
    if daily.off():
        cared_for = set()
    # upstream enters by itself in the company the app was started for alone
    runs_here = database.served_company() in (None, database.started_company_file()) and scheduler.enabled(db) and not daily.off()
    run = scheduler.last_run() if runs_here else None
    refused = {x["memorized_id"]: x["message"] for x in (run or {}).get("skipped", ()) if x.get("memorized_id")}
    rows = []
    for r in memorized_service.schedule_rows(db, due_only=True):
        why = None
        if daily.off() and r["next_date"] >= date.today():
            continue  # such a server has a script of its own for the day
        if r["kind"] == "invoice":
            if r["id"] in cared_for or key_of(r["id"], r["next_date"].isoformat()) in carded:
                continue
        elif r["mode"] == memorized_service.MODE_AUTO and runs_here:
            if run is None or r["next_date"].isoformat() > run["as_of"]:
                continue  # it is about to be entered
            why = refused.get(r["id"])
        rows.append({
            "kind": r["kind"], "id": r["id"], "name": (r["party"] if r["kind"] == "invoice" else None) or r["name"],
            "amount": str(r["amount"]), "date": r["next_date"].isoformat(), "why": why and why.partition(" was not entered: ")[2].partition(" If that is the same one, press ")[0], "same": bool(why and memorized.SAME in why),
        })
    return {"n": 1, "count": len(rows), "rows": rows[:SHOWN]} if rows else None


def went_out(request=None) -> dict | None:
    return _as_long_as_nothing_changed("went_out", _went_out)


def _went_out(db) -> dict | None:
    """What went out without anybody, in the last seven days. To be read, so
    it adds nothing to the number in the menu."""
    from app.models.invoices import Invoice

    e, since = store.evidence, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    with store.read() as c:
        said = [] if c is None else c.execute(sa.select(e.c.at, e.c.data).where(e.c.event == "sent_by_itself", e.c.at >= since).order_by(e.c.id.desc())).all()
        ids = {json.loads(r.data)["invoice_id"]: r.at for r in said}
        to = {} if not ids else dict(c.execute(sa.select(L.c.invoice_id, L.c.recipient).where(L.c.invoice_id.in_(ids))).all())
    found = {i.id: i for i in db.query(Invoice).filter(Invoice.id.in_(ids))} if ids else {}
    rows = [
        {"id": i, "number": found[i].invoice_number, "customer": found[i].customer.full_name, "amount": str(found[i].total), "at": at, "to": to.get(i)}
        for i, at in ids.items() if i in found
    ]
    total = sum((Decimal(r["amount"]) for r in rows), Decimal(0))
    return {"n": 0, "count": len(rows), "amount": str(total), "rows": rows[:SHOWN * 5]} if rows else None
