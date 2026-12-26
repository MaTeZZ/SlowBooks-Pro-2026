"""What an AI assistant is told at /api/mcp, and that all it does there is
propose. Every call goes the whole way: the door, the tool, the sign-in gate,
the Inbox's gate and the company file."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from starlette.middleware import Middleware
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware

from app.edition import cards, checks, mcp_ext, policy
from app.main import app
from app.models.bills import Bill
from app.models.contacts import Vendor
from app.models.transactions import Transaction
from app.switchboard.client import ApiError

LABEL = "AI assistant (Claude Code)"
WRITES = {
    "create_customer", "create_vendor", "create_item", "create_invoice", "create_bill",
    "create_expense", "create_journal_entry", "record_payment", "record_bill_payment",
    "void_record", "propose_entry",
}  # fmt: skip


class Assistant:
    """One open MCP session."""

    def __init__(self, admin, http, scope="propose"):
        made = admin.post("/api/tokens", json={"label": LABEL, "role": "readonly"}).json()
        self.id, self.token, self.http, self.sid = made["id"], made["token"], http, None
        self.may(admin, scope)
        self.hello()

    def may(self, admin, scope):
        done = admin.put(f"/api/edition/connections/{self.id}", json={"scope": scope})
        assert done.status_code == 200, done.text

    def rpc(self, method, params=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        answer = self.http.post("/api/mcp", headers=headers, json=message)
        assert answer.status_code == 200, answer.text
        self.sid = answer.headers.get("mcp-session-id") or self.sid
        return answer.json()["result"]

    def hello(self):
        self.sid = None
        who = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}
        self.instructions = self.rpc("initialize", who)["instructions"]

    def tools(self):
        return {t["name"]: t for t in self.rpc("tools/list")["tools"]}

    def call(self, tool, **args):
        """(whether it is an error, the text)"""
        result = self.rpc("tools/call", {"name": tool, "arguments": args})
        return result["isError"], "\n".join(c["text"] for c in result["content"])

    def ask(self, tool, **args):
        bad, text = self.call(tool, **args)
        assert not bad, text
        return json.loads(text)


@pytest.fixture
def assistant(client, unauthed_client, seed_accounts):
    return Assistant(client, unauthed_client)


def _open(client):
    items = client.get("/api/edition/inbox").json()["items"]
    return [client.get(f"/api/edition/proposals/{i['ref']}").json() for i in items]


# -- what it is told -----------------------------------------------------------


def test_every_tool_that_changes_the_books_says_that_it_proposes(assistant):
    tools = assistant.tools()
    assert {n for n, t in tools.items() if not t["annotations"]["readOnlyHint"]} == WRITES
    for name in WRITES:
        tool = tools[name]
        assert "saved to the Inbox" in tool["description"], name
        assert tool["title"].startswith("Propose"), name
        assert "reason" in tool["inputSchema"]["properties"], name
        # nothing is changed by the call, so there is nothing to ask before it
        assert tool["annotations"]["destructiveHint"] is False and "_meta" not in tool
    assert "PROPOSE" in assistant.instructions


def test_nothing_it_reads_speaks_of_a_tool_or_a_question_that_is_not_there(assistant):
    tools = assistant.tools()
    text = assistant.instructions + json.dumps(tools)
    for gone in (*mcp_ext.NOT_OFFERED, "asked_user", "idempotency", "left_blank", "tax_note", "money_note", "slowbookspro.com"):
        assert gone not in text, gone
    for name, tool in tools.items():
        assert not {"books", "key"} & set(tool["inputSchema"]["properties"]), name


def test_a_connection_that_only_reads_is_told_so_and_has_no_other_tools(client, unauthed_client):
    reader = Assistant(client, unauthed_client, "read")
    assert "ONLY READS" in reader.instructions and "PROPOSE" not in reader.instructions
    tools = reader.tools()
    assert not WRITES & set(tools) and {"context", "list_inbox", "api_get"} <= set(tools)
    told = reader.ask("context")
    assert told["this_connection"] == "read" and "only reads" in told["this_connection_means"]
    assert "token_role" not in told and "token_role_means" not in told
    # a program that kept an older list of tools
    bad, text = reader.call("create_vendor", data={"name": "Zeta"})
    assert bad and "only reads the books" in text and not _open(client)


def test_what_it_is_told_follows_the_setting_while_it_is_open(client, assistant):
    assert assistant.ask("context")["this_connection"] == "propose"
    assistant.may(client, "read")
    assert assistant.ask("context")["this_connection"] == "read"
    assert not WRITES & set(assistant.tools())
    assistant.hello()
    assert "ONLY READS" in assistant.instructions
    assistant.may(client, "propose")
    assert set(assistant.tools()) > WRITES


def test_all_that_can_be_proposed_has_a_tool(assistant):
    # propose_entry has no method: a step is a POST
    assert {method for method, _ in policy.PROPOSABLE} == {"POST"}
    said = assistant.tools()["propose_entry"]["description"]
    for _, path in policy.PROPOSABLE:
        assert path.replace("{}", "{id}") in said


# -- proposing -----------------------------------------------------------------


@pytest.mark.parametrize(
    "tool, args, path, query",
    [
        ("create_customer", {"data": {"name": "Ann"}}, "/api/customers", []),
        ("create_vendor", {"data": {"name": "Zeta"}}, "/api/vendors", []),
        ("create_item", {"data": {"name": "Hour", "item_type": "service"}}, "/api/items", []),
        ("create_invoice", {"data": {"customer_id": 1, "date": "2026-12-10", "lines": [{"description": "Work", "quantity": 1, "rate": "50"}]}}, "/api/invoices", []),
        ("create_bill", {"data": {"vendor_id": 1, "date": "2026-12-10", "lines": [{"account_id": 1, "amount": "9"}]}}, "/api/bills", []),
        ("create_expense", {"data": {"date": "2026-12-10", "payee": "Shell", "paid_from_account_id": 1, "expense_account_id": 2, "amount": "9"}}, "/api/expenses", []),
        ("create_journal_entry", {"data": {"date": "2026-12-10", "description": "x", "lines": [{"account_id": 1, "debit": "9"}, {"account_id": 2, "credit": "9"}]}}, "/api/journal", []),
        ("record_payment", {"data": {"customer_id": 1, "date": "2026-12-10", "amount": "9"}}, "/api/payments", []),
        ("record_bill_payment", {"data": {"vendor_id": 1, "date": "2026-12-10", "amount": "9"}}, "/api/bill-payments", []),
        ("void_record", {"kind": "payments", "record_id": 7, "fee_refunded": True}, "/api/payments/7/void", [["fee_refunded", "true"]]),
        ("propose_entry", {"steps": [{"path": "/api/bills/7/void"}]}, "/api/bills/7/void", []),
    ],
)  # fmt: skip
def test_a_change_becomes_one_item_exactly_as_it_was_given(client, assistant, db_session, tool, args, path, query):
    bad, text = assistant.call(tool, **args, reason="From the receipt.")
    assert not bad, text
    [item] = _open(client)
    assert text.startswith(f"Saved to the Inbox as item {item['ref']}. Nothing has been posted.")
    assert "refused" not in text
    assert item["note"] == "From the receipt." and item["proposer"] == LABEL
    [step] = item["steps"]
    assert (step["path"], step["query"], step["body"]) == (path, query, args.get("data"))
    assert db_session.query(Transaction).count() == 0 and db_session.query(Vendor).count() == 0


def test_a_tax_rate_it_did_not_state_is_not_put_in_its_mouth(client, assistant):
    client.put("/api/settings", json={"default_tax_rate": "8.25"})
    data = {"customer_id": 1, "date": "2026-12-10", "lines": [{"description": "Work", "quantity": 1, "rate": "50"}]}
    assert not assistant.call("create_invoice", data=data)[0]
    assert "tax_rate" not in _open(client)[0]["steps"][0]["body"]


def test_the_example_it_is_given_makes_a_vendor_and_its_bill(client, assistant, db_session, seed_accounts):
    """The example in propose_entry's own description, sent as it stands."""
    said = assistant.tools()["propose_entry"]["description"]
    example = json.loads(re.search(r'^\{"steps".*\}$', said, re.M).group())
    example["steps"][1]["body"]["lines"][0]["account_id"] = seed_accounts["6400"].id
    bad, text = assistant.call("propose_entry", **example)
    assert not bad, text
    [item] = _open(client)
    done = client.post(f"/api/edition/proposals/{item['ref']}/approve", json={"content_hash": item["content_hash"]})
    assert done.status_code == 200 and done.json()["state"] == "applied", done.text
    bill = db_session.query(Bill).one()
    assert (bill.vendor.name, bill.bill_number, str(bill.total)) == ("Zeta Supply", "INV-204", "84.20")
    # and the assistant can see what became of it
    seen = assistant.ask("inbox_item", item=item["ref"].lower())
    assert seen["state"] == "applied" and ["bills", bill.id] in seen["steps"][1]["records"]


def test_a_mistake_in_a_step_says_which_step(client, assistant):
    vendor = {"path": "/api/vendors", "body": {"name": "Zeta"}}
    bill = {"path": "/api/bills", "body": {"vendor_id": "$1.id", "date": "2026-12-20", "lines": [{"amont": "5"}]}}
    bad, text = assistant.call("propose_entry", steps=[vendor, bill])
    assert bad and "step 2.lines.0.amont: Extra inputs are not permitted" in text
    bad, text = assistant.call("propose_entry", steps=[vendor, {"path": "/api/users", "body": {}}])
    assert bad and "Step 2: This is not available to an AI connection." in text
    # one change has no steps to tell apart
    bad, text = assistant.call("create_bill", data=bill["body"] | {"vendor_id": 1})
    assert bad and "lines.0.amont" in text and "tep 1" not in text
    assert not _open(client)


def test_the_same_change_again_adds_nothing(client, assistant):
    for _ in range(2):
        bad, text = assistant.call("create_vendor", data={"name": "Zeta"})
        assert not bad
    assert "already there" in text and len(_open(client)) == 1


def test_it_hears_what_praxeumbooks_made_of_the_item(assistant, monkeypatch):
    card = {"title": "Expense: Shell, $42.50", "lines": ["Fuel up $42.50"], "notes": ["Sales tax was added."], "rows": [], "fields": [], "amount": "42.50"}
    found = [
        {"level": "ok", "code": "a", "text": "The date is fine."},
        {"level": "look", "code": "b", "text": "Shell is new."},
        {"level": "stop", "code": "c", "text": "The account is closed."},
    ]
    monkeypatch.setattr(cards, "describe", lambda steps: card)
    monkeypatch.setattr(checks, "run", lambda steps, origin, paper=None: found)
    _, text = assistant.call("create_vendor", data={"name": "Shell"})
    assert text.split("\n")[1:] == [
        "It reads: Expense: Shell, $42.50 | Fuel up $42.50 | Sales tax was added.",
        "It cannot be approved until this is put right: The account is closed.",
        "The person is asked to look at this: Shell is new.",
    ]


@pytest.mark.parametrize(
    "error, says",
    [
        (ApiError(0, "no answer"), "Send exactly the same again"),
        (ApiError(500, "Internal Server Error"), "Send exactly the same again"),
        (ApiError(503, "The Inbox cannot take this just now. Nothing was changed."), "The Inbox cannot take this just now. Nothing was changed."),
    ],
)
def test_a_lost_answer_does_not_send_it_searching_the_books(error, says):
    def fails(*_):
        raise error

    tools = mcp_ext.make_tools(mcp_ext.Proposer(fails))
    answer = tools.call("record_payment", {"data": {"customer_id": 1}})
    text = answer["content"][0]["text"]
    assert answer["isError"] and says in text and "search" not in text


def test_a_hidden_number_is_not_sent_back(client, assistant):
    bad, text = assistant.call("create_vendor", data={"name": "Zeta", "tax_id": "[hidden from AI]"})
    assert bad and "Leave that field out" in text and not _open(client)


# -- reading -------------------------------------------------------------------


def test_it_reads_the_inbox_and_why_the_person_said_no(client, assistant):
    assistant.call("create_vendor", data={"name": "Zeta"})
    [item] = _open(client)
    assert [i["ref"] for i in assistant.ask("list_inbox")] == [item["ref"]]
    said = {"content_hash": item["content_hash"], "why": "We call them Zeta Ltd."}
    assert client.post(f"/api/edition/proposals/{item['ref']}/reject", json=said).status_code == 200
    assert assistant.ask("list_inbox") == []
    assert [i["state"] for i in assistant.ask("list_inbox", group="done")] == ["rejected"]
    assert "We call them Zeta Ltd." in json.dumps(assistant.ask("inbox_item", item=item["ref"])["history"])
    bad, text = assistant.call("inbox_item", item="no/such")
    assert bad and "found nothing" in text


def test_the_apis_own_list_says_what_an_ai_can_reach(assistant):
    rows = {(r["method"], r["path"]): r for r in assistant.ask("find_operations", query="bill", limit=50) if "path" in r}
    assert rows["GET", "/api/bills"]["tool"] == "api_get"
    assert rows["POST", "/api/bill-payments"]["tool"] == "propose_entry"
    assert rows["PUT", "/api/bills/{bill_id}"]["tool"].startswith("none")
    assert not any("idempotency_key" in r for r in rows.values())
    how = assistant.ask("describe_operation", method="post", path="/api/bills")
    assert "propose_entry" in how["how_to_call"] and "BillCreate" in how["schemas"]
    how = assistant.ask("describe_operation", method="PUT", path="/api/bills/{bill_id}")
    assert how["how_to_call"] == "An AI connection cannot. Only the person can do this, in PraxeumBooks."
    bad, text = assistant.call("api_get", path="/api/invoices/3/void")
    assert bad and "it takes POST." in text and "_operation" not in text


# -- the door ------------------------------------------------------------------


def test_it_works_where_the_app_insists_on_https(client, seed_accounts, monkeypatch):
    """The tools' own requests must not be sent on to an https address."""
    monkeypatch.setattr(app, "user_middleware", [Middleware(HTTPSRedirectMiddleware), *app.user_middleware])
    monkeypatch.setattr(app, "middleware_stack", None)
    http = TestClient(app, base_url="http://testserver")
    assert http.get("/api/vendors", follow_redirects=False).status_code == 307
    client.base_url = "https://testserver"
    assistant = Assistant(client, TestClient(app, base_url="https://testserver"))
    assert assistant.ask("list_records", kind="accounts")
    assert not assistant.call("create_vendor", data={"name": "Zeta"})[0]


def test_nothing_is_taken_while_the_books_are_being_restored(assistant, monkeypatch):
    monkeypatch.setattr("app.services.auth.restore_under_way", lambda: True)
    answer = assistant.http.post("/api/mcp", headers={"Authorization": f"Bearer {assistant.token}"}, json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert answer.status_code == 503 and "restored" in answer.json()["detail"]


def test_an_accountants_copy_takes_no_proposal(client, assistant, monkeypatch):
    """Nobody can approve there, so nothing may wait there."""
    monkeypatch.setattr("app.services.accountants_copy.mode", lambda: {"dividing_date": "2026-11-30"})
    entry = {"date": "2026-12-10", "description": "x", "lines": [{"account_id": 1, "debit": "9"}, {"account_id": 2, "credit": "9"}]}
    said = assistant.http.post("/api/journal", headers={"Authorization": f"Bearer {assistant.token}"}, json=entry)
    assert said.status_code == 403 and "accountant's copy" in said.json()["detail"]
