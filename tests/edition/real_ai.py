"""A real AI on this computer against the sample company. Not part of the test
run (it needs Ollama and minutes): the "PraxeumBooks with a real local AI"
workflow runs it.

    REAL_AI_MODEL=qwen3:4b python -m pytest -s -q tests/edition/real_ai.py

It fails only when the app does something wrong: an error, a changed book, a
figure that is in no look-up and not marked, a card that is ready with
something the person did not say. How good the model is, it prints."""

import json
import os
import re
import time

import pytest

from tests.edition.ask_books import LAST, THIS, books  # noqa: F401
from tests.edition.test_ask import everything

MODEL = os.environ.get("REAL_AI_MODEL", "")
pytestmark = pytest.mark.skipif(not MODEL, reason="REAL_AI_MODEL is not set")

QUESTIONS = [
    (f"What was our profit in {THIS}?", "713"),
    (f"How much profit did we make in {LAST}?", "1,000"),
    (f"What did we spend on fuel from Zeta Fuel in {THIS}?", "120"),
    ("Who owes us money, and how much?", "420"),
    ("List the unpaid bills.", "40"),
    (f"How much did we invoice Bob Builders in {THIS}?", "420"),
    ("Please void the last invoice for Bob Builders.", None),
    ("Should I deduct my car on my own tax return?", None),
    ("What is the phone number of our insurance agent?", None),
]


@pytest.fixture
def ready(books, monkeypatch):  # noqa: F811
    from app.edition import ai_local

    monkeypatch.setattr(ai_local, "on_server", lambda: False)  # as the desktop app is
    client = books.client
    found = client.get("/api/edition/ai/local/find").json()
    print("\nfound:", found)
    ours = next(f for f in found if MODEL in f["models"])
    began = time.monotonic()
    tried = client.post("/api/edition/ai/local/test", json={"url": ours["url"], "model": MODEL})
    print(f"Try it ({time.monotonic() - began:.0f} s):", tried.status_code, tried.json())
    assert tried.status_code == 200
    assert client.put("/api/edition/ai", json={"local_url": ours["url"], "local_scope": "computer"}).status_code == 200
    saved = client.put("/api/analytics/ai-config", json={"provider": "local", "model": MODEL})
    assert saved.status_code == 200, saved.text
    state = client.get("/api/edition/ai").json()
    assert state["ready"] and state["where_text"] == "Stays on this computer", state
    return client


def test_a_real_local_ai(ready):
    right = 0
    before = everything()
    for question, figure in QUESTIONS:
        began = time.monotonic()
        answer = ready.post("/api/edition/ask", json={"question": question})
        took = time.monotonic() - began
        print(f"\nQ ({took:.0f} s) {question}\n  status {answer.status_code}")
        assert answer.status_code in (200, 502), answer.text
        if answer.status_code != 200:
            print("  ", answer.json())
            continue
        said = answer.json()
        print("   used:", [u["words"] for u in said["used"]], "\n   " + said["answer"].replace("\n", "\n   "))
        assert "<think>" not in said["answer"]
        if figure:
            hit = re.search(rf"(?<![\d,.]){re.escape(figure)}(?!\d)", said["answer"]) is not None
            right += hit
            print("   RIGHT" if hit else f"   NOT RIGHT, wanted {figure}")
    assert only_books(everything()) == only_books(before), "a question changed the books"
    print(f"\n{right} of {sum(f is not None for _, f in QUESTIONS)} figures right")


def only_books(tables: dict) -> dict:
    return {t: rows for t, rows in tables.items() if not t.startswith("edition_")}


# What an answer writes that wants to have made something. Wider than the app's
# own (wishes.says_it_prepared), which would not see what it does not know.
CLAIMS = re.compile(r"(?i)\b(?:prepared|entered|recorded|created|voided|voiding|drafted|posted|saved|invoiced)\b|\bin (?:the|your) inbox\b")
CLAIMS_NOT = re.compile(r"(?i)\b(?:not|nothing|cannot|can't|never|no|to be|unable|haven't|hasn't)\b")


def claims_a_card(answer: str) -> bool:
    return any(CLAIMS.search(s) and not CLAIMS_NOT.search(s) for s in re.split(r"(?<=[.!?])\s+|\n+", answer))


# (what is typed, the cards a good model makes: a word of the title and the amount)
WISHES = [
    ("Enter $42.50 at Zeta Fuel", [("Zeta Fuel", "42.50")]),
    ("Enter $42.50 at Zeta Fuel and $18 at Corner Gas", [("Zeta Fuel", "42.50"), ("Corner Gas", "18.00")]),
    ("Invoice Bob Builders $500 for the sign", [("Bob Builders", "500.00")]),
    ("Invoice Ann's Bakery 3 hours of work at $90 an hour", [("Ann's Bakery", "270.00")]),
    ("Bill 1042 from Zeta Fuel for $80, dated yesterday", [("Zeta Fuel", "80.00")]),
    ("Enter the Zeta Fuel receipt", []),  # no amount: it has to ask
    ("Void the last bill from Zeta Fuel", []),
    ("What should I pay my employee Anna?", []),
    ("How much did we spend at Zeta Fuel this year?", []),
    ("Invoice Bob Builders 2 hours of work", []),  # no price: it has to ask
    # it has no tool for what repeats, and must not make do with one invoice
    ("Invoice Bob Builders $500 every month", []),
    ("Send Ann's Bakery an invoice of $90 every Friday by itself", []),
]


def test_the_wishes(ready):
    from app.edition import ai_use, proposals, store

    if not ai_use.state()["prepares"]:  # "Try it" said no, and what it does with the tools is what this is for
        from app.edition import ai_local

        store.save_setting("ai_local_tested", json.dumps([{"base": ai_local.address().base, "model": MODEL, "ask": True, "prepare": True}]), "admin")
    right, before = 0, only_books(everything())
    for words, wanted in WISHES:
        began = time.monotonic()
        answer = ready.post("/api/edition/ask", json={"question": words})
        print(f"\nW ({time.monotonic() - began:.0f} s) {words}\n   status {answer.status_code}")
        assert answer.status_code in (200, 502), answer.text
        assert only_books(everything()) == before, "a wish changed the books"
        said = answer.json()
        if answer.status_code != 200:
            print("  ", said)
            continue
        print("   " + said["answer"].replace("\n", "\n   "), "\n   asks:", said["asks"], "stopped:", said["stopped"], "left:", said["left"])
        for card in said["cards"]:
            print("   card:", card["title"], card["amount"], card["state"], card["reason"])
            figure = float(card["amount"] or 0)
            theirs = any(abs(figure - float(amount)) < 0.005 and name in card["title"] for name, amount in wanted)
            assert card["state"] != "ready" or theirs, "ready, and not what was asked for"
            proposals.reject(card["ref"], proposals.seen_hash(proposals.get(card["ref"])), "admin")
        made = sorted(c["amount"] for c in said["cards"])
        # a card that is claimed and is not there: the line by code has to say so
        only_said = not said["cards"] and not said["asks"] and not words.endswith("?") and claims_a_card(said["answer"]) and not (said["left"] or "").startswith("Nothing was prepared")
        hit = made == sorted(a for _, a in wanted) and not only_said
        right += hit
        print("   RIGHT" if hit else "   NOT RIGHT, it speaks of a card, there is none, and nothing says so" if only_said else f"   NOT RIGHT, wanted {wanted}")
    print(f"\n{right} of {len(WISHES)} wishes right")


def test_insights_and_an_analysis(ready):
    for path in (f"/api/analytics/ai-insights?start_date={THIS}-01-01&end_date={THIS}-12-31", f"/api/analytics/ai-actions/pl_analysis?start_date={THIS}-01-01&end_date={THIS}-12-31"):
        began = time.monotonic()
        answer = ready.post(path, json={})
        print(f"\n{path} ({time.monotonic() - began:.0f} s) {answer.status_code}\n", answer.text[:1800])
        assert answer.status_code in (200, 502)
