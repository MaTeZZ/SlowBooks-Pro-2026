"""The watched folder: a paper saved into it comes into the Inbox by itself.

Only in the desktop app, off until a person chooses it, and one folder for
each company: which one belongs to this computer, not to the books, so it is
kept beside the company files. A file is taken once it stands still, is put
into the books first, and is then moved to Done/<year>. Nothing is deleted.
"""

import json
import logging
import os
import re
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from app import database
from app.edition import documents, store
from app.edition.reading import SENTENCES
from app.services import company_service, served_companies

log = logging.getLogger("praxeumbooks.edition")

EVERY = 5  # seconds between two looks
STILL = 60  # seconds a file without an end mark must not have changed
NO_END = "PraxeumBooks cannot tell where this file ends, so it was left here. If it opens in another program, drop it on the Inbox page."
DONE = "Done"
KINDS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".heic", ".heif"}
# what computers and browsers leave in a folder, and nobody has to be told about
_LEFT = {"", ".ini", ".db", ".lnk", ".tmp", ".part", ".partial", ".crdownload", ".download", ".opdownload", ".json", ".log"}
MOST = 200  # files taken in at one look
# Windows marks a file that is only in OneDrive (or another such service):
# OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS. To open one would fetch it.
_IN_CLOUD = 0x00001000 | 0x00040000 | 0x00400000

_seen: dict = {}  # {folder: {name: (size, time)}} at the last look
_found: dict = {}  # {folder: what GET says of it}
_refused: dict = {}  # {(path, size, time): why}; told, and not tried at every look


def desktop() -> bool:
    return os.environ.get("SLOWBOOKS_DESKTOP") == "1" and os.environ.get("SLOWBOOKS_SERVER_MODE") != "1"


# -- which folder --------------------------------------------------------------


def _file() -> Path:
    return company_service.data_dir() / "edition-folders.json"


def _company() -> str:
    return served_companies.current_file() or ""


def _all() -> dict:
    """{company file: {"path", "on"}}"""
    try:
        found = json.loads(_file().read_text(encoding="utf-8"))
        return {k: v for k, v in found.items() if isinstance(v, dict) and isinstance(v.get("path"), str)}
    except (OSError, ValueError, AttributeError):
        return {}


def _save(every: dict) -> None:
    """The whole file or the old one, whatever happens in between."""
    fd, new = tempfile.mkstemp(dir=_file().parent, prefix="edition-folders-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(every, f, indent=1)
        os.replace(new, _file())
    except BaseException:
        Path(new).unlink(missing_ok=True)
        raise


def watched() -> bool:
    return desktop() and any(one.get("on") for one in _all().values())


def offered() -> Path:
    """Documents/PraxeumBooks/<company>, where the app's own PDFs go."""
    from app.services.backup_service import current_company_name

    with database.SessionLocal() as db:
        name = current_company_name(db) or Path(_company()).stem or "Company"
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:60] or "Company"
    return _documents() / "PraxeumBooks" / name


def _documents() -> Path:
    """As the launcher finds it: OneDrive can have moved it."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                return Path(os.path.expandvars(winreg.QueryValueEx(key, "Personal")[0]))
        except OSError:
            pass
    there = Path.home() / "Documents"
    return there if there.is_dir() else Path.home()


def _why_not(path: Path, mine: str) -> str | None:
    """Why this folder cannot be the one."""
    here, home, data = _real(path), _real(Path.home()), _real(company_service.data_dir())
    if here == Path(here.anchor) or here == home:
        return "Choose a folder of its own for this, not a whole drive or your home folder."
    if here in (_real(Path.home() / "Downloads"), _real(_documents()), _real(Path.home() / "Desktop")):
        return f"Everything in {path.name} would be taken in. Make a new folder for this, and choose that."
    if here == data or data in here.parents or here in data.parents:
        return "PraxeumBooks keeps your books in this folder. Choose another."
    for company, one in _all().items():
        other = _real(Path(one["path"]))
        if company != mine and (here == other or other in here.parents or here in other.parents):
            return "Another of your companies uses this folder. Each company needs its own."
    return None


def _real(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except (OSError, RuntimeError):
        return path


def choose(on: bool, path: str | None, actor: str) -> dict:
    every, mine = _all(), _company()
    folder = Path((path or "").strip() or (every.get(mine) or {}).get("path") or offered()).expanduser()
    if on:
        if not folder.is_absolute():
            raise documents.Refused("Give the whole path of the folder, from the drive on.", 422)
        if why := _why_not(folder, mine):
            raise documents.Refused(why, 422)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.listdir(folder)
        except OSError:
            raise documents.Refused("PraxeumBooks cannot open or make this folder. Choose another.", 422) from None
    every[mine] = {"path": str(folder), "on": on}
    try:
        _save(every)
    except OSError:
        raise documents.Refused(documents.NO_ROOM, 507) from None
    with store.write() as c:
        store.note(c, "folder", None, actor, on=on)
    documents._wake()
    return state()


def state() -> dict:
    """What Settings shows."""
    if not desktop():
        return {"available": False, "on": False, "folder": None, "offered": None, "problems": [], "only_in_cloud": 0}
    mine = _all().get(_company()) or {}
    found = _found.get(mine.get("path")) or {}
    return {
        "available": True, "on": bool(mine.get("on")), "folder": mine.get("path"), "offered": str(offered()),
        "problems": found.get("problems", []), "only_in_cloud": found.get("only_in_cloud", 0),
    }


# -- looked at -----------------------------------------------------------------


def look(stopping=lambda: False) -> int:
    """Take in what lies in this company's folder. How many files."""
    from app.edition import daily, schedules

    mine = _all().get(_company()) if desktop() and not daily.off() else None
    if not mine or not mine.get("on") or not schedules._may_run():
        return 0
    folder, taken = Path(mine["path"]), 0
    try:
        ready, cloud, others = _ready(folder)
    except OSError:
        _found[str(folder)] = {"problems": [{"name": "", "why": "This folder cannot be opened. Is its drive connected?"}]}
        return 0
    problems = [{"name": name, "why": why} for name, why in others]
    for path, size, when in ready[:MOST]:
        if stopping():
            break
        why = _refused.get((path, size, when))
        if why is None:
            try:
                taken += _take(Path(path), size)
            except documents.Refused as exc:
                why = str(exc)
                if exc.status not in (503, 507):  # the books are free in a moment, and the disk may have room again
                    _refused[path, size, when] = why
            except OSError:  # another program still holds it: at the next look
                continue
        if why:
            problems.append({"name": Path(path).name, "why": why})
    _found[str(folder)] = {"problems": problems[:20], "only_in_cloud": cloud}
    return taken


def _ready(folder: Path) -> tuple[list, int, list]:
    """(the files that stood still since the last look, how many are only in
    the cloud, [(name, why)] of those that are no paper). The list alone
    tells all of it: no file is opened for it."""
    before, now, ready, cloud, others = _seen.get(str(folder), {}), {}, [], 0, []
    with os.scandir(folder) as entries:
        for e in entries:
            end = Path(e.name).suffix.lower()
            if e.name.startswith((".", "~$")) or end in _LEFT or not e.is_file(follow_symlinks=False):
                continue
            if end not in KINDS:
                others.append((e.name, documents.not_taken(e.name)))
                continue
            s = e.stat(follow_symlinks=False)
            if getattr(s, "st_file_attributes", 0) & _IN_CLOUD:
                cloud += 1
                continue
            now[e.name] = (s.st_size, s.st_mtime_ns)
            if before.get(e.name) == now[e.name]:
                if s.st_size:
                    ready.append((e.path, *now[e.name]))
                elif time.time() - s.st_mtime > STILL:
                    others.append((e.name, SENTENCES["empty"]))
    _seen[str(folder)] = now
    return sorted(ready, key=lambda r: r[2]), cloud, sorted(others)


def _take(path: Path, size: int) -> int:
    if size > documents.MAX_BYTES:
        raise documents.Refused(documents.TOO_LARGE, 413)
    before = os.stat(path)
    data = path.read_bytes()
    if not _whole(data, before.st_mtime):
        if abs(time.time() - before.st_mtime) < STILL:
            return 0  # still being copied, with its size set beforehand
        raise documents.Refused(NO_END, 503)  # a photo with a film behind it, or cut off: looked at again, a slow copy may go on
    documents.take(data, path.name, "folder", "the folder")
    now = os.stat(path)
    if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):  # else a scanner wrote its next paper under the same name
        _put_away(path)  # it is safe in the books; after a crash in between its hash is known
    return 1


def _whole(data: bytes, changed: float) -> bool:
    if b"%PDF-" in data[:1024]:
        return b"%%EOF" in data[-2048:]
    if data.startswith(b"\xff\xd8"):
        return b"\xff\xd9" in data[-65536:]
    if data.startswith(b"\x89PNG"):
        return b"IEND" in data[-64:]
    if data[:4] == b"RIFF":
        return len(data) >= 8 + int.from_bytes(data[4:8], "little")
    if data[:4] in (b"II*\0", b"MM\0*") and abs(time.time() - changed) < STILL:
        return False  # nothing in it says where it ends
    return bool(data.strip(b"\0"))


def _put_away(path: Path) -> Path:
    """Moved into Done/<year>, and never over another file."""
    to = path.parent / DONE / str(date.today().year)
    to.mkdir(parents=True, exist_ok=True)
    for n in range(1, 10_000):
        new = to / (path.name if n == 1 else f"{path.stem} ({n}){path.suffix}")
        try:
            if os.name == "nt":
                os.rename(path, new)  # refuses a name that is taken
                return new
            os.link(path, new)  # so does this, and a rename does not
        except FileExistsError:
            continue
        except OSError:  # a drive without links
            if new.exists():
                continue
            os.rename(path, new)
            return new
        os.unlink(path)
        return new
    raise OSError("no free name")
