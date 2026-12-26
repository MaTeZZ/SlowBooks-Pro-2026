"""Papers taken in, read, kept and found again.

    waiting -> reading -> read      it has an item in the Inbox, or says why not
                       -> stuck     it could not be read
    read | stuck -> aside           a person put it away

The file is a row of upstream's stored_files, so it is in every backup and is
encrypted with the books; the attachment of the entry it became points at that
same row. The queue is the state column: one file at a time, and what an
earlier start of the app left in the middle is taken up again. A file is only
ever opened in the reader's own process (reading.worker).
"""

import csv
import hashlib
import io
import json
import logging
import re
import secrets
import tempfile
import threading
import zipfile
import zlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import sqlalchemy as sa

from app import database
from app.edition import cards, paper, store
from app.edition.gatekeeper import _REF_IN
from app.edition.reading import Facts, Page, Unreadable, Value
from app.edition.store import documents as D
from app.edition.store import page_reads as R
from app.edition.store import proposals as P
from app.edition.store import steps as T
from app.edition.store import vendor_paper as V
from app.models.attachments import Attachment
from app.models.bills import Bill
from app.models.contacts import Vendor
from app.models.stored_files import StoredFile
from app.models.transactions import Transaction
from app.models.vendor_credits import VendorCredit
from app.services import backup_files, file_store, replace_transaction

log = logging.getLogger("praxeumbooks.edition")

KIND = "edition_document"  # in stored_files.kind
MAX_BYTES = 25 * 1024 * 1024
LARGE = 700_000  # a photo over this is kept as a smaller copy
SIDE, NARROWEST = 2000, 1000  # its longest side; a long till receipt keeps its width
SEARCHED = 20_000  # characters of a paper a search looks in
TRIES = 2
AI_STATEMENT = 20  # pages of one statement an AI is asked about, each several cents
BACKUP_MOST = 20 * 1024 * 1024 * 1024
FILES = StoredFile.__table__

TYPES = "PraxeumBooks takes PDF files and pictures (JPEG, PNG, WebP or TIFF)."
TOO_LARGE = f"This file is larger than {MAX_BYTES // (1024 * 1024)} MB. Save it smaller, or split it, and try again."
STOPPED = "PraxeumBooks stopped twice while it read this file, so it was left alone. Enter it yourself, or save it as a new PDF and try that one."
NOT_READ = "This file could not be read. Enter it yourself, or save it as a new PDF and try that one."
NO_ROOM = "This file could not be saved. Check that there is room on the disk, and try again."
GONE = "The file itself is not in your books any more."
WRONG_PASSWORD = "That password does not open this PDF. Try again."
NO_LINES = "PraxeumBooks found no lines on this statement. Your bank may offer the same month as a CSV or OFX file: import that on the bank page."
DECIDED = "This paper is in your books already. To enter it anew, undo that entry first."
IN_INBOX = "This paper has an item in the Inbox. Decide that one first."
BEING_READ = "PraxeumBooks is reading this paper just now. Try again in a minute."

# what an entry's step makes, and the word upstream attaches files to it under
RECORDS = {"/api/expenses": ("expense", Transaction), "/api/bills": ("bill", Bill), "/api/vendor-credits": ("vendor_credit", VendorCredit)}
PAGES = {"expense": "expenses", "bill": "bills", "vendor_credit": "vendor-credits"}

_turn = threading.Lock()
_passwords: dict = {}  # {(company, ref): it}, until the app closes: it is never written down
_pictures: dict = {}  # the pages drawn last


class Refused(Exception):
    def __init__(self, text: str, status: int = 409):
        super().__init__(text)
        self.status = status


# -- taken in ------------------------------------------------------------------


def what(data: bytes) -> str:
    """The type by the first bytes: a name and a browser say what they like."""
    from app.edition.reading import SENTENCES

    if not data:
        raise Refused(SENTENCES["empty"], 400)
    if len(data) > MAX_BYTES:
        raise Refused(TOO_LARGE, 413)
    if b"%PDF-" in data[:1024]:
        return "application/pdf"
    for start, mime in ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"II*\0", "image/tiff"), (b"MM\0*", "image/tiff")):
        if data.startswith(start):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"):
        raise Refused(SENTENCES["heic"], 415)
    raise Refused(TYPES, 415)


def plain_name(name: str) -> str:
    """A name to show and to save under: no folder, and nothing that a list
    would not print or that turns the text round."""
    name = re.split(r"[/\\]", name or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    return " ".join(name.split())[-200:] or "document"


def take(data: bytes, name: str, origin: str, actor: str | None) -> dict:
    """Keep a file and put it in the queue. {ref, state, again, said?}"""
    mime, sha = what(data), hashlib.sha256(data).hexdigest()
    if there := _again(sha):
        return there
    name, ref = plain_name(name), store.new_ref()
    try:
        with store.write() as c:
            kept = c.execute(sa.insert(FILES).values(kind=KIND, original_name=name, content_type=mime, size=len(data), sha256=sha, data=data))
            c.execute(
                sa.insert(D).values(
                    ref=ref, sha256=sha, name=name, mime=mime, received_bytes=len(data), kept_bytes=len(data),
                    stored_file_id=kept.inserted_primary_key[0], origin=origin, received_at=store.now(), received_by=actor,
                    state="waiting", tries=0, search=name.casefold(),
                )
            )
            store.note(c, "paper_in", ref, actor, name=name, sha256=sha, origin=origin)
    except sa.exc.IntegrityError:  # the same file, a moment ago
        if there := _again(sha):
            return there
        raise
    except sa.exc.OperationalError:
        log.exception("A paper could not be kept")
        raise Refused(NO_ROOM, 507) from None
    _wake()
    return {"ref": ref, "state": "waiting", "again": False}


def _again(sha: str) -> dict | None:
    with store.read() as c:
        row = c and c.execute(sa.select(D).where(D.c.sha256 == sha)).first()
    if not row:
        return None
    item = _items([row.ref]).get(row.ref)
    on = cards.day(datetime.fromisoformat(row.received_at).astimezone().date())
    said = {
        "entered": "This paper is in your books already.",
        "in_inbox": "This paper is in your Inbox already.",
        "undone": f"You had this paper on {on}, and its entry was undone.",
        "not_entered": f"You had this paper on {on} and said \"Not this\".",
        "aside": f"You had this paper on {on} and put it aside.",
    }.get(_shown(row, item), "PraxeumBooks has this paper already.")
    return {"ref": row.ref, "state": row.state, "again": True, "said": said}


def _wake() -> None:
    from app.edition import daily

    daily.wake_reader()


# -- read, one at a time -------------------------------------------------------


def run(stopping=lambda: False) -> int:
    """Read what waits, until nothing does. How many were read."""
    from app.edition import schedules

    with store.read() as c:
        if c is None or not c.execute(sa.select(D.c.id).limit(1)).first():
            return 0
    done = 0
    with _turn:
        link()
        _left_behind()
        while not stopping() and schedules._may_run() and (row := _claim()) is not None:
            _read_one(row)
            done += 1
    return done


def _left_behind() -> None:
    """Files the app was closed over. The second time it is the file's fault."""
    from app.edition.proposals import _minutes_ago
    from app.services.auth import BOOT_ID

    with store.read() as c:
        rows = c.execute(sa.select(D.c.id, D.c.boot_id, D.c.started_at, D.c.tries).where(D.c.state == "reading")).all()
        several = c.dialect.name == "postgresql"  # other workers read too: theirs is left only when it is old
    for row in rows:
        if several and row.boot_id != BOOT_ID and (row.started_at or "") > _minutes_ago(10):
            continue
        values = {"state": "stuck", "why": STOPPED, "code": "stopped"} if row.tries >= TRIES else {"state": "waiting"}
        with store.write() as c:
            c.execute(sa.update(D).where(D.c.id == row.id, D.c.state == "reading").values(**values))


def _claim():
    from app.services.auth import BOOT_ID

    while True:
        with store.read() as c:
            row = c.execute(sa.select(D.c.id).where(D.c.state == "waiting").order_by(D.c.id).limit(1)).first()
        if row is None:
            return None
        with store.write() as c:
            mine = c.execute(
                sa.update(D).where(D.c.id == row.id, D.c.state == "waiting")
                .values(state="reading", boot_id=BOOT_ID, started_at=store.now(), tries=D.c.tries + 1, why=None, code=None)
            )
            if mine.rowcount == 1:
                return c.execute(sa.select(D).where(D.c.id == row.id)).first()


def let_go() -> None:
    """The app is closing in the middle of a file: that is not the file's fault."""
    from app.services.auth import BOOT_ID

    with store.read() as c:
        if c is None or not c.execute(sa.select(D.c.id).where(D.c.state == "reading", D.c.boot_id == BOOT_ID)).first():
            return
    with store.write() as c:
        c.execute(sa.update(D).where(D.c.state == "reading", D.c.boot_id == BOOT_ID, D.c.tries > 0).values(tries=D.c.tries - 1))


def _read_one(row) -> None:
    try:
        with store.read() as c:
            there = _live(c, row.ref)
        if there:  # the app stopped between the item and this row
            return _finish(row, state="read")
        data, password = _bytes(row.stored_file_id), _passwords.get((_company(), row.ref))
        if data is None:
            return _finish(row, state="stuck", why=GONE, code="gone")
        reading = _open(data, password)
        for page in reading.pages:
            page.words = [w._replace(text=text) for w in page.words if (text := _print(w.text))]
        facts, how, looks = _facts_of(reading.pages), "app", []
        _keep_pages(row.ref, "app", {p.n: p.plain() for p in reading.pages})
        if facts.kind != "statement" and not _proved(facts):
            try:
                facts, how, looks = _ask_ai(row.ref, data, reading, facts, password)
            except Exception:  # what the app read by itself stands without it
                log.exception("An AI could not be asked about paper %s", row.ref)
        for name in ("vendor", "number"):
            if v := getattr(facts, name):
                setattr(facts, name, v._replace(printed=_print(v.printed), value=_print(v.value)) if _print(v.value) else None)
        _keep(row, reading, facts, how, looks)
        if row.mime in ("image/jpeg", "image/png", "image/webp") and row.kept_bytes == row.received_bytes > LARGE:
            _keep_smaller(row, data, reading.pages[0])
        _finish(row, state="read", why=_propose(row.ref, facts.kind))
    except Unreadable as exc:
        said = WRONG_PASSWORD if exc.code == "password" and _passwords.pop((_company(), row.ref), None) else exc.sentence
        _finish(row, state="stuck", why=said, code=exc.code)
    except Exception:
        log.exception("Paper %s could not be read", row.ref)
        _finish(row, state="stuck", why=NOT_READ, code="error")


def _print(text) -> str:
    """Only what a printer would print: a page's text can hold anything. And
    never "$1.id", which in the Inbox stands for what a step has made."""
    text = "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in str(text)).strip()
    return text.replace("$", "") if _REF_IN.fullmatch(text) else text


def _finish(row, **values) -> None:
    """Unless a person did something with it meanwhile."""
    with store.write() as c:
        c.execute(sa.update(D).where(D.c.id == row.id, D.c.state == "reading").values(**values))


def _open(data: bytes, password: str | None):
    from app.edition.reading import worker
    from app.services.settings_service import get_setting_raw

    with database.SessionLocal() as db:
        engine = get_setting_raw(db, "ocr_engine")
    return worker.read(data, password=password, engine=engine)


def _facts_of(pages) -> Facts:
    from app.edition.reading import fields
    from app.services.backup_service import current_company_name

    with database.SessionLocal() as db:
        us = current_company_name(db) or ""  # stands on every bill too, and is not who it is from
    return fields.find(pages, us)


def _bytes(stored_file_id: int) -> bytes | None:
    with store.read() as c:
        return c and c.execute(sa.select(FILES.c.data).where(FILES.c.id == stored_file_id)).scalar()


def _pack(value) -> bytes:
    return zlib.compress(json.dumps(value, default=str).encode())


def _unpack(data: bytes):
    return json.loads(zlib.decompress(data))


def _keep_pages(ref: str, how: str, pages: dict) -> None:
    with store.write() as c:
        c.execute(sa.delete(R).where(R.c.document == ref, R.c.how == how, sa.true() if how == "app" else R.c.page.in_(pages)))
        for n, page in pages.items():
            c.execute(sa.insert(R).values(document=ref, page=n, how=how, data=_pack(page), made_at=store.now()))


def _keep(row, reading, facts: Facts, how: str, looks: list) -> None:
    from app.edition.reading import words

    text, room = [], SEARCHED
    for page in reading.pages:
        for line in words.lines(page):
            if room > 0:
                text.append(line[:room])
                room -= len(line) + 1
    vendor, number, on, total = (v.value if (v := getattr(facts, k)) else None for k in ("vendor", "number", "date", "total"))
    with store.write() as c:
        c.execute(
            sa.update(D).where(D.c.id == row.id)
            .values(
                pages=reading.count, kind=facts.kind, how=how, facts=json.dumps({"facts": facts.plain(), "looks": looks}, default=str),
                vendor=vendor and str(vendor)[:200], number=number and str(number)[:100], dated=on and on.isoformat(), cents=_cents(total),
                search=" ".join([row.name, str(vendor or ""), str(number or ""), *text]).casefold(),
            )
        )


def _cents(amount) -> int | None:
    return None if amount is None else int(abs(Decimal(str(amount))) * 100)


def _keep_smaller(row, data: bytes, page: Page) -> None:
    """A photo of 12 MP is ten times what print needs, and a year of them
    would fill the backups. It was read as it came; its hash stays known."""
    from app.edition.reading import worker

    wide, high = page.width, page.height
    if 45 < page.turned % 180 < 135:  # its places are for the page turned upright
        wide, high = high, wide
    width = max(SIDE if wide >= high else round(SIDE * wide / high), min(NARROWEST, round(wide)))
    try:
        small = worker.draw(data, 1, width=width)
    except Unreadable:
        return  # it was read, and stays as it is
    if len(small) >= len(data):
        return
    with store.write() as c:
        c.execute(sa.update(FILES).where(FILES.c.id == row.stored_file_id).values(data=small, size=len(small), sha256=hashlib.sha256(small).hexdigest(), content_type="image/jpeg"))
        c.execute(sa.update(D).where(D.c.id == row.id).values(mime="image/jpeg", kept_bytes=len(small)))


# -- what an AI is asked -------------------------------------------------------


def _proved(facts: Facts) -> bool:
    return facts.adds is True and all(getattr(facts, k) is not None and facts.sure.get(k) for k in ("vendor", "date", "total"))


def _asked(ref: str, data: bytes, pages: list, kind: str, password) -> list:
    """[(page, what the person's AI read on it)], when they let one look at
    pages. Each is asked and paid for once: what came back is kept."""
    from app.edition import page_ai
    from app.routes import analytics

    how = "ai_lines" if kind == "statement" else "ai"
    with store.read() as c:
        paid = {r.page: _unpack(r.data) for r in c.execute(sa.select(R).where(R.c.document == ref, R.c.how == how))}
    with database.SessionLocal() as db:
        cfg = analytics._read_ai_config(db)
    found = []
    for page in pages:
        if page.n in paid:
            found.append((page, page_ai.check(paid[page.n], page, kind)))
            continue
        if page_ai.not_now(cfg):
            break
        try:
            got = page_ai.read(cfg, data, page, kind, password=password)
        except page_ai.Unread as exc:
            log.info("An AI did not read page %s of paper %s: %s", page.n, ref, exc.code)
            if kind == "statement":
                break  # the rest proves nothing without it, and costs as much
            continue
        _keep_pages(ref, how, {page.n: got.raw})
        found.append((page, got))
    return found


def _ask_ai(ref: str, data: bytes, reading, facts: Facts, password) -> tuple[Facts, str, list]:
    """What the app could not prove by itself: the first page and the last."""
    pages = {p.n: p for p in reading.pages[:1] + reading.pages[-1:]}
    found = _asked(ref, data, list(pages.values()), "receipt", password)
    if found and found[0][1].kind == "statement":
        return Facts(kind="statement"), "ai", []
    if not any(got.total.value is not None for _, got in found):
        return facts, "app", []
    return _joined(found, facts)


def _joined(found: list, own: Facts) -> tuple[Facts, str, list]:
    """One set of facts from the pages an AI read: who and when from the first
    that says so, the money from the last page with a total."""
    last = next((page, got) for page, got in reversed(found) if got.total.value is not None)
    money = ("subtotal", "tax", "tip", "total")
    out, looks = Facts(kind=found[0][1].kind, adds=last[1].adds, more_than_one=any(got.more_than_one for _, got in found)), []
    for name in ("vendor", "date", "number", "due", "account_last4", *money):
        for page, got in [last] if name in money else found:
            value = getattr(got, name)
            if value.value is not None:
                setattr(out, name, Value(value.printed or "", value.value, page.n, value.box or (0, 0, 0, 0)))
                out.sure[name] = got.sure.get(name) is True
                break
    out.sure["kind"] = out.kind == own.kind and own.sure.get("kind") is True
    out.currency = next((got.currency for _, got in found if got.currency), None)
    for _, got in found:
        looks += [list(one) for one in got.looks if list(one) not in looks]
    if own.total is not None and own.total.value != out.total.value:
        looks.append(["two_readings", f"PraxeumBooks took {cards.money_text(own.total.value)} for the total, and the AI took {cards.money_text(out.total.value)}."])
    return out, "ai", looks


# -- its item ------------------------------------------------------------------


def _propose(ref: str, kind: str) -> str | None:
    """Put the paper's item in the Inbox. None, or why it has none."""
    from app.edition import proposals

    if kind == "statement":
        return _propose_statement(ref)
    one = of(ref)

    def suggest(db, vendor, accounts):
        try:
            from app.edition import page_ai

            return page_ai.suggest_category(db, vendor, " ".join(one.lines)[:2000], accounts)
        except Exception:  # it is only an idea
            log.exception("An AI could not be asked for a category")
            return None

    steps, why = paper.prepare(one, suggest)
    if why:
        return why
    proposals.save(steps, origin="document", proposer="PraxeumBooks", document=ref)
    return None


def _propose_statement(ref: str) -> str | None:
    from app.edition import proposals, statements

    pages, why = of(ref).pages, NO_LINES
    try:
        if statements.from_pages(ref, pages, "PraxeumBooks"):
            return None
    except proposals.Refused as exc:
        why = str(exc)
    if 0 < len(pages) <= AI_STATEMENT:
        row = _row(ref)
        try:
            copied = _asked(ref, _bytes(row.stored_file_id), pages, "statement", _passwords.get((_company(), ref)))
            if len(copied) == len(pages) and statements.from_ai(ref, [got for _, got in copied], "PraxeumBooks"):
                return None
        except Exception:  # the bank page still takes the bank's own file
            log.exception("An AI could not be asked about statement %s", ref)
    return why


def of(ref: str | None) -> "paper.Paper | None":
    """The paper as the checks compare it with its entry."""
    with store.read() as c:
        row = c and ref and c.execute(sa.select(D).where(D.c.ref == ref)).first()
        if not row:
            return None
        pages = [Page.of(_unpack(r.data)) for r in c.execute(sa.select(R).where(R.c.document == ref, R.c.how == "app").order_by(R.c.page))]
        known = {v.vendor_id: set(json.loads(v.marks)) for v in c.execute(sa.select(V))}
        key = store._get(c, "paper_key") or ""
    kept = json.loads(row.facts) if row.facts else {}
    said = json.loads(row.said) if row.said else {}
    return paper.Paper(
        ref=ref, facts=Facts.of(kept["facts"]) if kept else Facts(), pages=pages, count=row.pages or max(len(pages), 1), kind=said.get("kind"), said=said,
        sha256=row.sha256, stored_file_id=row.stored_file_id, looks=kept.get("looks") or [],
        marks={text: paper.mark(key, text) for text in paper.payment_details(pages)}, known_marks=known,
    )


def person_said(c, ref: str, fields: dict, total: str | None) -> None:
    """What a person typed on the card: it counts for more than what was read,
    as long as the entry still says it."""
    row = c.execute(sa.select(D.c.said).where(D.c.ref == ref)).first()
    if row is None:
        return
    said = json.loads(row.said) if row.said else {}
    for key, value in fields.items():
        said[key.split(".body.")[-1]] = value
    if total is not None and any("amount" in k or "rate" in k or "quantity" in k for k in fields):
        said["total"] = total
    c.execute(sa.update(D).where(D.c.ref == ref).values(said=json.dumps(said, default=str)))


# -- the entry it became -------------------------------------------------------


def link(ref: str | None = None) -> int:
    """Attach the file to what its item entered. After every yes, and again
    from the queue: it may run any number of times."""
    with store.read() as c:
        if c is None:
            return 0
        q = (
            sa.select(D.c.ref, T.c.template, T.c.answer)
            .join(P, P.c.document == D.c.ref).join(T, T.c.proposal_id == P.c.id)
            .where(D.c.record_id.is_(None), T.c.state == "applied", T.c.template.in_(RECORDS))
            .order_by(D.c.id, P.c.id.desc())
        )
        rows = c.execute(q if ref is None else q.where(D.c.ref == ref)).all()
    done = set()
    for row in rows:
        made = (json.loads(row.answer or "null") or {}).get("id")
        if made and row.ref not in done:
            done.add(row.ref)
            _attach(row.ref, RECORDS[row.template][0], int(made))
    if ref is None:
        _catch_up()
    return len(done)


def _attach(ref: str, kind: str, record_id: int) -> None:
    """One attachment on that entry, pointing at the row that is there."""
    A, model = Attachment.__table__, next(m for k, m in RECORDS.values() if k == kind)
    with database.SessionLocal() as db:
        record = db.get(model, record_id)
        if record is None:
            return
        books = cards.Books(db, [paper._step("/api/expenses", {})])  # for how it reads a record; it wants a step
        party, amount, on = books.party_of(record), books.total_of(record), record.date
        name, vendor_id = books.party_name(party), party.id if isinstance(party, Vendor) else None
    seen = of(ref)
    with store.write() as c:
        row = c.execute(sa.select(D).where(D.c.ref == ref)).first()
        if row is None:
            return
        same = sa.select(A.c.id).where(A.c.entity_type == kind, A.c.entity_id == record_id, A.c.stored_file_id == row.stored_file_id)
        if c.execute(same).first() is None:
            c.execute(
                sa.insert(A).values(
                    entity_type=kind, entity_id=record_id, filename=re.sub(r"[^A-Za-z0-9 ._()\-]", "_", row.name).lstrip(".") or "document",
                    file_path=f"stored_files/{row.stored_file_id}", mime_type=row.mime, file_size=row.kept_bytes, stored_file_id=row.stored_file_id,
                )
            )
        c.execute(
            sa.update(D).where(D.c.ref == ref)
            .values(record_type=kind, record_id=record_id, vendor=(name or row.vendor or "")[:200] or None, dated=on.isoformat(), cents=_cents(amount),
                    search=row.search if (name or "").casefold() in (row.search or "") else f"{row.search} {name}".casefold())
        )
        if vendor_id and seen and seen.marks:
            _remember(c, vendor_id, seen)
        store.note(c, "paper_kept", ref, "system", entry=f"{kind}:{record_id}")


def _remember(c, vendor_id: int, seen) -> None:
    """How this vendor's papers ask to be paid, now that a person said yes to one."""
    if not store._get(c, "paper_key"):
        store._set(c, "paper_key", secrets.token_hex(32))
    key = store._get(c, "paper_key")
    marks = {paper.mark(key, text) for text in seen.marks}
    row = c.execute(sa.select(V.c.marks).where(V.c.vendor_id == vendor_id)).first()
    every = json.dumps(sorted(marks | set(json.loads(row.marks) if row else [])))
    c.execute(sa.delete(V).where(V.c.vendor_id == vendor_id))
    c.execute(sa.insert(V).values(vendor_id=vendor_id, marks=every, seen_at=store.now()))


def _catch_up() -> None:
    """Entries changed on their own page: upstream voids the old one and posts
    a new one, and the file belongs to that one now."""
    found = []
    with store.read() as c:
        for kind, model in (("expense", Transaction), ("vendor_credit", VendorCredit)):
            t = model.__table__
            rows = c.execute(sa.select(D.c.ref, t.c.replaced_by_id).join(t, t.c.id == D.c.record_id).where(D.c.record_type == kind, t.c.replaced_by_id.isnot(None))).all()
            found += [(row.ref, kind, row.replaced_by_id) for row in rows]
    for one in found:
        _follow(*one)


def _follow(ref: str, kind: str, new_id: int) -> None:
    for _ in range(100):  # changed more than once
        with database.SessionLocal() as db:
            record = db.get(next(m for k, m in RECORDS.values() if k == kind), new_id)
            after = getattr(record, "replaced_by_id", None)
        if not after:
            break
        new_id = after
    _attach(ref, kind, new_id)


def replaced(kind: str, old_id: int, new_id: int) -> None:
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(D.c.ref).where(D.c.record_type == kind, D.c.record_id == old_id)).all()
    for (ref,) in rows:
        _follow(ref, kind, new_id)


def install() -> None:
    """Three of upstream's names. Deleting the attachment of an entry must not
    destroy the original, an entry that is changed takes its paper along, and
    a company file with its papers in it outgrows the 1 GB a backup may have."""
    delete_stored, replace = file_store.delete_stored, replace_transaction.replace
    if getattr(delete_stored, "_ours", False):
        return

    def keep_papers(db, row):
        if row is None or row.kind != KIND:
            delete_stored(db, row)

    def replace_and_follow(db, kind, original_id, data, *args, **kwargs):
        answer = replace(db, kind, original_id, data, *args, **kwargs)
        if kind in PAGES:
            try:
                replaced(kind, original_id, replace_transaction.KINDS[kind].new_id(answer))
            except Exception:  # the entry is changed; the queue catches up with the paper
                log.exception("The paper of a changed entry could not be moved")
        return answer

    keep_papers._ours = replace_and_follow._ours = True
    file_store.delete_stored, replace_transaction.replace = keep_papers, replace_and_follow
    larger_backups()


def larger_backups() -> None:
    """The papers are in the company file, so its backups pass upstream's
    limit. The launcher opens a backup before the app runs, and calls this too."""
    backup_files.TOO_LARGE_MESSAGE = backup_files.TOO_LARGE_MESSAGE.replace(
        f"{backup_files.BACKUP_FILE_MAX_BYTES // 1024**3} GB", f"{BACKUP_MOST // 1024**3} GB"
    )
    backup_files.BACKUP_FILE_MAX_BYTES = BACKUP_MOST


# -- decided by a person -------------------------------------------------------


def _row(ref: str):
    with store.read() as c:
        row = c and c.execute(sa.select(D).where(D.c.ref == ref)).first()
    if not row:
        raise Refused("There is no such paper in this company's books.", 404)
    return row


def _live(c, ref: str) -> str | None:
    """The state of the item that stands for this paper, while there is one."""
    return c.execute(sa.select(P.c.state).where(P.c.document == ref, P.c.state.in_((*store.OPEN, "applied")))).scalar()


def _refuse_second(c, ref: str) -> None:
    """One paper is one entry, whoever proposes it."""
    if live := _live(c, ref):
        raise Refused(DECIDED if live == "applied" else IN_INBOX)


def refuse_for_assistant(c, ref: str) -> None:
    _refuse_second(c, ref)
    if c.execute(sa.select(D.c.state).where(D.c.ref == ref)).scalar() in ("waiting", "reading"):
        raise Refused(BEING_READ)  # there is nothing yet to compare its figures with


def has_an_item(c, ref: str) -> None:
    """It says so now, and no more what a person had to do first."""
    c.execute(sa.update(D).where(D.c.ref == ref, D.c.state.in_(("read", "stuck", "aside"))).values(state="read", why=None, code=None))


def _free(ref: str):
    row = _row(ref)
    with store.read() as c:
        _refuse_second(c, ref)
    if row.state == "reading":
        raise Refused(BEING_READ)
    return row


def _put(row, event: str, actor: str, **values) -> None:
    with store.write() as c:
        if c.execute(sa.update(D).where(D.c.id == row.id, D.c.state == row.state).values(**values)).rowcount != 1:
            raise Refused(BEING_READ)
        store.note(c, event, row.ref, actor)


def again(ref: str, actor: str) -> dict:
    """Read it anew. What an AI read of it is not asked, or paid for, again."""
    _put(_free(ref), "paper_again", actor, state="waiting", tries=0, why=None, code=None, said=None, record_type=None, record_id=None)
    _wake()
    return get(ref)


def aside(ref: str, actor: str) -> dict:
    _put(_free(ref), "paper_aside", actor, state="aside")
    return get(ref)


def password(ref: str, given: str, actor: str) -> dict:
    """It opens the file for as long as the app runs, and is not kept."""
    row = _row(ref)
    _passwords[_company(), ref] = given
    if row.state == "stuck" and row.code == "password":
        _put(row, "paper_password", actor, state="waiting", tries=0, why=None, code=None)
        _wake()
    return get(ref)


def enter(ref: str, kind: str, actor: str) -> dict:
    """A person says what it is. What could not be read, the card asks for."""
    row = _free(ref)
    if kind not in (*paper.KINDS, "statement"):
        raise Refused("Say whether it is a receipt, a bill, a credit or a statement.", 422)
    _put(row, "paper_kind", actor, state="read", why=None, code=None, said=json.dumps({"kind": kind}), record_type=None, record_id=None)
    try:
        why = _propose(ref, kind)
    except Exception:
        log.exception("Paper %s could not be made into an item", ref)
        why = NOT_READ
    if why:
        with store.write() as c:
            c.execute(sa.update(D).where(D.c.id == row.id).values(why=why))
    return get(ref)


def remove(ref: str, actor: str) -> None:
    """For good, and only what no entry leans on. Its name and hash stay in
    the list of what was done."""
    row = _free(ref)
    A = Attachment.__table__
    with store.write() as c:
        if row.record_id or c.execute(sa.select(A.c.id).where(A.c.stored_file_id == row.stored_file_id)).first():
            raise Refused("This paper belongs to an entry in your books, so it stays.")
        c.execute(sa.delete(R).where(R.c.document == ref))
        c.execute(sa.delete(D).where(D.c.id == row.id))
        c.execute(sa.delete(FILES).where(FILES.c.id == row.stored_file_id, FILES.c.kind == KIND))
        store.note(c, "paper_deleted", ref, actor, name=row.name, sha256=row.sha256)


# -- found again ---------------------------------------------------------------

_SHORT = [D.c[k] for k in ("id", "ref", "name", "mime", "origin", "received_at", "received_by", "received_bytes", "kept_bytes", "state", "why", "code", "pages", "kind", "how", "vendor", "number", "dated", "cents", "record_type", "record_id")]
_NEEDS = sa.or_(D.c.state == "stuck", sa.and_(D.c.state == "read", sa.or_(D.c.why.isnot(None), ~sa.exists().where(P.c.document == D.c.ref))))
_ITEM_SAYS = {"applied": "entered", "undone": "undone", "rejected": "not_entered"}


def _items(refs: list) -> dict:
    """{paper: (ref, state) of the item to decide, else of its newest}"""
    found = {}
    with store.read() as c:
        for n in range(0, len(refs), 500):
            for row in c.execute(sa.select(P.c.document, P.c.ref, P.c.state).where(P.c.document.in_(refs[n : n + 500])).order_by(P.c.id)):
                if found.get(row.document, ("", ""))[1] not in store.OPEN:  # a statement has one for each account
                    found[row.document] = (row.ref, row.state)
    return found


def _shown(row, item) -> str:
    """waiting | reading | needs_you | aside | in_inbox | entered | undone | not_entered"""
    if row.state in ("waiting", "reading", "aside"):
        return row.state
    if row.state == "stuck" or row.why:
        return "needs_you"
    return "needs_you" if item is None else _ITEM_SAYS.get(item[1], "in_inbox")


def _short(row, item) -> dict:
    keep = ("ref", "name", "mime", "origin", "received_at", "received_by", "received_bytes", "kept_bytes", "why", "code", "pages", "kind", "how", "vendor", "number")
    return {
        **{k: getattr(row, k) for k in keep},
        "state": row.state, "shown": _shown(row, item), "date": row.dated,
        "amount": None if row.cents is None else f"{Decimal(row.cents) / 100:.2f}",
        "item": {"ref": item[0], "state": item[1]} if item else None,
        "entry": {"kind": row.record_type, "id": row.record_id, "hash": f"#/{PAGES[row.record_type]}/{row.record_id}"} if row.record_id else None,
    }


def listed(state=None, vendor=None, year=None, q=None, low=None, high=None, before=None, limit: int = 100) -> list[dict]:
    """Newest first. `state` is one of the row's own, or "needs_you"."""
    s = sa.select(*_SHORT).order_by(D.c.id.desc()).limit(limit)
    if state:
        s = s.where(_NEEDS if state == "needs_you" else D.c.state == state)
    if vendor:
        s = s.where(sa.func.lower(D.c.vendor).contains(vendor.lower(), autoescape=True))
    if year:
        s = s.where(D.c.dated.between(f"{year:04d}-01-01", f"{year:04d}-12-31"))
    if low is not None:
        s = s.where(D.c.cents >= _cents(low))
    if high is not None:
        s = s.where(D.c.cents <= _cents(high))
    for word in (q or "").casefold().split()[:10]:
        said = D.c.search.contains(word, autoescape=True)
        amount = _amount_in(word)
        s = s.where(said if amount is None else sa.or_(said, D.c.cents == amount))
    if before:
        s = s.where(D.c.id < before)
    with store.read() as c:
        rows = [] if c is None else c.execute(s).all()
    items = _items([r.ref for r in rows]) if rows else {}
    return [{**_short(r, items.get(r.ref)), "id": r.id} for r in rows]


def _amount_in(word: str) -> int | None:
    plain = word.lstrip("$").replace(",", "")
    try:
        return _cents(plain) if re.fullmatch(r"\d{1,12}(\.\d\d)?", plain) else None
    except InvalidOperation:
        return None


def without_an_item() -> list[dict]:
    """What the Inbox shows beside its items: on its way, or in need of a person."""
    rows = [d for state in ("needs_you", "reading", "waiting") for d in listed(state=state, limit=500)]
    return rows


def counts() -> dict:
    with store.read() as c:
        if c is None:
            return {"needs_you": 0, "to_read": 0}
        needs = c.execute(sa.select(sa.func.count()).select_from(D).where(_NEEDS)).scalar()
        to_read = c.execute(sa.select(sa.func.count()).select_from(D).where(D.c.state.in_(("waiting", "reading")))).scalar()
    return {"needs_you": needs, "to_read": to_read}


def size() -> dict:
    with store.read() as c:
        row = c and c.execute(sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(D.c.kept_bytes), 0))).first()
    return {"files": row[0], "bytes": int(row[1])} if row else {"files": 0, "bytes": 0}


# which field of a card a printed value belongs to
_MARKS = {
    "total": ("amount", "lines.0.amount", "lines.0.rate"), "date": ("date",), "vendor": ("vendor_id", "payee", "name"),
    "number": ("bill_number", "ref_number", "memo"), "due": ("due_date",), "account_last4": ("paid_from_account_id",),
}


def get(ref: str) -> dict:
    row, seen = _row(ref), of(ref)
    item = _items([ref]).get(ref)
    out = _short(row, item)
    out["page_list"] = [{"n": p.n, "width": p.width, "height": p.height, "source": p.source, "read": bool(p.words)} for p in seen.pages]
    out["facts"], out["marks"] = {}, {}
    for name in ("vendor", "date", "number", "due", "subtotal", "tax", "tip", "total", "account_last4"):
        if (v := getattr(seen.facts, name)) is None:
            continue
        place = {"page": v.page, "box": list(v.box)} if any(v.box) else None
        out["facts"][name] = {"printed": v.printed, "value": str(v.value), "sure": seen.sure(name), **(place or {})}
        if place and item:
            out["marks"][name] = place
    if item and out["marks"]:
        out["marks"] = _by_field(item[0], out["marks"])
    return out


def _by_field(ref: str, places: dict) -> dict:
    """{key of a field on the item's card: where it stands on the paper}"""
    from app.edition import proposals

    keys = [f["key"] for f in proposals.get(ref)["card"].get("fields") or []]
    ends = {f".body.{end}": place for name, place in places.items() for end in _MARKS.get(name, ())}
    return {key: place for key in keys for end, place in ends.items() if key.endswith(end)}


def original(ref: str) -> tuple[bytes, str, str]:
    """(what is kept, its name, its type)"""
    row = _row(ref)
    data = _bytes(row.stored_file_id)
    if data is None:
        raise Refused(GONE, 404)
    name = row.name if row.mime != "image/jpeg" or re.search(r"(?i)\.jpe?g$", row.name) else re.sub(r"\.\w{2,5}$", "", row.name) + ".jpg"
    return data, name, row.mime


def picture(ref: str, n: int, width: int = 1200) -> bytes:
    """Page n as a JPEG, laid as its words are."""
    from app.edition.reading import worker

    row, width = _row(ref), min(max(width, 100), 3000)
    key = (_company(), ref, n, width, row.mime, row.kept_bytes, row.how)
    if there := _pictures.get(key):
        return there
    data = _bytes(row.stored_file_id)
    if data is None:
        raise Refused(GONE, 404)
    page = page_of(ref, n)
    try:
        drawn = worker.draw(data, n, width=width, turned=page.turned if page else 0, password=_passwords.get((_company(), ref)))
    except Unreadable as exc:
        raise Refused(exc.sentence, 423 if exc.code == "password" else 422) from None
    _pictures[key] = drawn
    for old in list(_pictures)[:-40]:
        _pictures.pop(old, None)
    return drawn


def page_of(ref: str, n: int) -> Page | None:
    with store.read() as c:
        row = c and c.execute(sa.select(R.c.data).where(R.c.document == ref, R.c.page == n, R.c.how == "app")).first()
    return Page.of(_unpack(row.data)) if row else None


def for_assistant(ref: str, n: int) -> dict:
    """A page for the person's own AI connection: only of a paper that is
    still to be decided, its bank and tax numbers covered."""
    row = _row(ref)
    if _shown(row, _items([ref]).get(ref)) not in ("needs_you", "in_inbox"):
        raise Refused("Only papers that wait in the Inbox are shown to an AI connection.", 403)
    page, data = page_of(ref, n), _bytes(row.stored_file_id)
    if page is None or data is None:
        raise Refused("There is no such page.", 404)
    from app.edition import page_ai

    return page_ai.for_assistant(data, page, name=row.name, pages=row.pages or 1, kind=row.kind, password=_passwords.get((_company(), ref)))


def _company() -> str:
    from app.services import served_companies

    return served_companies.current_file() or ""


# -- taken along ---------------------------------------------------------------

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ENDINGS = {"application/pdf": "pdf", "image/png": "png", "image/webp": "webp", "image/tiff": "tif"}


def _for_windows(text: str | None) -> str:
    plain = _BAD.sub("_", " ".join((text or "").split()))[:60].strip(" .") or "No name"
    return plain + "_" if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", plain) else plain


def export(year: int, out) -> int:
    """A year's papers as a zip: <year>/<vendor>/<date> <vendor> <amount>
    (REF).pdf, those nobody entered under "Not entered", and a list of all."""
    with store.read() as c:
        # one without a date is of the year it came in
        when = sa.func.coalesce(D.c.dated, D.c.received_at)
        rows = [] if c is None else c.execute(sa.select(*_SHORT, D.c.sha256, D.c.stored_file_id).where(when >= f"{year:04d}", when < f"{year + 1:04d}").order_by(when, D.c.id)).all()
    items, lines, count = _items([r.ref for r in rows]) if rows else {}, [], 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            shown = _shown(r, items.get(r.ref))
            amount = "" if r.cents is None else f"{Decimal(r.cents) / 100:.2f}"
            folder = _for_windows(r.vendor) if shown == "entered" else "Not entered"
            name = " ".join(p for p in (r.dated or "No date", _for_windows(r.vendor), amount, f"({r.ref})") if p)
            path, data = f"{year}/{folder}/{name}.{_ENDINGS.get(r.mime, 'jpg')}", _bytes(r.stored_file_id)
            if data is not None:
                z.writestr(path, data)
                count += 1
            entry = f"{r.record_type.replace('_', ' ')} {r.record_id}" if r.record_id else ""
            lines.append([r.dated or "", r.vendor or "", amount, r.number or "", r.kind or "", _SAID[shown], entry, path if data is not None else "Missing", r.name, r.received_at, r.received_by or "", r.sha256])
        text = io.StringIO()
        sheet = csv.writer(text)
        sheet.writerow(["Date", "Vendor", "Amount", "Number", "Kind", "State", "Entry", "File", "Name when it came", "Came in", "By", "SHA-256 as it came"])
        # a cell that starts like this is a formula to a spreadsheet
        sheet.writerows([["'" + v if str(v)[:1] in "=+-@\t\r" and v else v for v in line] for line in lines])
        z.writestr(f"{year}/List of papers.csv", "\ufeff" + text.getvalue())
    return count


_SAID = {
    "waiting": "Not read yet", "reading": "Not read yet", "needs_you": "Needs a person", "aside": "Put aside", "in_inbox": "In the Inbox",
    "entered": "Entered", "undone": "Undone", "not_entered": "Not entered",
}


def exported(year: int):
    """The zip as an open file that nobody else can see, and that is gone when it is closed."""
    if not 1900 <= year <= date.max.year - 1:
        raise Refused("Choose a year.", 422)
    out = tempfile.TemporaryFile()
    try:
        export(year, out)
        out.seek(0)
    except BaseException:
        out.close()
        raise
    return out
