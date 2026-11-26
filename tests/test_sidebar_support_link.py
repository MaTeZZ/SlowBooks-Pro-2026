"""PraxeumBooks (the Beeon.net edition) has no donation link in the sidebar.

Upstream's sidebar footer links to its author's Ko-fi page ("Donate"). The
Beeon.net edition is supported through Beeon.net: the sidebar footer carries
no outside link, and the README names no donation page either.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_sidebar_footer_has_no_outside_donation_link():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    footer = html[html.index('id="sidebar-footer"') :]
    footer = footer[: footer.index("</div>")]
    assert not re.findall(r"<a\b", footer), footer
    assert "ko-fi" not in footer.lower() and "Donate" not in footer


def test_the_readme_names_no_donation_page():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "ko-fi.com" not in readme.lower()
