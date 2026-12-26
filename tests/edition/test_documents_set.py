"""The made-up set of papers (tests/edition/papers) the whole way: from the
pages as read to the card. No wrong amount may ever be on a card that is Ready,
and the numbers of right ones only go up.

The photos' words are the ones Tesseract saw (papers/seen.json), so this runs
without a text reader. The PDFs are made here and read by the real reader.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.edition import checks, documents, paper
from app.edition.reading import Page, Reading, fields, worker
from app.models.accounts import Account
from app.models.banking import BankAccount
from app.models.contacts import Vendor
from app.models.transactions import Transaction, TransactionLine
from app.services.name_case import normalize_name
from app.services.settings_service import set_setting
from tests.edition import papers_fake as fake
from tests.edition.papers import make, ordinary
from tests.edition.papers_fake import drop, item
from tests.edition.papers_fake import paper as seen_paper
from tests.edition.test_cards import books  # noqa: F401

SEEN = Path(__file__).parent / "papers" / "seen.json"
FIND = fields.find


class Then(date):
    """The set is of 2026, whenever this runs."""

    @classmethod
    def today(cls):
        return cls(2026, 12, 26)


@pytest.fixture
def office(client, books, db_session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(checks, "date", Then)
    fake.use(monkeypatch)
    monkeypatch.setattr(documents, "_facts_of", lambda pages: FIND(pages, "Moss Lane Studio LLC"))
    set_setting(db_session, "company_name", "Moss Lane Studio LLC")
    db_session.add(BankAccount(name="Checking", account_id=books["1000"], last_four="0000"))
    db_session.commit()
    client.books, client.db = books, db_session
    return client


def known_vendor(office, name):
    """A vendor of ours with one entry a year ago, as after a while of use."""
    db, name = office.db, normalize_name(name)
    if db.query(Vendor).filter(Vendor.name == name).first():
        return
    v = Vendor(name=name, default_expense_account_id=office.books["6400"])
    db.add(v)
    db.flush()
    db.add(Transaction(date=date(2025, 12, 30), description=f"Expense: {name}", source_type="expense", source_id=v.id, vendor_id=v.id, lines=[
        TransactionLine(account_id=db.get(Account, office.books["6400"]).id, debit=Decimal("1.01")), TransactionLine(account_id=office.books["1000"], credit=Decimal("1.01")),
    ]))  # fmt: skip
    db.commit()


def through(office, papers, monkeypatch) -> dict:
    """{id: (what became of it, its amount, why)} of [(answer, bytes)]"""
    out = {}
    for answer, data in papers:
        for one in answer["documents"]:
            if one.get("vendor"):
                known_vendor(office, one["vendor"])
        ref = drop(office, data, answer["file"])["ref"]
        documents.run()
        seen = seen_paper(office, ref)
        if seen["item"] is None:
            out[answer["id"]] = (seen["shown"], None, seen["why"])
            continue
        card = item(office, seen)
        looks = [c["text"] for c in card["checks"] if c["level"] != "ok"]
        out[answer["id"]] = (card["state"], card["steps"][-1]["body"], looks)
        office.post(f"/api/edition/proposals/{card['ref']}/reject", json={"content_hash": card["content_hash"]})
    return out


def totals(answer) -> set:
    return {abs(Decimal(str(d["total"]))) for d in answer["documents"] if d.get("total") is not None}


def counted(papers, out, capsys=None) -> dict:
    """right: Ready with the paper's total. asked: a person looks. wrong: Ready with anything else."""
    found = {"right": [], "asked": [], "wrong": []}
    for answer, _ in papers:
        state, body, why = out[answer["id"]]
        if state != "ready":
            found["asked"].append((answer["id"], why))
            continue
        line = body if "amount" in body else body["lines"][0]
        amount = Decimal(str(line.get("amount") or line.get("rate")))
        doc = answer["documents"][0]
        same = totals(answer) == {amount} and doc["kind"] in paper.KINDS and body["date"] == doc["date"]
        found["right" if same else "wrong"].append((answer["id"], amount))
    return found


def _photos():
    said = json.loads(SEEN.read_text(encoding="utf-8"))
    return [(s["answer"], json.dumps(s["pages"])) for s in said.values() if s.get("pages") and s["answer"]["set"] == "receipts"]


def test_the_photos(office, monkeypatch):
    papers = [(answer, b"%PDF-1.7\n" + pages.encode() + b"\n%%EOF") for answer, pages in _photos()]

    def open_(data, password=None):
        pages = [Page.of(p) for p in json.loads(data[9:-6])]
        return Reading(pages, len(pages))

    monkeypatch.setattr(documents, "_open", open_)
    found = counted(papers, through(office, papers, monkeypatch))
    assert found["wrong"] == []
    assert len(found["right"]) >= 20, found["asked"]


def test_the_pdfs(office, monkeypatch, tmp_path):
    answers = [a for a in make.make(tmp_path, photos=False) if a["set"] == "receipts" and a["file"].endswith(".pdf")]
    papers = [(a, (tmp_path / a["file"]).read_bytes()) for a in answers]
    assert len(papers) > 20
    monkeypatch.setattr(documents, "_open", lambda data, password=None: worker.read(data, password=password or "letmein"))
    monkeypatch.setattr("app.edition.reading.ocr.recognize", lambda png, engine=None: ("none", []))
    found = counted(papers, through(office, papers, monkeypatch))
    assert found["wrong"] == []
    assert len(found["right"]) >= 18, found["asked"]


def test_ordinary_papers_with_their_fine_print(office, monkeypatch):
    """Of vendors that are known. What asks here for a word at the foot costs a person a look each time."""
    monkeypatch.setattr(documents, "_facts_of", lambda pages: FIND(pages, "Bee Co"))
    ready, wrong, turned = [], [], []
    for name, p in ordinary.P.items():
        known_vendor(office, p["vendor"])
        one = item(office, fake.read(office, fake.pdf([x.replace("4417", "0000") for x in p["lines"]], note=name)))
        turned += [name] * any(c["code"] == "turned" for c in one["checks"])
        if one["state"] == "ready":
            ready.append(name)
            wrong += [name] * ((one["kind"], one["amount"]) != (p["kind"], f"{p['total']:.2f}"))
        office.post(f"/api/edition/proposals/{one['ref']}/reject", json={"content_hash": one["content_hash"]})
    assert wrong == [] and len(ready) >= 147, sorted(set(ordinary.P) - set(ready))
    assert len(turned) <= len(ordinary.P) // 20, turned
