"""The watched folder: what is taken, when, and where it goes."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.edition import daily, documents, folder
from app.services import company_service
from tests.edition import papers_fake as fake
from tests.edition.papers_fake import pdf

DATA = pdf(["SHELL", "Total   42.50"])


@pytest.fixture
def desk(client, seed_accounts, tmp_path, monkeypatch):
    """The desktop app at this computer, with a home and a data folder of its own."""
    home, data = tmp_path / "home", tmp_path / "data"
    (home / "Documents").mkdir(parents=True)
    (home / "Downloads").mkdir()
    data.mkdir()
    for name, value in {"SLOWBOOKS_DESKTOP": "1", "HOME": str(home), "USERPROFILE": str(home), "SLOWBOOKS_DATA_DIR": str(data), "SLOWBOOKS_AUTO_ENTER": "1"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SLOWBOOKS_SERVER_MODE", raising=False)
    monkeypatch.setattr("app.routes.auth._desktop_window", lambda request: True)
    fake.use(monkeypatch)
    for kept in (folder._seen, folder._found, folder._refused):
        kept.clear()
    client.home, client.data = home, data
    return client


def put(client, on=True, path=None):
    return client.put("/api/edition/folder", json={"on": on, **({"folder": str(path)} if path else {})})


@pytest.fixture
def watched(desk):
    chosen = put(desk).json()
    assert chosen["on"] is True
    return Path(chosen["folder"])


def looks(n=2) -> int:
    return sum(folder.look() for _ in range(n))


def lies(place: Path) -> list:
    return sorted(str(p.relative_to(place)).replace(os.sep, "/") for p in place.rglob("*") if p.is_file())


# -- chosen --------------------------------------------------------------------


def test_off_until_it_is_chosen(desk):
    said = desk.get("/api/edition/folder").json()
    assert (said["available"], said["on"], said["folder"]) == (True, False, None)
    assert Path(said["offered"]).parent == desk.home / "Documents" / "PraxeumBooks" and not Path(said["offered"]).exists()
    assert folder.watched() is False and looks() == 0
    assert put(desk).json()["folder"] == said["offered"] and Path(said["offered"]).is_dir()
    assert folder.watched() is True and daily._until_the_next_paper() == folder.EVERY
    assert "folder" not in json.dumps([dict(r) for r in _settings()]).lower(), "it belongs to this computer, not to the books"
    assert put(desk, on=False).json()["on"] is False and looks() == 0


def _settings():
    from app.edition import store

    with store.read() as c:
        return [] if c is None else [r._mapping for r in c.execute(store.meta.select())]


@pytest.mark.parametrize("path, says", [
    ("{drive}", "a whole drive"), ("{home}", "home folder"), ("{home}/Downloads", "Everything in Downloads"), ("{home}/Documents", "Everything in Documents"),
    ("{data}", "keeps your books"), ("{data}/companies", "keeps your books"), ("{data}/..", "keeps your books"), ("papers", "whole path"),
    ("{home}/other/sub", "Another of your companies"), ("{home}/other", "Another of your companies"), ("{home}/file.txt", "cannot open or make"),
])  # fmt: skip
def test_folders_that_are_not_taken(desk, path, says):
    (desk.home / "file.txt").write_text("x")
    (desk.data / "edition-folders.json").write_text(json.dumps({"bravo.db": {"path": str(desk.home / "other"), "on": False}}))
    answer = put(desk, path=path.format(home=desk.home, data=desk.data, drive=Path.cwd().anchor))
    assert answer.status_code == 422 and says in answer.json()["detail"]
    assert folder.watched() is False


def test_who_may_choose_it(desk, unauthed_client, monkeypatch):
    assert unauthed_client.put("/api/edition/folder", json={"on": True}).status_code == 401
    monkeypatch.setattr("app.routes.auth._desktop_window", lambda request: False)
    assert put(desk).status_code == 403, "from a phone on the network"
    monkeypatch.setenv("SLOWBOOKS_SERVER_MODE", "1")
    assert desk.get("/api/edition/folder").json()["available"] is False and folder.watched() is False


@pytest.mark.parametrize("text", ["", "{", "[]", '{"x": 1}', '{"x": {"path": 3}}'])
def test_a_broken_list_of_folders(desk, text):
    (desk.data / "edition-folders.json").write_text(text)
    assert desk.get("/api/edition/folder").json()["on"] is False and looks() == 0
    assert put(desk).status_code == 200


# -- looked at -----------------------------------------------------------------


def test_taken_when_it_stands_still_then_moved_to_done(desk, watched):
    (watched / "Shell.pdf").write_bytes(DATA)
    assert folder.look() == 0, "it may still be growing"
    assert folder.look() == 1
    [paper] = documents.listed()
    assert (paper["name"], paper["origin"], paper["received_by"]) == ("Shell.pdf", "folder", "the folder")
    year = fake.date.today().year
    assert lies(watched) == [f"Done/{year}/Shell.pdf"] and (watched / f"Done/{year}/Shell.pdf").read_bytes() == DATA
    assert looks() == 0, "what is in Done stays there"


def test_a_file_that_grows_and_a_copy_that_was_cut_off(desk, watched):
    slow = watched / "slow.pdf"
    for n in range(4):
        slow.write_bytes(DATA[: 10 * (n + 1)])
        os.utime(slow, (n, n))
        assert folder.look() == 0
    assert looks(3) == 0 and lies(watched) == ["slow.pdf"], "it stands still and its end is missing"
    slow.write_bytes(DATA)
    assert looks() == 1


def test_a_file_whose_end_is_not_found_is_said(desk, watched):
    """A phone's photo with a short film behind it, and a PDF without its end."""
    (watched / "motion.jpg").write_bytes(fake.photo() + b"\0\0\0\x18ftypmp42" + b"\x11\x22" * 50_000)
    (watched / "cut.pdf").write_bytes(DATA.replace(b"%%EOF", b""))
    assert looks(3) == 0 and folder.state()["problems"] == [], "it may still be on its way"
    for p in watched.iterdir():
        os.utime(p, (0, os.stat(p).st_mtime - folder.STILL - 1))
    assert looks(3) == 0 and lies(watched) == ["cut.pdf", "motion.jpg"]
    assert {p["name"]: p["why"] for p in desk.get("/api/edition/folder").json()["problems"]} == {"cut.pdf": folder.NO_END, "motion.jpg": folder.NO_END}
    (watched / "cut.pdf").write_bytes(DATA)
    assert looks() == 1 and [p["name"] for p in folder.state()["problems"]] == ["motion.jpg"]


def test_the_next_scan_under_the_same_name_is_a_paper_of_its_own(desk, watched, monkeypatch):
    """A scanner that always writes scan.pdf, in the moment between the books and the move."""
    one, two = DATA, pdf(["ZETA", "Total   990.00"])
    (watched / "scan.pdf").write_bytes(one)
    take = documents.take

    def slow(*a):
        took = take(*a)
        (watched / "scan.pdf").write_bytes(two)
        return took

    folder.look()
    with monkeypatch.context() as m:
        m.setattr(documents, "take", slow)
        assert folder.look() == 1 and lies(watched) == ["scan.pdf"]
    assert looks() == 1 and len(documents.listed()) == 2
    done = watched / "Done" / str(fake.date.today().year)
    assert [p.name for p in done.iterdir()] == ["scan.pdf"] and (done / "scan.pdf").read_bytes() == two


def test_a_picture_that_does_not_say_where_it_ends(desk, watched, monkeypatch):
    """A slow copy that stands still for two looks."""
    from PIL import Image

    out = io.BytesIO()
    Image.effect_noise((300, 400), 50).save(out, "TIFF")
    tiff, webp = out.getvalue(), b"RIFF" + (400).to_bytes(4, "little") + b"WEBP" + b"x" * 396
    (watched / "scan.tif").write_bytes(tiff[: len(tiff) // 2])
    (watched / "photo.webp").write_bytes(webp[:200])
    assert looks(4) == 0 and documents.listed() == []
    (watched / "scan.tif").write_bytes(tiff)
    (watched / "photo.webp").write_bytes(webp)
    assert looks() == 1, "the one says how long it is"
    os.utime(watched / "scan.tif", (0, os.stat(watched / "scan.tif").st_mtime - folder.STILL - 1))
    assert looks() == 1
    assert sorted((d["name"], d["received_bytes"]) for d in documents.listed()) == [("photo.webp", len(webp)), ("scan.tif", len(tiff))]


def test_books_that_are_locked_are_no_fault_of_the_file(desk, watched, monkeypatch):
    (watched / "a.pdf").write_bytes(DATA)
    with monkeypatch.context() as m:
        m.setattr(documents, "take", lambda *a: (_ for _ in ()).throw(documents.Refused(documents.BUSY, 503)))
        assert looks(3) == 0 and folder.state()["problems"][0]["why"] == documents.BUSY
    assert folder.look() == 1


def test_what_is_left_alone(desk, watched):
    for name in ("a.pdf.crdownload", "~$b.pdf", ".hidden.pdf", "notes.docx", "empty.pdf"):
        (watched / name).write_bytes(b"" if name == "empty.pdf" else DATA)
    (watched / "sub").mkdir()
    (watched / "sub" / "c.pdf").write_bytes(DATA)
    outside = desk.home / "secret.pdf"
    outside.write_bytes(DATA)
    os.symlink(outside, watched / "link.pdf")
    before = lies(watched)
    assert looks(3) == 0 and lies(watched) == before and documents.listed() == []


def test_what_cannot_be_taken_is_said_and_stays(desk, watched, monkeypatch):
    (watched / "phone.heic").write_bytes(b"\0\0\0\x18ftypheic" + b"x" * 20)
    (watched / "not.pdf").write_bytes(b"hello")
    monkeypatch.setattr(documents, "MAX_BYTES", 1000)
    (watched / "large.pdf").write_bytes(b"%PDF-" + b"x" * 1000 + b"%%EOF")
    real, tried = documents.take, []
    monkeypatch.setattr(documents, "take", lambda *a: tried.append(a[1]) or real(*a))
    looks(4)
    told = {p["name"]: p["why"] for p in desk.get("/api/edition/folder").json()["problems"]}
    assert "Most Compatible" in told["phone.heic"] and "takes PDF" in told["not.pdf"] and "larger than" in told["large.pdf"]
    assert lies(watched) == ["large.pdf", "not.pdf", "phone.heic"] and sorted(tried) == ["not.pdf", "phone.heic"], "once each"


def test_only_in_the_cloud(desk, watched, monkeypatch):
    """Windows' own marks, on a stand-in: opening one would fetch it."""
    far = SimpleNamespace(name="far.pdf", path=str(watched / "far.pdf"), is_file=lambda **_: True, stat=lambda **_: SimpleNamespace(st_size=5, st_mtime_ns=1, st_file_attributes=0x400020))

    class Listing(list):
        __enter__ = lambda self: self  # noqa: E731
        __exit__ = lambda self, *_: False  # noqa: E731

    with monkeypatch.context() as m:
        m.setattr(folder.os, "scandir", lambda _: Listing([far]))
        assert looks(3) == 0
    assert folder.state()["only_in_cloud"] == 1


def test_a_name_that_is_taken_in_done(desk, watched):
    for n in range(3):
        (watched / "scan.pdf").write_bytes(pdf([f"paper {n}"]))
        assert looks() == 1
    year = fake.date.today().year
    assert lies(watched) == [f"Done/{year}/scan (2).pdf", f"Done/{year}/scan (3).pdf", f"Done/{year}/scan.pdf"]


def test_a_stop_between_the_books_and_the_move(desk, watched, monkeypatch):
    """It is in the books and still in the folder: known by its hash, moved, and not read twice."""
    (watched / "a.pdf").write_bytes(DATA)
    with monkeypatch.context() as m:
        m.setattr(folder, "_put_away", lambda path: (_ for _ in ()).throw(OSError("locked")))
        assert looks(3) == 0
    assert len(documents.listed()) == 1 and lies(watched) == ["a.pdf"]
    assert folder.look() == 1 and len(documents.listed()) == 1
    assert lies(watched)[0].startswith("Done/")


def test_a_folder_that_is_gone(desk, watched):
    watched.rmdir()
    assert looks() == 0
    assert "Is its drive connected?" in desk.get("/api/edition/folder").json()["problems"][0]["why"]


def test_a_pause_a_copy_and_the_servers_switch_stop_it(desk, watched, monkeypatch):
    (watched / "a.pdf").write_bytes(DATA)
    desk.put("/api/edition/settings", json={"paused": True})
    assert looks(3) == 0
    desk.put("/api/edition/settings", json={"paused": False})
    with monkeypatch.context() as m:
        m.setenv("SLOWBOOKS_AUTO_ENTER", "0")
        assert looks(3) == 0
    assert looks() == 1


def test_each_company_has_its_own(desk, watched, monkeypatch):
    """The folder of a company that is not open waits for it."""
    (watched / "a.pdf").write_bytes(DATA)
    monkeypatch.setattr(folder, "_company", lambda: "bravo.db")
    assert looks(3) == 0
    other = put(desk, path=desk.home / "bravo").json()
    assert other["folder"] == str(desk.home / "bravo") and len(folder._all()) == 2


def test_the_data_folder_is_the_apps(desk):
    assert folder._file().parent == company_service.data_dir()
