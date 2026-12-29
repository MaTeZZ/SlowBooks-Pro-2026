"""/api/edition/reminders as the contract has it, kept in memory, for the
screens' tests. What the server itself does is tested against the server."""

import hashlib
import json
from urllib.parse import urlsplit

from tests.edition.inbox_fake import item

PLAIN = "Hello {name},\n\nOur records show Invoice {number} for {balance}, due on {due}, is still open. If you have already sent payment, thank you and please disregard this note. A copy is attached.\n\n{also}Thank you,\nHarbor Consulting"
DAY = {40: "Nov 19, 2026", 19: "Dec 10, 2026", 5: "Dec 24, 2026"}


def _hash(x):
    x["hash"] = hashlib.sha256((x["subject"] + x["body"]).encode()).hexdigest()
    return x


def letter(n, customer, balance, days, **more):
    number = more.get("number", str(1000 + n))
    others = more.get("others", [])
    also = f"Also open: {'; '.join('Invoice {number}, {balance}, due {due_date}'.format(**o) for o in others)}.\n\n" if others else ""
    return _hash({
        "invoice_id": n, "rule_id": 2, "number": number, "customer": customer, "customer_id": n, "about": None, "balance": balance,
        "balance_text": f"${float(balance):,.2f}", "due_date": "2026-12-10", "days": days, "nth": "1st", "to": f"ap{n}@customer.test", "copies": [],
        "subject": f"Friendly reminder: Invoice {number}",
        "body": PLAIN.format(name=customer, number=number, balance=f"${float(balance):,.2f}", due=DAY.get(days, "Dec 1, 2026"), also=also),
        "how": "plain", "picked": True, "why": None, "error": None, "others": others,
    } | more)  # fmt: skip


def usual():
    return [
        letter(1, "Miller & Sons", "1250.00", 40, nth="2nd", copies=["office@miller.test"], others=[{"number": "1007", "balance": "$200.00", "due_date": "Dec 3, 2026"}]),
        letter(2, "Quarry <b>Tools</b>", "800.00", 19),
        letter(3, "Elm House", "2000.00", 19, about="Flat 1", picked=False, why="Did they get this invoice? It was never marked as sent."),
    ]


def left():
    row = {"number": "1011", "customer": "Doubtful Ltd", "customer_id": 11, "balance_text": "$90.00", "days": 33}
    return [
        {**row, "invoice_id": 11, "code": "hold", "why": "There is a dispute."},
        {**row, "invoice_id": 12, "number": "1012", "customer": "No Mail Inc", "code": "nobody", "why": "No email address on file."},
    ]


def money():
    """"Money from customers": a line that is clear, and two that are not."""
    line = {"bank": "Checking", "hash": "#/banking/7"}
    return {
        "n": 2, "more": 3,
        "offers": [line | {"line": 41, "customer": "Quarry <b>Tools</b>", "amount": "1250.00", "date": "2026-12-22", "words": "ACH CREDIT QUARRY <i>TOOLS</i> 0099", "why": "Invoice 1001 to Quarry <b>Tools</b> is open for just this amount."}],
        "asks": [
            line | {"line": 42, "amount": "500.00", "date": "2026-12-23", "words": "MOBILE DEPOSIT", "why": "Invoice 1004 to Miller and Invoice 1006 to Birch Cafe are open for this amount."},
            line | {"line": 43, "amount": "90.00", "date": "2026-12-24", "words": "MILLER", "why": "Miller owes you $500.00, which is another amount."},
        ],
    }  # fmt: skip


class Reminders:
    def __init__(self, letters=None, left_out=None, money=None, **more):
        self.money = money
        self.letters = usual() if letters is None else letters
        self.left = left() if left_out is None else left_out
        self.state = {"off": None, "gap": 7, "on": True, "kinder": False, "where_text": "", "most": 25} | more
        self.calls, self.outcome, self.refuses, self.quiet = [], {}, {}, False

    def answers(self, path):
        return path == "/api/edition/reminders" or path.startswith("/api/edition/reminders/")

    def card(self):
        return self._late() | ({"money": self.money} if self.money else {})

    def _late(self):
        if not self.letters or self.state["off"] or self.quiet:
            return {}
        return {"reminders": {"n": 1, "count": len(self.letters), "amount": f"{sum(float(x['balance']) for x in self.letters):.2f}", "oldest": max(x["days"] for x in self.letters)}}

    def handle(self, route):
        req, path = route.request, urlsplit(route.request.url).path.removeprefix("/api/edition/reminders").strip("/")
        body = json.loads(req.post_data) if req.post_data else None
        if req.method != "GET":
            self.calls.append((req.method, path, body))
        status, said = self._answer(req.method, path, body)
        route.fulfill(status=status, json=said)

    def _answer(self, method, path, body):
        if (method, path) in self.refuses:
            return self.refuses[method, path]
        if method == "GET":
            return 200, {**self.state, "letters": self.letters if not self.state["off"] else [], "left": self.left if not self.state["off"] else []}
        if path == "not-now":
            self.quiet = True
            return 200, {"until": "2027-01-05"}
        if path == "settings":
            self.state.update(body)
            if "on" in body:
                self.state["off"] = None if body["on"] else {"code": "ours", "text": "You turned off the reminders that PraxeumBooks writes for you."}
            return 200, {"on": self.state["on"], "gap": self.state["gap"]}
        if path == "send":
            said = []
            for p in body["letters"]:
                x = next(x for x in self.letters if x["invoice_id"] == p["invoice_id"])
                state, reason = self.outcome.get(p["invoice_id"], ("sent", None)) if x["hash"] == p["hash"] else ("not_sent", "It changed after it was shown to you. Look at it again.")
                said.append({"invoice_id": p["invoice_id"], "state": state, "reason": reason})
                if state != "failed":
                    self.letters = [y for y in self.letters if y is not x]
            return 200, {"results": said}
        if path == "kinder" and method == "POST":
            return 200, {"texts": [{"rule_id": 2, "label": "3 days overdue", "why": None, "subject": "A small note about {{ invoice_number }}", "body": "Hello {{ customer_name }}",
                                    "example": {"subject": "A small note about 1001", "body": "Hello Miller & Sons,\n\nThis is just a kind note."}}]}  # fmt: skip
        if path == "kinder":
            for x in self.letters:
                x.update(subject=body["subject"], body=body["body"], how="ai")
                _hash(x)
            return 200, {"letters": len(self.letters)}
        n = int(path.split("/")[0])
        x = next((x for x in self.letters if x["invoice_id"] == n), None)
        if path.endswith("/hold"):
            if method == "DELETE":
                self.left = [y for y in self.left if y["invoice_id"] != n]
            else:
                self.letters = [y for y in self.letters if y is not x]
                self.left.append({**{k: x[k] for k in ("invoice_id", "number", "customer", "customer_id", "balance_text", "days")}, "code": "hold", "why": "There is a dispute."})
            return 200, {"held": method == "POST"}
        if body.get("plain"):
            x.update(letter(n, x["customer"], x["balance"], x["days"], others=x["others"]), how="plain")
            return 200, x
        if body["hash"] != x["hash"]:
            return 409, {"detail": "It changed after it was shown to you. Look at it again."}
        x.update(subject=body["subject"], body=body["body"], how="person")
        return 200, _hash(x)


class Both:
    """The Inbox and the reminders behind one address."""

    def __init__(self, inbox, reminders):
        self.inbox, self.reminders = inbox, reminders

    def handle(self, route):
        path = urlsplit(route.request.url).path
        if "/reminders/money/" in path:
            return self._receive(route, int(path.rsplit("/", 1)[1]))
        if self.reminders.answers(path):
            return self.reminders.handle(route)
        if path in ("/api/edition/inbox", "/api/edition/count"):
            return self._with_the_card(route, path)
        return self.inbox.handle(route)

    def _receive(self, route, line):
        """The payment as a card, and its line is said no more."""
        self.reminders.calls.append(("POST", f"money/{line}", None))
        money = self.reminders.money
        if refused := self.reminders.refuses.get(("POST", "money")):
            return route.fulfill(status=refused[0], json=refused[1])
        (x,) = [o for o in money["offers"] if o["line"] == line]
        money.update(offers=[], n=money["n"] - 1)
        self.inbox.items.append(item("PAY234", f"Payment from {x['customer']}, $1,250.00", x["amount"], ["Invoice 1001 is paid."], origin="bank", kind="payment", tier="password", state="needs_you", proposer="anna",
                                     note=x["words"], reason="Payments, voids and journal entries are approved one at a time, with your password."))  # fmt: skip
        return route.fulfill(status=200, json={"item": "PAY234", "again": False})

    def _with_the_card(self, route, path):
        query = {"group": "done" if "group=done" in route.request.url else "open"}
        status, said, *_ = self.inbox._answer("GET", path.removeprefix("/api/edition"), query, None)
        more = self.reminders.card()
        if path.endswith("inbox"):
            said = {**said, "more": more}
        else:
            said = {**said, "waiting": said["waiting"] + sum(m["n"] for m in more.values())}
        route.fulfill(status=status, json=said)
