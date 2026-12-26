"""What a statement's way into the books leans on in upstream's bank page.

What it foresees is worked out with upstream's own functions, so an update
that changes one of them stops here and not in someone's books. That the
forecast comes true is test_statements.py's 300 lines."""

import inspect
import json

import pytest

from app.edition import gatekeeper, policy, replay, statements
from app.main import app
from app.routes import bank_rules, banking
from app.schemas import bank_rules as rule_schemas
from app.services import bank_csv_import, bank_dedupe, bank_matching, bank_register, bank_rules_engine, closing_date, ofx_import, undeposited_funds, voids
from tests.edition.statement_books import Books

CALLED = [
    (bank_csv_import.parse_csv, ["csv_text", "mapping"]),
    (bank_csv_import.assign_import_ids, ["fmt", "transactions"]),
    (bank_dedupe.drop_already_imported, ["db", "bank_account_id", "transactions", "import_source"]),
    (bank_dedupe.cannot_be_the_same_line, ["source_a", "id_a", "check_a", "source_b", "id_b", "check_b"]),
    (statements._apps_own, ["db", "bank_account", "rows"]),
    (bank_matching.auto_match, ["db", "bank_account", "rows"]),
    (bank_matching.candidate_lines, ["db", "account_id", "amount", "on_date", "window_days", "exclude_line_ids"]),
    (bank_register.payees_for, ["db", "txns"]),
    (bank_rules_engine.rule_for, ["db", "payee", "amount", "description"]),
    (bank_rules_engine.escape_pattern, ["text"]),
    (bank_rules_engine._hit, ["rule", "payee", "vendor_names", "amount", "description"]),
    (bank_rules.create_rule, ["data", "db"]),
    (closing_date.get_closing_date, ["db"]),
    (undeposited_funds.waiting_items, ["db", "uf_id", "as_of"]),
    (voids.voided_transaction_ids, ["db", "txn_ids"]),
]


@pytest.mark.parametrize("function, takes", CALLED, ids=lambda x: getattr(x, "__name__", ""))
def test_it_takes_what_it_took(function, takes):
    assert list(inspect.signature(function).parameters) == takes


def test_the_names_and_numbers_it_goes_by():
    assert bank_matching.AUTO_WINDOW_DAYS == statements.NEAR
    assert (bank_dedupe.IN_BOOKS, bank_dedupe.EXCLUDED) == ("in_books", ("excluded", "in_books"))
    assert {"name", "pattern", "rule_type", "account_id", "vendor_id", "amount_direction"} <= set(rule_schemas.BankRuleCreate.model_fields)
    # an import and the page's own button both look the function up when they need it
    assert bank_dedupe.set_aside_already_in_books is statements._copies_set_aside
    assert "import set_aside_already_in_books" in inspect.getsource(ofx_import.finish_import)
    assert "import set_aside_already_in_books" in inspect.getsource(banking.feed_auto_match)


def test_the_addresses_it_sends_to():
    """Each is there, takes the fields that are sent and asks for no others."""
    sent = {
        "/api/banking/transactions/{}/add": {"category_account_id", "vendor_id"},
        "/api/banking/transactions/{}/match": {"line_id"},
        "/api/banking/transactions/{}/restore": set(),
        "/api/banking/transactions/{}/unmatch": set(),
        "/api/banking/entries/{}/void": set(),
        "/api/transfers/{}/void": set(),
        "/api/banking/accounts/{}/feed/exclude-all": {"line_ids"},
        "/api/banking/registers/{}/lines/{}/cleared": {"cleared"},
        "/api/bank-import/import-csv/{}": {"file", "mapping"},
    }
    assert {path for _, path in policy.OF_A_STATEMENT} <= set(sent)
    for path, fields in sent.items():
        _, route = gatekeeper.find(app, "POST", path.replace("{}", "1"))
        assert route is not None and policy.bare(route.path) == path, path
        schema = route.body_field._type_adapter.json_schema() if route.body_field is not None else {}
        parts = [schema, *schema.get("$defs", {}).values()]
        assert fields <= {name for part in parts for name in part.get("properties", {})}, path
        assert {name for part in parts if "Split" not in part.get("title", "") for name in part.get("required", ())} <= fields, path


def test_a_file_goes_through_the_app_as_a_browser_sends_it(client, seed_accounts, db_session):
    """The form is written by hand: read back by the app, and always the same
    bytes for the same step."""
    from starlette.testclient import TestClient

    books = Books(client, db_session)
    value = {"_file": {"name": "statement.csv", "text": 'Date,Description,Payee,Amount,Check\n2026-09-02,"é, ""x""",Ü,-1.00,\n'}, "mapping": statements.MAPPING}
    body, kind = replay._body(value)
    assert (body, kind) == replay._body(json.loads(json.dumps(value)))
    assert isinstance(client, TestClient)
    said = client.post(f"/api/bank-import/import-csv/{books.checking}", content=body, headers={"Content-Type": kind.decode()}).json()
    # these three are what tells that no line was lost on the way
    assert (said["total"], said["imported"], said["skipped"], said["errors"]) == (1, 1, 0, [])
    assert [(ln["payee"], ln["description"]) for ln in books.page()] == [("Ü", 'é, "x"')]
    assert replay._body({"a": 1}) == (b'{"a": 1}', b"application/json") and replay._body(None) == (b"", b"")


def test_a_file_the_app_cannot_take_is_no_success(client, seed_accounts, db_session):
    """It answers 200 and says so inside."""
    books = Books(client, db_session)
    body, kind = replay._body({"_file": {"name": "s.csv", "text": "Date\n"}, "mapping": statements.MAPPING})
    answer = client.post(f"/api/bank-import/import-csv/{books.checking}", content=body, headers={"Content-Type": kind.decode()})
    assert answer.status_code == 200
    step = {"template": statements.IMPORT}
    assert "No transactions" in statements.nothing_came(step, replay.Answer(200, [], answer.content))
