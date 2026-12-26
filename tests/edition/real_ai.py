"""A real AI on this computer against the sample company. Not part of the test
run (it needs Ollama and minutes): the "PraxeumBooks with a real local AI"
workflow runs it.

    REAL_AI_MODEL=qwen3:4b python -m pytest -s -q tests/edition/real_ai.py

It fails only when the app does something wrong: an error, a changed book, a
figure that is in no look-up and not marked. How good the model is, it prints."""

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
    after = everything()
    for counted in (before, after):
        counted.pop("edition_ai_spend")  # how much the AI was used, which is no book
    assert after == before, "a question changed the books"
    print(f"\n{right} of {sum(f is not None for _, f in QUESTIONS)} figures right")


def test_insights_and_an_analysis(ready):
    for path in (f"/api/analytics/ai-insights?start_date={THIS}-01-01&end_date={THIS}-12-31", f"/api/analytics/ai-actions/pl_analysis?start_date={THIS}-01-01&end_date={THIS}-12-31"):
        began = time.monotonic()
        answer = ready.post(path, json={})
        print(f"\n{path} ({time.monotonic() - began:.0f} s) {answer.status_code}\n", answer.text[:1800])
        assert answer.status_code in (200, 502)
