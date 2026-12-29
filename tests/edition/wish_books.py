"""A small shop's books for the assistant's tests: two customers called
Miller, vendors with habits, prices, a job, and recurring invoices."""

from datetime import date, timedelta

import pytest

from app import database
from app.services.settings_service import set_setting
from tests.edition.ask_ai import chosen

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


class Shop:
    def __init__(self, client, accounts):
        self.client = client
        self.account = {number: a.id for number, a in accounts.items()}

    def post(self, path, **body):
        made = self.client.post(path, json=body)
        assert made.status_code in (200, 201), f"{path}: {made.text}"
        return made.json()

    def customer(self, name, **more):
        return self.post("/api/customers", name=name, **more)["id"]

    def vendor(self, name, **more):
        return self.post("/api/vendors", name=name, **more)["id"]

    def spent(self, vendor, amount, days, category="6000", source="1000", **more):
        who = {"vendor_id": vendor} if isinstance(vendor, int) else {"payee": vendor}
        return self.post("/api/expenses", date=ago(days), expense_account_id=self.account[category], paid_from_account_id=self.account[source], amount=str(amount), **who, **more)

    def item(self, name, rate, **more):
        return self.post("/api/items", name=name, item_type="service", rate=str(rate), is_taxable=False, **more)["id"]

    def recurring(self, customer, start, rate, **more):
        return self.post("/api/recurring", customer_id=customer, frequency="monthly", start_date=start, lines=[{"description": "Upkeep", "quantity": 1, "rate": rate}], **more)["id"]

    def fill(self):
        self.miller = self.customer("Miller & Sons", email="ap@miller.test")
        self.jones = self.customer("Jones Bakery")
        self.shell, self.costco, self.elm = self.vendor("Shell"), self.vendor("Costco"), self.vendor("Elm Street Rentals")
        self.van = self.post("/api/accounts", name="Van", account_number="6951", account_type="expense")["id"]
        self.fuel = self.post("/api/accounts", name="Fuel", account_number="6961", account_type="expense")["id"]
        self.account |= {"6951": self.van, "6961": self.fuel}
        for days in (70, 40, 20):
            self.spent(self.shell, 31 + days, days, "6961")
            self.spent(self.costco, 60 + days, days, "6000")
        self.rent = self.post("/api/bills", vendor_id=self.elm, date=ago(30), bill_number="R-11", lines=[{"account_id": self.account["6000"], "amount": 1800}])["id"]
        with database.SessionLocal() as db:  # set up, and never used here
            for key, value in {"smtp_host": "127.0.0.1", "smtp_port": "9", "smtp_from_email": "books@our.test"}.items():
                set_setting(db, key, value)
            db.commit()
        self.consulting, self.honey = self.item("Consulting", 150), self.item("Honey", 9, description="Jar of honey")
        return self


@pytest.fixture
def shop(client, seed_accounts, monkeypatch):
    monkeypatch.setenv("SLOWBOOKS_AUTO_ENTER", "1")  # the suite has it at 0, and no schedule can be chosen then
    return Shop(client, seed_accounts).fill()


def prepares(fake):
    """The stand-in AI may prepare entries, and is asked over the real gate."""
    fake.use.now = {"off": False, "ready": True, "why": None, "where_text": "Stays on this computer", "prepares": True, "prepares_why": ""}
    return fake


@pytest.fixture
def helper(monkeypatch):
    return prepares(chosen("openai", monkeypatch))


@pytest.fixture(params=["openai", "anthropic", "gemini", "local"])
def any_helper(request, monkeypatch):
    return prepares(chosen(request.param, monkeypatch))
