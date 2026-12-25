"""scripts/edition/rename.py: the name changes, the credit and the names inside the program do not."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "edition" / "rename.py"
_spec = importlib.util.spec_from_file_location("edition_rename", _SCRIPT)
rename = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rename)

OLD = "Slow" + "Books"  # written in two pieces: this file is itself read by the script


@pytest.mark.parametrize(
    "before, after",
    [
        (f"{OLD} Pro 2026 is open", "PraxeumBooks is open"),
        (f"{OLD} Pro's log, Slowbooks too", "PraxeumBooks's log, PraxeumBooks too"),
        (f"{OLD}Pro-mac.spec", "PraxeumBooks-mac.spec"),
        (f"{OLD}&nbsp;Pro", "PraxeumBooks"),
        (f"X-{OLD}-Company / x-slowbooks-company", "X-PraxeumBooks-Company / x-praxeumbooks-company"),
        # Wrapped inside a string, a comment and a paragraph.
        (f'"in {OLD} "\n    "Pro\'s own log"', '"in PraxeumBooks\'s "\n    "own log"'),
        (f'"from {OLD} "\n    "Pro. Leave it"', '"from PraxeumBooks. "\n    "Leave it"'),
        (f"# as {OLD}\n    # Pro can send", "# as PraxeumBooks\n    # can send"),
        (f"with {OLD}\nPro version 2", "with PraxeumBooks\nversion 2"),
        (f"{OLD}\n- Profit & Loss", "PraxeumBooks\n- Profit & Loss"),
    ],
)
def test_the_name_changes(before, after):
    assert rename.rename_text(before) == after
    assert rename.leftovers(after) == []
    assert rename.rename_text(after) == after, "a second run changes nothing"


@pytest.mark.parametrize(
    "text",
    [
        f"{OLD} Pro 2026 — originally created by Trent Von Holten",
        f"Copyright (c) 2026 Trent Von Holten ({OLD} Pro)",
        f"https://github.com/VonHoltenCodes/{OLD}-Pro-2026.git",
        f"https://github.com/VonHoltenCodes/{OLD}-Switchboard/releases",
        f"{OLD}-Pro-Testing#101",
        "SLOWBOOKS_DATA_DIR slowbooks_id .slowbooks-master.key slowbooks.sqlite dl.slowbookspro.com",
    ],
)
def test_credit_links_and_inner_names_stay(text):
    assert rename.rename_text(text) == text
    assert rename.leftovers(text) == []


def test_an_unknown_spelling_is_reported():
    assert rename.leftovers("Slow Books is great")
    assert rename.leftovers("PraxeumBooks\n Pro is left")


def test_a_tree_is_renamed_the_same_way_twice(tmp_path):
    def tree(folder: str) -> str:
        root = tmp_path / folder
        (root / "packaging").mkdir(parents=True)
        (root / "packaging" / f"{OLD}Pro.iss").write_text(f"Name={OLD} Pro\r\n", newline="")
        (root / "LICENSE").write_text(f"{OLD} Pro 2026\n")
        (root / "logo.png").write_bytes(b"\x89PNG\0" + OLD.encode())
        git = ["git", "-C", str(root), "-c", "core.autocrlf=false"]
        for args in (["init", "-q"], ["add", "-A"]):
            subprocess.run([*git, *args], check=True)
        assert rename.run(root) == []
        assert (root / "packaging" / "PraxeumBooks.iss").read_bytes() == b"Name=PraxeumBooks\r\n"
        assert (root / "LICENSE").read_text() == f"{OLD} Pro 2026\n"
        subprocess.run([*git, "add", "-A"], check=True)
        return subprocess.run([*git, "write-tree"], check=True, capture_output=True, text=True).stdout

    assert tree("a") == tree("b")
