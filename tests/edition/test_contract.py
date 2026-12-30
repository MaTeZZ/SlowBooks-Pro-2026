"""What the edition leans on in upstream's app (release check 11).

An update that renames, drops or changes one of these stops here, with the
name of what is gone, and not in someone's books."""

import ast
import importlib
import re
from pathlib import Path

import pytest
import sqlalchemy as sa

from app import edition
from app.database import Base
from app.edition import gatekeeper, policy, reads, proposals, store
from app.main import app
from tests.edition.test_bad_ai import PASSWORD, REAL_CHECKS, TODAY, WRITES, ai, world  # noqa: F401

FILES = sorted(Path(proposals.__file__).parent.glob("*.py"))


def _upstream_names(tree):
    """{local name: (module, name)} of what a file takes from upstream."""
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "app" and not node.module.startswith("app.edition"):
            for one in node.names:
                if (node.module, one.name) != ("app", "edition"):
                    found[one.asname or one.name] = (node.module, one.name)
    return found


@pytest.mark.parametrize("file", FILES, ids=lambda f: f.name)
def test_every_upstream_name_is_still_there(file):
    """Each import, and each thing asked of what was imported (auth.BOOT_ID,
    AuditLog.save_id), read from the code itself."""
    tree, gone = ast.parse(file.read_text(encoding="utf-8")), []
    things = {}
    for local, (module, name) in _upstream_names(tree).items():
        home = importlib.import_module(module)
        try:
            things[local] = getattr(home, name) if hasattr(home, name) else importlib.import_module(f"{module}.{name}")
        except ImportError:
            gone.append(f"{module}.{name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in things:
            if not hasattr(things[node.value.id], node.attr):
                gone.append(f"{node.value.id}.{node.attr}")
    assert gone == []


def test_names_the_edition_spells_out():
    """In SQL, in headers and in the signed session, where no import would tell."""
    from app.services import auth

    assert auth.RESTORE_MARK_SETTING == "sign_in_restore_mark"
    columns = {name: set(Base.metadata.tables[name].c.keys()) for name in ("api_tokens", "settings", "audit_log")}
    assert {"id", "token_hash", "role", "label", "is_active", "allow_backups", "allow_payroll", "allow_imports", "allow_tax_forms"} <= columns["api_tokens"]
    assert {"key", "value"} <= columns["settings"] and {"table_name", "record_id", "save_id", "source"} <= columns["audit_log"]
    # every grant a token can carry is one the edition takes away
    grants = {c for c in columns["api_tokens"] if c.startswith("allow_")}
    assert grants == {"allow_backups", "allow_payroll", "allow_imports", "allow_tax_forms"}
    cookies = [m.kwargs.get("session_cookie") for m in app.user_middleware if "session_cookie" in m.kwargs]
    assert cookies == ["slowbooks_session"]


def test_what_the_session_and_the_gate_say(client, unauthed_client, monkeypatch):
    """The session's own words, and what a token's request carries."""
    seen = {}

    async def look(request, path):
        seen.update(request.state.token_principal)

    client.get("/api/vendors")
    token = client.post("/api/tokens", json={"label": "AI assistant", "role": "readonly", "allow_tax_forms": True}).json()["token"]
    monkeypatch.setattr(edition, "gate", look)
    assert unauthed_client.get("/api/vendors", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert seen["label"] == "AI assistant" and seen["role"] == "readonly" and seen["allow_tax_forms"] is True
    me = client.get("/api/auth/status").json()["user"]
    assert me["username"] and me["role"] == "admin"


# What each request must have, as it is now. A field that becomes required
# would make every item an assistant prepared before the update unusable.
MUST = {
    "/api/banking/transactions": {"date", "amount"},  # the account and the category are asked for by checks.py
    "/api/expenses": {"date", "paid_from_account_id"},
    "/api/bills": {"vendor_id", "date"},
    "/api/vendor-credits": {"vendor_id", "date"},
    "/api/invoices": {"customer_id", "date"},
    "/api/recurring": {"customer_id", "frequency", "start_date"},
    "/api/vendors": {"name"},
    "/api/customers": {"name"},
    "/api/items": {"name", "item_type"},
    "/api/journal": {"date", "description", "lines"},
    "/api/payments": {"customer_id", "date", "amount"},
    "/api/bill-payments": {"vendor_id", "date", "amount"},
}


def _route(method, key):
    return next(r for _, methods, template, r in gatekeeper._table(app) if policy.bare(template) == key and method in methods)


def _schema(route):
    return route.body_field._type_adapter.json_schema() if route.body_field is not None else {}


def _names_in(schema) -> set:
    """Every field name of a request, its lines' included."""
    parts = [schema, *schema.get("$defs", {}).values()]
    return {name for part in parts for name in part.get("properties", {})}


def test_what_may_be_proposed_exists_and_asks_nothing_new():
    fields, queries = set(), set()
    for method, key in policy.PROPOSABLE:
        route = _route(method, key)
        schema = _schema(route)
        whole = [schema, *schema.get("$defs", {}).values(), *schema.get("anyOf", [])]
        needed = set().union(*(s.get("required", ()) for s in whole if s.get("title", "").endswith(("Create", "Request")) and "Line" not in s.get("title", "") and "Allocation" not in s.get("title", "") and "Application" not in s.get("title", "")))
        assert needed == MUST.get(key, set()), key
        assert not [q for q in route.dependant.query_params if q.field_info.is_required()], key
        assert not route.dependant.header_params, key
        fields |= _names_in(schema)
        queries |= {q.alias for q in route.dependant.query_params}
    # the questions that are the person's to answer are asked by these names
    assert policy.ANSWERS_IN_BODY <= fields and policy.ANSWERS_IN_QUERY <= queries
    unknown = {n for n in fields | queries if re.search(r"override|allow|force|confirm|skip|ignore|anyway", n)}
    assert unknown - policy.ANSWERS_IN_BODY - policy.ANSWERS_IN_QUERY == {"allows_negative_price", "allows_fractional_quantity"}, "a new question: whose is the answer?"


def test_what_may_not_be_read_exists():
    templates = {t for _, methods, t, _ in gatekeeper._table(app) if "GET" in methods}
    for under in policy.NOT_READ_UNDER:
        assert any(re.match(re.escape(under) + "(/|-|$)", t) for t in templates), under
    for ending in policy.NOT_READ_ENDING:
        assert any(t.endswith(ending) for t in templates), ending


def test_somebody_has_looked_at_every_read():
    """A read that came with an update is refused to an AI until it is put in
    reads.LOOKED_AT or in policy.NOT_READ_UNDER; this names it."""
    ours = {policy.bare(t) for _, methods, t, _ in gatekeeper._table(app) if "GET" in methods and t.startswith("/api/") and t != "/api/mcp"}
    signs_in = {t for t in ours if t.startswith("/api/auth/oidc/")}  # a browser's way to another company's sign-in page
    new = {t for t in ours if t not in reads.LOOKED_AT and not policy.refused(t)} - signs_in
    assert not new, "may an AI connection read these?"
    assert not {t for t in reads.LOOKED_AT if t not in ours}, "gone from the app"
    assert not {t for t in reads.LOOKED_AT if not policy.may_read(t)}, "in both lists"


def test_the_gates_check_is_the_apps_check(world, ai):  # noqa: F811
    """The gate asks FastAPI's own helpers; the assistant hears what the app
    would have said."""
    send = ai("propose")
    for path, body in (
        ("/api/expenses", {"date": "soon"}),
        ("/api/expenses", None),
        ("/api/expenses", {**world.good["/api/expenses"], "nope": 1}),
        ("/api/bills", {"vendor_id": "x", "lines": [{"amount": "a lot"}]}),
        ("/api/journal", {**world.good["/api/journal"], "lines": 3}),
        ("/api/invoices/abc/void", None),
        ("/api/vendors", []),
    ):
        mine, theirs = world.post(path, json=body), send("POST", path, json=body)
        assert mine.status_code == theirs.status_code == 422, (path, theirs.text)
        assert [(e["type"], e["loc"]) for e in mine.json()["detail"]] == [(e["type"], e["loc"]) for e in theirs.json()["detail"]], path


def _path(world, key):  # noqa: F811
    """A policy key with the number of a sample record in it."""
    ids = {"/api/invoices/{}/send": "draft", "/api/recurring/{}/generate": "rec_id", "/api/expenses/{}/void": "expense_id", "/api/journal/{}/void": "entry_id", "/api/payments/{}/void": "payment_id", "/api/bill-payments/{}/void": "bill_payment_id"}
    return key.replace("{}", str(world.ids[ids[key]] if key in ids else 1))


def test_what_was_seen_is_the_same_until_something_changes(world, ai, monkeypatch):  # noqa: F811
    """What the page sends back covers all it was shown. Were any of that
    different from one look to the next, no yes would ever be taken."""
    monkeypatch.setattr("app.edition.checks.run", REAL_CHECKS)
    send = ai("propose")
    world.ids["draft"] = world.post("/api/invoices", json=world.good["/api/invoices"]).json()["id"]
    for method, key in policy.PROPOSABLE:
        ref = send(method, _path(world, key), json=world.good.get(key)).json()["item"]
        saved = proposals.seen_hash(proposals.get(ref))
        looks = [world.get(f"/api/edition/proposals/{ref}").json()["content_hash"] for _ in range(2)]
        assert looks == [saved, saved], key


def test_every_kind_is_approved_and_taken_back(world, ai, db_session, monkeypatch):  # noqa: F811
    """Each request the edition sends, on a sample company: the record the
    policy says it makes is found in the change log under the person's name,
    and the way back the policy names takes it back."""
    monkeypatch.setattr("app.edition.checks.undoable", lambda step: True)
    send = ai("propose")
    world.ids["draft"] = world.post("/api/invoices", json=world.good["/api/invoices"]).json()["id"]
    # a paid invoice cannot be voided: its payment goes first
    for method, key in sorted(policy.PROPOSABLE, key=lambda k: (k[1].endswith("/void"), "payment" not in k[1])):
        if key.endswith("/email"):
            continue
        rule = policy.PROPOSABLE[method, key]
        path = _path(world, key)
        held = send(method, path, json=world.good.get(key))
        assert held.status_code == 202, (key, held.text)
        ref = held.json()["item"]
        yes = {"content_hash": proposals.seen_hash(proposals.get(ref)), "password": PASSWORD}
        done = world.post(f"/api/edition/proposals/{ref}/approve", json=yes).json()
        assert done["state"] == "applied", (key, done)
        step = done["steps"][0]
        wrote = db_session.execute(sa.text("SELECT username, source FROM audit_log WHERE save_id = :s"), {"s": proposals.get(ref)["steps"][0]["save_id"]}).all()
        assert wrote and {u for u, _ in wrote} == {"admin"} and {s for _, s in wrote} == {f"inbox:{ref}"}, key
        if rule.makes:
            record = proposals._record_of(step, rule)
            assert record and [rule.makes, record] in step["records"], (key, step)
        if rule.undo:
            back = world.post(f"/api/edition/proposals/{ref}/undo")
            assert back.status_code == 200 and back.json()["state"] == "undone", (key, back.text)
            assert "{" + "id}" in rule.undo[1] and rule.undo[0] in WRITES


def test_the_closing_date_is_asked_the_way_the_app_asks_it(world, ai):  # noqa: F811
    ref = ai("propose")("POST", "/api/expenses", json=world.good["/api/expenses"]).json()["item"]
    closed = world.put("/api/settings", json={"closing_date": TODAY, "closing_date_password": "closed-books-1"})
    assert closed.status_code == 200, closed.text
    at, yes = f"/api/edition/proposals/{ref}/approve", {"content_hash": proposals.seen_hash(proposals.get(ref))}
    refused = world.post(at, json=yes)
    assert refused.status_code == 403 and refused.headers["X-Closing-Date-Override"] == "password"
    assert proposals.get(ref)["state"] == "failed"
    done = world.post(at, json=yes, headers={"X-Closing-Date-Password": "closed-books-1"})
    assert done.status_code == 200 and done.json()["state"] == "applied", done.text
    with store.read() as c:
        kept = [str(tuple(r)) for t in store.MD.sorted_tables for r in c.execute(sa.select(t))]
    assert kept and not [r for r in kept if "closed-books-1" in r], "the password is kept nowhere"
