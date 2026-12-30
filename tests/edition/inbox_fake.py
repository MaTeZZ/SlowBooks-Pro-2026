"""/api/edition as the contract has it, kept in memory, for the screens' tests:
a page.route handler over realistic items. What the server itself does is
tested against the server."""

import json
from urllib.parse import parse_qs, urlsplit

AI = "AI assistant (Claude Code)"
OK = {"level": "ok", "code": "ok"}


def item(ref, title, amount, lines, **more):
    """One card. `wish`: None for what Claude Code prepared by itself."""
    state = more.get("state", "ready")
    made = {
        "ref": ref, "origin": "ai", "proposer": AI, "kind": "expense", "tier": "batch", "state": state,
        "reason": None, "note": None, "amount": amount, "content_hash": ref.lower().ljust(64, "0"), "subject": None,
        "batch": None, "document": None, "wish": ref if more.get("origin", "ai") == "ai" else None, "asked_for": None, "made_at": "2026-12-24T17:42:00+00:00", "decided_at": None, "decided_by": None,
        "title": title, "party": None, "date": "2026-12-22", "lines": lines,
        "card": {}, "checks": [], "history": [{"at": "2026-12-24T17:42:00+00:00", "event": "proposed", "actor": AI, "data": {}}],
        "steps": [{"position": 1, "method": "POST", "path": "/api/expenses", "query": [], "body": {}, "state": "waiting", "records": [], "error": None}],
        "can_undo": state == "applied",
    } | more
    made["card"] = {"title": title, "lines": lines, "rows": [], "fields": [], "notes": []} | made["card"]
    return made


def step(position, path, state="waiting", records=(), **more):
    return {"position": position, "method": "POST", "path": path, "query": [], "body": {}, "state": state, "records": list(records), "error": None} | more


def usual():
    """What a small company's Inbox holds on a working day."""
    return [
        item("SHELL2", "Expense: Shell, $42.50", "42.50", ["Fuel up $42.50", "Checking down $42.50"],
             note="Receipt from Tuesday, van 2.",
             checks=[{**OK, "text": "The lines add up to $42.50."},
                     {**OK, "text": "You have used Shell before.", "links": [{"text": "Shell", "hash": "#/vendors/7"}]},
                     {**OK, "text": "The date is not in a closed period."},
                     {**OK, "text": "Nothing like it is in your books already."}],
             card={"rows": [{"label": "Paid to", "value": "Shell"}, {"label": "Date", "value": "Dec 22, 2026"},
                            {"label": "Paid from", "value": "Checking"}, {"label": "Category", "value": "Fuel"},
                            {"label": "Memo", "value": "Van 2"}],
                   "fields": [{"key": "1.body.date", "label": "Date", "type": "date", "value": "2026-12-22", "required": True},
                              {"key": "1.body.lines.0.amount", "label": "Amount", "type": "money", "value": "42.50", "required": True},
                              {"key": "1.body.pay_from", "label": "Paid from", "type": "account", "value": 1, "required": True},
                              {"key": "1.body.memo", "label": "Memo", "type": "longtext", "value": "Van 2", "required": False}]}),
        item("DEPOT3", "Bill: Harbor Paper Co., $318.20", "318.20", ["Office supplies up $318.20", "You owe Harbor Paper Co. $318.20 more"], kind="bill", date="2026-12-19",
             steps=[step(1, "/api/bills")]),
        item("ANDER4", "Invoice: Anders Cafe, $450.00", "450.00", ["Anders Cafe owes you $450.00 more", "Service income up $450.00", "Emailed to books@anders.test"],
             origin="schedule", proposer="admin", kind="recurring", subject="recurring:3:2026-12-31", date="2026-12-31",
             checks=[{**OK, "text": "It is the next one of this schedule."}],
             steps=[step(1, "/api/recurring/3/generate"), step(2, "/api/invoices/$1.invoice_ids.0/email")],
             card={"steps": [{"position": 1, "title": "Make the invoice"}, {"position": 2, "title": "Email it to books@anders.test"}]}),
        item("NOBIL5", "Bill: Zeta Plumbing, $1,240.00", "1240.00", ["Repairs up $1,240.00", "You owe Zeta Plumbing $1,240.00 more"], state="needs_you", kind="bill",
             tier="single", reason="The due date is before the bill's date.", date="2026-12-18",
             checks=[{"level": "stop", "code": "no_date", "text": "The due date is before the bill's date.", "field": "2.body.due_date"},
                     {"level": "look", "code": "no_number", "text": "This bill has no bill number, so PraxeumBooks cannot tell whether you entered it before.", "field": "2.body.bill_number",
                      "links": [{"text": "Bills of Zeta Plumbing", "hash": "#/bills"}, {"text": "bad", "hash": "javascript:alert(1)"}]},
                     {**OK, "text": "The lines add up to $1,240.00."}],
             steps=[step(1, "/api/vendors"), step(2, "/api/bills")],
             card={"steps": [{"position": 1, "title": "New vendor: Zeta Plumbing"}, {"position": 2, "title": "Bill of $1,240.00"}],
                   "rows": [{"label": "Vendor", "value": "Zeta Plumbing (new)"}, {"label": "Bill number", "value": "(none)"}],
                   "fields": [{"key": "2.body.bill_number", "label": "Bill number", "type": "text", "value": None, "required": False},
                              {"key": "2.body.due_date", "label": "Due date", "type": "date", "value": "2026-12-01", "required": True}]}),
        item("PAYME6", "Payment from Salt & Pine Catering Co., $980.00", "980.00", ["Checking up $980.00", "Salt & Pine Catering Co. owes you $980.00 less"],
             state="needs_you", kind="payment", tier="password", reason="Payments, voids and journal entries are approved one at a time, with your password.",
             steps=[step(1, "/api/payments")], checks=[{**OK, "text": "The invoice it pays is open."}]),
        item("UNCLR7", "Expense: City Parking, $18.00", "18.00", ["Travel up $18.00", "Checking down $18.00"], state="unclear",
             reason="PraxeumBooks does not know yet whether this went through.", decided_by="ana", decided_at="2026-12-24T18:01:00+00:00",
             steps=[step(1, "/api/expenses", "unclear")]),
        item("DONEA8", "Expense: Astoria Hardware, $84.20", "84.20", ["Repairs up $84.20", "Visa up $84.20"], state="applied", decided_by="ana",
             decided_at="2026-12-23T15:12:00+00:00", steps=[step(1, "/api/expenses", "applied", [["transactions", 41]])]),
        item("NOTTH9", "Expense: Astoria Hardware, $84.20", "84.20", [], state="rejected", decided_by="ana", decided_at="2026-12-23T15:13:00+00:00"),
    ]


class Inbox:
    def __init__(self, items=None):
        self.items = usual() if items is None else items
        self.settings = {"paused": False, "batch_total": "10000", "password_from": None}
        self.rules = {}
        self.same, self.asked_about = None, []  # what a schedule bills this customer as well, for the invoice form
        self.connections = {}
        self.password = "right-pass"
        self.approve = lambda it, body: self._decided(it, "applied")
        self.calls = []  # (method, path, body) of every write
        self.role_refused = False

    def find(self, ref):
        return next((i for i in self.items if i["ref"] == ref), None)

    @staticmethod
    def _decided(it, state, reason=None):
        it.update(state=state, reason=reason, decided_by="ana", decided_at="2026-12-24T19:00:00+00:00", can_undo=state == "applied")
        return 200, it

    def handle(self, route):
        req, url = route.request, urlsplit(route.request.url)
        path = url.path.removeprefix("/api/edition")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = json.loads(req.post_data) if req.post_data else None
        if req.method != "GET":
            self.calls.append((req.method, path, body))
        status, said, *headers = self._answer(req.method, path, query, body)
        route.fulfill(status=status, json=said, headers=headers[0] if headers else {})

    def _answer(self, method, path, query, body):
        parts = path.strip("/").split("/")
        if parts[0] in ("ai", "documents", "folder"):  # an AI's and the papers' screens have stand-ins of their own (ai_fake, documents_fake)
            return 404, {"detail": "Not Found"}
        if path == "/count":
            if self.role_refused:
                return 403, {"detail": "Your role does not approve entries."}
            n = {s: sum(i["state"] == s for i in self.items) for s in ("ready", "needs_you", "failed", "unclear")}
            ready = n.pop("ready")
            return 200, {"ready": ready, "needs_you": sum(n.values()), "waiting": ready + sum(n.values())}
        if path == "/ask":
            return 404, {"detail": "Not Found"}
        if path == "/inbox":
            shut = ("applied", "rejected", "undone")
            items = [i for i in self.items if (i["state"] in shut) == (query["group"] == "done")]
            return 200, {"items": items, "paused": self.settings["paused"], "batch_most": 25, "batch_total": self.settings["batch_total"], "next": None}
        if path == "/settings":
            if method == "PUT":
                self.settings.update(body)
            return 200, self.settings
        if path == "/connections":
            return 200, self.connections
        if parts[0] == "connections":
            self.connections[parts[1]] = body["scope"]
            return 200, {"id": int(parts[1]), "scope": body["scope"]}
        if path == "/schedules":
            return 200, {"rules": self.rules, "a_day": 50}
        if path == "/schedules/same":
            self.asked_about.append(query)
            return 200, {"text": self.same}
        if parts[0] == "schedules":
            if parts[-1] == "skip":
                return 200, {}
            if body["mode"] == "auto" and body["password"] != self.password:
                return 403, {"detail": "That is not your password."}
            self.rules[parts[1]] = {k: v for k, v in body.items() if k != "password"}
            return 200, self.rules[parts[1]]
        if path == "/proposals/approve-batch":
            done = [self.approve(self.find(i["ref"]), body)[1] for i in body["items"]]
            return 200, {"batch": "B", "results": [{k: d[k] for k in ("ref", "state", "reason")} for d in done], "applied": sum(d["state"] == "applied" for d in done)}
        it = self.find(parts[1])
        if it is None:
            return 404, {"detail": "There is no such item in this company's Inbox."}
        if method == "GET":
            return 200, it
        if body and body.get("content_hash", it["content_hash"]) != it["content_hash"]:
            return 409, {"detail": "This item changed after it was shown to you. Look at it again."}
        what = parts[2]
        if what == "approve":
            if it["tier"] == "password" and body.get("password") != self.password:
                said = "That is not your password." if body.get("password") else "Enter your password to approve this."
                return 403, {"detail": said}, {"X-Edition-Password": "ask"}
            return self.approve(it, body)
        if what == "reject":
            self._decided(it, "rejected")
            return 200, {"ref": it["ref"], "state": "rejected"}
        if what == "undo":
            return self._decided(it, "undone")
        if what == "resolve":
            if body["went_through"]:
                return self._decided(it, "applied")
            return self._decided(it, "failed", "You said this did not go through.")
        if what == "change":
            for f in it["card"]["fields"]:
                f["value"] = body["fields"].get(f["key"], f["value"])
            it.update(state="ready", reason=None, content_hash="c" * 64, checks=[{**OK, "text": "The lines add up."}])
            return 200, it
        raise AssertionError((method, path))
