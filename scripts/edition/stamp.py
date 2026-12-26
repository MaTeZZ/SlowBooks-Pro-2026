"""Give a build of this edition its own number: 2.33.5 becomes 2.33.5.1.

    python scripts/edition/stamp.py            (the build does this; it changes two files, which are not committed)

Upstream's version line stays as it is in the branch, so that taking in their
next release never collides with it. The number is in scripts/edition/news.json:
raise it for every version that is published, or Beeon Setup tells people who
have the one before that they are up to date. It need not start again when
upstream's own version goes up.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LINE = re.compile(r'^__version__ = "(\d+\.\d+\.\d+)"$', re.M)


def stamp(root: Path = ROOT) -> str:
    ours = json.loads((root / "scripts/edition/news.json").read_text(encoding="utf-8"))
    init, notes = root / "app/__init__.py", root / "app/static/whats-new.json"
    text = init.read_text(encoding="utf-8")
    found = LINE.search(text)
    if not found:
        raise SystemExit("app/__init__.py holds no version of three numbers: is it stamped already?")
    version = f"{found[1]}.{int(ours['number'])}"
    init.write_text(LINE.sub(f'__version__ = "{version}"', text, count=1), encoding="utf-8")
    theirs = json.loads(notes.read_text(encoding="utf-8"))
    # the first entry is the one a program without an entry of its own shows
    mine = {version: {"title": ours["title"], "items": ours["items"]}}
    notes.write_text(json.dumps({**mine, **theirs}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return version


if __name__ == "__main__":
    print(stamp())
    sys.exit(0)
