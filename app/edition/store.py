"""The edition's own records: tables named edition_* inside the company file.

Inside, so that a backup, a restore, encryption and a copy of the file carry
them without any code of ours, on SQLite and Postgres alike. They are made on
the first write, by this module: never by Alembic and never on upstream's
Base, so upstream's database version stays the only one. A company that does
not use the Inbox keeps a file like any other.

Rules that upstream's backup, restore and upgrade depend on: no foreign key to
one of upstream's tables, no trigger, no view.
"""

import json
import secrets
from contextlib import contextmanager
from datetime import datetime, timezone

import sqlalchemy as sa

from app import database

# 2: agreed and asked, with the schedules; 3: what the AI cost; 4: documents;
# 5: Tax season; 6: wishes, payment reminders, month end
SCHEMA = 6
MD = sa.MetaData()
_LOCK = 7264099  # the advisory lock on Postgres; upstream uses 7264013

meta = sa.Table(
    "edition_meta",
    MD,
    sa.Column("key", sa.String(60), primary_key=True),
    sa.Column("value", sa.Text),
)
# One row per AI connection that reads and proposes, by its token's hash: a
# label can be changed and the row's id says nothing after a restore.
ai_connections = sa.Table(
    "edition_ai_connections",
    MD,
    sa.Column("token_hash", sa.String(64), primary_key=True),
    sa.Column("token_id", sa.Integer, nullable=False),
    sa.Column("scope", sa.String(12), nullable=False),  # propose
    sa.Column("made_by", sa.String(100)),
    sa.Column("made_at", sa.String(32), nullable=False),
)
proposals = sa.Table(
    "edition_proposals",
    MD,
    sa.Column("id", sa.Integer, primary_key=True),
    # what a message calls it: an id comes round again after a restore
    sa.Column("ref", sa.String(12), nullable=False, unique=True),
    sa.Column("origin", sa.String(12), nullable=False),  # ai | schedule | document | bank
    sa.Column("proposer", sa.String(120)),  # the connection's label, or a username
    sa.Column("token_hash", sa.String(64)),
    sa.Column("kind", sa.String(30), nullable=False),
    sa.Column("tier", sa.String(10), nullable=False),  # batch | single | password
    sa.Column("state", sa.String(12), nullable=False, index=True),  # as proposals.py has them
    sa.Column("reason", sa.Text),  # why it needs a person, in one sentence
    sa.Column("note", sa.Text),  # the proposer's own words
    sa.Column("card", sa.Text),  # cards.describe(), JSON
    sa.Column("checks", sa.Text),  # checks.run(), JSON
    sa.Column("amount", sa.String(24)),
    sa.Column("content_hash", sa.String(64), nullable=False),
    # the content's hash while the item is open, then NULL: one open item for
    # the same request, however often an assistant sends it
    sa.Column("open_hash", sa.String(64), unique=True),
    sa.Column("subject", sa.String(80), index=True),  # e.g. recurring:12:2026-12-31
    sa.Column("document", sa.String(12), index=True),  # the paper it was made from, by its ref
    sa.Column("batch", sa.String(12), index=True),
    sa.Column("wish", sa.String(12)),  # the wish it was prepared for; no index: an old file would not get it
    sa.Column("made_at", sa.String(32), nullable=False),
    sa.Column("decided_at", sa.String(32)),
    sa.Column("decided_by", sa.String(100)),
    sqlite_autoincrement=True,
)
steps = sa.Table(
    "edition_steps",
    MD,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("proposal_id", sa.Integer, nullable=False, index=True),
    sa.Column("position", sa.Integer, nullable=False),  # from 1
    sa.Column("method", sa.String(8), nullable=False),
    sa.Column("template", sa.String(200), nullable=False),
    sa.Column("path", sa.String(400), nullable=False),
    sa.Column("query", sa.Text),  # JSON list of pairs
    sa.Column("body", sa.Text),  # JSON
    sa.Column("state", sa.String(10), nullable=False),  # waiting applying applied failed unclear undone
    # The audit log's id for everything this step writes, chosen before it is
    # sent: finding it there afterwards is the proof that the step was done.
    sa.Column("save_id", sa.String(32)),
    sa.Column("boot_id", sa.String(32)),
    sa.Column("started_at", sa.String(32)),
    sa.Column("status_code", sa.Integer),
    sa.Column("answer", sa.Text),  # the answer's own fields later steps use, JSON
    sa.Column("records", sa.Text),  # [[table, id], ...]
    sa.Column("error", sa.Text),
    sqlite_autoincrement=True,
)
evidence = sa.Table(
    "edition_evidence",
    MD,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("at", sa.String(32), nullable=False),
    sa.Column("event", sa.String(30), nullable=False),
    sa.Column("ref", sa.String(12), index=True),
    sa.Column("actor", sa.String(120)),
    sa.Column("data", sa.Text),
    sqlite_autoincrement=True,
)
schedule_rules = sa.Table(
    "edition_schedule_rules",
    MD,
    sa.Column("recurring_id", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("mode", sa.String(8), nullable=False),  # press | ask | auto
    sa.Column("max_amount", sa.String(24)),
    sa.Column("ends_on", sa.String(10)),
    sa.Column("recipient", sa.Text),
    sa.Column("cc", sa.Text),
    sa.Column("base_url", sa.Text),
    sa.Column("content_hash", sa.String(64)),
    # the company's own sales tax rate when it was last the schedule's as
    # well, or when the choice was saved; none in a choice of an older version
    sa.Column("company_rate", sa.String(24)),
    # JSON [address, copies]: where the invoices went when "auto" was chosen
    # or last said yes to, and the new ones a card is asking about
    sa.Column("agreed", sa.Text),
    sa.Column("asked", sa.Text),
    # the newest proposal when the rule was saved: a "not now" said before
    # that no longer counts
    sa.Column("since", sa.Integer),
    sa.Column("suspended", sa.Text),  # why "auto" asks for now
    sa.Column("set_by", sa.String(100)),
    sa.Column("set_at", sa.String(32)),
)
sent_ledger = sa.Table(
    "edition_sent_ledger",
    MD,
    sa.Column("key", sa.String(80), primary_key=True),  # recurring:12:2026-12-31
    sa.Column("recurring_id", sa.Integer, nullable=False),
    sa.Column("occurrence", sa.String(10), nullable=False),
    # making -> made -> sending -> sent | failed | unclear; void: the invoice
    # was voided before its email had gone out
    sa.Column("state", sa.String(10), nullable=False),
    sa.Column("invoice_id", sa.Integer),
    sa.Column("recipient", sa.Text),
    # card | auto | stopped: an "auto" one whose email stopped them all, and
    # which waits for a person
    sa.Column("origin", sa.String(8), nullable=False),
    sa.Column("day", sa.String(10), nullable=False),  # the local date, for the daily limit
    sa.Column("amount", sa.String(24)),
    sa.Column("detail", sa.Text),
    sa.Column("boot_id", sa.String(32)),
    sa.Column("started_at", sa.String(32), nullable=False),
    sa.Column("finished_at", sa.String(32)),
)
# What was sent to an AI in a month and what came back, in tokens. Dollars are
# worked out when they are shown, from the prices this version knows.
ai_spend = sa.Table(
    "edition_ai_spend",
    MD,
    sa.Column("month", sa.String(7), primary_key=True),  # 2026-12
    sa.Column("provider", sa.String(30), primary_key=True),
    sa.Column("model", sa.String(120), primary_key=True),
    sa.Column("tokens_in", sa.BigInteger, nullable=False),
    sa.Column("tokens_out", sa.BigInteger, nullable=False),
    sa.Column("requests", sa.Integer, nullable=False),
    # requests whose answer said no numbers: theirs are guessed from the text
    sa.Column("unknown", sa.Integer, nullable=False),
)
# Papers: receipts, bills, credits and statements. The file itself is a row of
# upstream's stored_files (kind edition_document); what was read, and what
# became of it, is here.
documents = sa.Table(
    "edition_documents",
    MD,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("ref", sa.String(12), nullable=False, unique=True),
    sa.Column("sha256", sa.String(64), nullable=False, unique=True),  # of the file as it was received
    sa.Column("name", sa.String(255), nullable=False),
    sa.Column("mime", sa.String(100), nullable=False),  # of what is kept
    sa.Column("received_bytes", sa.Integer, nullable=False),
    sa.Column("kept_bytes", sa.Integer, nullable=False),
    sa.Column("stored_file_id", sa.Integer, nullable=False),
    sa.Column("origin", sa.String(12), nullable=False),  # drop | folder | assistant
    sa.Column("received_at", sa.String(32), nullable=False),
    sa.Column("received_by", sa.String(120)),
    sa.Column("state", sa.String(12), nullable=False, index=True),  # waiting reading read stuck aside
    sa.Column("why", sa.Text),  # why it needs a person, when it has no item to say so
    sa.Column("code", sa.String(12)),  # password, damaged, slow ...
    sa.Column("tries", sa.Integer, nullable=False),
    sa.Column("boot_id", sa.String(32)),
    sa.Column("started_at", sa.String(32)),
    sa.Column("pages", sa.Integer),  # how many the file has
    sa.Column("kind", sa.String(12)),  # receipt bill credit statement other
    sa.Column("how", sa.String(8)),  # who read the fields: app | ai
    sa.Column("facts", sa.Text),  # reading.Facts, JSON
    sa.Column("said", sa.Text),  # {card field: value} a person typed on its card, JSON
    # In plain text, so that a search finds it; the file beside it is no more
    # private. Case is folded here: SQLite's lower() knows only A to Z.
    sa.Column("search", sa.Text),
    # as read, then as entered
    sa.Column("vendor", sa.String(200)),
    sa.Column("number", sa.String(100)),
    sa.Column("dated", sa.String(10), index=True),
    sa.Column("cents", sa.BigInteger, index=True),
    # the entry it is attached to: expense | bill | vendor_credit, and its id
    sa.Column("record_type", sa.String(20)),
    sa.Column("record_id", sa.Integer, index=True),
    sqlite_autoincrement=True,
)
# What was read of a page, so that it is not read twice, and an AI not paid twice
page_reads = sa.Table(
    "edition_page_reads",
    MD,
    sa.Column("document", sa.String(12), primary_key=True),
    sa.Column("page", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("how", sa.String(20), primary_key=True),  # app: reading.Page; ai: reading.Facts
    sa.Column("data", sa.LargeBinary, nullable=False),  # JSON, packed
    sa.Column("made_at", sa.String(32), nullable=False),
)
# Where each vendor's papers asked to be paid, as keyed marks: a new one is
# the sign of a forged bill
vendor_paper = sa.Table(
    "edition_vendor_paper",
    MD,
    sa.Column("vendor_id", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("marks", sa.Text, nullable=False),  # JSON
    sa.Column("seen_at", sa.String(32), nullable=False),
)
# Tax season: what a person answered, and what became of each form
tax_answers = sa.Table(
    "edition_tax_answers",
    MD,
    sa.Column("year", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("about", sa.String(40), primary_key=True),  # company, vendor:12, quarter:4
    sa.Column("key", sa.String(40), primary_key=True),
    sa.Column("value", sa.Text, nullable=False),  # JSON
    sa.Column("by", sa.String(100)),
    sa.Column("at", sa.String(32), nullable=False),
)
tax_marks = sa.Table(
    "edition_tax_marks",
    MD,
    sa.Column("year", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("item", sa.String(40), primary_key=True),  # 941:Q4, nec, pack
    sa.Column("state", sa.String(12), nullable=False),  # filed | handed | not_needed | later
    sa.Column("until", sa.String(10)),  # later: from this day on it is said again
    sa.Column("note", sa.Text),  # the confirmation number
    # JSON {name: figure} of that moment, to tell when the books changed since
    sa.Column("figures", sa.Text),
    sa.Column("by", sa.String(100)),
    sa.Column("at", sa.String(32), nullable=False),
)
# What a person typed to the assistant that prepared work from it: the figures
# and names on its cards are held against these words
wishes = sa.Table(
    "edition_wishes",
    MD,
    sa.Column("ref", sa.String(12), primary_key=True),
    sa.Column("at", sa.String(32), nullable=False),
    sa.Column("by", sa.String(100)),
    sa.Column("words", sa.Text, nullable=False),  # JSON list, in the order typed
    sa.Column("known", sa.Text),  # JSON: the numbers that were looked up
    sa.Column("asked", sa.Integer, nullable=False, default=0),  # questions asked back
    sa.Column("question", sa.Text),  # that one, for what a bare number in the answer means
)
# Payment reminders. The letters are worked out anew each time; only a changed
# text and what became of a sending are kept
reminder_letters = sa.Table(
    "edition_reminder_letters",
    MD,
    sa.Column("invoice_id", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("rule_id", sa.Integer, primary_key=True, autoincrement=False),
    # none: the plain text; an AI's with its placeholders; a person's as typed
    sa.Column("subject", sa.Text),
    sa.Column("body", sa.Text),
    sa.Column("how", sa.String(8), nullable=False),  # plain | ai | person
    sa.Column("balance", sa.String(24)),  # these two: when the text was changed
    sa.Column("days", sa.Integer),
    sa.Column("state", sa.String(8), nullable=False),  # draft | sending | sent | failed | unclear
    sa.Column("error", sa.Text),
    sa.Column("mail_before", sa.Integer),  # the last email in the log before this one
    sa.Column("boot_id", sa.String(32)),
    sa.Column("at", sa.String(32), nullable=False),
    sa.Column("by", sa.String(100)),
)
reminder_holds = sa.Table(
    "edition_reminder_holds",
    MD,
    sa.Column("invoice_id", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("kind", sa.String(10), nullable=False),  # dispute | later | never
    sa.Column("until", sa.String(10)),
    sa.Column("note", sa.Text),
    sa.Column("by", sa.String(100)),
    sa.Column("at", sa.String(32), nullable=False),
)
# Month end: what a person called fine as it is, and what was signed off
month_marks = sa.Table(
    "edition_month_marks",
    MD,
    sa.Column("month", sa.String(7), primary_key=True),  # 2026-12, or * for every month
    # a payee in it as the first 16 letters of the name's hash; the name is in note
    sa.Column("item", sa.String(120), primary_key=True),
    sa.Column("state", sa.String(8), nullable=False),  # fine | none | gone
    sa.Column("seen", sa.String(24)),  # its number or amount then: asked again when that grows
    sa.Column("which", sa.Text),  # JSON: what it was said of, and asked again when there is another among them
    sa.Column("note", sa.Text),
    sa.Column("by", sa.String(100)),
    sa.Column("at", sa.String(32), nullable=False),
)
month_signoffs = sa.Table(
    "edition_month_signoffs",
    MD,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("month", sa.String(7), nullable=False, index=True),
    sa.Column("at", sa.String(32), nullable=False),
    sa.Column("by", sa.String(100)),
    sa.Column("audit_id", sa.Integer),  # the change log's last row then
    sa.Column("print", sa.Text),  # JSON, like the next two: the ledger by account
    sa.Column("figures", sa.Text),  # what the page said
    sa.Column("open", sa.Text),  # what was left
    sa.Column("note", sa.Text),
    sqlite_autoincrement=True,
)

OPEN = ("ready", "needs_you", "applying", "unclear", "failed")
_REF = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # nothing that reads as something else


class NewerThanThisApp(Exception):
    """A later version of the edition wrote this file's records."""

    def __str__(self):
        return (
            "A newer version of PraxeumBooks has used this company's Inbox. "
            "Update PraxeumBooks to use it here too. Your books are not affected."
        )


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_ref() -> str:
    return "".join(secrets.choice(_REF) for _ in range(6))


def _there(c) -> bool:
    return sa.inspect(c).has_table("edition_meta")


def _get(c, key: str, default=None):
    row = c.execute(sa.select(meta.c.value).where(meta.c.key == key)).first()
    return default if row is None else row[0]


def _set(c, key: str, value) -> None:
    if c.execute(sa.update(meta).where(meta.c.key == key).values(value=value)).rowcount == 0:
        c.execute(sa.insert(meta).values(key=key, value=value))


def _restore_mark(c) -> str:
    return (
        c.execute(
            sa.text("SELECT value FROM settings WHERE key = 'sign_in_restore_mark'")
        ).scalar()
        or ""
    )


def _bring_up_to_date(c) -> None:
    if not _there(c):
        if c.dialect.name == "postgresql":
            c.exec_driver_sql(f"SELECT pg_advisory_xact_lock({_LOCK})")
        MD.create_all(c)
        if _get(c, "schema") is None:
            _set(c, "schema", str(SCHEMA))
            _set(c, "restore_mark", _restore_mark(c))
            if _restore_mark(c):  # what went out before the restore is not known here
                _set(c, "restored_at", now())
                _close_ai(c)
        return
    found = int(_get(c, "schema", "0") or 0)
    if found > SCHEMA:
        raise NewerThanThisApp
    if found < SCHEMA:
        if c.dialect.name == "postgresql":  # its other workers come here at the same moment
            c.exec_driver_sql(f"SELECT pg_advisory_xact_lock({_LOCK})")
            if int(_get(c, "schema", "0") or 0) >= SCHEMA:
                return
        # additive only: tables, and columns that may be empty
        MD.create_all(c)
        for table in MD.sorted_tables:
            there = {col["name"] for col in sa.inspect(c).get_columns(table.name)}
            for col in table.columns:
                if col.name not in there:
                    c.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(c.dialect)}")
        _set(c, "schema", str(SCHEMA))


RESTORED = "The books were restored from a backup since this was prepared."
MAY_HAVE_IT = "The books were restored from a backup since. The customer may have this invoice already."


def _close_ai(c) -> None:
    """The backup's own words on this are old: AI may have been turned off
    since, and the client's yes taken back. An administrator says it anew."""
    _set(c, "set.ai_off", "1")
    _set(c, "set.ai_consent", None)
    _set(c, "set.ai_restored", "1")


def _notice_a_restore(c) -> None:
    """Upstream writes a new mark into every restored company, and into a
    backup opened as a company of its own. What was under way then is not
    known now, and nothing goes out by itself until a person says so."""
    mark = _restore_mark(c)
    if mark == (_get(c, "restore_mark") or ""):
        return
    c.execute(
        sa.update(proposals)
        .where(proposals.c.state == "applying")
        .values(state="unclear", reason=RESTORED)
    )
    c.execute(
        sa.update(proposals)
        .where(proposals.c.state == "ready")
        .values(state="needs_you", reason=RESTORED)
    )
    # said on every card of an invoice that a yes would send, whatever else it
    # waits for: the yes may have been given after the backup was made
    said = sa.func.coalesce(proposals.c.note, "")
    c.execute(
        sa.update(proposals)
        .where(proposals.c.origin == "schedule", proposals.c.state.in_(("ready", "needs_you", "failed")), ~said.contains(MAY_HAVE_IT))
        .values(tier="single", note=sa.func.trim(said + " " + MAY_HAVE_IT))
    )
    c.execute(
        sa.update(schedule_rules)
        .where(schedule_rules.c.mode == "auto")
        .values(suspended=RESTORED)
    )
    _close_ai(c)
    _set(c, "restore_mark", mark)
    _set(c, "restored_at", now())
    note(c, "restored", None, "system")


@contextmanager
def write():
    """Core statements on the company this work is for, committed on leaving.

    Never hold this open while the app is asked to do something: SQLite has
    one write lock, and the app would wait for it and fail."""
    s = database.SessionLocal()  # looked up now: it follows the company
    try:
        database.begin_write(s)
        c = s.connection()
        _bring_up_to_date(c)
        _notice_a_restore(c)
        yield c
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


@contextmanager
def read():
    """The same for reading. Yields None for a company with no records yet,
    unless it was restored: what it had before is then gone with its records."""
    s = database.SessionLocal()
    try:
        c = s.connection()
        there, mark = _there(c), _restore_mark(c)
        if not there and not mark:
            yield None
            return
        found = int(_get(c, "schema", "0") or 0) if there else 0
        if found > SCHEMA:
            raise NewerThanThisApp
        if found < SCHEMA or mark != (_get(c, "restore_mark") or ""):
            s.close()
            with write() as w:
                yield w
            return
        yield c
    finally:
        s.close()


def note(c, event: str, ref: str | None, actor: str | None, **data) -> None:
    """One line of evidence: who did what to which item."""
    c.execute(
        sa.insert(evidence).values(
            at=now(),
            event=event,
            ref=ref,
            actor=actor,
            data=json.dumps(data, default=str) if data else None,
        )
    )


def setting(key: str, default=None):
    with read() as c:
        return default if c is None else _get(c, f"set.{key}", default)


def settings(*keys) -> dict:
    """Several at once, as they are at one moment."""
    with read() as c:
        return {k: None if c is None else _get(c, f"set.{k}") for k in keys}


def save_setting(key: str, value, actor: str) -> None:
    with write() as c:
        _set(c, f"set.{key}", None if value is None else str(value))
        note(c, "setting", None, actor, key=key, value=value)
    if key == "paused":  # what waited for the end of the pause goes on at once
        from app.edition import daily

        daily.wake()
        daily.wake_reader()


def forget_in_copy(cur) -> None:
    """An accountant's copy leaves without the Inbox (H7, accountants_copy),
    and without the papers nobody has entered. One that belongs to an entry
    goes along as its attachment. (The copy is written anew afterwards, so
    nothing of what is deleted stays in the file.)"""
    there = {n for (n,) in cur.execute("SELECT name FROM sqlite_master WHERE name IN ('stored_files', 'attachments')")}
    if "stored_files" in there:
        kept = " AND id NOT IN (SELECT stored_file_id FROM attachments WHERE stored_file_id IS NOT NULL)" if "attachments" in there else ""
        cur.execute(f"DELETE FROM stored_files WHERE kind = 'edition_document'{kept}")
    names = cur.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'edition\\_%' ESCAPE '\\'"
    ).fetchall()
    for (name,) in names:
        cur.execute(f'DROP TABLE "{name}"')
