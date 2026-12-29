"""/api/edition/month as the server has it, kept in memory, for the screen's
tests. The figures are only there to be shown."""

import json
from urllib.parse import urlsplit


def line(key, title, text, state="left", n=1, go="#/banking", **more):
    return {"key": key, "title": title, "state": state, "text": text, "n": n, "go": go and {"hash": go, "text": "Go"}, "amount": None, "seen": str(n), "note": None, "by": None, "at": None, "always": False} | more


def number(key, value, hash_="#/reports/profit-loss?start_date=2026-11-01&end_date=2026-11-30"):
    return {"key": key, "value": value, "hash": hash_}


class Month:
    def __init__(self):
        self.items = [
            line("bank:3", "Checking", "Last finished: Nov 24.", go="#/banking/3"),
            line("bills_due", "Bills to pay", "2 bills are past the day to pay: $310.00.", n=2, go="#/bills", amount="310.00", seen="310.00"),
            line("receipts", "Receipts", "7 payments and bills have no receipt, from $75.00 up.", n=7, go=None),
            line("bank:4", "Savings", "Checked against the statement of Nov 30.", "done", 0, "#/banking/4"),
            line("sales_tax", "Sales tax", "You owed the state $412.00 on November 30.", "info", 1, "#/sales-tax", amount="412.00"),
        ]
        self.rows = [
            {"key": "gone:" + "a" * 16, "text": "Nothing to Elm <b>Street</b> this month. It was there in each of the last 5 months, about $1,800.00.", "amount": "1800.00", "hash": "#/vendors", "always": True, "payee": "Elm <b>Street</b>"},
            {"key": "amount:expense:12", "text": "Shell: $420.00. Usually about $60.00 (7 times since January).", "amount": "420.00", "hash": "#/expenses/12", "always": False},
        ]
        self.papers = [{"key": f"expense:{n}", "date": f"2026-11-{n:02d}", "payee": "Shell" if n % 2 else "", "payee_key": "b" * 16 if n % 2 else None, "amount": f"{900 - n}.00", "account": "Fuel", "hash": f"#/expenses/{n}"} for n in range(1, 8)]
        self.signoff = {"state": "none", "by": None, "at": None, "note": None, "sentence": "", "open": [], "changed": None, "may": True, "seen": "s" * 64}
        self.check = {"ok": True, "differences": 0, "not_checked": 0, "sentence": "No difference was found. 11 of 21 checks cannot look back to November 30: they were made for today."}
        self.over, self.line, self.weeks = True, True, None
        self.from_, self.never, self.gone = "75.00", [], []
        self.refuses = {}  # {what: (status, sentence)}
        self.calls = []

    def page(self, month):
        parts = [["You earned ", number("earned", "12300.00"), " and spent ", number("spent", "9850.00"), ". ", number("left", "2450.00"), " is left, ", number("left_change", "550.00"), " more than in October."], ["Customers owed you ", number("customers", "5400.00", "#/reports/ar-aging?as_of_date=2026-11-30"), "."]]
        return {"month": month, "label": "November 2026" if month == "2026-11" else month, "name": "November", "over": self.over, "months": [{"month": "2026-12", "label": "December 2026"}, {"month": "2026-11", "label": "November 2026"}],
                "look": {"basis": "Counted by the date of each invoice and bill, paid or not.", "parts": parts, "figures": {"earned": "12300.00"}}, "items": self.items, "signoff": self.signoff, "line": self.line, "weeks": self.weeks}  # fmt: skip

    def handle(self, route):
        req = route.request
        month, _, what = urlsplit(req.url).path.removeprefix("/api/edition/month/").partition("/")
        body = json.loads(req.post_data) if req.post_data else None
        if req.method != "GET":
            self.calls.append((what or month, body))
        status, said = self.refuses.get(what or month) or (200, self._answer(req.method, month, what, body))
        return route.fulfill(status=status, json={"detail": said} if status != 200 else said)

    def _answer(self, method, month, what, body):
        if method == "GET":
            return {"": lambda: self.page(month), "papers": lambda: {"from": self.from_, "rows": self.papers, "more": 0, "never": self.never},
                    "unusual": lambda: {"rows": self.rows, "more": 0, "over": self.gone}, "books-check": lambda: self.check}[what]()  # fmt: skip
        if month == "settings":
            self.line = body.get("line", self.line)
            self.from_ = body.get("receipt_from", self.from_)
            return {"receipt_from": self.from_, "line": self.line}
        if what == "sign":
            self.signoff = self.signoff | {"state": "signed", "by": "anna", "at": "2026-12-09T12:00:00+00:00", "note": body["note"], "sentence": "Signed off by anna on Dec 9.", "open": [i["title"] for i in self.items if i["state"] == "left"]}
            return self.signoff
        self._mark(**body)
        return {}

    def _mark(self, item, state, always=False, seen=None, note=None):
        for i in self.items:
            if i["key"] == item:
                i.update(state="done" if always and state else "fine" if state else "left", note=note, by="anna", at="2026-12-09T12:00:00+00:00", always=bool(always and state))
        if item.startswith("payee:"):
            self.never = [{"key": item, "name": note}] if state else []
            self.papers = [p for p in self.papers if p["payee_key"] != item[6:]] if state else Month().papers
        elif item.startswith("expense:"):
            self.papers = [p for p in Month().papers if not state or p["key"] != item]
        elif state == "gone" or always:
            self.gone = [{"key": item, "name": note}] if state else []
            self.rows = [r for r in Month().rows if not state or r["key"] != item]
        else:
            self.rows = [r for r in Month().rows if not state or r["key"] != item]
