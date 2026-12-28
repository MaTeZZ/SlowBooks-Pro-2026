"""A made-up workshop with contractors of every sort and three people on the
payroll, entered through the app. Not a test itself: test_tax_*.py use it."""

import calendar
from datetime import date

TODAY = date(2027, 1, 20)


class Workshop:
    def __init__(self, client, db):
        self.client, self.db = client, db
        accounts = client.get("/api/accounts").json()
        self.ids = {a["account_number"]: a["id"] for a in accounts if a["account_number"]}
        self.rent, self.work = self.ids["6500"], self.ids["5300"]
        self.supplies = self.ids["6400"]
        self.card = self.post("/api/accounts", account_number="2990", name="Business Visa", account_type="liability", detail_type="credit_card", bank_kind="credit_card")["id"]
        self.paypal = self.post("/api/accounts", account_number="1090", name="PayPal", account_type="asset", detail_type="bank", bank_kind="bank")["id"]
        self.put("/api/settings", company_name="Harbor Light Woodworks", company_address1="1 Test Street", company_address2="Suite 9", company_city="Fresno", company_state="California",
                 company_zip="93650", company_phone="555-0100", company_tax_id="12-3456789")  # fmt: skip
        self.vendors, self.n = {}, 0
        self.starts()

    def starts(self, on="2025-12-31"):
        """The books begin with money in the bank, before the year does."""
        self.post("/api/journal", date=on, description="Start", lines=[{"account_id": self.ids["1000"], "debit": "1000", "credit": "0"}, {"account_id": self.ids["3000"], "debit": "0", "credit": "1000"}])

    def post(self, path, **body):
        answer = self.client.post(path, json=body)
        assert answer.status_code in (200, 201), (path, answer.text)
        return answer.json()

    def put(self, path, **body):
        answer = self.client.put(path, json=body)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    def get(self, path, status=200):
        answer = self.client.get(f"/api/edition/tax/{path}")
        assert answer.status_code == status, (path, answer.text)
        return answer.json()

    # -- contractors

    def vendor(self, name, **more) -> int:
        home = {"address1": "5 Fake Road", "city": "Reno", "state": "NV", "zip": "89501"}
        self.vendors[name] = self.post("/api/vendors", **({"name": name, "is_1099_vendor": True, "w9_on_file": True, "tax_id": f"{len(self.vendors) + 10}-7654321"} | home | more))["id"]
        return self.vendors[name]

    def bill(self, name, amount, on="2026-04-02", account=None, by=None, number=None):
        """A bill, and the payment of it."""
        self.n += 1
        vendor = self.vendors[name]
        bill = self.post("/api/bills", vendor_id=vendor, bill_number=f"B{self.n}", date=on, lines=[{"account_id": account or self.work, "description": "x", "quantity": 1, "rate": amount}])
        self.post("/api/bill-payments", vendor_id=vendor, date=on, amount=amount, check_number=number, pay_from_account_id=by, allocations=[{"bill_id": bill["id"], "amount": amount}])

    def expense(self, name, amount, on="2026-05-02", account=None, by=None, **more):
        return self.post("/api/expenses", date=on, vendor_id=self.vendors[name], expense_account_id=account or self.work, paid_from_account_id=by or self.ids["1000"], amount=amount, **more)

    def everybody(self):
        self.vendor("Nora Finch", tax_id="123-45-6789")
        self.bill("Nora Finch", "2100.00", "2026-03-04", number="1044")
        self.expense("Nora Finch", "2100.00", "2026-07-19")
        self.expense("Nora Finch", "300.00", "2026-08-01", by=self.card)
        self.vendor("Tomas Reed", company="Reed Finishing", tax_id=None, w9_on_file=False, zip=None)
        self.bill("Tomas Reed", "2950.00")
        self.vendor("Pier 9 Storage", is_1099_vendor=False, tax_id=None, w9_on_file=False)
        self.bill("Pier 9 Storage", "9600.00", account=self.rent)
        self.vendor("Cobalt Supply Inc", is_1099_vendor=False)
        self.bill("Cobalt Supply Inc", "5000.00", account=self.supplies)
        self.vendor("Ada Finch", vendor_1099_type="NEC")
        self.bill("Ada Finch", "1999.99")
        self.vendor("Quill Law Office", is_1099_vendor=False)
        self.bill("Quill Law Office", "650.00", account=self.ids["6950"])
        self.vendor("Mill Yard", vendor_1099_type="MISC")
        self.bill("Mill Yard", "24000.00")
        self.vendor("Pablo Wen", tax_id="98-7654321")
        self.bill("Pablo Wen", "1700.00")
        self.expense("Pablo Wen", "800.00", by=self.paypal)
        return self

    # -- payroll

    def payroll(self, months=range(1, 13), rate=60000):
        person = {"pay_frequency": "monthly", "filing_status": "single", "work_state": "CA", "pay_type": "salary"}
        home = {"address1": "7 Fake Avenue", "city": "Fresno", "state": "CA", "zip": "93650"}
        self.people = [
            self.post("/api/employees", **person, **home, first_name="Lena", last_name="Ortiz", pay_rate=rate, ssn="219-09-9999")["id"],
            self.post("/api/employees", **person, first_name="Sam", last_name="Boyd", pay_rate=36000)["id"],
        ]
        for m in months:
            self.pay(m)
        return self

    def pay(self, m):
        last = calendar.monthrange(2026, m)[1]
        stubs = [{"employee_id": i} for i in self.people]
        run = self.post("/api/payroll", period_start=f"2026-{m:02d}-01", period_end=f"2026-{m:02d}-{last}", pay_date=f"2026-{m:02d}-{last}", stubs=stubs)
        self.post(f"/api/payroll/{run['id']}/process")

    # -- the page

    def say(self, *said, status=200):
        """(about, key, value) each, as the page sends them."""
        answer = self.client.put("/api/edition/tax/2026/answers", json={"answers": [{"about": a, "key": k, "value": v} for a, k, v in said]})
        assert answer.status_code == status, answer.text
        return answer.json()

    def key(self, start, about="company", new=True) -> str:
        """The key of a question about payments: its sum is in it while the
        payments are new, and the answer afterwards."""
        found = [q["key"] for q in self.get("2026")["questions"] if q["about"] == about and q["key"].startswith(start) and (q["value"] is None) == new]
        assert len(found) == 1, (start, about, found)
        return found[0]

    def files(self, contractors=None, payroll=None):
        self.say(*(("company", f"who_files_{part}", who) for part, who in (("contractors", contractors), ("payroll", payroll)) if who))

    def mark(self, item, state, status=200, **more):
        answer = self.client.post("/api/edition/tax/2026/marks", json={"item": item, "state": state, **more})
        assert answer.status_code == status, answer.text
        return answer.json()

    def pack(self, client=None, **more):
        answer = (client or self.client).post("/api/edition/tax/2026/pack", json={"books": False, **more})
        assert answer.status_code == 200, answer.text
        return answer

    def people_now(self) -> dict:
        return {p["name"]: p for p in self.get("2026/contractors")["people"]}
