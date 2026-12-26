"""A company with a checking account, a card and statements for them. Not a
test itself: test_statements.py and its neighbors use it."""

from datetime import date
from decimal import Decimal as D

from app.edition import statements
from app.edition.reading import statement as paper

NEVER = date(2026, 9, 1), date(2026, 9, 30)


def reading(rows, last4="4417", card=None, opening="1000.00", days=NEVER, **more) -> paper.Account:
    """A statement as it was read, its sums right: rows are (day, amount,
    words) or (day, amount, words, check number)."""
    lines, sign = [], -1 if card else 1
    for n, (on, amount, words, *check) in enumerate(rows, 1):
        value = D(amount)
        lines.append(paper.Line(n, 1, 100.0 + 12 * n, date.fromisoformat(on), words, words, value, None, check[0] if check else None, printed=value * sign, signed=True))
    closing = D(opening) + sign * sum((ln.amount for ln in lines), D(0))
    return paper.Account(**{"last4": last4, "card": card, "start": days[0], "end": days[1], "opening": D(opening), "closing": closing, "lines": lines, **more})


class Books:
    def __init__(self, client, db):
        self.client, self.db, self.papers = client, db, 0
        accounts = client.get("/api/accounts").json()
        self.ids = {a["account_number"]: a["id"] for a in accounts if a["account_number"]}
        self.bank = self.ids["1000"]
        self.spend = [a["id"] for a in accounts if a["account_type"] == "expense"][:4]
        self.checking = self.post("/api/banking/accounts", name="Checking", account_id=self.bank, last_four="4417")["id"]
        ledger = self.post("/api/accounts", account_number="2990", name="Business Card", account_type="liability", detail_type="credit_card", bank_kind="credit_card")["id"]
        self.card_ledger = ledger
        self.card = self.post("/api/banking/accounts", name="Business Card", account_id=ledger, last_four="5521")["id"]

    def post(self, path, **body):
        answer = self.client.post(path, json=body)
        assert answer.status_code in (200, 201), (path, answer.text)
        return answer.json()

    def spent(self, on, amount, payee, **more):
        """An expense entered by hand."""
        body = {"date": on, "expense_account_id": self.spend[0], "paid_from_account_id": self.bank, "amount": amount, "payee": payee, **more}
        return self.post("/api/expenses", **body)

    def feed(self, *rows, source="simplefin", account=None):
        """(day, amount, name) as a bank feed brings them, each time with the same id."""
        from app.services.ofx_import import import_transactions

        lines = [{"fitid": f"{source}-{on}-{a}-{n}", "date": date.fromisoformat(on), "amount": D(a), "payee": name, "memo": ""} for n, (on, a, name) in enumerate(rows)]
        said = import_transactions(self.db, account or self.checking, lines, source)
        self.db.commit()
        return said

    def page(self, account=None) -> list:
        self.db.expire_all()
        return self.client.get("/api/banking/transactions", params={"bank_account_id": account or self.checking}).json()

    def statement(self, *rows, account=None, **more) -> str:
        self.papers += 1
        return statements.propose(f"PAPER{self.papers}", reading(rows, **more), account, "admin")

    def see(self, ref) -> dict:
        answer = self.client.get(f"/api/edition/statements/{ref}")
        assert answer.status_code == 200, answer.text
        return answer.json()

    def line(self, ref, n) -> dict:
        return next(ln for ln in self.see(ref)["lines"] if ln["n"] == n)

    def say(self, ref, *changes, ok=200, **more):
        answer = self.client.post(f"/api/edition/statements/{ref}/lines", json={"content_hash": self.see(ref)["content_hash"], "changes": list(changes), **more})
        assert answer.status_code == ok, answer.text
        return answer.json()

    def yes(self, ref, ok=200):
        answer = self.client.post(f"/api/edition/proposals/{ref}/approve", json={"content_hash": self.see(ref)["content_hash"]})
        assert answer.status_code == ok, answer.text
        return answer.json()

    def undo(self, ref, ok=200):
        answer = self.client.post(f"/api/edition/proposals/{ref}/undo")
        assert answer.status_code == ok, answer.text
        return answer.json()

    def balance(self, account=None) -> D:
        """What the books say the account holds."""
        return D(str(self.client.get("/api/banking/ledger-balance", params={"account_id": account or self.bank}).json()["balance"]))
