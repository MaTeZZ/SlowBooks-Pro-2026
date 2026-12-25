"""Turn an upstream SlowBooks Pro tree into the PraxeumBooks one: the name, and nothing else.

    python scripts/edition/rename.py TREE

TREE is a git checkout of an upstream tag. The same tree always gives the same
result, so running this on a tag must reproduce the `upstream-renamed` branch
exactly (release check 1). Everything that is a change of ours, and not the
name, belongs on the edition's own branch.

The license asks a modified copy to carry another name, and to keep the
original author's credit. So the credit and copyright lines are never touched,
and neither are links to the author's own repositories.

Exit code 1: a spelling of the name is left that no rule here knows. Look at
it, then add a rule, or add it to LEFT_ALONE with the reason.
"""

import re
import subprocess
import sys
from pathlib import Path

NAME = "PraxeumBooks"

# Whole files that stay as upstream wrote them.
UNTOUCHED = {"LICENSE", "CHANGELOG.md"}

# Lines that stay as they are: the author's credit and copyright (LICENSE, section 4).
_CREDIT = re.compile(r"originally created by|(?:Copyright|\(c\)|©|&copy;).{0,80}Von ?Holten", re.IGNORECASE)

# Pieces of text that keep the old name: the author's repositories, by address
# or by bare name in a sentence.
LEFT_ALONE = [
    r"SlowBooks-(?:Pro-2026|Pro-Testing|Switchboard|Demo-Video)(?:\.git)?",
    r"Slowbooks-Pro-Art",
]

_ANY_NAME = r"S[lL]ow[bB]ooks"
# What may stand between "SlowBooks" and "Pro" when a sentence was wrapped
# there: the end of a string and the start of the next, or a comment's mark.
_WRAP = r"[ \t]*(?:\\n)?[\"'`]?[ \t]*(?:\+|\\)?[ \t]*\r?\n[ \t]*(?:\+[ \t]*)?(?:[frb]{0,2}[\"'`]|#+|//+|\*|>)?[ \t]*"
_RULES = [
    # "SlowBooks" <new line> "Pro's log" -> "PraxeumBooks's" <new line> "log"
    (re.compile(rf"{_ANY_NAME}(?P<wrap>{_WRAP})Pro(?: 2026)?\b(?P<own>['’]s|[.,:;)]+)?(?P<gap> ?)"), "wrapped"),
    (re.compile(rf"{_ANY_NAME} Pro(?P<wrap>{_WRAP})2026\b(?P<own>)(?P<gap> ?)"), "wrapped"),
    (re.compile(rf"{_ANY_NAME}(?: |&nbsp;)Pro(?:(?: |&nbsp;)2026)?\b"), NAME),
    (re.compile(rf"{_ANY_NAME}Pro"), NAME),
    (re.compile(_ANY_NAME), NAME),
    # A header has one name in any letter case; HTTP code writes it in lower case.
    (re.compile(r"x-slowbooks-company"), "x-praxeumbooks-company"),
]
_KEEP = re.compile("|".join(f"(?:{p})" for p in LEFT_ALONE))


def _wrapped(m: re.Match) -> str:
    # The gap after "Pro" goes with it: the line break already separates the words.
    return NAME + (m.group("own") or "") + m.group("wrap")


def rename_text(text: str) -> str:
    kept: list[str] = []

    def hide(m: re.Match) -> str:
        kept.append(m.group(0))
        return f"\x00{len(kept) - 1}\x00"

    out = "".join(
        re.sub(r"[^\r\n]+", hide, line, count=1) if _CREDIT.search(line) else _KEEP.sub(hide, line)
        for line in text.splitlines(keepends=True)
    )
    for pattern, new in _RULES:
        out = pattern.sub(_wrapped if new == "wrapped" else new, out)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], out)


def rename_path(path: str) -> str:
    head, _, last = path.rpartition("/")
    last = re.sub(rf"{_ANY_NAME}(?:Pro)?", NAME, last)
    return f"{head}/{last}" if head else last


def leftovers(text: str) -> list[str]:
    """Product-name spellings the rules did not know. The lower-case and
    upper-case ones (slowbooks_id, SLOWBOOKS_DATA_DIR, slowbooks.sqlite) are
    names inside the program that saved files and settings depend on."""
    bare = "".join(_KEEP.sub("", line) for line in text.splitlines(keepends=True) if not _CREDIT.search(line))
    found = re.finditer(rf"S[lL]ow ?[bB]ooks|{NAME}(?:\s|&nbsp;)+Pro\b", bare)
    return [bare[max(0, m.start() - 30) : m.end() + 30].replace("\n", " ") for m in found]


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True).stdout
    return [f for f in out.decode("utf-8").split("\0") if f]


def run(root: Path) -> list[str]:
    problems = []
    for name in tracked(root):
        path = root / name
        if name in UNTOUCHED or path.is_symlink() or not path.is_file():
            continue
        raw = path.read_bytes()
        if b"\0" not in raw[:8000] and b"slow" in raw.lower():
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            if text is not None:
                new = rename_text(text)
                if new != text:
                    path.write_bytes(new.encode("utf-8"))
                problems += [f"{name}: {found.strip()}" for found in leftovers(new)]
        target = rename_path(name)
        if target != name:
            subprocess.run(["git", "-C", str(root), "mv", name, target], check=True)
    return problems


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    found = run(Path(sys.argv[1]))
    for line in found:
        print("left over:", line)
    sys.exit(1 if found else 0)
