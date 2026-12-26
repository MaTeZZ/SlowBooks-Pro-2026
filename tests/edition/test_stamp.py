"""The number a published build gets on top of upstream's version."""

import json
import re
import shutil

import pytest

from scripts.edition import stamp
from tests.edition.test_ai_connection import ROOT


@pytest.fixture
def tree(tmp_path):
    for name in ("app/__init__.py", "app/static/whats-new.json", "scripts/edition/news.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    # the Windows build runs these tests after it was stamped itself
    init, notes = tmp_path / "app/__init__.py", tmp_path / "app/static/whats-new.json"
    init.write_text(re.sub(r'(__version__ = "\d+\.\d+\.\d+)\.\d+"', r'\1"', init.read_text(encoding="utf-8")), encoding="utf-8")
    kept = {v: n for v, n in json.loads(notes.read_text(encoding="utf-8")).items() if v.count(".") == 2}
    notes.write_text(json.dumps(kept), encoding="utf-8")
    return tmp_path


def test_a_build_is_newer_than_upstreams_and_shows_our_notes(tree):
    from app.routes.system import is_newer

    before = json.loads((tree / "app/static/whats-new.json").read_text(encoding="utf-8"))
    theirs = next(iter(before))
    version = stamp.stamp(tree)
    assert version.rpartition(".")[0] == theirs and is_newer(version, theirs)
    assert f'__version__ = "{version}"\n' in (tree / "app/__init__.py").read_text(encoding="utf-8")
    after = json.loads((tree / "app/static/whats-new.json").read_text(encoding="utf-8"))
    assert list(after) == [version, *before] and {k: after[k] for k in before} == before
    assert after[version]["title"] and all(after[version]["items"])


def test_it_is_not_stamped_twice(tree):
    stamp.stamp(tree)
    with pytest.raises(SystemExit, match="stamped already"):
        stamp.stamp(tree)
