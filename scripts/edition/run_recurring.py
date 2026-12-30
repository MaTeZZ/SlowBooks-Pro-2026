#!/usr/bin/env python3
"""scripts/run_recurring.py for a server's cron, with what PraxeumBooks adds
to it: a memorized bill or entry that the books have from its paper already is
left alone, and the log says why.

    0 6 * * * cd /path/to/bookkeeper && python3 scripts/edition/run_recurring.py
"""

import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[2]))

if __name__ == "__main__":
    import app.models  # noqa: F401  (every table, so that foreign keys resolve)
    from app.edition import memorized

    memorized.install()
    runpy.run_path(str(HERE.parents[1] / "run_recurring.py"), run_name="__main__")
