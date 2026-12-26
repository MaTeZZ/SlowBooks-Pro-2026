"""Real files through the real parts, from the drop to the item: a statement,
a bill, and an AI connection that looks at a page and proposes."""

import base64
from io import BytesIO

import pytest
from PIL import Image

from app.edition import documents
from tests.edition.papers import make
from tests.edition.papers_fake import drop, item, paper, yes
from tests.edition.test_bad_ai import ai, world  # noqa: F401  (fixtures)
from tests.edition.test_checks import TODAY


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    folder = tmp_path_factory.mktemp("papers")
    return folder, {a["id"]: a for a in make.make(folder, photos=False)}


def _read(client, files, which):
    folder, answers = files
    ref = drop(client, (folder / answers[which]["file"]).read_bytes(), answers[which]["file"])["ref"]
    documents.run()
    return paper(client, ref)


def test_a_statement_is_an_item_of_its_own_kind(client, seed_accounts, files):
    seen = _read(client, files, "s01")
    assert (seen["kind"], seen["state"], seen["why"], seen["shown"]) == ("statement", "read", None, "in_inbox")
    one = item(client, seen)
    assert (one["kind"], one["document"], one["tier"]) == ("statement", seen["ref"], "single")
    assert client.get("/api/edition/inbox").json()["documents"] == []
    shown = client.get(f"/api/edition/statements/{one['ref']}")
    assert shown.status_code == 200 and shown.json()["document"] == seen["ref"]
    assert client.post(f"/api/edition/documents/{seen['ref']}/again").status_code == 409


def test_a_bill_as_a_picture_and_as_figures(client, seed_accounts, files):
    seen = _read(client, files, "b01")
    doc = files[1]["b01"]["documents"][0]
    assert seen["facts"]["total"]["value"] == doc["total"] and seen["amount"] == doc["total"]
    drawn = client.get(f"/api/edition/documents/{seen['ref']}/pages/1?width=600")
    with Image.open(BytesIO(drawn.content)) as im:
        page = seen["page_list"][0]
        assert im.width == 600 and abs(im.height / im.width - page["height"] / page["width"]) < 0.01, "places fit the picture"
    assert "1.body.name" in seen["marks"] or "1.body.vendor_id" in seen["marks"]


def test_an_assistant_reads_a_page_and_its_figures_are_looked_up(world, ai, files):  # noqa: F811
    seen = _read(world, files, "b28")  # no item: a person, or their assistant, says what it is
    send = ai("propose")
    assert seen["item"] is None and [d["ref"] for d in send("GET", "/api/edition/documents").json()["documents"]] == [seen["ref"]]
    page = send("GET", f"/api/edition/documents/{seen['ref']}/pages/1")
    assert page.status_code == 200, page.text
    assert base64.b64decode(page.json()["pictures"][0])[:3] == b"\xff\xd8\xff" and page.json()["text"]
    body = {**world.good["/api/expenses"], "amount": "77777.77", "date": TODAY.isoformat()}
    held = send("POST", "/api/edition/proposals", json={"steps": [{"path": "/api/expenses", "body": body}], "document": seen["ref"]})
    assert held.status_code == 202, held.text
    one = item(world, held.json()["item"])
    assert one["state"] == "needs_you" and [c for c in one["checks"] if c["code"] in ("paper_total", "not_printed", "not_this_kind")]
    statement = _read(world, files, "s01")
    assert send("GET", f"/api/edition/documents/{statement['ref']}/pages/1").status_code == 403
    assert send("GET", f"/api/edition/statements/{statement['item']['ref']}").status_code == 403
    assert yes
