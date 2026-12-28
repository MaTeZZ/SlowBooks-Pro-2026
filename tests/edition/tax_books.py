"""A made-up workshop with contractors of every sort and three people on the
payroll, entered through the app. Not a test itself: test_tax_*.py use it.

Where app/edition/tax/payroll.py is not there, a small stand-in answers in its
place: these tests are about what the page does with payroll's figures. What
the figures are is test_tax_payroll.py's.
"""

import calendar
import importlib.util
import sys
import types
from datetime import date
from decimal import Decimal as D

TODAY = date(2027, 1, 20)


def _stand_in():
    from app.edition.tax.shapes import Form, Line, Question
    from app.models.payroll import PayRun, PayRunStatus, PayStub

    def stubs(db, first=1, last=12):
        rows = db.query(PayStub).join(PayRun).filter(PayRun.status == PayRunStatus.PROCESSED).all()
        return [s for s in rows if first <= s.pay_run.pay_date.month <= last]

    def form(name, year, period, rows, box):
        made = Form(name, year, period, f"Form {name}", "2026")
        made.lines = [
            Line(box, "Wages, tips, other compensation", sum((D(s.gross_pay) for s in rows), D(0)), "exact"),
            Line("13", "Total deposits", None, "ask", "Not in the books.", "deposits", "quarter:4"),
            Line("9", "Tips", None, "blank", "None."),
        ]
        return made

    def w3(db, year, answers=None):
        made = form("W-3", year, None, stubs(db), "1")
        made.lines.insert(0, Line("c", "Total number of Forms W-2", str(len({s.employee_id for s in stubs(db)})), "exact"))
        return made

    def w2(db, year, employee_id, answers=None):
        rows = [s for s in stubs(db) if s.employee_id == employee_id]
        made = form("W-2", year, None, rows, "1")
        made.lines.append(Line("12a", "Code TT", D("10.00"), "proposal", "Please confirm.", "overtime_ok", f"employee:{employee_id}"))
        return made

    def people(db, year):
        found = {s.employee_id: s.employee for s in stubs(db)}
        return [{"employee_id": i, "name": e.full_name, "last4": e.ssn_last_four, "has_full_ssn": bool(e.ssn_enc), "missing": [] if e.zip else ["The address is not complete."]} for i, e in sorted(found.items())]

    fake = types.ModuleType("app.edition.tax.payroll")
    fake.Books = lambda db, year, answers=None: (db, year, answers)
    fake._w2 = lambda books, employee_id: w2(books[0], books[1], employee_id, books[2])
    fake.has_payroll = lambda db, year: bool(stubs(db))
    fake.form_941 = lambda db, year, quarter, answers=None: form("941", year, f"Q{quarter}", stubs(db, 3 * quarter - 2, 3 * quarter), "2")
    fake.form_940 = lambda db, year, answers=None: form("940", year, None, stubs(db), "3")
    fake.w3, fake.w2, fake.w2_people, fake.notes = w3, w2, people, lambda db, year, answers=None: []
    fake.questions = lambda db, year, answers=None: [
        Question("deposits", "quarter:4", "How much payroll tax did you send the IRS for October to December?", "", "money", needed_for=["941"]),
        Question("sick_pay", "company", "Did an insurance company pay sick pay to one of your people?", "", "yesno", [("yes", "Yes"), ("no", "No")], needed_for=["941", "w2"], owner=True),
        Question("deposit_schedule", "company", "How often must you send payroll tax to the IRS?", "", "choice", [("monthly", "Once a month"), ("semiweekly", "A few days after each pay day")], needed_for=["941"]),
    ]  # fmt: skip
    sys.modules[fake.__name__] = fake
    import app.edition.tax

    app.edition.tax.payroll = fake


STAND_IN = importlib.util.find_spec("app.edition.tax.payroll") is None
if STAND_IN:
    _stand_in()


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
        self.vendors[name] = self.post("/api/vendors", **({"name": name, "is_1099_vendor": True, "w9_on_file": True, "tax_id": "98-7654321"} | home | more))["id"]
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
        self.vendor("Pablo Wen")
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
            last = calendar.monthrange(2026, m)[1]
            stubs = [{"employee_id": i} for i in self.people]
            run = self.post("/api/payroll", period_start=f"2026-{m:02d}-01", period_end=f"2026-{m:02d}-{last}", pay_date=f"2026-{m:02d}-{last}", stubs=stubs)
            self.post(f"/api/payroll/{run['id']}/process")
        return self

    # -- the page

    def say(self, *said, status=200):
        """(about, key, value) each, as the page sends them."""
        answer = self.client.put("/api/edition/tax/2026/answers", json={"answers": [{"about": a, "key": k, "value": v} for a, k, v in said]})
        assert answer.status_code == status, answer.text
        return answer.json()

    def files(self, contractors=None, payroll=None):
        self.say(*(("company", f"who_files_{part}", who) for part, who in (("contractors", contractors), ("payroll", payroll)) if who))

    def mark(self, item, state, status=200, **more):
        answer = self.client.post("/api/edition/tax/2026/marks", json={"item": item, "state": state, **more})
        assert answer.status_code == status, answer.text
        return answer.json()

    def people_now(self) -> dict:
        return {p["name"]: p for p in self.get("2026/contractors")["people"]}
