"""The process that opens a stranger's file, and the app's side of it.

    read(data)      every page as words with places
    draw(data, n)   one page as a JPEG for the person
    facts(pages)    what the words say: a page of words can keep a finder busy for hours too
    cut(data, parts)  a file of several papers as one file for each

A file of 3 kB can make the PDF library take 12 GB, crash it, or keep it busy
for ever. So a file is only opened in a process of its own that may take 1 GB
of memory and is stopped when it is slow. What goes wrong there ends that
process and never the app.

The child reads one line (what to do) and the file from its standard input
and answers with lines of JSON, a picture's bytes right after its line. Pages
that are pictures come back drawn; their text is read here, by the text
reader of Windows or macOS or by Tesseract (ocr.py).

    python -m app.edition.reading.worker      the child, from source
    PraxeumBooks.exe --_read                  the child, in the packaged app
"""

import errno
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.edition.reading import Facts, Page, Reading, Unreadable

log = logging.getLogger("slowbooks.edition.reading")

MEMORY = 1024 << 20  # bytes the child may take
PAGE_SECONDS = 15  # without a new page
FACTS_SECONDS = 40  # for each answer of facts(): 200 full pages take 6 on a slow day
FILE_SECONDS = 120  # of the child's own work for a file
PAGES = 200
MARKED = 4  # so many of its first pages are looked at for stamps
# Of a whole file, as words the app then holds: a full statement page has 1,000 of 6,000 letters.
WORDS, LETTERS = 250_000, 1_500_000
# Of one line and one picture the child may hand back
LINE, PICTURE = 16 << 20, 64 << 20
CUT = 2400  # points across a page of which a piece is kept: about 280 to the inch
ROOT = Path(__file__).resolve().parents[3]
# One file at a time: two would be 2 GB. Drawing has its own turn, so that a
# person can look at a paper while a long one is read.
_READING, _DRAWING = threading.Lock(), threading.Lock()


# -- the app's side ------------------------------------------------------------


def read(data: bytes, *, password: str | None = None, engine: str | None = None) -> Reading:
    """`engine`: the text reader chosen in the settings; None lets the computer choose."""
    from app.edition.reading import ocr

    pages, held = [], _Held()
    with _READING, _Child({"op": "read", "password": password, "most": PAGES}, data) as child:
        count = child.answer()["pages"]
        while "done" not in (said := child.answer()):
            if "marks" in said:
                _read_marks(child, said, pages[said["of"] - 1], ocr, engine)
                continue
            if "total" in said:
                pages[said["page"] - 1].shown = _another_amount(child, said, ocr, engine) or pages[said["page"] - 1].shown
                continue
            page = Page.of(said["page"])
            if "picture" in said:
                _read_picture(child, said, page, ocr, engine)
            pages.append(page)
            # the child counts as well, but it is the part that nobody trusts
            held.add(page.words)
            if len(pages) > PAGES:
                raise Unreadable("too_big")
    return Reading(pages, count)


class _Held:
    """How much a file has given so far."""

    words = letters = 0

    def add(self, words: list) -> None:
        self.words += len(words)
        self.letters += sum(len(w.text) for w in words)
        if self.words > WORDS or self.letters > LETTERS:
            raise Unreadable("too_big")


def facts(pages: list[Page], us: str = "", home: str = "USD", *, statement: bool = False):
    """(Facts, the statement's accounts or None, how it says it is to be paid).

    The accounts are a list of statement.Account when the paper is a statement,
    or when a person said that it is one (`statement`). None: it is none, or
    statement.read() refused it and says why when it is asked again.
    Raises Unreadable, as read() does: a page may be made to take for ever."""
    from app.edition.reading.statement import Account

    data = json.dumps([p.plain() for p in pages]).encode()
    with _READING, _Child({"op": "facts", "us": us, "home": home, "statement": statement}, data, FACTS_SECONDS) as child:
        found = Facts.of(child.answer()["facts"])
        said = child.answer()
        if said.get("failed"):
            log.warning("The lines of a statement could not be read: %s", said["failed"])
        accounts = said["accounts"] and [Account.of(a) for a in said["accounts"]]
        return found, accounts, child.answer()["details"]


_CLEAN = re.compile(r"\D{0,4}(\d{1,3}(?:,\d{3})+|\d+)[.,]\d\d\D{0,3}")


def _another_amount(child, said, ocr, engine) -> str | None:
    """A PDF can store $108.25 and draw $908.25 with a font of its own. The
    total is therefore read once more, as a person sees it. A text reader
    errs too: only the same other amount, twice, in two pictures, counts."""
    line, alone = (child.bytes(n) for n in said["pictures"])
    seen = None
    for png, (left, right) in ((line, said["place"]), (alone, (0, PICTURE))):
        _, words = ocr.recognize(png, engine)
        text = "".join(w.text for w in sorted(words, key=lambda w: w.x0) if left < (w.x0 + w.x1) / 2 < right)
        if not _CLEAN.fullmatch(text):
            return None
        got, stored = (re.sub(r"\D", "", t) for t in (text, said["total"]))
        if got == stored or got[1:] == stored or seen and got != re.sub(r"\D", "", seen):  # a $ is easily taken for an 8
            return None
        seen = seen or text
    return seen


def _read_marks(child, said, page, ocr, engine) -> None:
    """Pictures that may be stamps. All but a stamp's own words is forgotten: the rest are logos."""
    from app.edition.reading import turned

    for ways in [[child.bytes(size) for size in ways] for ways in said["marks"]]:
        for png in ways:
            name, found = ocr.recognize(png, engine)
            if name == "none":
                return
            if word := turned.stamp(" ".join(w.text for w in found)):
                page.across += [word] * (word not in page.across)  # a frame and its letters are two pieces
                break


def _read_picture(child, said, page, ocr, engine) -> None:
    """A page that is a picture. When few sensible words come out it may lie
    on its side or on its head, so it is asked for again, turned."""
    best, own = -1.0, (page.words, page.turned, page.width, page.height)
    for quarter in (270, 180, 90, None):
        name, words = ocr.recognize(child.bytes(said["picture"]), engine)
        if name == "none":
            page.ocr = page.ocr or name
            break
        if (worth := ocr.worth(words)) > best:
            best, page.ocr = worth, name
            page.turned, (page.width, page.height) = said["turned"], said["size"]
            scale, left, top = said["place"]
            page.words = [w._replace(x0=w.x0 * scale + left, y0=w.y0 * scale + top, x1=w.x1 * scale + left, y1=w.y1 * scale + top) for w in words]
        if quarter is None or best >= ocr.ENOUGH:
            break
        child.say({"turn": quarter})
        said = child.answer()
    if len(own[0]) > len(page.words):
        page.words, page.turned, page.width, page.height = own
    child.say({"next": True, "turned": page.turned})


def draw(data: bytes, n: int, *, width: int = 1400, turned: float = 0, password: str | None = None) -> bytes:
    """Page n (from 1) as a JPEG, `turned` as the page's words are."""
    ask = {"op": "draw", "password": password, "page": n, "width": min(max(int(width), 50), 4000), "turned": float(turned)}
    with _DRAWING, _Child(ask, data) as child:
        return child.bytes(child.answer()["picture"])


def cut(data: bytes, parts: list) -> list[tuple[bytes, str]]:
    """Each of `parts` (Facts.parts, each place with its page's degrees behind
    it) as a file of its own: [(its bytes, "pdf" or "jpg")]. Pages of a PDF
    stay as they are; a piece of a page is a picture of it."""
    out, room = [], PICTURE + 4 * len(data)  # pages that share one large picture each take it along
    with _DRAWING, _Child({"op": "cut", "parts": parts}, data) as child:
        for _ in parts:
            said = child.answer()
            room -= said["size"]
            if room < 0:
                raise Unreadable("too_big")
            out.append((child.bytes(said["size"]), said["is"]))
    return out


def halves(page: Page) -> list:
    """Where a page can be cut in two, now that a person says it holds two."""
    data = json.dumps([page.plain()]).encode()
    with _READING, _Child({"op": "halves"}, data, FACTS_SECONDS) as child:
        return child.answer()["parts"]


def _command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--_read"]
    return [_python(), "-m", "app.edition.reading.worker"]


def _python() -> str:
    """In a virtual environment on Windows, python.exe only starts the real
    Python and waits. Watching its size would watch the wrong one, so the real
    one is started, told of the environment as multiprocessing does it."""
    if os.name == "nt" and not getattr(sys, "frozen", False):
        return getattr(sys, "_base_executable", None) or sys.executable
    return sys.executable


def _environment() -> dict:
    """The child opens files from strangers, so it is not told the company
    file's key, the database's address or any other secret of the app."""
    secret = re.compile(r"KEY|SECRET|TOKEN|PASSW|DATABASE|CREDENTIAL|DSN", re.I)
    out = {k: v for k, v in os.environ.items() if not secret.search(k)}
    if _python() != sys.executable:
        out["__PYVENV_LAUNCHER__"] = sys.executable
    return out


class _Child:
    def __init__(self, ask: dict, data: bytes, step: float | None = None):
        if not data:
            raise Unreadable("empty")
        self.ask, self.data = ask, data
        self.ended = None  # why it was stopped here
        self.limited = True  # it said that it cannot grow past MEMORY
        self.due = None  # when the answer it is working on must have come
        self.left, self.step = FILE_SECONDS, step or PAGE_SECONDS

    def __enter__(self):
        # frozen, the app's folder cannot be written to and is not needed
        self.proc = subprocess.Popen(
            _command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_environment(),
            cwd=None if getattr(sys, "frozen", False) else ROOT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._watch, daemon=True).start()
        try:
            self.limited = self.answer()["limited"]
            self.say({**self.ask, "size": len(self.data)}, self.data)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        self.due = None
        self.proc.kill()
        self.proc.wait()
        for pipe in (self.proc.stdin, self.proc.stdout):
            try:
                pipe.close()
            except OSError:  # what was still to be written has nobody to read it
                pass

    def _watch(self):
        while self.proc.poll() is None:
            due = self.due
            if due and time.monotonic() > due:
                self.ended = "slow"
            elif not self.limited and size_of(self.proc) > MEMORY:
                self.ended = "too_big"
            if self.ended:
                self.proc.kill()
                return
            time.sleep(0.05 if self.limited else 0.2)

    def _wait(self, take):
        """The clock runs only while the child works, not while the text reader does."""
        start = time.monotonic()
        self.due = start + min(self.step, self.left)
        try:
            return take()
        except OSError:  # it ended while it was being written to
            return b""
        finally:
            self.due = None
            self.left = max(0.0, self.left - (time.monotonic() - start))

    def say(self, what: dict, data: bytes = b"") -> None:
        def give():
            self.proc.stdin.write(json.dumps(what).encode() + b"\n" + data)
            self.proc.stdin.flush()

        self._wait(give)  # a child that is gone is noticed at its next answer

    def answer(self) -> dict:
        line = self._wait(lambda: self.proc.stdout.readline(LINE))
        if not line.endswith(b"\n"):
            raise Unreadable("too_big" if len(line) == LINE else self._why())
        said = json.loads(line)
        if "error" in said:
            raise Unreadable(said["error"])
        return said

    def bytes(self, size: int) -> bytes:
        if not 0 <= size <= PICTURE:
            raise Unreadable("too_big")
        data = self._wait(lambda: self.proc.stdout.read(size))
        if len(data) != size:
            raise Unreadable(self._why())
        return data

    def _why(self) -> str:
        """It ended without a word. The PDF library stops the process when it
        gets no more memory: a trap or an abort, on Windows its own code."""
        try:
            code = self.proc.wait(5)
        except subprocess.TimeoutExpired:
            code = None
        log.warning("The reader stopped by itself: %s", self.ended or code)
        if self.ended:
            return self.ended
        # Ended from outside, by a shutdown, a service's stop or Ctrl+C: no word against the file
        if code in ((1, 0x40010004, 0xC000013A) if os.name == "nt" else (-1, -2, -15)):
            return "stopped"
        if os.name == "nt":
            return "too_big" if code in (OWN, 3, 0xE0000008, 0xC0000017, 0xC0000409, 0xC000001D, 0x80000003) else "slow" if code == 1816 else "damaged"
        return {OWN: "too_big", -4: "too_big", -5: "too_big", -6: "too_big", -9: "too_big", -24: "slow"}.get(code, "damaged")


def size_of(proc) -> int:
    """The memory a child has taken, in bytes; 0 when it cannot be told. Only
    asked about a child that could not limit itself (macOS does not let it)."""
    if os.name != "nt":
        try:
            return int(subprocess.run(["ps", "-o", "rss=", "-p", str(proc.pid)], capture_output=True, timeout=5).stdout or 0) * 1024
        except (OSError, ValueError, subprocess.SubprocessError):
            return 0
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("peak_set", "set", "a", "b", "c", "d", "taken", "peak_taken")
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    found = Counters(cb=ctypes.sizeof(Counters))
    return found.taken if kernel.K32GetProcessMemoryInfo(int(proc._handle), ctypes.byref(found), found.cb) else 0


# -- the child -----------------------------------------------------------------


def limit() -> bool:
    """Take no more than MEMORY, and end by itself after a while: nobody is
    left to stop it when the app is ended meanwhile. False when this system
    does not allow it; the app then watches the size instead."""
    try:
        return _limit_windows() if os.name == "nt" else _limit_unix()
    except Exception:
        return False


def _limit_unix() -> bool:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (2 * FILE_SECONDS, 2 * FILE_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    # macOS takes the number and does not keep to it
    return sys.platform.startswith("linux")


def _limit_windows() -> bool:
    """A job object the process puts itself into."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):  # JOBOBJECT_BASIC_LIMIT_INFORMATION
        _fields_ = [
            ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
            ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [
            ("basic", Basic), ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
            ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job, limits = kernel.CreateJobObjectW(None, None), Extended()
    # its memory, its time (in 100 ns), and no error window that waits for a click
    limits.basic.flags = 0x100 | 0x2 | 0x400
    limits.basic.process_time = 2 * FILE_SECONDS * 10_000_000
    limits.process_memory = MEMORY
    extended = 9  # JobObjectExtendedLimitInformation
    return bool(
        job
        and kernel.SetInformationJobObject(job, extended, ctypes.byref(limits), ctypes.sizeof(limits))
        and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())
    )


OWN = 4  # the child ends by itself and could not say why. Never 1: that is how Windows ends a process from outside


def main() -> int:
    try:
        return _main()
    except Exception:  # not even the answer could be written
        return OWN


def _no_memory(e: OSError) -> bool:
    return e.errno == errno.ENOMEM or getattr(e, "winerror", None) in (8, 14, 1450, 1455)


def _main() -> int:
    # The numbers of the pipes, not sys.stdin: a Windows program without a
    # console has no sys.stdin, and text would change the bytes.
    take, give = open(0, "rb", closefd=False), open(1, "wb", closefd=False)
    sys.stdout = sys.stderr  # what a module of the app or a library prints is no answer

    def say(what: dict, data: bytes = b"") -> None:
        give.write(json.dumps(what).encode() + b"\n" + data)
        give.flush()

    try:
        say({"limited": limit()})
        ask = json.loads(take.readline())
        do = {"facts": _find, "halves": _halves, "cut": _cut}.get(ask["op"], _work)
        do(ask, take.read(ask["size"]), take, say)
    except Unreadable as e:
        say({"error": e.code})
    except MemoryError:
        say({"error": "too_big"})
    except OSError as e:  # when the app has ended or wants no more, nobody hears this either
        say({"error": "too_big" if _no_memory(e) else "damaged"})
    except Exception:  # a broken file breaks a library in ways nobody has listed
        say({"error": "damaged"})
    return 0


def _find(ask: dict, data: bytes, take, say) -> None:
    """Three answers, each with a clock of its own."""
    from app.edition.reading import fields, statement

    pages = [Page.of(p) for p in json.loads(data)]
    found = fields.find(pages, ask["us"], ask["home"])
    # also when one of them was found and seems fine: the others would be lost without a word
    if found.kind != "statement" and not ask["statement"] and (len(pages) > 1 or found.more_than_one or found.adds is not True):
        found.parts = fields.apart(pages, ask["us"], ask["home"])
    say({"facts": found.plain()})
    accounts = failed = None
    if ask["statement"] or found.kind == "statement":
        try:
            accounts = [a.plain() for a in statement.read(pages)]
        except statement.NotRead:
            pass
        except MemoryError:
            raise
        except Exception as e:  # the paper is still there for a person, with what was found on it
            failed = type(e).__name__
    say({"accounts": accounts, "failed": failed})
    # paper.py brings the app's own modules, which look for a database and for
    # the file with the app's secrets: here there is neither
    os.environ.update(DATABASE_URL="sqlite:///:memory:", SLOWBOOKS_ENV_FILE=os.devnull)
    from app.edition.paper import payment_details

    say({"details": payment_details(pages)})


def _halves(ask: dict, data: bytes, take, say) -> None:
    from app.edition.reading import fields

    say({"parts": fields.apart([Page.of(p) for p in json.loads(data)], asked=True)})


def _cut(ask: dict, data: bytes, take, say) -> None:
    from app.edition.reading import pdf, pictures

    file = _opened(ask, data)
    of_pdf = isinstance(file, pdf.Pdf)
    for part in ask["parts"]:
        if of_pdf and not any(place for _, place, _ in part):
            one, kind = file.some([n - 1 for n, _, _ in part]), "pdf"
        else:
            images = [pictures.piece(file.picture(n - 1, width=CUT) if of_pdf else file.picture(n - 1, "RGB"), place, turned) for n, place, turned in part]
            one, kind = pictures.kept(images), "jpg" if len(images) == 1 else "pdf"
        say({"size": len(one), "is": kind}, one)


def _opened(ask: dict, data: bytes):
    from app.edition.reading import pdf, pictures

    file = pdf.Pdf(data, ask.get("password")) if b"%PDF-" in data[:1024] else pictures.Pictures(data)
    if not file.count:
        raise Unreadable("empty")
    return file


def _work(ask: dict, data: bytes, take, say) -> None:
    from app.edition.reading import pdf, pictures

    file = _opened(ask, data)
    if ask["op"] == "draw":
        i = ask["page"] - 1
        if not 0 <= i < file.count:
            raise Unreadable("damaged")
        im = file.picture(i, width=ask["width"]) if isinstance(file, pdf.Pdf) else file.picture(i, "RGB")
        picture = pictures.jpeg(im, ask["width"], ask["turned"])
        return say({"picture": len(picture)}, picture)

    say({"pages": file.count})
    held, own = _Held(), []
    for i in range(min(file.count, ask["most"])):
        try:
            page, im, scale = file.read(i)
        except Unreadable as e:
            if e.code != "damaged" or file.count == 1:
                raise
            page, im = _lost(i), None
        except (MemoryError, OSError):
            raise
        except Exception:
            if file.count == 1:
                raise
            page, im = _lost(i), None
        held.add(page.words)
        if page.source == "text":
            own.append(page)
        low, high = im.getextrema() if im else (0, 0)
        if low == high:  # the words are there, or it is one even colour: nothing to read
            say({"page": page.plain()})
            if page.source == "text" and page.words and i < MARKED:
                _marks(file, page, say)
            continue
        said = {"turn": 0}
        while "turn" in said:
            flat, turned, size, (k, left, top) = pictures.ready(im, said["turn"])
            picture = pictures.png(flat)
            say({
                "page": page.plain(), "picture": len(picture), "turned": turned % 360,
                "size": [round(v / scale, 1) for v in size], "place": [k / scale, left / scale, top / scale],
            }, picture)
            said = json.loads(take.readline())
        if i < MARKED:
            page.turned = said["turned"]
            _marks(file, page, say)
    if own and held.words < 60_000 and (drawn := _proven_total(file, own)):
        total, (line, place, alone) = drawn
        say({"total": total.printed, "page": total.page, "place": place, "pictures": [len(line), len(alone)]}, line + alone)
    say({"done": True})


def _marks(file, page: Page, say) -> None:
    """This is only a second look: the page was read, whatever happens here."""
    try:
        found = file.marks(page)
    except Exception:
        return
    if found:
        say({"marks": [[len(png) for png in ways] for ways in found], "of": page.n}, b"".join(png for ways in found for png in ways))


def _proven_total(file, pages: list[Page]):
    """The total that the file's own words prove, and how it is drawn."""
    from app.edition.reading import fields

    try:
        found = fields.find(pages)
        if found.adds and found.sure["total"] and re.search(r"[.,]\d\d\b", found.total.printed):
            return found.total, file.total(found.total.page - 1, found.total.box, pages)
    except Exception:  # the file was read; this is only a second look at it
        pass
    return None


def _lost(i: int) -> Page:
    """One broken page of a longer file: it is there, and nobody could read it."""
    return Page(i + 1, 612, 792, "scan", ocr="none")


if __name__ == "__main__":
    sys.exit(main())
