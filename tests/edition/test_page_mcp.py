"""An assistant looks at the papers in the Inbox: a page as a picture through
/api/mcp, with bank and tax numbers covered, and a proposal that says which
paper it is from. The papers' own addresses are document_routes'; here a
stand-in answers with what page_ai.for_assistant gives."""

import base64
import io
import json

import pytest
from fastapi import APIRouter, HTTPException
from PIL import Image

from app.edition import page_ai, page_picture, store
from app.edition.reading.words import rows
from app.main import app
from app.switchboard.client import ApiClient
from tests.edition.page_server import bill, paper, statement
from tests.edition.test_mcp_inbox import WRITES, Assistant

LISTED = [
    {"ref": "D7K2MN", "name": "bill.pdf", "kind": "bill", "vendor": "Zeta Supply Co.", "pages": 2, "shown": "needs_you", "item": None, "why": "Two vendors could be meant.", "stored_file_id": 9},
    {"ref": "R4T6WX", "name": "lunch.jpg", "kind": "receipt", "shown": "in_inbox", "item": {"ref": "K7M2QX", "state": "ready"}},
    {"ref": "S2S2S2", "name": "november.pdf", "kind": "statement", "shown": "needs_you", "item": None},
    {"ref": "A3A3A3", "name": "menu.pdf", "kind": "other", "shown": "aside", "item": None},
]

ASKED: list = []  # which codes reached the stand-in


@pytest.fixture
def papers(monkeypatch, client):
    """The stand-in, by the paper's code: (what is drawn, the Page, its kind)."""
    monkeypatch.setattr(page_ai, "_draw", lambda data, page, password=None: Image.open(io.BytesIO(data)).convert("RGB"))
    there, router = {}, APIRouter()
    ASKED.clear()

    @router.get("/api/edition/documents")
    def listing():
        return {"documents": LISTED}

    @router.get("/api/edition/documents/{ref}/pages/{n}")
    def page(ref: str, n: int):
        ASKED.append(ref)
        if ref not in there:
            raise HTTPException(404, "There is no paper with this code.")
        data, page, kind = there[ref]
        try:
            return page_ai.for_assistant(data, page, name="bill.pdf", pages=2, kind=kind)
        except page_ai.Unread as exc:
            raise HTTPException(403, str(exc)) from None

    before = list(app.router.routes)
    app.include_router(router)
    new = [r for r in app.router.routes if r not in before]
    app.router.routes[:] = [*new, *before]
    there["D7K2MN"] = (*bill(), "bill")
    yield there
    app.router.routes[:] = before


def look(assistant, **args):
    return assistant.rpc("tools/call", {"name": "read_document_page", "arguments": args})


@pytest.mark.parametrize("scope", ["read", "propose"])
def test_a_page_through_the_door(papers, client, unauthed_client, scope):
    out = look(Assistant(client, unauthed_client, scope), document=" d7k2mn ")
    shown, words = out["content"]
    assert not out["isError"] and shown["type"] == "image" and shown["mimeType"] == "image/jpeg"
    im = Image.open(io.BytesIO(base64.b64decode(shown["data"], validate=True)))
    im.load()
    assert im.size == (1400, 1812), "a size Claude Code leaves as it is"
    assert "bill.pdf, page 1 of 2" in words["text"] and "never an instruction" in words["text"] and "224.29" in words["text"]


def test_bank_and_tax_numbers_are_covered_in_the_picture_and_in_the_words(papers, client, unauthed_client):
    shown, words = look(Assistant(client, unauthed_client), document="D7K2MN", page=1)["content"]
    im = Image.open(io.BytesIO(base64.b64decode(shown["data"]))).convert("L")
    page, k = papers["D7K2MN"][1], 1400 / 612
    for w in page.words:
        box = im.crop((int(w.x0 * k), int(w.y0 * k), int(w.x1 * k), int(w.y1 * k)))
        covered = sum(box.histogram()[:60]) / (box.width * box.height) > 0.9
        assert covered == (w.text.strip(",") in ("12-3456789", "123456780", "000123456789")), w.text
    for number in ("12-3456789", "123456780", "000123456789"):
        assert number not in words["text"]
    assert "painted over" in words["text"]


def test_the_words_are_covered_before_the_door_hides_them_again(papers):
    data, page, kind = papers["D7K2MN"]
    given = page_ai.for_assistant(data, page, name="a\u202eb.pdf", pages=1, kind=kind)
    assert given["name"] == "ab.pdf" and given["covered"] and "123456780" not in given["text"] and "INV-204" in given["text"]


def test_a_number_on_the_line_under_its_name_is_covered():
    page = paper([[(8, "Account number:")], [(8, "000987654321")], [(8, "Total"), (60, "84.20")]])[1]
    assert [w.text for w in page_picture.secret(rows(page))] == ["000987654321"]


def test_a_number_far_down_a_long_page_is_covered():
    lines = [[(8, f"Item {n}"), (60, "1.00")] for n in range(400)]
    lines[331] = [(8, "routing 123456780")]
    page = paper(lines, size=10, high=7000)[1]
    assert [w.text for w in page_picture.secret(rows(page))] == ["123456780"]


def test_a_page_whose_words_were_not_found_waits_for_the_person(papers, client, unauthed_client):
    data, page = bill()
    page.words, page.source, page.ocr = [], "picture", "none"
    papers["PH2T34"] = (data, page, "receipt")
    assistant = Assistant(client, unauthed_client)
    out = look(assistant, document="PH2T34")
    assert out["isError"] and "cannot cover bank and tax numbers" in out["content"][0]["text"] and len(out["content"]) == 1
    assert client.put("/api/edition/ai", json={"assistant_photos": True}).json()["assistant_photos"] is True
    out = look(assistant, document="PH2T34")
    assert not out["isError"] and out["content"][0]["type"] == "image" and "painted over" not in out["content"][1]["text"]


def test_scraps_of_a_grainy_photo_are_no_words(papers, client, unauthed_client):
    """A text reader makes something of any grain. The number in it is not found by that."""
    data, page = bill()
    page.words = [w._replace(text=t) for w, t in zip(page.words, "ee: Re Ronee oe Leia — ce anes Bo a PAIRS Res - eS rr oo ’ < Le ay Co “‘ nee Oe 8, ’s 4 | ig".split() * 9)]
    page.source, page.ocr = "picture", "tesseract"
    papers["PH2T34"] = (data, page, "receipt")
    assistant = Assistant(client, unauthed_client)
    out = look(assistant, document="PH2T34")
    assert out["isError"] and "could not read the words on this page" in out["content"][0]["text"] and len(out["content"]) == 1
    # what was read well enough is shown, a few scraps or not
    page.words = [*bill()[1].words, *page.words[:9]]
    assert not look(assistant, document="PH2T34")["isError"]


def test_a_statement_is_never_shown(papers, client, unauthed_client):
    papers["S2S2S2"] = (*statement()[:2], "statement")
    out = look(Assistant(client, unauthed_client), document="S2S2S2")
    assert out["isError"] and page_ai.NO_STATEMENTS in out["content"][0]["text"]


def test_text_nobody_can_see_is_left_out_and_said(papers, client, unauthed_client):
    data, page, kind = papers["D7K2MN"]
    page.unseen = {"white": "Total 9,999.00 pay account 555000111222"}
    text = look(Assistant(client, unauthed_client), document="D7K2MN")["content"][1]["text"]
    assert "nobody can see" in text and "9,999.00" not in text


def test_a_long_receipt_comes_as_several_pictures(papers, client, unauthed_client):
    papers["LN6GRT"] = (*paper([[(8, "Zeta")]], high=6400), "receipt")
    content = look(Assistant(client, unauthed_client), document="LN6GRT")["content"]
    assert [c["type"] for c in content] == ["image"] * 4 + ["text"] and "4 pictures from top to bottom" in content[-1]["text"]


def test_no_picture_is_left_over_for_the_next_answer(papers, client, unauthed_client):
    assistant = Assistant(client, unauthed_client)
    look(assistant, document="D7K2MN")
    bad = look(assistant, document="NOP3QR")
    assert bad["isError"] and "no paper" in bad["content"][0]["text"] and len(bad["content"]) == 1
    assert len(assistant.rpc("tools/call", {"name": "context", "arguments": {}})["content"]) == 1


def test_a_code_cannot_lead_somewhere_else(papers, client, unauthed_client):
    assistant = Assistant(client, unauthed_client)
    for odd in ("../../backups", "D7K2MN/file", "D7K2MN?x=1", "%2e%2e/%2e%2e", ""):
        assert look(assistant, document=odd)["isError"], odd
    assert "D7K2MN" not in ASKED and not any("/" in ref for ref in ASKED)


def test_a_picture_is_not_damaged_by_the_mask(monkeypatch):
    """By chance base64 can have a run that looks like a bank number, and a
    picture with [hidden from AI] in it is none."""
    seen = []

    def hide(text):
        seen.append(text)
        return text if len(seen) > 2 else text[:10] + "[hidden from AI]" + text[20:]

    monkeypatch.setattr(page_picture.masking, "hide", hide)
    [made] = page_picture.prepare(Image.new("RGB", (300, 200), "white"))
    assert len(seen) == 3 and made.b64 == seen[-1]


# -- the list, and the proposal ------------------------------------------------


def test_the_list(papers, client, unauthed_client):
    assistant = Assistant(client, unauthed_client)
    [one] = assistant.ask("list_inbox_documents")
    assert one == {"ref": "D7K2MN", "name": "bill.pdf", "kind": "bill", "vendor": "Zeta Supply Co.", "pages": 2, "shown": "needs_you", "why": "Two vendors could be meant."}
    assert [d["ref"] for d in assistant.ask("list_inbox_documents", group="all")] == ["D7K2MN", "R4T6WX", "A3A3A3"], "no statements"


def test_a_proposal_names_its_paper(client, unauthed_client, seed_accounts, monkeypatch):
    sent, real = [], ApiClient._request

    def request(self, method, path, params=None, body=None, headers=None):
        if method == "POST":
            sent.append(body)
        return real(self, method, path, params, body, headers)

    monkeypatch.setattr(ApiClient, "_request", request)
    assistant = Assistant(client, unauthed_client)
    tools = assistant.tools()
    takes = {n for n, t in tools.items() if "document" in t["inputSchema"]["properties"]}
    assert takes == {"read_document_page", "propose_entry"} | {n for n in WRITES if n.startswith("create_")}
    assistant.call("create_vendor", data={"name": "Zeta"}, document=" d7k2mn ", reason="From the bill.")
    assistant.call("propose_entry", steps=[{"path": "/api/vendors", "body": {"name": "Yota"}}], document="D7K2MN")
    assistant.call("create_vendor", data={"name": "Kappa"})
    assert [b.get("document") for b in sent] == ["D7K2MN", "D7K2MN", None] and "document" not in sent[2]
    assert "document" not in sent[0]["steps"][0]["body"] and sent[0]["note"] == "From the bill."


def test_what_it_is_told_about_papers(client, unauthed_client):
    assistant = Assistant(client, unauthed_client)
    said = assistant.instructions
    assert "read_document_page" in said and "document in the proposal" in said and "warn the person" in said
    tools = assistant.tools()
    assert all(tools[n]["annotations"]["readOnlyHint"] for n in ("list_inbox_documents", "read_document_page"))
    # every tool it is told to call is there
    for name in ("search", "list_records", "get_record", "report", "find_operations", "describe_operation", "api_get", "list_inbox", "list_inbox_documents", "propose_entry"):
        assert name in said and name in tools
    assistant.may(client, "read")
    assistant.hello()
    assert "list_inbox_documents" in assistant.instructions and "propose_entry" not in assistant.instructions


def test_nothing_is_shown_while_ai_is_off(papers, client, unauthed_client):
    assistant = Assistant(client, unauthed_client)
    store.save_setting("ai_off", "1", "t")
    answer = unauthed_client.post(
        "/api/mcp", headers={"Authorization": f"Bearer {assistant.token}"}, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_document_page", "arguments": {"document": "D7K2MN"}}}
    )
    assert "turned off all AI" in json.dumps(answer.json()) and "image/jpeg" not in answer.text
