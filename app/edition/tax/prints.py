"""Upstream's prints of W-2, W-3, 1099-NEC, 1099-MISC, 1096, 940 and 941 say what they
are: papers for the drawer and the accountant, not for the government.

The templates of the same names in app/edition/templates come before
upstream's. They get the same data, so a form's fingerprint in Form history
stays what it was. An operator's own local templates still come first.
"""

from pathlib import Path

from jinja2 import ChoiceLoader, FileSystemLoader
from sqlalchemy.exc import SQLAlchemyError

from app import database
from app.services import pdf_service
from app.services.settings_service import get_setting_raw

FOLDER = Path(__file__).resolve().parents[1] / "templates"


def install() -> None:
    env = pdf_service._jinja_env
    if isinstance(env.loader.builtin, ChoiceLoader):
        return
    env.loader.builtin = ChoiceLoader([FileSystemLoader(str(FOLDER)), env.loader.builtin])
    env.globals["edition_suite"] = suite
    if env.cache is not None:
        env.cache.clear()


def suite() -> str:
    """The second line of the company's address, which upstream's prints do
    not get handed."""
    s = database.SessionLocal()
    try:
        return (get_setting_raw(s, "company_address2") or "").strip()
    except SQLAlchemyError:
        return ""  # a print does not fail for this line
    finally:
        s.close()
