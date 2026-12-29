"""A made-up garden shop with a year whose answers are known, entered through
the app. Beside it goes a notebook: every amount written down once more, in
plain numbers, to compute the month a second way. Not a test itself."""

import calendar
from collections import defaultdict
from datetime import date
from decimal import Decimal

TODAY = date(2026, 12, 9)
MONTHS = [*(f"2025-{n:02d}" for n in (11, 12)), *(f"2026-{n:02d}" for n in range(1, 12))]
NOV = "/api/edition/month/2026-11"


class Shop:
    def __init__(self, client, db=None):
        self.client, self.db = client, db
        accounts = client.get("/api/accounts").json()
        self.ids = {a["account_number"]: a["id"] for a in accounts if a["account_number"]}
        self.bank = self.ids["1000"]
        self.card = self.post("/api/accounts", account_number="2990", name="Business Visa", account_type="liability", detail_type="credit_card", bank_kind="credit_card")["id"]
        self.rent, self.fuel, self.power, self.tools = (self.account(n, name) for n, name in (("6901", "Rent"), ("6902", "Fuel"), ("6903", "Utilities"), ("6904", "Small tools")))
        self.sales, self.advice = (self.account(n, name, "income") for n, name in (("4901", "Plants"), ("4902", "Advice")))
        self.names = {self.rent: "Rent", self.fuel: "Fuel", self.power: "Utilities", self.tools: "Small tools", self.sales: "Plants", self.advice: "Advice"}
        self.items = {a: self.post("/api/items", name=f"{self.names[a]}, sold", item_type="service", rate=1, income_account_id=a)["id"] for a in (self.sales, self.advice)}
        self.customers, self.vendors = {}, {}
        # the notebook
        self.earned = {"accrual": defaultdict(Decimal), "cash": defaultdict(Decimal)}  # (month, account)
        self.spent = {"accrual": defaultdict(Decimal), "cash": defaultdict(Decimal)}
        self.in_bank, self.on_card = [], []  # (day, amount)
        self.owed, self.owe = {}, {}  # {id: [day, due, amount, [(day, paid)], account]}

    # -- the app

    def post(self, path, **body):
        answer = self.client.post(path, json=body)
        assert answer.status_code in (200, 201), (path, answer.text)
        return answer.json()

    def put(self, path, **body):
        answer = self.client.put(path, json=body)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    def get(self, path, status=200, **query):
        answer = self.client.get(path, params=query)
        assert answer.status_code == status, (path, answer.text)
        return answer.json()

    def account(self, number, name, kind="expense") -> int:
        return self.post("/api/accounts", account_number=number, name=name, account_type=kind)["id"]

    def customer(self, name) -> int:
        if name not in self.customers:
            self.customers[name] = self.post("/api/customers", name=name, email=f"{name.split()[0].lower()}@shop.test")["id"]
        return self.customers[name]

    def vendor(self, name) -> int:
        if name not in self.vendors:
            self.vendors[name] = self.post("/api/vendors", name=name)["id"]
        return self.vendors[name]

    # -- an entry, and the note of it

    def _note(self, side, account, day, amount, *bases):
        for basis in bases:
            side[basis][day[:7], account] += Decimal(str(amount))

    def invoice(self, name, day, amount, account=None, due=None, **more) -> dict:
        account = account or self.sales
        made = self.post("/api/invoices", customer_id=self.customer(name), date=day, due_date=due or day, lines=[{"item_id": self.items[account], "description": "x", "quantity": 1, "rate": amount}], **more)
        self.owed[made["id"]] = [day, due or day, Decimal(str(amount)), [], account]
        self._note(self.earned, account, day, amount, "accrual")
        return made

    def paid(self, name, day, amount, *invoices, to=None) -> dict:
        """A payment, for these invoices in turn."""
        left, parts = Decimal(str(amount)), []
        for i in invoices:
            part = min(left, self.owed[i][2] - sum(p for _, p in self.owed[i][3]))
            parts.append({"invoice_id": i, "amount": str(part)})
            self.owed[i][3].append((day, part))
            self._note(self.earned, self.owed[i][4], day, part, "cash")
            left -= part
        self.in_bank.append((day, Decimal(str(amount))))
        return self.post("/api/payments", customer_id=self.customer(name), date=day, amount=str(amount), deposit_to_account_id=to or self.bank, allocations=parts)

    def expense(self, payee, day, amount, account, by=None, vendor=True, **more) -> dict:
        who = {"vendor_id": self.vendor(payee)} if vendor else {"payee": payee}
        made = self.post("/api/expenses", date=day, expense_account_id=account, paid_from_account_id=by or self.bank, amount=amount, **who, **more)
        self._note(self.spent, account, day, amount, "accrual", "cash")
        (self.on_card if by == self.card else self.in_bank).append((day, Decimal(str(amount)) * (1 if by == self.card else -1)))
        return made

    def bill(self, name, day, amount, account, due=None) -> dict:
        made = self.post("/api/bills", vendor_id=self.vendor(name), date=day, due_date=due or day, bill_number=f"B{len(self.owe) + 1}", lines=[{"account_id": account, "description": "x", "quantity": 1, "rate": amount}])
        self.owe[made["id"]] = [day, due or day, Decimal(str(amount)), [], account]
        self._note(self.spent, account, day, amount, "accrual")
        return made

    def pay(self, name, day, bill) -> dict:
        amount = self.owe[bill][2]
        self.owe[bill][3].append((day, amount))
        self._note(self.spent, self.owe[bill][4], day, amount, "cash")
        self.in_bank.append((day, -amount))
        return self.post("/api/bill-payments", vendor_id=self.vendor(name), date=day, amount=str(amount), allocations=[{"bill_id": bill, "amount": str(amount)}])

    def start(self, day="2025-10-31", amount=10000):
        self.post("/api/journal", date=day, description="Start", lines=[{"account_id": self.bank, "debit": str(amount), "credit": "0"}, {"account_id": self.ids["3000"], "debit": "0", "credit": str(amount)}])
        self.in_bank.append((day, Decimal(amount)))
        return self

    def reconcile(self, account, day, finish=True) -> int:
        """With everything there is up to that day ticked."""
        made = self.post("/api/banking/reconciliations", account_id=account, statement_date=day, statement_balance="0")["id"]
        self.put(f"/api/banking/reconciliations/{made}", statement_balance=str(self.get("/api/banking/ledger-balance", account_id=account, as_of=day)["balance"]))
        if finish:
            self.post(f"/api/banking/reconciliations/{made}/mark-all")
            self.post(f"/api/banking/reconciliations/{made}/complete")
        return made

    # -- the year

    def year(self):
        """Thirteen months much alike, and a November with something of
        everything."""
        self.start()
        self.old_invoices = {}
        before = None
        for n, k in enumerate(MONTHS):
            last = calendar.monthrange(int(k[:4]), int(k[5:]))[1]
            november = k == "2026-11"
            sold = self.invoice("Miller Farm", f"{k}-03", 2000 + 10 * n, due=f"{k}-{last}")["id"]
            self.invoice("Birch Cafe", f"{k}-05", "150.25", self.advice, due=f"{k}-20") if november else None
            if before:  # each is paid in the month after
                self.paid("Miller Farm", f"{k}-12", self.owed[before][2], before)
            before = self.old_invoices[k] = sold
            self.expense("Shell", f"{k}-06", 420 if november else 55 + n % 3, self.fuel, by=self.card)
            if not november:
                self.expense("Elm Street Rentals", f"{k}-01", 1800, self.rent, vendor=False)
                lamp = self.bill("City Power", f"{k}-08", 200 + n * 5, self.power, due=f"{k}-22")["id"]
                self.pay("City Power", f"{k}-22", lamp)
        self.expense("Quarry Tools", "2026-11-09", "612.40", self.tools)
        self.late_bill = self.bill("City Power", "2026-11-08", 900, self.power, due="2026-11-22")["id"]
        return self

    # -- the same figures once more, from the notebook

    def total(self, side, month, basis="accrual") -> Decimal:
        return sum((a for (k, _), a in side[basis].items() if k == month), Decimal(0))

    def balance(self, notes, day) -> Decimal:
        return sum((a for on, a in notes if on <= day), Decimal(0))

    def open_on(self, docs, day) -> list:
        """[(due, what was not paid by then)]"""
        rows = [(due, amount - sum(p for on, p in paid if on <= day)) for made, due, amount, paid, _ in docs.values() if made <= day]
        return [r for r in rows if r[1]]

    # -- the page

    def page(self, month="2026-11", client=None) -> dict:
        answer = (client or self.client).get(f"/api/edition/month/{month}")
        assert answer.status_code == 200, answer.text
        return answer.json()

    def items_of(self, month="2026-11", client=None) -> dict:
        return {i["key"]: i for i in self.page(month, client)["items"]}

    def mark(self, item, state, month="2026-11", status=200, **more):
        answer = self.client.put(f"/api/edition/month/{month}/marks", json={"item": item, "state": state, **more})
        assert answer.status_code == status, answer.text
        return answer.json()

    def sign(self, month="2026-11", status=200, note="Known", client=None, seen=None):
        client = client or self.client
        seen = seen or self.page(month, client)["signoff"]["seen"]
        answer = client.post(f"/api/edition/month/{month}/sign", json={"seen": seen, "note": note})
        assert answer.status_code == status, answer.text
        return answer.json()

    def signed(self, month="2026-11", client=None) -> dict:
        return self.page(month, client)["signoff"]


def said(look) -> list[str]:
    """The sentences as they are read."""
    def words(p):
        return p if isinstance(p, str) else f"${Decimal(p['value']):,.2f}".replace("$-", "-$")

    return ["".join(map(words, parts)) for parts in look["parts"]]


def at_random(shop: Shop, seed: int, n: int = 45) -> Shop:
    """Entries of every kind over four months, some paid in part, some void."""
    import random

    r = random.Random(seed)
    shop.start("2026-07-31", 5000)
    open_, bills = {}, []
    for _ in range(n):
        day = f"2026-{r.choice([8, 9, 10, 11]):02d}-{r.randint(1, 28):02d}"
        amount = Decimal(r.randint(100, 90000)) / 100
        kind = r.choice(["invoice", "invoice", "paid", "expense", "expense", "card", "bill", "pay", "void"])
        if kind == "invoice":
            made = shop.invoice(who := r.choice(["Ash", "Birch", "Cedar"]), day, str(amount), r.choice([shop.sales, shop.advice]), due=f"{day[:8]}28")
            open_.setdefault(who, []).append(made["id"])
        elif kind == "paid" and open_:
            who = r.choice(sorted(open_))
            i = open_[who][-1]
            left = shop.owed[i][2] - sum(p for _, p in shop.owed[i][3])
            if left > 1:
                on = max(day, shop.owed[i][0])
                shop.paid(who, on, r.choice([left, (left / 3).quantize(Decimal("0.01"))]), i)
        elif kind in ("expense", "card"):
            shop.expense(r.choice(["Shell", "Costco", "Quarry Tools"]), day, str(amount), r.choice([shop.rent, shop.fuel, shop.power]), by=shop.card if kind == "card" else None)
        elif kind == "bill":
            bills.append((made := shop.bill("City Power", day, str(amount), shop.power))["id"])
        elif kind == "pay" and bills:
            shop.pay("City Power", max(day, shop.owe[bills[-1]][0]), bills.pop())
        elif kind == "void":  # entered and voided: nothing to note
            made = shop.post("/api/expenses", date=day, expense_account_id=shop.fuel, paid_from_account_id=shop.bank, amount=str(amount), payee="Mistake")
            shop.post(f"/api/expenses/{made['id']}/void")
    return shop
