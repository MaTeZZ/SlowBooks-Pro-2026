"""Take in a new upstream release with one command.

    python scripts/edition/update.py take v2.33.5     merge that release into this branch
    python scripts/edition/update.py check            the checks a release of ours must pass
    python scripts/edition/update.py try              would upstream's next release merge? (changes nothing)

How it works. The branch `upstream-renamed` holds each upstream release after
scripts/edition/rename.py, one commit per release, each on top of the last.
Git then compares a new release with the previous RENAMED one, so the new name
never shows up as a difference: the update of December 24, 2026 had 63 files
in conflict the old way, and 8 this way.

`take` stops at real conflicts and leaves them to a person. Repairs are
remembered (git rerere), so the same one is not made twice.
"""

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = "https://github.com/VonHoltenCodes/SlowBooks-Pro-2026"
BRANCH = "upstream-renamed"
# What this edition may change in upstream's own files (release check 2). Raise
# it only on purpose: every line here is one a future update can collide with.
MAX_FILES = 60
MAX_LINES = 1200
# Folders that are ours alone.
OURS = ("app/edition/", "app/static/edition/", "tests/edition/", "scripts/edition/", "docs/edition/")


def git(*args: str, cwd: Path = ROOT, ok: tuple = (0,)) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8")
    if p.returncode not in ok:
        raise SystemExit(f"git {' '.join(args)}\n{p.stdout}{p.stderr}")
    return p.stdout.strip()


def renamed_tree(ref: str) -> str:
    """The tree of `ref` after the rename script, as a git tree id."""
    folder = Path(tempfile.mkdtemp(prefix="edition-"))
    work = folder / "tree"
    try:
        git("worktree", "add", "--quiet", "--detach", str(work), ref)
        p = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/edition/rename.py"), str(work)], capture_output=True, text=True)
        if p.returncode:
            raise SystemExit(f"The rename script does not know a spelling in {ref}:\n{p.stdout}{p.stderr}")
        git("add", "-A", cwd=work)
        return git("write-tree", cwd=work)
    finally:
        git("worktree", "remove", "--force", str(work), ok=(0, 128))
        shutil.rmtree(folder, ignore_errors=True)


def commit_renamed(ref: str, parent: str) -> str:
    raw = git("rev-parse", f"{ref}^{{commit}}")
    tree = renamed_tree(raw)
    who = ["-c", "user.name=Beeon", "-c", "user.email=support@beeon.net"]
    parents = ["-p", parent]
    if git("merge-base", raw, parent) != raw:
        parents += ["-p", raw]
    return git(*who, "commit-tree", tree, *parents, "-m", f"Upstream {ref} under the PraxeumBooks name\n\nUpstream-Commit: {raw}")


def branch_tip() -> str:
    for name in (BRANCH, f"origin/{BRANCH}"):
        tip = git("rev-parse", "--verify", "--quiet", name, ok=(0, 1))
        if tip:
            return tip
    raise SystemExit(f"There is no {BRANCH} branch here. Fetch it first.")


def upstream_of(renamed: str) -> str:
    m = re.search(r"^Upstream-Commit: ([0-9a-f]{40})$", git("log", "-1", "--format=%B", renamed), re.M)
    if not m:
        raise SystemExit(f"{renamed} does not say which upstream commit it is")
    return m.group(1)


def conflicts_of(ours: str, theirs: str) -> list[str]:
    """The files a merge would leave to a person. Nothing is changed."""
    p = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs], cwd=ROOT, capture_output=True, text=True)
    return [] if p.returncode == 0 else p.stdout.strip().splitlines()[1:]


def take(tag: str) -> int:
    if git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Commit or put away your changes first.")
    git("config", "rerere.enabled", "true")
    git("config", "rerere.autoupdate", "true")
    git("fetch", "--quiet", UPSTREAM, f"refs/tags/{tag}:refs/tags/{tag}")
    tip = branch_tip()
    new = commit_renamed(tag, tip)
    git("branch", "--force", BRANCH, new)
    p = subprocess.run(["git", "merge", "--no-ff", "--no-edit", "-m", f"PraxeumBooks: upstream {tag}", new], cwd=ROOT, capture_output=True, text=True)
    left = git("diff", "--name-only", "--diff-filter=U").splitlines()
    print(f"{tag}: {git('rev-list', '--count', f'{upstream_of(tip)}..{tag}')} upstream commits, {len(left)} files in conflict")
    for name in left:
        print("  ", name)
    if left:
        print("Repair them, `git add` them, `git commit`, then run: python scripts/edition/update.py check")
        return 1
    if p.returncode:
        raise SystemExit(p.stdout + p.stderr)
    return check()


def attempt() -> int:
    for ref in ("release-candidate", "main"):
        git("fetch", "--quiet", UPSTREAM, ref)
        head = git("rev-parse", "FETCH_HEAD")
        found = conflicts_of("HEAD", commit_renamed(head, branch_tip()))
        print(f"upstream {ref} ({head[:8]}): {len(found)} files in conflict", *(f"\n   {f}" for f in found))
    return 0


def migration_heads(ref: str) -> set[str]:
    """Alembic heads read from the files, without running them."""
    revisions, parents = set(), set()
    names = [f for f in git("ls-tree", "-r", "--name-only", ref, "migrations/versions").splitlines() if f.endswith(".py")]
    for name in names:
        text = git("show", f"{ref}:{name}")
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(\([^)]*\)|[^\n]*)", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            parents.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    return revisions - parents


def check() -> int:
    """Release checks 1, 2, 5 and 6. The others need the app running: tests/edition/."""
    tip, bad = branch_tip(), []

    def verdict(ok: bool, text: str) -> None:
        print("ok  " if ok else "FAIL", text)
        if not ok:
            bad.append(text)

    raw = upstream_of(tip)
    verdict(renamed_tree(raw) == git("rev-parse", f"{tip}^{{tree}}"), "1  the rename script reproduces the renamed upstream tree")
    verdict(git("merge-base", "HEAD", tip) == tip, f"1  this branch holds all of {BRANCH}")
    files = lines = 0
    for row in git("diff", "--numstat", "--no-renames", tip, "HEAD").splitlines():
        added, removed, name = row.split("\t", 2)
        if name.startswith(("tests/", "docs/", *OURS)):
            continue
        files += 1
        lines += sum(int(n) for n in (added, removed) if n != "-")
    verdict(files <= MAX_FILES and lines <= MAX_LINES, f"2  {files} upstream files changed (limit {MAX_FILES}), {lines} lines (limit {MAX_LINES})")
    mine, theirs = migration_heads("HEAD"), migration_heads(tip)
    verdict(len(mine) == 1 and mine == theirs, f"5  one database version, and it is upstream's ({', '.join(sorted(mine))})")
    verdict(git("rev-parse", "HEAD:LICENSE") == git("rev-parse", f"{raw}:LICENSE"), "6  the license is upstream's, unchanged")
    page = git("show", "HEAD:index.html")
    verdict("2026 Trent Von Holten" in page and "originally created by Trent Von Holten" in git("show", "HEAD:app/static/artists.json"),
            "6  the author's copyright line and credit are shown")
    installer = git("show", "HEAD:packaging/windows/PraxeumBooks.iss")
    verdict("LicenseFile=..\\..\\LICENSE" in installer and 'DestName: "LICENSE.txt"' in installer,
            "6  the installer shows the license and puts it beside the program")
    return 1 if bad else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("take").add_argument("tag")
    sub.add_parser("check")
    sub.add_parser("try")
    a = ap.parse_args()
    sys.exit(take(a.tag) if a.cmd == "take" else check() if a.cmd == "check" else attempt())
