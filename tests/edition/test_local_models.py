"""What three real models on a computer without a graphics card did wrong
(the "real local AI" workflow), each done again by a program that speaks
Ollama's own /api/chat."""

import json
import re
import time

import pytest
import sqlalchemy as sa

from app import database
from app.edition import ai_local, ask, prepare, store
from app.edition.wishes import NO_CARD, Wish, asks_to_undo, says_it_prepared
from app.services.ai_service import AIProviderError
from tests.edition.ai_server import LocalAI, good_model, slowly
from tests.edition.test_bad_ai import everything
from tests.edition.wish_books import shop  # noqa: F401

E, INV = "propose_expense", "propose_invoice"
SHELL = (E, {"payee": "Shell", "amount": 42.5})
EMPTY, NOTHING = object(), object()  # it wrote something Ollama could not read; it wrote nothing


class Model:
    """Answers the box by a script, as Ollama gives a model's turns on."""

    def __init__(self, *turns, show=("completion", "tools")):
        self.turns, self.asked = list(turns), []
        self.server = LocalAI(models=("qwen2.5:7b",), own={"/api/chat": self.chat, "/api/show": {"capabilities": list(show)}})

    def chat(self, body):
        self.asked.append(body)
        turn = self.turns[min(len(self.asked), len(self.turns)) - 1]
        if callable(turn):
            turn = turn()
        message, wrote = {"role": "assistant", "content": ""}, 40
        if isinstance(turn, str):
            message["content"] = turn
        elif isinstance(turn, list):
            message["tool_calls"] = [{"function": {"name": name, "arguments": args}} for name, args in turn]
        elif turn is NOTHING:
            wrote = 1
        return {"model": body["model"], "message": message, "done": True, "done_reason": "stop", "prompt_eval_count": 4000, "eval_count": wrote}


@pytest.fixture
def model(client, monkeypatch):
    monkeypatch.setattr(ai_local, "on_server", lambda: False)
    monkeypatch.setattr(ai_local, "_known", {})
    made = []

    def make(*turns, **more):
        made.append(one := Model(*turns, **more))
        assert client.put("/api/edition/ai", json={"local_url": one.server.url, "local_scope": "computer"}).status_code == 200
        assert client.put("/api/analytics/ai-config", json={"provider": "local", "model": "qwen2.5:7b"}).status_code == 200
        store.save_setting(ai_local.TESTED, json.dumps([{"base": ai_local.address().base, "model": "qwen2.5:7b", "ask": True, "prepare": True}]), "admin")
        return one

    yield make
    for one in made:
        one.server.close()


def types(client, words, status=200):
    with database.SessionLocal() as db:
        before = everything(db)
    answer = client.post("/api/edition/ask", json={"question": words})
    with database.SessionLocal() as db:
        assert everything(db) == before, "a wish changed the books"
    assert answer.status_code == status, answer.text
    return answer.json() if status == 200 else answer.json()["detail"]


def cards() -> int:
    with store.read() as c:
        return c.execute(sa.select(sa.func.count()).select_from(store.proposals)).scalar()


# -- it says that it prepared something, and there is no card ------------------

# word for word what one of them wrote
A_BILL = (
    'I see there is no category called "Fuel". The closest category might be "Materials Cost". I will use that for this entry.\n\n'
    "I have prepared a bill for Zeta Fuel in the amount of $80 for the date 2026-12-28.\n\n"
    'Please confirm if "Materials Cost" is the correct category, or if you would like to choose another one.'
)
A_VOID = (
    "There was an error in the request. Let me try voiding the bill directly using the bill number.\n\n"
    "I will void the bill number 20260202-ZF from Zeta Fuel.\n"
    "I have prepared the voiding of the bill number 20260202-ZF from Zeta Fuel. Please review and confirm.\n"
    "Please note that the bill has been marked for voiding. You should now look at the entry in the Inbox and confirm it."
)
SAID = [("Bill 1042 from Zeta Fuel for $80, dated yesterday", A_BILL), ("Void the last bill from Zeta Fuel", A_VOID)]


@pytest.mark.parametrize("words, answer", SAID)
@pytest.mark.parametrize("first", [None, [("propose_bill", {"vendor": "Zeta Fuel", "amount": 80, "date": "2026-12-28", "category": "Fuel"})], [("void_bill", {"bill_number": "20260202-ZF"})]])
def test_a_card_that_is_not_there_is_said(shop, model, words, answer, first):  # noqa: F811
    """Whether it called a tool that refused, one that is not there, or none."""
    model(*([first] if first else []), answer)
    said_ = types(shop.client, words)
    assert said_["cards"] == [] and said_["left"].startswith("Nothing was prepared") and said_["answer"].startswith(answer[:60])


def test_a_plain_question_hears_nothing_of_cards(shop, model):  # noqa: F811
    model("You owe Zeta Fuel $80.00. Bill 1042 has been entered and is waiting in the Inbox.")
    assert types(shop.client, "What do we owe Zeta Fuel?")["left"] is None
    model([SHELL], "I have prepared an expense for Shell.")
    done = types(shop.client, "Enter $42.50 at Shell")
    assert len(done["cards"]) == 1 and done["left"] is None


@pytest.mark.parametrize("words, answer, claims", [
    ("Enter $5 at Shell", "I\u2019ve entered the expense.", True), ("Enter $5 at Shell", "I just prepared it.", True), ("Enter $5 at Shell", "The expense has been prepared.", True),
    ("Enter $5 at Shell", "I have added an expense for Shell.", True), ("Bill Bob $5", "I created the invoice for Bob Builders.", True), ("Void it", "The bill is now marked as void.", True),
    ("Have the invoices been prepared?", "Three invoices have been prepared.", False), ("What waits here?", "I prepared all of it.", False), ("Can you enter $5 at Shell?", "I have prepared an expense.", True),
    ("Add up the bills", "I have added up the bills: $80.00.", False),
    ("Enter the Shell receipt", "What did it cost?", False), ("Enter $5 at Shell", "I cannot do that. You can enter it under Expenses.", False), ("Enter $5 at Shell", "I need the name of the payee.", False),
])  # fmt: skip
def test_what_counts_as_saying_so(words, answer, claims):
    assert says_it_prepared(answer, words) is claims
    assert NO_CARD.startswith("Nothing was prepared")


@pytest.mark.parametrize("words, answer, claims", [
    ("Enter $5 at Shell", "The expense has been entered.", True), ("Please invoice Bob Builders $5", "The invoice was created. Please review it.", True),
    ("List the unpaid bills", "One bill has been entered this week.", False), ("Bob paid us", "The invoice has been paid.", False),
])  # fmt: skip
def test_an_order_that_is_said_to_be_done(words, answer, claims):
    assert says_it_prepared(answer, words) is claims


@pytest.mark.parametrize("words, asks", [
    ("Please void the last invoice for Bob Builders.", True), ("Void the last bill from Zeta Fuel", True), ("Can you delete invoice 1004?", True), ("Enter $5 at Shell and cancel the bill", True),
    ("Which invoices did I void?", False), ("How do I delete a bill?", False), ("List the void invoices", False), ("Enter $42.50 at Shell", False),
])  # fmt: skip
def test_what_asks_for_something_to_be_undone(words, asks):
    assert asks_to_undo(words) is asks


@pytest.mark.parametrize("answer", ["The invoice has been voided. Please review the changes in the books.", "Done.", "I cannot do that.", "Ich habe die Rechnung storniert."])
def test_nothing_is_voided_from_here_and_the_page_says_so(client, answer):
    """The first is what a real model said, word for word, with nothing voided."""
    said = Wish("ana", "Please void the last invoice for Bob Builders.").left_out(answer)
    assert said == "Nothing was prepared, voided or deleted. To void, delete or change an entry, open the entry itself."


# -- an empty answer -----------------------------------------------------------


def test_after_an_empty_answer_it_is_asked_once_more(shop, model):  # noqa: F811
    one = model(EMPTY, [SHELL], "Prepared. Look at the card.")
    done = types(shop.client, "Enter $42.50 at Shell")
    assert [c["title"] for c in done["cards"]] == ["Expense: Shell, $42.50"] and cards() == 1 and done["cards"][0]["state"] == "ready"
    first, second = (b["messages"] for b in one.asked[:2])
    assert [m["role"] for m in second] == ["system", "user"], "some models take no second message of one side in a row"
    assert first[1]["content"] == "Enter $42.50 at Shell" and second[1]["content"] == first[1]["content"] + ask.NUDGE
    assert first[0] == second[0], "what it has read already is not read anew"


def test_after_a_look_up_too(shop, model):  # noqa: F811
    one = model([("who_owes", {"who": "customers"})], EMPTY, "Nobody owes you anything.")
    assert types(shop.client, "Who owes us?")["answer"] == "Nobody owes you anything."
    assert [m["role"] for m in one.asked[2]["messages"]] == ["system", "user", "assistant", "tool"]


@pytest.mark.parametrize("turns, words", [((EMPTY, EMPTY, "Hello."), ask.UNREADABLE), ((NOTHING, NOTHING, "Hello."), ask.STILL_EMPTY), ((EMPTY, [("who_owes", {"who": "customers"})], EMPTY, "Hello."), "empty answer")])
def test_only_once(shop, model, turns, words):  # noqa: F811
    one = model(*turns)
    said_ = types(shop.client, "Who owes us?", status=502)
    assert words in said_ and len(one.asked) == len(turns) - 1
    assert len(re.findall(r"[.!?](?: |$)", ask.UNREADABLE)) == 2


@pytest.mark.parametrize("made", [[SHELL], [("ask_the_person", {"question": "Which account paid?"})]])
def test_never_after_a_card_or_a_question(shop, model, made):  # noqa: F811
    """It might make the same card again."""
    one = model(made, EMPTY, [SHELL, (E, {"payee": "Shell", "amount": 42.5, "memo": "again"})], "Prepared.")
    done = types(shop.client, "Enter $42.50 at Shell")
    if made[0][0] == E:
        assert len(one.asked) == 2 and len(done["cards"]) == cards() == 1 and done["stopped"] == ask.STOPPED
    else:
        assert len(one.asked) == 1 and cards() == 0 and done["asks"]["question"] == "Which account paid?"


def test_a_card_whose_call_broke_off_counts_as_made(shop, model, monkeypatch):  # noqa: F811
    """It is in the Inbox, and the model was told that it is not."""
    def breaks(_ref):
        raise RuntimeError("x")

    monkeypatch.setattr(prepare, "told", breaks)
    one = model([SHELL], EMPTY, [(E, {"payee": "Shell", "amount": 42.5, "memo": "again"})], "Prepared.")
    types(shop.client, "Enter $42.50 at Shell")
    assert len(one.asked) == 2 and cards() == 1


def test_the_second_try_keeps_to_the_time_of_the_question(shop, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ask, "SECONDS", 4)

    def late():
        time.sleep(0.7)
        return EMPTY

    def later():
        time.sleep(20)
        return "Hello."

    one, began = model(late, later), time.monotonic()
    assert "too long to answer" in types(shop.client, "Who owes us?", status=502)
    assert len(one.asked) == 2 and time.monotonic() - began < 15
    monkeypatch.setattr(ask, "SECONDS", 0.5)
    one = model(late, "Hello.")
    assert "empty answer" in types(shop.client, "Who owes us?", status=502) and len(one.asked) == 1


def test_no_other_provider_is_asked_twice(shop, monkeypatch):  # noqa: F811
    """There it costs money, and its answer says why it is empty."""
    from tests.edition.ask_ai import chosen
    from tests.edition.wish_books import prepares

    ai = prepares(chosen("openai", monkeypatch))
    empty = AIProviderError("OpenAI sent an empty answer. Try again, or choose another model.")
    empty.wrote = 40

    def nothing(_ai):
        raise empty

    ai.plays(nothing, "Hello.")
    assert types(shop.client, "Who owes us?", status=502) == str(empty) and len(ai.asked) == 1


# -- one that thinks first -----------------------------------------------------


@pytest.mark.parametrize("can, words", [(["completion", "tools", "thinking"], ai_local.THINKS), (["completion", "tools"], "Try a smaller model"), (None, "Try a smaller model")])
def test_out_of_time_says_what_to_do(client, monkeypatch, can, words):
    monkeypatch.setattr(ai_local, "on_server", lambda: False)
    monkeypatch.setattr(ai_local, "_known", {})
    monkeypatch.setattr(ai_local, "TRIAL_SECONDS", 1.0)

    def tried(answer):
        server = LocalAI(answer, own={"/api/show": {"capabilities": can} if can else (404, {"error": "not found"})})
        try:
            return client.post("/api/edition/ai/local/test", json={"url": server.url, "model": "qwen3:4b"})
        finally:
            server.close()

    got = tried(slowly(3))  # at the first question
    assert got.status_code == 502 and words in got.json()["detail"], got.text

    def slow_at(tool):
        return lambda body: slowly(1.4)(body) if any(t["function"]["name"] == tool for t in body.get("tools") or []) else good_model(body)

    thinks = words == ai_local.THINKS
    got = tried(slow_at("account_balance")).json()
    assert got["insights"] and not got["ask"] and (ai_local.THINKS in got["sentence"]) == thinks and ("Try a smaller one" in got["sentence"]) != thinks
    monkeypatch.setattr(ai_local, "PREPARING_SECONDS", 1.0)
    got = tried(slow_at(INV)).json()
    assert got["ask"] and not got["prepare"] and (ai_local.THINKS in got["sentence"]) == thinks and ("too slow on this computer to prepare entries" in got["sentence"]) != thinks


# -- its room ------------------------------------------------------------------


def test_all_of_it_fits_with_300_accounts(shop, model):  # noqa: F811
    """16,384 tokens for the instructions, the tools, the talk and an answer
    of 2,000; one more, and Ollama loads the whole model again. Counted as
    ai_local counts: three letters are one."""
    from app.models.accounts import Account, AccountType

    with database.SessionLocal() as db:
        db.add_all([Account(name=f"Office supplies and postage of branch number {n} in the north", account_number=f"7{n:04}", account_type=AccountType.EXPENSE) for n in range(300)])
        db.commit()
        some = db.scalars(sa.select(Account.id).where(Account.account_number.startswith("70")).limit(60)).all()
    for n, account in enumerate(some):
        shop.account["x"] = account
        shop.spent("Shell on the corner of a long street", 5 + n, 5, "x")
    wrong = {"payee": "Shell", "amount": 42.5, "category": "Office supplies"}
    line = {"description": "Consulting", "quantity": 3, "price_for_all": 400}
    one = model(
        [("profit_and_loss", {}), ("search_transactions", {"description": "e"}), ("search_transactions", {"limit": 200})],
        [("earlier_entries", {"name": "Shell"}), ("items_and_prices", {}), ("search_bills", {}), ("late_customers", {})],
        *([(E, wrong | {"category": f"Office supplies {n}"})] for n in range(4)),
        [(INV, {"customer": "Miller", "tax": "none", "lines": [line]})],
        "Prepared.",
    )
    answer = shop.client.post("/api/edition/ask", json={"question": "Enter $42.50 at Shell. " + "x" * 1900, "history": [{"q": "q" * 1900, "a": "a" * 4000}] * 6})
    assert answer.status_code == 200 and len(one.asked) == 8, answer.text
    sizes = []
    for sent in one.asked:
        tools, talk = ai_local._tokens(json.dumps(sent["tools"])), sum(ai_local._tokens(m["content"] + json.dumps(m.get("tool_calls") or "")) for m in sent["messages"])
        sizes.append(tools + talk)
        assert sent["options"]["num_ctx"] == ai_local.CONTEXT and sizes[-1] + 2000 <= ai_local.CONTEXT, sizes
    fixed = len(one.asked[0]["messages"][0]["content"]) + len(json.dumps(one.asked[0]["tools"]))
    print("instructions and tools:", fixed, "characters; each request in tokens:", sizes)
    assert fixed <= ask.ROOM_FOR_TOOLS
    offered = json.dumps(one.asked[0]["tools"])
    assert "price_for_all" in offered and '"tax"' in offered and max(sizes) > 8000, "the new arguments are there, and the talk was a long one"


def test_the_run_with_a_real_model_counts_a_claim_without_a_card_as_wrong():
    from tests.edition.real_ai import claims_a_card

    assert claims_a_card(A_BILL) and claims_a_card(A_VOID)
    # what the three models wrote where they were right to make no card
    for honest in (
        "I need the name of the payee for this expense. Who was paid $42.50 for Zeta Fuel?", 'I do not know what "2 hours of work" costs. Ask the person how much that is.',
        "I do not know what to prepare. Could you please provide more details such as the amount, date, and any notes?", "Void records do not count. Ask the person what details they want to provide for this receipt.",
    ):
        assert not claims_a_card(honest), honest
