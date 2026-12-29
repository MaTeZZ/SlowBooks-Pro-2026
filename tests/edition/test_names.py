"""names.find: whom a name means, and whether the person's words hold it."""

import pytest

from app import database
from app.edition import names
from tests.edition.wish_books import shop  # noqa: F401


@pytest.fixture
def find(shop):  # noqa: F811
    def _find(kind, text):
        with database.SessionLocal() as db:
            return names.find(db, kind, text)

    return _find


@pytest.mark.parametrize("text, how", [
    ("Miller & Sons", "one"), ("miller and sons", "one"), ("Miller", "one"), ("MILLER & SONS, LLC", "one"), ("Miller's", "one"),
    ("Mill", "guess"), ("Miler", "guess"), ("Miller & Sons Plumbing", "guess"), ("Müller", "guess"), ("Quarry Tools", "none"), ("", "none"), ("x" * 300, "none"), ("&&", "none"),
])  # fmt: skip
def test_one_a_guess_or_none(find, shop, text, how):  # noqa: F811
    found = find("customer", text)
    assert (found.how, found.id) == (how, None if how == "none" else shop.miller)
    assert found.name == (None if how == "none" else "Miller & Sons")


def test_several_are_named_and_one_is_never_picked(find, shop):  # noqa: F811
    shop.customer("Miller Supply")
    found = find("customer", "Miller")
    assert (found.how, found.id, found.others) == ("several", None, ["Miller & Sons", "Miller Supply"])
    assert find("customer", "Miller Supply").how == "one"
    for more in ("Orchards", "Tiles", "Zoology", "Ferry", "Quilts"):
        shop.customer(f"Miller {more}")
    assert len(find("customer", "Miller").others) == names.MOST


def test_the_same_name_comes_before_a_longer_one(find, shop):  # noqa: F811
    own = shop.vendor("Shell Beach Hotel")
    assert find("vendor", "Shell").id == shop.shell and find("vendor", "Shell Beach").id == own


def test_who_is_not_in_use_is_not_found(find, shop):  # noqa: F811
    assert shop.client.delete(f"/api/vendors/{shop.vendor('Old Mill')}").status_code in (200, 204)
    assert find("vendor", "Old Mill").how == "none"


def test_accounts_by_name_number_and_kind(find, shop):  # noqa: F811
    assert find("account", "Van").id == shop.van and find("account", "6951").id == shop.van
    assert find("bank", "Checking").id == shop.account["1000"] and find("bank", "Van").how == "none"
    assert find("account", "Checking").how == "none", "a bank account is no category"
    assert find("item", "honey").id == shop.honey


def test_jobs_and_classes(find, shop):  # noqa: F811
    job = shop.post("/api/jobs", customer_id=shop.miller, name="Barn")["id"]
    kind = shop.post("/api/classes", name="Retail")["id"]
    assert find("job", "barn").id == job and find("class", "Retail").id == kind


@pytest.mark.parametrize("words, name, named", [
    ("Invoice Miller 3 hours", "Miller & Sons", True),
    ("Invoice Millers", "Miller & Sons", True),
    ("Invoice Miller's", "Miller & Sons", True),
    ("tools for $40", "Quarry Tools", False),
    ("Quarry $40", "Quarry Tools", True),
    ("office paper", "Office Supply Co", False),
    ("the office supply", "Office Supply Co", True),
    ("Enter $84 at Shell", "84 Lumber", False),
    ("a day at the lake", "A&B Plumbing", False),
    ("Enter $1000 at Shell", "1000", False),
    ("anything", "", False),
])  # fmt: skip
def test_a_plain_word_names_nobody(words, name, named):
    assert names.names_it(names.said_words(words), name) is named


def test_the_new_one_is_there_by_now(shop):  # noqa: F811
    quarry = shop.customer("Quarry Tools LLC")
    with database.SessionLocal() as db:
        assert names.the_same(db, "customer", "quarry tools") == quarry
        assert names.the_same(db, "customer", "Quarry") is None
    steps = [
        {"template": "/api/customers", "path": "/api/customers", "method": "POST", "query": [], "body": {"name": "Quarry Tools"}},
        {"template": "/api/invoices", "path": "/api/invoices", "method": "POST", "query": [], "body": {"customer_id": "$1.id"}},
        {"template": "/api/invoices/{invoice_id}/email", "path": "/api/invoices/$2.id/email", "method": "POST", "query": [], "body": {}},
    ]
    after = names.with_known(steps, "customer", quarry)
    assert [s["path"] for s in after] == ["/api/invoices", "/api/invoices/$1.id/email"] and after[0]["body"] == {"customer_id": quarry}
