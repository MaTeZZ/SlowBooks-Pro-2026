"""A small company with what real books have in them: two years, a void
invoice, a draft, a voided payment, a refund, euros, a journal entry. The
assistant's answers are held against it."""

import pytest

THIS, LAST = 2026, 2025


class Books:
    def __init__(self, client, accounts):
        self.client = client
        self.account = {number: a.id for number, a in accounts.items()}

    def post(self, path, **body):
        made = self.client.post(path, json=body)
        assert made.status_code in (200, 201), f"{path}: {made.text}"
        return made.json()

    def get(self, path, **query):
        found = self.client.get(path, params=query)
        assert found.status_code == 200, found.text
        return found.json()

    def invoice(self, customer, day, amount, **more):
        return self.post("/api/invoices", customer_id=customer, date=day,
                         lines=[{"description": "Work", "quantity": 1, "rate": amount}], **more)

    def bill(self, vendor, day, amount, account, **more):
        return self.post("/api/bills", vendor_id=vendor, date=day,
                         lines=[{"description": "Goods", "quantity": 1, "rate": amount, "account_id": self.account[account]}], **more)

    def fill(self):
        self.ann = self.post("/api/customers", name="Ann's Bakery", email="ann@bakery.test")["id"]
        self.bob = self.post("/api/customers", name="Bob Builders")["id"]
        self.zeta = self.post("/api/vendors", name="Zeta Fuel")["id"]
        self.lumen = self.post("/api/vendors", name="Lumen GmbH")["id"]
        # sales: 1,000 last year; this year 500, 300 (unpaid), EUR 100 at 1.20
        old = self.invoice(self.ann, f"{LAST}-06-10", 1000)
        self.post("/api/payments", customer_id=self.ann, date=f"{LAST}-07-01", amount=1000, allocations=[{"invoice_id": old["id"], "amount": 1000}])
        paid = self.invoice(self.ann, f"{THIS}-02-10", 500)
        self.post("/api/payments", customer_id=self.ann, date=f"{THIS}-03-01", amount=500, allocations=[{"invoice_id": paid["id"], "amount": 500}])
        self.invoice(self.bob, f"{THIS}-03-05", 300)
        self.invoice(self.bob, f"{THIS}-04-05", 100, currency="EUR", exchange_rate="1.20")
        void = self.invoice(self.bob, f"{THIS}-05-05", 7000)
        self.post(f"/api/invoices/{void['id']}/void")
        # taken twice by mistake; the second was voided
        twice = self.post("/api/payments", customer_id=self.ann, date=f"{THIS}-03-02", amount=500, allocations=[])
        self.post(f"/api/payments/{twice['id']}/void")
        self.post("/api/credit-memos", customer_id=self.ann, date=f"{THIS}-03-20", lines=[{"description": "Returned", "quantity": 1, "rate": 50}])
        # costs: 80 and 40 of fuel by bill, 25 from the bank, EUR 10 at 1.20; one void
        bill = self.bill(self.zeta, f"{THIS}-02-02", 80, "6000")
        self.post("/api/bill-payments", vendor_id=self.zeta, date=f"{THIS}-02-20", amount=80, allocations=[{"bill_id": bill["id"], "amount": 80}])
        self.bill(self.zeta, f"{THIS}-03-02", 40, "6000")
        self.bill(self.lumen, f"{THIS}-03-03", 10, "6000", currency="EUR", exchange_rate="1.20")
        wrong = self.bill(self.zeta, f"{THIS}-03-04", 9000, "6000")
        self.post(f"/api/bills/{wrong['id']}/void")
        self.post("/api/expenses", date=f"{THIS}-04-01", expense_account_id=self.account["6000"], paid_from_account_id=self.account["1000"], amount="25", payee="Corner Gas")
        return self


@pytest.fixture
def books(client, seed_accounts):
    return Books(client, seed_accounts).fill()
