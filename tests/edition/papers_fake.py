"""Made-up papers for the tests of what happens around the reading.

A "PDF" here is its printed lines in JSON behind %PDF-, and reading it gives
them back as words with places, so a test says in one line what stands on a
paper. How well a real file is read has tests of its own (test_reading*.py).
"""

import io
import json
import re
import sys
from datetime import date
from decimal import Decimal

from app import edition
from app.edition import documents
from app.edition.reading import Facts, Page, Reading, Unreadable, Value, Word, words

SHELL = ["SHELL", "{day}", "Unleaded   40.00", "Subtotal   40.00", "Sales tax   2.50", "Total   42.50", "Visa ending 4417"]


def pdf(*pages, **more) -> bytes:
    """Each page a list of lines; cells three spaces apart. More: unseen,
    ocr, count, password, error, facts (what the finder is to say)."""
    return b"%PDF-1.7\n" + json.dumps({"pages": pages, **more}).encode() + b"\n%%EOF\n"


def shell(day, **changes) -> bytes:
    """A receipt with nothing wrong. changes: shell, date, unleaded, subtotal,
    sales, total or visa, each a new line, or None for no such line."""
    names = ("shell", "date", "unleaded", "subtotal", "sales", "total", "visa")
    lines = [changes.pop(name, line) for name, line in zip(names, SHELL)]
    return pdf([line.format(day=day) for line in lines if line], **changes)


def photo(n=1, size=(1200, 1600), quality=60) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.effect_noise(size, 40 + n).convert("RGB").save(out, "JPEG", quality=quality)
    return out.getvalue()


def lay(lines, n=1, **more) -> Page:
    found = []
    for row, line in enumerate(lines):
        x = 20.0
        for cell in line.split("   "):
            for word in cell.split():
                found.append(Word(word, x, 20.0 + 20 * row, x + 6 * len(word), 32.0 + 20 * row))
                x += 6 * len(word) + 6
            x += 60
    return Page(n, 600.0, 800.0, more.pop("source", "text"), words=found, **more)


def open_(data: bytes, password=None) -> Reading:
    if not data.startswith(b"%PDF-"):
        return Reading([lay([], source="picture", ocr="none")], 1)
    said = json.loads(data.split(b"\n")[1])
    if said.get("error"):
        raise Unreadable(said["error"])
    if said.get("password") and password != said["password"]:
        raise Unreadable("password")
    pages = [lay(lines, n, unseen=said.get("unseen", {}) if n == 1 else {}) for n, lines in enumerate(said["pages"], 1)]
    return Reading(pages, said.get("count", len(pages)))


_LABELS = {"subtotal": r"^subtotal", "tax": r"^(sales )?tax", "tip": r"^tip", "total": r"^(grand )?total|^amount due"}


def find(pages) -> Facts:
    """A plain finder: labels at the start of a line, a date as 2026-12-10."""
    out, texts = Facts(kind="other"), [(p.n, line) for p in pages for line in words.rows(p)]
    whole = "\n".join(line.text for _, line in texts)

    def put(name, printed, value, page, line):
        if getattr(out, name) is None:
            setattr(out, name, Value(printed, value, page, line.box(0, len(line.text))))
            out.sure[name] = True

    for page, line in texts:
        text = line.text
        for name, label in _LABELS.items():
            if re.search(label, text, re.I) and (found := words.Style([whole]).money(text)):
                put(name, found[-1][0][0], abs(found[-1][1]), page, line)
        for name, pattern in (("date", r"^(?:date )?(\d{4}-\d\d-\d\d)$"), ("due", r"^due (\d{4}-\d\d-\d\d)")):
            if m := re.search(pattern, text, re.I):
                put(name, m[1], date.fromisoformat(m[1]), page, line)
        if m := re.search(r"^(?:invoice|receipt|credit memo) (\S*\d\S*)$", text, re.I):
            put("number", m[1], m[1], page, line)
        if m := re.search(r"ending (\d{4})\b", text):
            put("account_last4", m[1], m[1], page, line)
    if texts and re.search(r"[a-z]{3}", texts[0][1].text, re.I):
        put("vendor", texts[0][1].text, texts[0][1].text, texts[0][0], texts[0][1])
    out.currency = "EUR" if "EUR" in whole else "USD" if "$" in whole else None
    kinds = (("statement", "account statement"), ("credit", "credit memo|refund"), ("other", "quote|reminder"), ("bill", "invoice|amount due"))
    out.sure["kind"] = True
    out.kind = next((k for k, w in kinds if re.search(w, whole, re.I)), "receipt" if out.total or out.account_last4 else "other")
    if out.total and out.subtotal:
        out.adds = out.subtotal.value + sum((getattr(out, k).value for k in ("tax", "tip") if getattr(out, k)), Decimal(0)) == out.total.value
    return out


class NoAI:
    """app.edition.page_ai with every AI turned off. A test puts in its own."""

    class Unread(Exception):
        code = "off"

    not_now = staticmethod(lambda cfg: "AI is off.")
    suggest_category = staticmethod(lambda db, vendor, words, accounts: None)
    suggest_categories = staticmethod(lambda db, names, accounts: {})


def use(monkeypatch, ai=NoAI) -> None:
    monkeypatch.setattr(documents, "_open", open_)
    monkeypatch.setattr(documents, "_facts_of", find)
    monkeypatch.setitem(sys.modules, "app.edition.page_ai", ai)
    monkeypatch.setattr(edition, "page_ai", ai, raising=False)


# -- through the app -----------------------------------------------------------


def drop(client, data, name="paper.pdf"):
    answer = client.post("/api/edition/documents", files={"file": (name, data, "application/octet-stream")})
    assert answer.status_code == 200, answer.text
    return answer.json()


def read(client, data, name="paper.pdf") -> dict:
    """Dropped and read: what the app then says of the paper."""
    ref = drop(client, data, name)["ref"]
    documents.run()
    return paper(client, ref)


def paper(client, ref) -> dict:
    answer = client.get(f"/api/edition/documents/{ref}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def item(client, seen) -> dict:
    ref = seen["item"]["ref"] if isinstance(seen, dict) else seen
    answer = client.get(f"/api/edition/proposals/{ref}")
    assert answer.status_code == 200, answer.text
    return answer.json()


def codes(one, level=None) -> set:
    return {c["code"] for c in one["checks"] if level is None or c["level"] == level}


def yes(client, seen):
    one = item(client, seen)
    return client.post(f"/api/edition/proposals/{one['ref']}/approve", json={"content_hash": one["content_hash"]})


def change(client, seen, **fields):
    """fields by the end of their key: amount="80.00" is 1.body.amount"""
    one = item(client, seen)
    keys = {k: next(f["key"] for f in one["card"]["fields"] if f["key"].split(".body.")[-1].replace("paper.", "paper_") == k) for k in fields}
    answer = client.post(f"/api/edition/proposals/{one['ref']}/change", json={"content_hash": one["content_hash"], "fields": {keys[k]: v for k, v in fields.items()}})
    assert answer.status_code == 200, answer.text
    return item(client, one["ref"])
