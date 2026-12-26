"""How well are the made-up papers read on this computer?

    python -m tests.edition.papers.measure [--papers FOLDER] [--child PraxeumBooks.exe] [--pdf]
                                          [--words FILE | --seen FILE] [-v]

Made for the Windows build: it says which text reader is here, whether a file
that wants too much memory is stopped, and how many fields come out right.
--child reads through the packaged app instead of this source.
--words FILE keeps what the text reader saw on photos and scans, with the
answers; --seen FILE counts that again later, without the papers and without a
text reader. tests/edition/papers/seen.json is what Tesseract saw.
Ends with 1 when a limit does not hold or a wrong amount would have passed as proven.
"""

import argparse
import atexit
import json
import os
import platform
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.edition.reading import Page, Unreadable, fields, ocr, worker  # noqa: E402
from app.services import ocr_engines  # noqa: E402
from tests.edition.papers import hostile, make, score  # noqa: E402


US = "Moss Lane Studio LLC"  # every paper is addressed to this made-up company


def read_all(folder: Path, answers: list[dict], say=lambda line: None) -> dict:
    """{id: {"seconds", "error"} or {"seconds", "pages"}}"""
    out = {}
    for a in answers:
        start = time.monotonic()
        data, found = (folder / a["file"]).read_bytes(), {}
        for password in (None, "letmein"):
            try:
                found["pages"] = [p.plain() for p in worker.read(data, password=password).pages]
                break
            except Unreadable as e:
                found["error"] = e.code
                if e.code != "password":
                    break
        out[a["id"]] = {"seconds": round(time.monotonic() - start, 1), **found}
        say(f"{a['id']} {out[a['id']]['seconds']} s {found.get('error', '')}")
    return out


def guess(facts) -> dict:
    """Our facts in the shape of the answers: a credit there is a minus, and a
    paper that names no currency is in the company's own."""
    sign = -1 if facts.kind == "credit" else 1
    money = {k: v and str(sign * v.value) for k in ("subtotal", "tax", "tip", "total") for v in [getattr(facts, k)]}
    dates = {k: v and v.value.isoformat() for k in ("date", "due") for v in [getattr(facts, k)]}
    return {
        "kind": facts.kind, "vendor": facts.vendor and facts.vendor.value, "number": facts.number and facts.number.value,
        "currency": facts.currency or "USD", **dates, **money,
    }


def keep(file: Path, answers: list[dict], read: dict) -> None:
    out = {}
    for a in answers:
        pages = read[a["id"]].get("pages", [])
        if any(p["ocr"] not in (None, "none") for p in pages):
            pages = [{**p, "words": [[t, *(round(v, 1) for v in box)] for t, *box in p["words"]]} for p in pages]
            out[a["id"]] = {"answer": a, "seconds": read[a["id"]]["seconds"], "pages": pages}
    lines = ",\n".join(f"{json.dumps(k)}: {json.dumps(v, separators=(',', ':'))}" for k, v in out.items())
    file.write_text("{\n" + lines + "\n}\n", encoding="utf-8")


def seen(file: Path) -> tuple[list[dict], dict]:
    read = json.loads(file.read_text("utf-8"))
    return [v["answer"] for v in read.values()], read


def look(answers: list[dict], read: dict) -> tuple[dict, dict]:
    """(what score.py takes, {id: Facts})"""
    guesses, all_facts = {}, {}
    for a in answers:
        if "pages" not in read[a["id"]]:
            continue
        pages = [Page.of(p) for p in read[a["id"]]["pages"]]
        facts = all_facts[a["id"]] = fields.find(pages, US)
        flags = ["hidden"] if any(p.unseen for p in pages) else []
        paper = facts.kind in ("receipt", "bill", "credit")
        flags += [] if paper else ["not_a_bill"]
        if read[a["id"]].get("error") == "password":
            flags.append("password")
        if facts.adds is False:
            flags.append("wrong_sum")
        guesses[a["id"]] = {"documents": [guess(facts)] if paper else [], "flags": flags}
    return guesses, all_facts


def proven(facts) -> bool:
    """What the Inbox may call ready without asking, as far as the paper goes."""
    return bool(facts.kind in ("receipt", "bill", "credit") and facts.adds and facts.sure.get("total") and not facts.more_than_one)


def proof(answers: list[dict], facts: dict) -> dict:
    """The number that matters: a wrong amount that looks proven."""
    out = {"right": [], "wrong": [], "asked": []}
    for a in answers:
        if a["set"] != "receipts" or a["id"] not in facts:
            continue
        f = facts[a["id"]]
        if not proven(f):
            out["asked"].append(a["id"])
            continue
        doc = a["documents"][0] if len(a["documents"]) == 1 else {}
        right = score.field("total", doc.get("total"), guess(f)["total"]) == "right"
        out["right" if right else "wrong"].append(a["id"])
    return out


def limits() -> list[str]:
    """What must be stopped and is not, on this computer."""
    bad = []
    for name, data in (("1 GB in 2 kB", hostile.gigabyte()), ("nested forms", hostile.nested())):
        start = time.monotonic()
        try:
            worker.read(data)
            said = "was read"
        except Unreadable as e:
            said = e.code
        print(f"{name}: {said}, {time.monotonic() - start:.1f} s")
        if said == "was read":
            bad.append(name)
    with worker._Child({"op": "read", "password": None, "most": 1}, hostile.good()) as child:
        print("The reader limits its own memory:", "yes" if child.limited else "no, it is watched")
        print("Its size, as the app sees it:", worker.size_of(child.proc) >> 20, "MB")
    return bad


def main() -> int:
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("--papers", type=Path, help="a folder with the papers, or where to put them")
    ask.add_argument("--child", type=Path, help="the packaged app, to read through it")
    ask.add_argument("--pdf", action="store_true", help="without photos and scans")
    ask.add_argument("--words", type=Path, help="keep what was seen here")
    ask.add_argument("--seen", type=Path, help="count what was kept")
    ask.add_argument("-v", action="store_true", help="say what is wrong, paper by paper")
    given = ask.parse_args()
    sys.stdout.reconfigure(errors="replace")  # a Windows console does not know every letter
    bad = []
    if given.seen:
        answers, read = seen(given.seen)
    else:
        if given.child:
            exe = given.child.resolve()
            worker._command = lambda: [str(exe), "--_read"]
        engine = ocr_engines.get_engine()
        print(platform.platform(), "| text reader:", ocr.NAMES.get(engine.name) if engine.available() else "none", engine.info().get("languages"))
        bad = limits()
        folder = given.papers
        if not folder:
            folder = Path(tempfile.mkdtemp(prefix="papers-"))
            atexit.register(shutil.rmtree, folder, True)
        if (folder / "answers.json").exists():
            answers = json.loads((folder / "answers.json").read_text("utf-8"))
        else:
            answers = make.make(folder, not given.pdf)
        read = read_all(folder, answers, print if given.v else lambda line: None)
        if given.words:
            keep(given.words, answers, read)
    guesses, facts = look(answers, read)
    papers = [a for a in answers if a["set"] == "receipts"]
    pictures = [a for a in papers if any(p["ocr"] not in (None, "none") for p in read[a["id"]].get("pages", []))]
    for name, some in (("all", papers), ("photos and scans", pictures), ("layouts it was not made with", [a for a in papers if "other" in a["tags"]])):
        print(f"\n-- {name}: {len(some)} papers, {sum(read[a['id']]['seconds'] for a in some):.0f} s")
        if some:
            score.main(some, guesses, given.v and name == "all")
            print("proven sum:", {k: v if k == "wrong" else len(v) for k, v in proof(some, facts).items()})
    wrong = proof(papers, facts)["wrong"]
    if bad or wrong:
        print("\nNOT GOOD:", *bad, *wrong)
    return 1 if bad or wrong else 0


if __name__ == "__main__":
    sys.exit(main())
