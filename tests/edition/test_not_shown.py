"""A photo without words that can be read is not shown to the person's own
assistant. The Inbox says so beside it, and where that can be allowed."""

from app.edition import documents, store
from tests.edition.papers_fake import NoAI, item, paper, pdf, photo, read, shell
from tests.edition.test_cards import books  # noqa: F401
from tests.edition.test_checks import DAY, known  # noqa: F401
from tests.edition.test_documents import desk  # noqa: F401


def _inbox(client):
    got = client.get("/api/edition/inbox").json()
    return {d["ref"]: d["not_shown"] for d in got["documents"]}, {i["document"]: i.get("not_shown", False) for i in got["items"]}


def test_the_inbox_says_which_paper_the_assistant_may_not_see(desk):  # noqa: F811
    dark, quote = read(desk, photo(), "IMG_1.jpg")["ref"], read(desk, pdf(["ZETA", "Quote", "Total   42.50"]))["ref"]
    fine, half = read(desk, shell(DAY))["ref"], read(desk, shell(DAY, shell="NEW SHOP"))["ref"]
    papers, items = _inbox(desk)
    assert papers == {dark: True, quote: False} and items == {fine: False, half: False}
    assert paper(desk, dark)["not_shown"] is True and paper(desk, quote)["not_shown"] is False
    # said to be a receipt, it has a card that lacks everything: also beside that
    ref = desk.post(f"/api/edition/documents/{dark}/enter", json={"kind": "receipt"}).json()["item"]["ref"]
    assert _inbox(desk)[1][dark] is True and item(desk, ref)["state"] == "needs_you"
    assert desk.put("/api/edition/ai", json={"assistant_photos": True}).status_code == 200
    assert not any(v for part in _inbox(desk) for v in part.values()) and paper(desk, dark)["not_shown"] is False


def test_it_says_the_same_as_the_door(desk):  # noqa: F811
    """page_ai refuses by the same look at the page's words."""
    from app.edition import page_picture

    refs = [read(desk, photo(), "a.jpg")["ref"], read(desk, shell(DAY))["ref"]]
    assert [not page_picture.readable(documents.page_of(ref, 1)) for ref in refs] == [ref in documents.not_shown(refs) for ref in refs] == [True, False]


def test_a_paper_that_is_read_anew_is_looked_at_anew(desk, monkeypatch):  # noqa: F811
    ref = read(desk, photo(), "a.jpg")["ref"]
    assert documents.not_shown([ref]) == {ref}
    monkeypatch.setattr(documents, "_open", lambda data, password=None: __import__("tests.edition.papers_fake", fromlist=["x"]).open_(shell(DAY)))
    desk.post(f"/api/edition/documents/{ref}/again")
    with store.read() as c:  # read twice within a second, which is all its clock knows
        was = c.execute(store.documents.select()).first().started_at
    monkeypatch.setattr(store, "now", lambda: was)
    documents.run()
    assert documents.not_shown([ref]) == set()


def test_a_statement_is_shown_to_no_assistant_whatever_is_allowed(desk):  # noqa: F811
    ref = read(desk, photo(), "a.jpg")["ref"]
    with store.write() as c:
        c.execute(store.documents.update().values(kind="statement"))
    assert documents.not_shown([ref]) == set() and NoAI
