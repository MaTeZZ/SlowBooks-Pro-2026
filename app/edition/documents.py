"""Papers taken in, read, kept and found again.

    waiting -> reading -> read      it has an item in the Inbox, or says why not
                       -> stuck     it could not be read
    read | stuck -> aside           a person put it away, or it was cut into its papers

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
from typing import NamedTuple

import sqlalchemy as sa
from sqlalchemy.orm import Session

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
from app.models.banking import BankAccount
from app.models.bills import Bill, BillStatus
from app.models.contacts import Vendor
from app.models.stored_files import StoredFile
from app.models.transactions import Transaction
from app.models.vendor_credits import VendorCredit, VendorCreditStatus
from app.services import backup_files, company_file, encryption, file_store, replace_transaction
from app.services.upload_limits import MAX_IMPORT_BYTES
from app.services.voids import voided_transaction_ids

log = logging.getLogger("praxeumbooks.edition")

KIND = "edition_document"  # in stored_files.kind
MAX_BYTES = 25 * 1024 * 1024
LARGE = 700_000  # a photo over this is kept as a smaller copy
SIDE, NARROWEST = 2000, 1000  # its longest side; a long till receipt keeps its width
SEARCHED = 20_000  # characters of a paper a search looks in
TRIES = 2
ENDED = 3  # times in one run of the app that a reader ended from outside is started again
AI_STATEMENT = 20  # pages of one statement an AI is asked about, each several cents
BACKUP_MOST = 20 * 1024 * 1024 * 1024
UPSTREAMS_MOST = 1024**3  # what it was before
FILES = StoredFile.__table__

TYPES = "PraxeumBooks takes PDF files and pictures (JPEG, PNG, WebP or TIFF)."
BANK_FILE = "This is a file of transactions from your bank{which}, and no paper. Open Banking, open the account it is for, and press \"Import file\"."
# what people drop beside papers, by the ending of its name, and what to do with it
OTHER_FILES = {
    ("csv", "ofx", "qfx", "qbo", "qif"): BANK_FILE.format(which=""),
    ("doc", "docx", "odt", "rtf", "pages"): "This is a text document. If it is a bill, open it, save it as a PDF, and drop that.",
    ("xls", "xlsx", "ods", "numbers"): "This is a spreadsheet. If it is a bill, save it as a PDF and drop that. If your bank made it, save it as CSV and import that under Banking.",
    ("eml", "msg"): "This is a saved mail. Open it, and drop the PDF or picture that came with it, or print the mail to a PDF.",
    ("zip", "7z", "rar"): "This is a packed folder. Open it, and drop the files in it.",
    ("htm", "html", "mht", "mhtml", "url"): "This is a web page. Open it, print it to a PDF, and drop that.",
}
TOO_LARGE = f"This file is larger than {MAX_BYTES // (1024 * 1024)} MB. Save it smaller, or split it, and try again."
STOPPED = "PraxeumBooks stopped twice while it read this file, so it was left alone. Enter it yourself, or save it as a new PDF and try that one."
NOT_READ = "This file could not be read. Enter it yourself, or save it as a new PDF and try that one."
NO_ROOM = "This file could not be saved. Check that there is room on the disk, and try again."
BUSY = "PraxeumBooks is busy saving something else. Try again in a moment."
NO_PAPER = "There is no such paper in the Inbox. list_inbox_documents says which there are."
NOT_HERE = "There is no such paper in this company's books."
GONE = "The file itself is not in your books any more."
WRONG_PASSWORD = "That password does not open this PDF. Try again."
NO_LINES = "PraxeumBooks found no lines on this statement. Your bank may offer the same month as a CSV or OFX file: import that on the bank page."
DECIDED = "This paper is in your books already. To enter it anew, undo that entry first."
ONE_PAPER = "PraxeumBooks cannot tell where one ends and the next begins. Photograph each one by itself and drop those. Then put this one aside."
CUT_LOCKED = "This PDF is locked with a password, so it cannot be taken apart. Save each paper in it as a file of its own, and drop those."
IN_INBOX = "This paper has an item in the Inbox. Decide that one first."
BEING_READ = "PraxeumBooks is reading this paper just now. Try again in a minute."

# what an entry's step makes, and the word upstream attaches files to it under
RECORDS = {"/api/expenses": ("expense", Transaction), "/api/bills": ("bill", Bill), "/api/vendor-credits": ("vendor_credit", VendorCredit), "/api/banking/transactions": ("bank_entry", Transaction)}
VOID = {"bill": BillStatus.VOID, "vendor_credit": VendorCreditStatus.VOID}  # an expense has no such word
PAGES = {"expense": "expenses", "bill": "bills", "vendor_credit": "vendor-credits", "bank_entry": "journal"}
IN_THE_BOOKS = ("entered", "on_bank_page")

_turn = threading.Lock()
_STARTED = store.now()
_passwords: dict = {}  # {(company, ref): it}, until the app closes: it is never written down
_ended: dict = {}  # {(company, ref): how often its reader was ended from outside}
_not_its_fault: set = set()  # papers left in the middle because the books were locked
_with_an_ai: set = set()  # papers an AI looks at right now: its time is not the file's
LEFT_AFTER = 45  # minutes after which another worker takes a paper: two pages of a slow AI, and its category
_pictures: dict = {}  # the pages drawn last


class Refused(Exception):
    def __init__(self, text: str, status: int = 409):
        super().__init__(text)
        self.status = status


# -- taken in ------------------------------------------------------------------


def not_taken(name: str, data: bytes = b"") -> str:
    """What to do with a file that is no paper."""
    end = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    head = data[:20_000]
    if b"OFXHEADER" in head or b"<OFX>" in head:
        account = re.search(rb"(?i)<(?:BANK|CC)ACCTFROM>.*?<ACCTID>[^<\r\n]*?(\d{4})\s*[<\r\n]", head, re.S)
        return BANK_FILE.format(which=f" for the account ending {account[1].decode()}" if account else "")
    return next((says for ends, says in OTHER_FILES.items() if end in ends), TYPES)


_FROM = re.compile(rb"(?i)<(BANK|CC|INV|LOAN)ACCTFROM>")
_ACCOUNT = re.compile(rb"(?is)\A.*?<ACCTID>([^<\r\n]+)")
BANK_FILE_MOST = 4 * 1024 * 1024  # some years of one account; to read more takes everybody's time


def _accounts_in(data: bytes) -> set:
    """{(kind, number)} of the accounts a bank's file names. It ends with the
    second one, or after many without a number: a file of 25 MB that repeats
    the tag must not hold up the app."""
    found = set()
    for n, m in enumerate(_FROM.finditer(data)):
        near = re.split(rb"(?i)<STMTTRN>", data[m.end() : m.end() + 600], maxsplit=1)[0]
        if account := _ACCOUNT.match(near):
            found.add((m[1].upper(), re.sub(rb"\W", b"", account[1])))
        if len(found) > 1 or n > 200:
            break
    return found


def bank_file(data: bytes) -> dict | None:
    """For a bank's own file that names one account, and that account is one
    on the Banking page: which one, and how many lines the app's own import
    finds in it. The person is asked, and that import takes it."""
    from app.services.ofx_import import UnreadableStatement, parse_ofx

    if len(data) > BANK_FILE_MOST or b"OFXHEADER" not in data[:20_000] and b"<OFX>" not in data[:20_000]:
        return None
    named = _accounts_in(data)
    if len(named) != 1:  # the app's import would put the lines of all of them on one
        return None
    [(kind, number)] = named
    last4 = number[-4:].decode("ascii", "replace")
    if not re.fullmatch(r"[0-9]{4}", last4) or kind not in (b"BANK", b"CC"):
        return None
    with database.SessionLocal() as db:
        rows = db.query(BankAccount).filter(BankAccount.last_four == last4, BankAccount.is_active.is_(True), BankAccount.account_id.isnot(None)).all()
        if len(rows) != 1 or (rows[0].account.bank_kind == "credit_card") != (kind == b"CC"):
            return None
        found = {"id": rows[0].id, "account_id": rows[0].account_id, "name": rows[0].name, "last4": last4}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    try:
        lines = parse_ofx(text)
    except UnreadableStatement:
        return None
    return {**found, "lines": len(lines)} if lines else None


def what(data: bytes, name: str = "") -> str:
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
    raise Refused(not_taken(name, data), 415)


def plain_name(name: str) -> str:
    """A name to show and to save under: no folder, and nothing that a list
    would not print or that turns the text round."""
    name = re.split(r"[/\\]", name or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    return " ".join(name.split())[-200:] or "document"


def take(data: bytes, name: str, origin: str, actor: str | None) -> dict:
    """Keep a file and put it in the queue. {ref, state, again, said?}"""
    mime, sha = what(data, name), hashlib.sha256(data).hexdigest()
    if there := _again(sha):
        return there
    name = plain_name(name)
    try:
        with store.write() as c:
            ref = _insert(c, data, name, mime, sha, origin, actor)
    except sa.exc.IntegrityError:  # the same file, a moment ago
        if there := _again(sha):
            return there
        raise
    except (sa.exc.OperationalError, *company_file.errors()) as exc:
        log.exception("A paper could not be kept")
        raise (Refused(BUSY, 503) if _locked(exc) else Refused(NO_ROOM, 507)) from None
    _wake()
    return {"ref": ref, "state": "waiting", "again": False}


def _insert(c, data: bytes, name: str, mime: str, sha: str, origin: str, actor: str | None) -> str:
    ref = store.new_ref()
    kept = c.execute(sa.insert(FILES).values(kind=KIND, original_name=name, content_type=mime, size=len(data), sha256=hashlib.sha256(data).hexdigest(), data=data))
    c.execute(
        sa.insert(D).values(
            ref=ref, sha256=sha, name=name, mime=mime, received_bytes=len(data), kept_bytes=len(data),
            stored_file_id=kept.inserted_primary_key[0], origin=origin, received_at=store.now(), received_by=actor,
            state="waiting", tries=0, search=name.casefold(),
        )
    )
    store.note(c, "paper_in", ref, actor, name=name, sha256=sha, origin=origin)
    return ref


def _locked(exc: Exception) -> bool:
    """Something else wrote to the books for longer than SQLite waits. It says
    so itself where the write begins, and through SQLAlchemy after that."""
    return isinstance(exc, (sa.exc.OperationalError, *company_file.errors())) and "is locked" in str(exc)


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
        "on_bank_page": "This statement is on your bank page already.",
        "undone": f"You had this paper on {on}, and its entry was {'voided' if item and item.says == 'voided' else 'undone'}.",
        "not_entered": f"You had this paper on {on} and said \"Not this\".",
        "aside": f"You had this paper on {on} and put it aside.",
    }.get(_shown(row, item), "PraxeumBooks has this paper already.")
    if row.state == "aside" and row.code == "apart":
        said = f"You had this file on {on}. It holds several papers, and each of them is a paper of its own here."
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
        _forget_passwords()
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
        rows = c.execute(sa.select(D.c.id, D.c.ref, D.c.boot_id, D.c.started_at, D.c.tries).where(D.c.state == "reading")).all()
        several = c.dialect.name == "postgresql"  # other workers read too: theirs is left only when it is old
    for row in rows:
        if several and row.boot_id != BOOT_ID and (row.started_at or "") > _minutes_ago(LEFT_AFTER):
            continue
        values = {"state": "stuck", "why": STOPPED, "code": "stopped"} if row.tries >= TRIES else {"state": "waiting"}
        if (_company(), row.ref) in _not_its_fault:
            values = {"state": "waiting", "tries": max(row.tries - 1, 0)}
        with store.write() as c:
            c.execute(sa.update(D).where(D.c.id == row.id, D.c.state == "reading").values(**values))
        _not_its_fault.discard((_company(), row.ref))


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
    """The app is closing in the middle of a file: that is not the file's
    fault. Unless it has been at it for longer than any file may take: the one
    that keeps the queue busy for ever has to come to its last try. The time
    of an AI, which always ends, is not the file's either."""
    from app.edition.proposals import _minutes_ago
    from app.edition.reading.worker import FILE_SECONDS
    from app.services.auth import BOOT_ID

    mine = sa.and_(D.c.state == "reading", D.c.boot_id == BOOT_ID, D.c.tries > 0, sa.or_(D.c.started_at >= _minutes_ago(FILE_SECONDS / 60), D.c.ref.in_([ref for company, ref in _with_an_ai if company == _company()])))
    with store.read() as c:
        if c is None or not c.execute(sa.select(D.c.id).where(mine)).first():
            return
    with store.write() as c:
        c.execute(sa.update(D).where(mine).values(tries=D.c.tries - 1))


def _read_one(row) -> None:
    try:
        try:
            values = _what_became(row)
        except Unreadable as exc:
            values = _unread(row, exc.code, exc.sentence)
        except Exception as exc:
            if _locked(exc):
                raise
            log.exception("Paper %s could not be read", row.ref)
            values = {"state": "stuck", "why": NOT_READ, "code": "error"}
        if values:
            _finish(row, **values)
    except Exception as exc:
        if not _locked(exc):
            raise
        log.warning("The books were locked, so paper %s is read again", row.ref)
        _not_its_fault.add((_company(), row.ref))  # it cannot even be written down now: _left_behind does it


def _what_became(row) -> dict | None:
    """How the paper ends in the queue. None when it is not ours any more: a
    person put it aside meanwhile, or the books were restored from a backup."""
    with store.read() as c:
        there = _live(c, row.ref)
    if there:  # the app stopped between the item and this row
        return {"state": "read"}
    data, password = _bytes(row.stored_file_id), _password_of(row.ref)
    if data is None:
        return {"state": "stuck", "why": GONE, "code": "gone"}
    reading = _open(data, password)
    for page in reading.pages:
        page.words = [w._replace(text=text) for w in page.words if (text := _print(w.text))]
        page.across = [text for said in page.across if (text := _print(said))]
    found, how, looks = _facts_of(reading.pages), "app", []
    facts, accounts, pay = found if isinstance(found, tuple) else (found, None, None)
    parts = [] if password else facts.parts  # its pieces would lie in the books without the lock
    _keep_pages(row.ref, "app", {p.n: p.plain() for p in reading.pages})
    if facts.kind != "statement" and not parts and facts.date and facts.sure.get("date"):
        facts.sure["date"] = not _another_day(data, reading.pages, facts.date, password)
    if facts.kind != "statement" and not parts and not _proved(facts):
        _with_an_ai.add(mine := (_company(), row.ref))
        try:
            facts, how, looks = _ask_ai(row.ref, data, reading, facts, password)
        except Exception:  # what the app read by itself stands without it
            log.exception("An AI could not be asked about paper %s", row.ref)
        finally:
            _with_an_ai.discard(mine)
    for name in ("vendor", "number", "to"):
        if v := getattr(facts, name):
            setattr(facts, name, v._replace(printed=_print(v.printed), value=_print(v.value)) if _print(v.value) else None)
    if not _keep(row, reading, facts, how, looks, pay):
        return None
    if parts and (cut := _apart(row, data, reading.pages, parts)):
        return cut
    if row.mime in ("image/jpeg", "image/png", "image/webp") and row.kept_bytes == row.received_bytes > LARGE:
        _keep_smaller(row, data, reading.pages[0])
    return {"state": "read", "why": _propose(row.ref, facts.kind, accounts)}


def _another_day(data: bytes, pages: list, day: Value, password) -> bool:
    """A total proves itself by its sum, a day by nothing: 12/10 on a photo was
    read as 12/19. Read once more by itself, it has to say the same."""
    from app.edition.reading import fields, ocr, worker

    page = next((p for p in pages if p.n == day.page), None)
    if page is None or page.ocr in (None, "none") or not any(day.box):
        return False
    x0, y0, x1, y1 = day.box
    try:
        drawn = worker.draw(data, page.n, width=2400, turned=page.turned, password=password)
        return fields.another_day(ocr.at(drawn, (x0 / page.width, y0 / page.height, x1 / page.width, y1 / page.height), _engine()), day.value)
    except Exception:  # it was read once, and that stands
        log.exception("A day could not be read once more")
        return False


def _apart(row, data: bytes, pages: list, parts: list, actor: str = "PraxeumBooks") -> dict | None:
    """Each paper of the file as one of its own, that waits to be read like any
    other. How the file they came in ends, or None: then it stays one paper."""
    from app.edition.reading import worker

    page = {p.n: p for p in pages}
    shares = lambda p, place: place and [place[0] / p.width, place[1] / p.height, place[2] / p.width, place[3] / p.height]  # noqa: E731
    try:
        files = worker.cut(data, [[[n, shares(page[n], place), page[n].turned] for n, place in part] for part in parts])
    except Unreadable:
        log.warning("Paper %s could not be taken apart", row.ref)
        return None
    if any(len(one) > MAX_BYTES for one, _ in files):
        return None
    stem, made = re.sub(r"\.\w{2,5}$", "", row.name)[:180], []
    with store.write() as c:
        for n, ((one, kind), part) in enumerate(zip(files, parts), 1):
            # known by where it came from: written anew, a PDF differs in its time
            sha = hashlib.sha256(f"{row.sha256}:{json.dumps(part)}".encode()).hexdigest()
            if c.execute(sa.select(D.c.id).where(D.c.sha256 == sha)).first():
                continue  # it was taken apart before, and has its papers
            name, mime = f"{stem} ({n} of {len(files)}).{kind}", {"pdf": "application/pdf", "jpg": "image/jpeg"}[kind]
            ref = _insert(c, one, name, mime, sha, row.origin, row.received_by)
            made.append(ref)
        store.note(c, "paper_apart", row.ref, actor, papers=made)
    return {"state": "aside", "code": "apart", "why": f"This file holds {len(files)} papers. Each of them is a paper of its own here."}


def _unread(row, code: str, sentence: str) -> dict:
    mine = _company(), row.ref
    if code == "stopped":  # the reader was ended from outside, as a shutdown does it: that says nothing of the file
        _ended[mine] = _ended.get(mine, 0) + 1
        if _ended[mine] <= ENDED:
            return {"state": "waiting", "tries": D.c.tries - 1}
        sentence = NOT_READ
    if code == "password" and _password_of(row.ref):
        _forget_password(row.ref)
        sentence = WRONG_PASSWORD
    return {"state": "stuck", "why": sentence, "code": code}


def _mine(row):
    """This paper, in this reading of it. By more than its number: a backup
    restored meanwhile gives the numbers out again."""
    return sa.and_(D.c.id == row.id, D.c.ref == row.ref, D.c.state == "reading", D.c.started_at == row.started_at)


def _print(text) -> str:
    """Only what a printer would print: a page's text can hold anything. And
    never "$1.id", which in the Inbox stands for what a step has made."""
    text = "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in str(text)).strip()
    return text.replace("$", "") if _REF_IN.fullmatch(text) else text


def _finish(row, **values) -> None:
    """Unless a person did something with it meanwhile."""
    with store.write() as c:
        c.execute(sa.update(D).where(_mine(row)).values(**values))


def _open(data: bytes, password: str | None):
    from app.edition.reading import worker

    return worker.read(data, password=password, engine=_engine())


def _engine() -> str | None:
    """The text reader chosen in the settings."""
    from app.services.settings_service import get_setting_raw

    with database.SessionLocal() as db:
        return get_setting_raw(db, "ocr_engine")


def _facts_of(pages):
    """(the facts, the accounts of a statement, how it asks to be paid), found
    in the reader's process and under its clock: a page can be made so that
    the search in it takes hours. Or the facts alone: the rest is then worked
    out where it is asked for."""
    from app.edition.reading import fields, worker
    from app.services.backup_service import current_company_name
    from app.services.currency import home_currency

    with database.SessionLocal() as db:
        us = current_company_name(db) or ""  # stands on every bill too, and is not who it is from
        home = home_currency(db)
    return worker.facts(pages, us, home) if hasattr(worker, "facts") else fields.find(pages, us)


def _accounts_of(ref: str) -> list | None:
    """Of a paper that a person calls a statement, by the reader too. None:
    none were found, or it says why when it is asked here."""
    from app.edition.reading import worker

    return worker.facts(of(ref).pages, statement=True)[1] if hasattr(worker, "facts") else None


def _bytes(stored_file_id: int) -> bytes | None:
    with store.read() as c:
        return c and c.execute(sa.select(FILES.c.data).where(FILES.c.id == stored_file_id)).scalar()


def _pack(value) -> bytes:
    return zlib.compress(json.dumps(value, default=str).encode())


def _unpack(data: bytes):
    return json.loads(zlib.decompress(data))


def _keep_pages(ref: str, how: str, pages: dict) -> None:
    for key in [k for k in list(_no_words) if k[:2] == (_company(), ref)]:
        _no_words.pop(key, None)  # read twice within a second, its key is the same
    with store.write() as c:
        if c.execute(sa.select(D.c.id).where(D.c.ref == ref)).first() is None:
            return  # deleted meanwhile, or not in the books that were restored
        c.execute(sa.delete(R).where(R.c.document == ref, R.c.how == how, sa.true() if how == "app" else R.c.page.in_(pages)))
        for n, page in pages.items():
            c.execute(sa.insert(R).values(document=ref, page=n, how=how, data=_pack(page), made_at=store.now()))


def _keep(row, reading, facts: Facts, how: str, looks: list, pay: list | None) -> bool:
    """Whether the paper was still there to write to."""
    from app.edition.reading import words

    text, room = [], SEARCHED
    for page in reading.pages:
        for line in words.lines(page):
            if room > 0:
                text.append(line[:room])
                room -= len(line) + 1
    vendor, number, on, total = (v.value if (v := getattr(facts, k)) else None for k in ("vendor", "number", "date", "total"))
    with store.write() as c:
        done = c.execute(
            sa.update(D).where(_mine(row))
            .values(
                pages=reading.count, kind=facts.kind, how=how, facts=json.dumps({"facts": facts.plain(), "looks": looks, "pay": pay}, default=str),
                vendor=vendor and str(vendor)[:200], number=number and str(number)[:100], dated=on and on.isoformat(), cents=_cents(total),
                search=" ".join([row.name, str(vendor or ""), str(number or ""), *text]).casefold(),
            )
        )
        return done.rowcount == 1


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
        # only over the very file that was read: this is the one place that replaces an original
        same = sa.and_(FILES.c.id == row.stored_file_id, FILES.c.kind == KIND, FILES.c.sha256 == hashlib.sha256(data).hexdigest())
        if c.execute(sa.update(FILES).where(same).values(data=small, size=len(small), sha256=hashlib.sha256(small).hexdigest(), content_type="image/jpeg")).rowcount:
            c.execute(sa.update(D).where(D.c.ref == row.ref).values(mime="image/jpeg", kept_bytes=len(small)))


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
    if not any(got.total for _, got in found):
        return facts, "app", []
    out, how, looks = _joined(found, facts)
    if facts.total is not None and any(p.words for p in reading.pages) and not any(out.sure.get(k) for k in ("vendor", "date", "total")):
        # the page has words of its own, and nothing the AI says is among them
        read = " ".join(filter(None, (str(out.vendor.value) + "," if out.vendor else "", cards.money_text(out.total.value) if out.total else "")))
        return facts, "app", [["two_readings", f"The AI read something else on it: {read.rstrip(',')}. None of that is on this paper, so it was not used."]]
    return out, how, looks


def _joined(found: list, own: Facts) -> tuple[Facts, str, list]:
    """One set of facts from the pages an AI read: who and when from the first
    that says so, the money from the last page with a total. What it left out
    is what the app read itself."""
    last = next((page, got) for page, got in reversed(found) if got.total)
    money = ("subtotal", "tax", "tip", "total")
    out, looks = Facts(kind=found[0][1].kind, adds=last[1].adds, more_than_one=any(got.more_than_one for _, got in found)), []
    for name in ("vendor", "date", "number", "due", "account_last4", *money):
        for page, got in [last] if name in money else found:
            if value := getattr(got, name):
                setattr(out, name, Value(value.printed or "", value.value, page.n, value.box or (0, 0, 0, 0)))
                out.sure[name] = got.sure.get(name) is True
                break
        else:
            if name not in money and (value := getattr(own, name)):
                setattr(out, name, value)
                out.sure[name] = own.sure.get(name, True)
    out.to = own.to
    both = [got for _, got in found if got.vendor and got.total]
    if own.more_than_one:
        out.more_than_one, out.adds = True, None
    if len(both) > 1 and (own.more_than_one or not _alike(both[0].vendor.value, both[-1].vendor.value)):
        # whose day goes with whose total nobody can say
        out.more_than_one, out.adds = True, None
        for name in ("number", "date", "due", *money):
            setattr(out, name, None)
    out.sure["kind"] = out.kind == own.kind and own.sure.get("kind") is True
    out.currency = next((got.currency for _, got in found if got.currency), None)
    for _, got in found:
        looks += [list(one) for one in got.looks if list(one) not in looks]
    if own.total is not None and out.total is not None and own.total.value != out.total.value:
        looks.append(["two_readings", f"PraxeumBooks took {cards.money_text(own.total.value)} for the total, and the AI took {cards.money_text(out.total.value)}."])
    # either stands on the page, so nothing else would say so: "Return by 01/14/2027" is a day too
    if own.date is not None and out.date is not None and own.date.value != out.date.value:
        looks.append(["two_readings", f"PraxeumBooks took {cards.day(own.date.value)} for the date, and the AI took {cards.day(out.date.value)}."])
    if own.vendor is not None and own.sure.get("vendor") and out.vendor is not None and not _alike(own.vendor.value, out.vendor.value):
        looks.append(["two_readings", f"PraxeumBooks took {own.vendor.value} for the name, and the AI took {out.vendor.value}."])
    return out, "ai", looks


def _alike(a, b) -> bool:
    from app.services.possible_duplicates import similar_payees

    return similar_payees(str(a), str(b))


# -- its item ------------------------------------------------------------------


def _propose(ref: str, kind: str, accounts: list | None = None) -> str | None:
    """Put the paper's item in the Inbox. None, or why it has none."""
    from app.edition import proposals

    if kind == "statement":
        return _propose_statement(ref, accounts)
    one = of(ref)

    def suggest(db, vendor, accounts):
        """By the vendor's name alone: the words of a paper the app read by
        itself are sent to nobody, and Settings says so."""
        try:
            from app.edition import page_ai

            return page_ai.suggest_category(db, vendor, None, accounts)
        except Exception:  # it is only an idea
            log.exception("An AI could not be asked for a category")
            return None

    steps, why = paper.prepare(one, suggest)
    if why:
        return why
    proposals.save(steps, origin="document", proposer="PraxeumBooks", document=ref)
    return None


def _propose_statement(ref: str, accounts: list | None = None) -> str | None:
    from app.edition import proposals, statements

    pages, why, by = of(ref).pages, NO_LINES, "PraxeumBooks"
    try:
        if made := [statements.propose(ref, one, None, by) for one in accounts] if accounts is not None else statements.from_pages(ref, pages, by):
            _ideas(made)
            return _date_statements(ref)
    except proposals.Refused as exc:
        why = str(exc)
    if 0 < len(pages) <= AI_STATEMENT:
        row = _row(ref)
        try:
            copied = _asked(ref, _bytes(row.stored_file_id), pages, "statement", _password_of(ref))
            if _row(ref).state != row.state:
                return None  # put aside while the AI was at it, which takes minutes
            if len(copied) == len(pages) and (made := statements.from_ai(ref, [got for _, got in copied], by)):
                _ideas(made)
                return _date_statements(ref)
        except Exception:  # the bank page still takes the bank's own file
            log.exception("An AI could not be asked about statement %s", ref)
    return why


def _ideas(made: list) -> None:
    """The names of the shops alone are asked about, and the item is there
    without an answer too."""
    from app.edition import statements

    def suggest(db, names):
        from app.edition import page_ai

        return page_ai.suggest_categories(db, names, paper._spending(db))

    for ref in made:
        try:
            statements.think(ref, suggest)
        except Exception:
            log.exception("An AI could not be asked about the lines of statement %s", ref)


def _date_statements(ref: str | None = None) -> None:
    """A statement is of the day it ends: by that it is found, and lies in the
    right year. Without a ref, those that have no day yet."""
    from app.edition import statements

    S = statements.table.c
    q = sa.select(S.document, sa.func.max(S.end).label("end")).join(D, D.c.ref == S.document).where(S.end.isnot(None)).group_by(S.document)
    with store.read() as c:
        rows = [] if c is None else c.execute(q.where(D.c.dated.is_(None) if ref is None else D.c.ref == ref)).all()
    if rows:
        with store.write() as c:
            for row in rows:
                c.execute(sa.update(D).where(D.c.ref == row.document).values(dated=row.end))


def of(ref: str | None) -> "paper.Paper | None":
    """The paper as the checks compare it with its entry."""
    with store.read() as c:
        row = c and ref and c.execute(sa.select(D).where(D.c.ref == ref)).first()
        if not row:
            return None
        pages = [Page.of(_unpack(r.data)) for r in c.execute(sa.select(R).where(R.c.document == ref, R.c.how == "app").order_by(R.c.page))]
        key = store._get(c, "paper_key") or ""
    kept = json.loads(row.facts) if row.facts else {}
    pay = kept.get("pay")
    said = json.loads(row.said) if row.said else {}
    return paper.Paper(
        ref=ref, facts=Facts.of(kept["facts"]) if kept else Facts(), pages=pages, count=row.pages or max(len(pages), 1), kind=said.get("kind"), said=said,
        sha256=row.sha256, stored_file_id=row.stored_file_id, looks=kept.get("looks") or [],
        marks={text: paper.mark(key, text) for text in (paper.payment_details(pages) if pay is None else pay)}, known_marks=_Known(),
    )


class _Known:
    """{vendor: the marks of its earlier papers}, of those whose entry stands:
    a forged bill that was undone vouches for nothing. Looked up when it is
    asked for, and only of the vendor that is asked about."""

    def get(self, vendor_id: int) -> set | None:
        with store.read() as c:
            kept = c and c.execute(sa.select(V.c.marks).where(V.c.vendor_id == vendor_id)).scalar()
            by_paper = json.loads(kept or "{}")
            if not isinstance(by_paper, dict):  # as an early version wrote it, without the papers
                return None
            rows = c.execute(sa.select(D.c.ref, D.c.record_type, D.c.record_id).where(D.c.record_id.isnot(None), D.c.ref.in_(by_paper))).all()
            void = _fallen(c, {(r.record_type, r.record_id) for r in rows})
        stand = [by_paper[r.ref] for r in rows if (r.record_type, r.record_id) not in void]
        return set().union(*stand) if stand else None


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
        rows = [(r.ref, one) for r in c.execute(q if ref is None else q.where(D.c.ref == ref)) if (one := _entry_of(r))]
        void = _fallen(c, {one for _, one in rows})  # an older item's, which the paper was freed of
    done = set()
    for one, entry in rows:
        if one not in done and entry not in void:
            done.add(one)
            _attach(one, *entry)
    if ref is None:
        _catch_up()
    elif (item := _items([ref]).get(ref)) and item.says != "in_inbox":
        _forget_shared(ref)
    return len(done)


def _entry_of(step) -> tuple | None:
    """(expense | bill | vendor_credit | bank_entry, its id) that this step made."""
    made = (json.loads(step.answer or "null") or {}).get("id")
    return (RECORDS[step.template][0], int(made)) if made else None


def _fallen(c, entries: set) -> set:
    """Those of these entries, each (kind, id), that do not stand any more,
    wherever they were voided. One that was changed lives on in the one that
    took its place."""
    out = set()
    for kind, model in RECORDS.values() if entries else ():
        t = model.__table__
        now = {i: i for k, i in entries if k == kind}
        for _ in range(100 if "replaced_by_id" in t.c else 0):  # changed more than once; a bill is changed in its place
            after = _by_id(c, sa.select(t.c.id, t.c.replaced_by_id).where(t.c.replaced_by_id.isnot(None)), t, now.values())
            if not after:
                break
            now = {i: after.get(n, n) for i, n in now.items()}
        there = sa.select(t.c.id, t.c.id)
        stand = set(_by_id(c, there.where(t.c.status != VOID[kind]) if kind in VOID else there, t, now.values()))
        if model is Transaction:
            with Session(bind=c, join_transaction_mode="rollback_only") as db:  # it reads, and ends nothing of c's
                stand -= voided_transaction_ids(db, stand)
        out |= {(kind, i) for i, n in now.items() if n not in stand}
    return out


def _by_id(c, query, t, ids) -> dict:
    ids, out = sorted(set(ids)), {}
    for n in range(0, len(ids), 500):
        out |= {row[0]: row[1] for row in c.execute(query.where(t.c.id.in_(ids[n : n + 500])))}
    return out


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
        c.execute(sa.update(D).where(D.c.ref == ref).values(record_type=kind, record_id=record_id, **_as_entered(row, name, on, amount)))
        if vendor_id and seen and seen.marks:
            _remember(c, vendor_id, seen)
        store.note(c, "paper_kept", ref, "system", entry=f"{kind}:{record_id}")


def _as_entered(row, name, on, amount) -> dict:
    """What a paper is found by, once it has an entry."""
    known = (name or "").casefold() in (row.search or "")
    return {
        "vendor": (name or row.vendor or "")[:200] or None, "dated": on.isoformat(), "cents": _cents(amount),
        "search": row.search if known else f"{row.search} {name}".casefold(),
    }


def _remember(c, vendor_id: int, seen) -> None:
    """How this vendor's papers ask to be paid, now that a person said yes to
    one: {paper: its marks}, so that it counts only while its entry stands."""
    if not store._get(c, "paper_key"):
        store._set(c, "paper_key", secrets.token_hex(32))
    key = store._get(c, "paper_key")
    kept = {v.vendor_id: json.loads(v.marks) for v in c.execute(sa.select(V).where(sa.or_(V.c.vendor_id == vendor_id, V.c.marks.contains(seen.ref))))}
    kept = {k: v for k, v in kept.items() if isinstance(v, dict)}
    for one in kept.values():
        one.pop(seen.ref, None)  # it was entered under another vendor before
    kept.setdefault(vendor_id, {})[seen.ref] = sorted({paper.mark(key, text) for text in seen.marks})
    for one, marks in kept.items():
        c.execute(sa.delete(V).where(V.c.vendor_id == one))
        c.execute(sa.insert(V).values(vendor_id=one, marks=json.dumps(marks), seen_at=store.now()))


def _catch_up() -> None:
    """Entries changed on their own page: upstream voids the old one and posts
    a new one, and the file belongs to that one now. A bill is changed in its
    place, and its paper is then found by what the bill says today."""
    found = []
    with store.read() as c:
        for kind, model in () if c is None else (("expense", Transaction), ("vendor_credit", VendorCredit)):
            t = model.__table__
            rows = c.execute(sa.select(D.c.ref, t.c.replaced_by_id).join(t, t.c.id == D.c.record_id).where(D.c.record_type == kind, t.c.replaced_by_id.isnot(None))).all()
            found += [(row.ref, kind, row.replaced_by_id) for row in rows]
    for one in found:
        _follow(*one)
    _date_statements()
    differ = []
    with store.read() as c:
        for kind, model in () if c is None else (("bill", Bill), ("vendor_credit", VendorCredit)):
            t, v = model.__table__, Vendor.__table__
            rate = t.c.exchange_rate if "exchange_rate" in t.c else sa.literal(None)
            q = sa.select(D.c.ref, D.c.vendor, D.c.dated, D.c.cents, D.c.search, t.c.date, t.c.total, rate.label("rate"), v.c.name.label("now"))
            q = q.join(t, t.c.id == D.c.record_id).outerjoin(v, v.c.id == t.c.vendor_id).where(D.c.record_type == kind, t.c.status != VOID[kind])
            for row in c.execute(q):
                says = _as_entered(row, row.now, row.date, cards._q(Decimal(str(row.total or 0)) * Decimal(str(row.rate or 1))))
                if any(says[k] != getattr(row, k) for k in says):
                    differ.append((row.ref, says))
    if differ:
        with store.write() as c:
            for ref, says in differ:
                c.execute(sa.update(D).where(D.c.ref == ref).values(**says))


def _caught_up() -> None:
    """For a list: it is shown as it was when this cannot be done just now."""
    try:
        _catch_up()
    except Exception:
        log.exception("The papers could not be compared with their entries")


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
    """Four of upstream's names. Deleting the attachment of an entry must not
    destroy the original, an entry that is changed takes its paper along, and
    a company file with its papers in it outgrows the 1 GB a backup may have
    and the 20 MB of an accountant's copy."""
    from app.routes import accountants_copy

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

    read_limited = accountants_copy.read_limited

    async def read_copy(file, label="File"):
        # as much as was sent: a file asked for 20 GB makes room for them first
        sent = min(file.size or 0, BACKUP_MOST) if label == "accountant's copy" else 0
        return await read_limited(file, label=label, max_bytes=max(sent, MAX_IMPORT_BYTES))

    keep_papers._ours = replace_and_follow._ours = read_copy._ours = True
    file_store.delete_stored, replace_transaction.replace = keep_papers, replace_and_follow
    accountants_copy.read_limited = read_copy
    larger_backups()


def larger_backups() -> None:
    """The papers are in the company file, so its backups pass upstream's
    limit. The launcher opens a backup before the app runs, and calls this too,
    each time: another limit than upstream's own is somebody's choice."""
    if backup_files.BACKUP_FILE_MAX_BYTES != UPSTREAMS_MOST:
        return
    backup_files.TOO_LARGE_MESSAGE = backup_files.TOO_LARGE_MESSAGE.replace(
        f"{backup_files.BACKUP_FILE_MAX_BYTES // 1024**3} GB", f"{BACKUP_MOST // 1024**3} GB"
    )
    backup_files.BACKUP_FILE_MAX_BYTES = BACKUP_MOST


# -- decided by a person -------------------------------------------------------


def _row(ref: str):
    with store.read() as c:
        row = c and c.execute(sa.select(D).where(D.c.ref == ref)).first()
    if not row:
        raise Refused(NOT_HERE, 404)
    return row


def _live(c, ref: str) -> str | None:
    """The state of the item that stands for this paper, while there is one.
    An item whose entry was voided does not: the paper is free again."""
    item = _states(c, [ref]).get(ref)
    return item.state if item and item.says in ("in_inbox", *IN_THE_BOOKS) else None


def _refuse_second(c, ref: str) -> None:
    """One paper is one entry, whoever proposes it."""
    if live := _live(c, ref):
        raise Refused(DECIDED if live == "applied" else IN_INBOX)


def refuse_for_assistant(c, ref: str) -> None:
    """After proposals.save has put aside the card that may be completed."""
    _refuse_second(c, ref)
    state = c.execute(sa.select(D.c.state).where(D.c.ref == ref)).scalar()
    if state == "aside" or _closed(c, [ref]):
        raise Refused(NO_PAPER)  # as it is told of a page of it
    if state in ("waiting", "reading"):
        raise Refused(BEING_READ)  # there is nothing yet to compare its figures with


def _closed(c, refs: list) -> set:
    """Those of these papers that are a bank statement, whoever knows it: the
    app, a person who said so, or an item that was made of it."""
    found = set()
    for n in range(0, len(refs), 500):
        some = refs[n : n + 500]
        for row in c.execute(sa.select(D.c.ref, D.c.kind, D.c.said).where(D.c.ref.in_(some))):
            if row.kind == "statement" or json.loads(row.said or "{}").get("kind") == "statement":
                found.add(row.ref)
        found.update(c.execute(sa.select(P.c.document).where(P.c.document.in_(some), P.c.kind == "statement")).scalars())
    return found


def closed(row) -> bool:
    """Whether this paper is a bank statement: no AI connection sees one."""
    with store.read() as c:
        return c is not None and row.ref in _closed(c, [row.ref])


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
    """Also a paper that is being read: what the reader still says of it is
    then left out (_mine)."""
    row = _row(ref)
    with store.read() as c:
        _refuse_second(c, ref)
    _put(row, "paper_aside", actor, state="aside")
    return get(ref)


def split(ref: str, actor: str) -> dict:
    """A person says that there are several on it: each page is one, or the
    two on this page are. Its own item is put away, once they are there."""
    from app.edition import proposals
    from app.edition.reading import worker

    row, pages = _row(ref), of(ref).pages
    item = _items([ref]).get(ref)
    if row.state in ("waiting", "reading") or not pages:
        raise Refused(BEING_READ if row.state != "stuck" else row.why or NOT_READ)
    if item and item.state in proposals.WAITING:
        one = proposals.get(item.ref)
        if any(s["state"] == "applied" for s in one["steps"]):
            raise Refused(DECIDED)
    elif item and item.says in IN_THE_BOOKS or item and item.says == "in_inbox":
        raise Refused(DECIDED if item.says != "in_inbox" else IN_INBOX)
    data = _bytes(row.stored_file_id)
    if data is None:
        raise Refused(GONE, 404)
    if _password_of(ref):
        raise Refused(CUT_LOCKED)
    try:
        parts = [[[p.n, None]] for p in pages] if len(pages) > 1 else worker.halves(pages[0])
        cut = parts and _apart(row, data, pages, parts, actor)
    except Unreadable as exc:
        raise Refused(CUT_LOCKED if exc.code == "password" else ONE_PAPER) from None
    if not cut:
        raise Refused(ONE_PAPER)
    if item and item.state in proposals.WAITING:
        try:
            proposals.reject(item.ref, proposals.seen_hash(one), actor, "It holds several papers, and each has a card of its own now.", bring_back=False)
        except proposals.Refused as exc:
            raise Refused(str(exc)) from None
    with store.write() as c:
        c.execute(sa.update(D).where(D.c.id == row.id).values(**cut))
    _wake()
    return get(ref)


def password(ref: str, given: str, actor: str) -> dict:
    """It opens the file for as long as the app runs."""
    row = _row(ref)
    _keep_password(ref, given)
    if row.state == "stuck" and row.code == "password":
        _put(row, "paper_password", actor, state="waiting", tries=0, why=None, code=None)
        _wake()
    return get(ref)


def _several(c) -> bool:
    """Whether other processes answer for this company too (Docker's workers)."""
    return c is not None and c.dialect.name == "postgresql"


def _keep_password(ref: str, given: str) -> None:
    """In this process's memory. Where several answer, each has to have it:
    there it lies in the database under the app's own key, until the paper is
    decided or the app starts anew."""
    with store.read() as c:
        several = _several(c)
    if several:
        with store.write() as c:
            store._set(c, f"pass.{ref}", f"{store.now()} {encryption.encrypt(given)}")
    else:
        _passwords[_company(), ref] = given


def _password_of(ref: str) -> str | None:
    with store.read() as c:
        if not _several(c):
            return _passwords.get((_company(), ref))
        kept = store._get(c, f"pass.{ref}")
    return encryption.decrypt(kept.split(" ", 1)[1]) if kept else None


def _forget_password(ref: str) -> None:
    _passwords.pop((_company(), ref), None)
    _forget_shared(ref)


def _forget_shared(ref: str) -> None:
    with store.read() as c:
        kept = _several(c) and store._get(c, f"pass.{ref}")
    if kept:
        with store.write() as c:
            c.execute(sa.delete(store.meta).where(store.meta.c.key == f"pass.{ref}"))


def _forget_passwords() -> None:
    """Those of an earlier start of the app."""
    M = store.meta.c
    old = sa.and_(M.key.like("pass.%"), M.value < _STARTED)
    with store.read() as c:
        there = _several(c) and c.execute(sa.select(M.key).where(old)).first()
    if there:
        with store.write() as c:
            c.execute(sa.delete(store.meta).where(old))


def enter(ref: str, kind: str, actor: str) -> dict:
    """A person says what it is. What could not be read, the card asks for."""
    row = _free(ref)
    if kind not in (*paper.KINDS, "statement"):
        raise Refused("Say whether it is a receipt, a bill, a credit, money back or a statement.", 422)
    _put(row, "paper_kind", actor, state="read", why=None, code=None, said=json.dumps({"kind": kind}), record_type=None, record_id=None)
    try:
        why = _propose(ref, kind, _accounts_of(ref) if kind == "statement" else None)
    except Unreadable as exc:
        why = exc.sentence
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
    _forget_password(ref)


# -- found again ---------------------------------------------------------------

_SHORT = [D.c[k] for k in ("id", "ref", "name", "mime", "origin", "received_at", "received_by", "received_bytes", "kept_bytes", "state", "why", "code", "pages", "kind", "how", "vendor", "number", "dated", "cents", "record_type", "record_id")]
_NEEDS = sa.or_(D.c.state == "stuck", sa.and_(D.c.state == "read", sa.or_(D.c.why.isnot(None), ~sa.exists().where(P.c.document == D.c.ref))))
_ITEM_SAYS = {"applied": "entered", "undone": "undone", "rejected": "not_entered", "replaced": "not_entered"}


class _Item(NamedTuple):
    ref: str
    state: str
    says: str  # in_inbox | entered | on_bank_page | voided | undone | not_entered
    lines: tuple = (0, 0)  # of a statement: entered, and on the bank page without a category


def _states(c, refs: list) -> dict:
    """{paper: the _Item to decide, else the one that stands for it in the
    books, else its newest}. What became of an entry the entry says itself: it
    may have been voided on its own page."""
    items, made = [], {}
    for n in range(0, len(refs), 500):
        some = P.c.document.in_(refs[n : n + 500])
        items += c.execute(sa.select(P.c.id, P.c.document, P.c.ref, P.c.state, P.c.kind).where(some)).all()
        q = sa.select(P.c.id, T.c.template, T.c.answer).join(T, T.c.proposal_id == P.c.id)
        for row in c.execute(q.where(some, P.c.state == "applied", T.c.state == "applied", T.c.template.in_(RECORDS))):
            if entry := _entry_of(row):
                made.setdefault(row.id, set()).add(entry)
    void, best = _fallen(c, set().union(*made.values())), {}
    for row in items:  # a statement has one for each account
        says = _ITEM_SAYS.get(row.state, "in_inbox")
        if says == "entered" and made.get(row.id) and made[row.id] <= void:
            says = "voided"
        rank = (says == "in_inbox", says == "entered", row.id)
        if row.document not in best or rank > best[row.document][0]:
            best[row.document] = rank, _Item(row.ref, row.state, says), row.kind
    return {ref: item._replace(says="on_bank_page") if kind == "statement" and item.says == "entered" else item for ref, (_, item, kind) in best.items()}


def _items(refs: list) -> dict:
    """The same with what became of a statement's lines."""
    from app.edition import statements

    with store.read() as c:
        found = {} if c is None or not refs else _states(c, refs)
    count = getattr(statements, "waiting", lambda ref: (0, 0))
    for ref, item in found.items():
        if item.says == "on_bank_page":
            lines = tuple(count(ref))
            found[ref] = item._replace(lines=lines, says="on_bank_page" if lines[1] else "entered")
    return found


def _shown(row, item) -> str:
    """waiting | reading | needs_you | aside | in_inbox | entered | on_bank_page | undone | not_entered"""
    if row.state in ("waiting", "reading", "aside"):
        return row.state
    if row.state == "stuck" or row.why or item is None:
        return "needs_you"
    return "undone" if item.says == "voided" else item.says


def _short(row, item) -> dict:
    keep = ("ref", "name", "mime", "origin", "received_at", "received_by", "received_bytes", "kept_bytes", "code", "pages", "kind", "how", "vendor", "number")
    shown = _shown(row, item)
    return {
        **{k: getattr(row, k) for k in keep},
        "state": row.state, "shown": shown, "date": row.dated,
        "amount": None if row.cents is None else f"{Decimal(row.cents) / 100:.2f}",
        "why": "Its entry was voided." if shown == "undone" and item.says == "voided" else row.why,
        "item": {"ref": item.ref, "state": item.state} if item else None,
        "lines": {"entered": item.lines[0], "waiting": item.lines[1]} if item and any(item.lines) else None,
        "entry": {"kind": row.record_type, "id": row.record_id, "hash": f"#/{PAGES[row.record_type]}/{row.record_id}"} if row.record_id else None,
    }


# one without a date is of the year it came in
_WHEN = sa.func.coalesce(D.c.dated, D.c.received_at)


def _of_year(year: int):
    return sa.and_(_WHEN >= f"{year:04d}", _WHEN < f"{year + 1:04d}")


def listed(state=None, vendor=None, year=None, q=None, low=None, high=None, before=None, limit: int = 100, only_entered: bool = False) -> list[dict]:
    """Newest first. `state` is one of the row's own, or "needs_you"."""
    if state in (None, "read"):  # the others have no entry
        _caught_up()
    s = sa.select(*_SHORT).order_by(D.c.id.desc()).limit(limit)
    if state:
        s = s.where(_NEEDS if state == "needs_you" else D.c.state == state)
    if vendor:
        s = s.where(sa.func.lower(D.c.vendor).contains(vendor.lower(), autoescape=True))
    if year:
        s = s.where(_of_year(year))
    if low is not None:
        s = s.where(D.c.cents >= _cents(low))
    if high is not None:
        s = s.where(D.c.cents <= _cents(high))
    for word in (q or "").casefold().split()[:10]:
        said = D.c.search.contains(word, autoescape=True)
        amount = _amount_in(word)
        s = s.where(said if amount is None else sa.or_(said, D.c.cents == amount))
    out = []
    while True:
        with store.read() as c:
            rows = [] if c is None else c.execute(s if before is None else s.where(D.c.id < before)).all()
        items = _items([r.ref for r in rows])
        found = [{**_short(r, items.get(r.ref)), "id": r.id} for r in rows]
        out += [d for d in found if d["shown"] in IN_THE_BOOKS] if only_entered else found
        if not only_entered or len(rows) < limit or len(out) >= limit:
            return out[:limit]
        before = rows[-1].id


def entered(ref: str) -> bool:
    """Whether this paper is in the books, and so for whoever may read them."""
    return _shown(_row(ref), _items([ref]).get(ref)) in IN_THE_BOOKS


_no_words: dict = {}  # {(company, ref, when it was read): whether a page has none that can be read}


def not_shown(refs) -> set:
    """Those of these papers with a page that an AI connection is not shown:
    nobody could find a bank number on it to cover (page_ai.for_assistant)."""
    from app.edition import page_picture

    refs = [r for r in refs if r]
    if not refs or store.setting("ai_assistant_photos") == "1":
        return set()
    found, company = set(), _company()
    with store.read() as c:
        rows = [] if c is None else [r for n in range(0, len(refs), 500) for r in c.execute(sa.select(D.c.ref, D.c.started_at, D.c.state).where(D.c.ref.in_(refs[n : n + 500])))]
        for row in rows:
            key = company, row.ref, row.started_at
            if row.state in ("waiting", "reading"):
                continue
            if key not in _no_words:
                pages = c.execute(sa.select(R.c.data).where(R.c.document == row.ref, R.c.how == "app")).scalars()
                _no_words[key] = any(not page_picture.readable(Page.of(_unpack(p))) for p in pages)
            if _no_words[key]:
                found.add(row.ref)
        hidden = _closed(c, sorted(found)) if found else set()  # a statement is shown to none
    for old in list(_no_words)[:-5000]:
        _no_words.pop(old, None)
    return found - hidden


def for_assistants() -> list[dict]:
    """The papers an AI connection is told of."""
    rows = [d for d in listed(limit=500) if d["shown"] in ("needs_you", "in_inbox", "waiting", "reading")]
    from app.edition import proposals

    with store.read() as c:
        hidden = set() if c is None else _closed(c, [d["ref"] for d in rows])
        # what the app could not tell on a card that the assistant may complete
        for d in rows:
            d["missing"] = proposals.lacking(c, d["ref"]) if d["item"] and d["item"]["state"] == "needs_you" and d["ref"] not in hidden else ""
            d["said_no"] = [why or "no reason given" for _, why in proposals.said_no(c, d["ref"])][:3] if c is not None else []
    return [d for d in rows if d["ref"] not in hidden]


def _amount_in(word: str) -> int | None:
    plain = word.lstrip("$").replace(",", "")
    try:
        return _cents(plain) if re.fullmatch(r"\d{1,12}(\.\d\d)?", plain) else None
    except InvalidOperation:
        return None


def without_an_item() -> list[dict]:
    """What the Inbox shows beside its items: on its way, or in need of a person."""
    rows = [d for state in ("needs_you", "reading", "waiting") for d in listed(state=state, limit=500)]
    closed_ = not_shown([d["ref"] for d in rows if d["shown"] == "needs_you"])
    return [{**d, "not_shown": d["ref"] in closed_} for d in rows]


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
    "number": ("bill_number", "ref_number", "memo"), "due": ("due_date",), "account_last4": ("paid_from_account_id", "account_id"),
}


def get(ref: str) -> dict:
    row, seen = _row(ref), of(ref)
    item = _items([ref]).get(ref)
    out = _short(row, item)
    out["page_list"] = [{"n": p.n, "width": p.width, "height": p.height, "source": p.source, "read": bool(p.words)} for p in seen.pages]
    out["not_shown"] = out["shown"] in ("needs_you", "in_inbox") and bool(not_shown([ref]))
    out["several"] = seen.facts.more_than_one or bool(item) and _says(item.ref, "several")
    out["facts"], out["marks"] = {}, {}
    for name in ("vendor", "date", "number", "due", "subtotal", "tax", "tip", "total", "account_last4"):
        if (v := getattr(seen.facts, name)) is None:
            continue
        place = {"page": v.page, "box": list(v.box)} if any(v.box) else None
        out["facts"][name] = {"printed": v.printed, "value": str(v.value), "sure": seen.sure(name), "there": paper._is_printed(seen, v.printed or v.value) if seen.lines else True, **(place or {})}
        if place and item:
            out["marks"][name] = place
    if item and out["marks"]:
        out["marks"] = _by_field(item.ref, out["marks"])
    return out


def _says(ref: str, code: str) -> bool:
    """Whether a check of this item says so."""
    with store.read() as c:
        checks = c and c.execute(sa.select(P.c.checks).where(P.c.ref == ref)).scalar()
    return any(one["code"] == code for one in json.loads(checks or "[]"))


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
    page, password = page_of(ref, n), _password_of(ref)
    try:
        drawn = worker.draw(data, n, width=width, turned=page.turned if page else 0, password=password)
    except Unreadable as exc:
        if exc.code != "password":
            raise Refused(exc.sentence, 422) from None
        if password:  # typed for a paper that was read before, so nothing has tried it until now
            _forget_password(ref)
        raise Refused(WRONG_PASSWORD if password else exc.sentence, 423) from None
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

    return page_ai.for_assistant(data, page, name=row.name, pages=row.pages or 1, kind="statement" if closed(row) else row.kind, password=_password_of(ref))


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
    _caught_up()
    with store.read() as c:
        rows = [] if c is None else c.execute(sa.select(*_SHORT, D.c.sha256, D.c.stored_file_id).where(_of_year(year)).order_by(_WHEN, D.c.id)).all()
    items, lines, count = _items([r.ref for r in rows]), [], 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
        for r in rows:
            item = items.get(r.ref)
            shown = _shown(r, item)
            said = _SAID["voided" if shown == "undone" and item.says == "voided" else shown].format(item and item.lines[1])
            amount = "" if r.cents is None else f"{Decimal(r.cents) / 100:.2f}"
            folder = _for_windows(r.vendor) if shown in IN_THE_BOOKS else "Not entered"
            name = " ".join(p for p in (r.dated or "No date", _for_windows(r.vendor), amount, f"({r.ref})") if p)
            path, data = f"{year}/{folder}/{name}.{_ENDINGS.get(r.mime, 'jpg')}", _bytes(r.stored_file_id)
            if data is not None:
                z.writestr(path, data)
                count += 1
            entry = f"{r.record_type.replace('_', ' ')} {r.record_id}" if r.record_id else ""
            lines.append([r.dated or "", r.vendor or "", amount, r.number or "", r.kind or "", said, entry, path if data is not None else "Missing", r.name, r.received_at, r.received_by or "", r.sha256])
        text = io.StringIO()
        sheet = csv.writer(text)
        sheet.writerow(["Date", "Vendor", "Amount", "Number", "Kind", "State", "Entry", "File", "Name when it came", "Came in", "By", "SHA-256 as it came"])
        # a cell that starts like this is a formula to a spreadsheet
        sheet.writerows([["'" + v if str(v)[:1] in "=+-@\t\r" and v else v for v in line] for line in lines])
        z.writestr(f"{year}/List of papers.csv", "\ufeff" + text.getvalue())
    return count


_SAID = {
    "waiting": "Not read yet", "reading": "Not read yet", "needs_you": "Needs a person", "aside": "Put aside", "in_inbox": "In the Inbox",
    "entered": "Entered", "undone": "Undone", "not_entered": "Not entered", "voided": "Its entry was voided",
    "on_bank_page": "On the bank page, {} without a category",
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
