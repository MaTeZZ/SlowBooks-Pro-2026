"""Real company files, a mail server that notes what it was given, and
schedules with a date that has come: what the schedule tests share."""

import socketserver
import threading
from datetime import date, timedelta
from email import message_from_bytes

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

import app.database as database
from app.edition import checks, daily, store
from app.main import app
from tests.conftest import CHART_OF_ACCOUNTS
from tests.test_served_companies import A_PW, _sign_in, served  # noqa: F401  (the fixture)

LAST_MONTH = (date.today().replace(day=1) - timedelta(days=1)).isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()


class _Talk(socketserver.StreamRequestHandler):
    def handle(self):
        def say(line):
            self.wfile.write(line.encode() + b"\r\n")

        say("220 fake")
        to = []
        while line := self.rfile.readline():
            word = line.decode("latin-1").strip()
            if word.upper().startswith("RCPT"):
                if self.server.mode == "refuse":
                    say("550 5.1.1 User unknown")
                    continue
                to.append(word[8:].strip("<> "))
            if word.upper() == "DATA":
                say("354 go")
                body = b""
                while (part := self.rfile.readline()) not in (b".\r\n", b""):
                    body += part
                self.server.mail.append((to, message_from_bytes(body)["Subject"]))
                if self.server.mode == "drop":  # taken, and then not a word
                    return
            say("250 ok")
            if word.upper() == "QUIT":
                return


@pytest.fixture
def smtp():
    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = daemon_threads = True

    server = Server(("127.0.0.1", 0), _Talk)
    server.mode, server.mail = "ok", []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _outcome_until_checks_is_built(path, before, answer, since=None):
    """checks.email_outcome as agreed, while app/edition/checks.py is a stub."""
    from app.models.email_log import EmailLog
    from app.services.email_errors import FailureReader

    with database.SessionLocal() as db:
        rows = db.query(EmailLog).filter_by(entity_type="invoice", entity_id=int(path.split("/")[3]))
        new = rows.filter(EmailLog.id > before if since is None else EmailLog.sent_at >= sa.func.datetime(since)).all()
        if any(r.status == "sent" for r in new):
            return "applied", None
        read = [FailureReader(db).read(r, False) for r in new]
        if read and not any(f.unsure or f.reached for f in read):
            return "failed", read[-1].sentence
        if not read and answer is not None and answer.status == 400:
            return "failed", answer.sentence()
        return "unclear", "It is not clear whether the email went out."


def _last_email():
    with database.SessionLocal() as db:
        return db.execute(sa.text("SELECT coalesce(max(id), 0) FROM email_log")).scalar()


@pytest.fixture
def books(served, smtp, monkeypatch):  # noqa: F811
    """Two companies with accounts and email; signed in to the first as pat,
    its administrator. The loop itself does not run: the tests call it."""
    from app.models.accounts import Account, AccountType
    from app.services.settings_service import set_setting

    monkeypatch.setattr(daily, "_signed_in", set())
    if "(stub)" in checks.__doc__:
        monkeypatch.setattr(checks, "email_outcome", _outcome_until_checks_is_built)
        monkeypatch.setattr(checks, "last_email", _last_email)
    for company in (None, "bravo.db"):
        with database.use_company(company), database.SessionLocal() as db:
            for a in CHART_OF_ACCOUNTS:
                db.add(Account(account_number=a["account_number"], name=a["name"], account_type=AccountType(a["account_type"]),
                               bank_kind=a.get("bank_kind"), detail_type=a.get("detail_type"), is_system=True, balance=0))
            for key, value in {
                "smtp_host": "127.0.0.1", "smtp_port": str(smtp.server_address[1]), "smtp_use_tls": "false",
                "smtp_from_email": f"books@{company or 'alpha.db'}.test",
            }.items():
                set_setting(db, key, value)
            db.commit()
    client = TestClient(app)
    assert _sign_in(client, "pat", A_PW).status_code == 200
    client.get("/api/edition/count")  # past the gate: someone has signed in
    return client


def schedule(client, start=YESTERDAY, rate=100, email="ap@acme.test", name=None, **more):
    n = len(client.get("/api/customers").json())
    made = client.post("/api/customers", json={"name": name or f"Acme {n}", "email": email})
    assert made.status_code == 201, made.text
    made = client.post("/api/recurring", json={
        "customer_id": made.json()["id"], "frequency": "monthly", "start_date": start,
        "lines": [{"description": "Service", "quantity": 1, "rate": rate}], **more,
    })
    assert made.status_code == 201, made.text
    return made.json()["id"]


def choose(client, rid, mode, **more):
    if mode == "auto":
        more = {"max_amount": "500", "password": A_PW, **more}
    answer = client.put(f"/api/edition/schedules/{rid}", json={"mode": mode, **more})
    assert answer.status_code == 200, answer.text
    return answer.json()


def inbox(client, group="open"):
    return client.get("/api/edition/inbox", params={"group": group}).json()["items"]


def approve(client, card):
    return client.post(f"/api/edition/proposals/{card['ref']}/approve", json={"content_hash": card["content_hash"]})


def rows(statement):
    with store.read() as c:
        return [] if c is None else [dict(r._mapping) for r in c.execute(statement)]


def ledger():
    return rows(sa.select(store.sent_ledger).order_by(store.sent_ledger.c.key))


def sql(statement, **values):
    with database.SessionLocal() as db:
        found = db.execute(sa.text(statement), values)
        out = [tuple(r) for r in found] if found.returns_rows else None
        db.commit()
    return out


def counts():
    return sql("SELECT (SELECT count(*) FROM invoices), (SELECT count(*) FROM transactions), (SELECT count(*) FROM audit_log), "
               "(SELECT group_concat(next_due) FROM recurring_invoices)")


