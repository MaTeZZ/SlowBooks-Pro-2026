"""/api/edition/tax as the contract has it, kept in memory, for the screens'
tests. A made-up carpentry shop: three people on the payroll, four contractors.
The figures are only there to be shown; the real ones are the server's tests'."""

import json
from urllib.parse import parse_qs, urlsplit

IRS_941 = "https://www.irs.gov/pub/irs-pdf/f941.pdf"
SSA = "https://www.ssa.gov/bso/bsowelcome.htm"
W9 = {"text": "A Form W-9 is one page with name, address and tax number.", "link": {"text": "Form W-9 at the IRS (PDF)", "url": "https://www.irs.gov/pub/irs-pdf/fw9.pdf"}}


def question(key, text, kind="yesno", about="company", **more):
    return {"key": key, "about": about, "text": text, "help": "", "kind": kind, "choices": [], "suggested": None, "value": None, "needed_for": [], "owner": False, "accountant": False, "left": False, "items": []} | more


def line(number, label, value=None, state="exact", **more):
    return {"line": number, "label": label, "value": value, "state": state, "note": None, "key": None, "about": None, "part": ""} | more


def usual_questions():
    return [
        question("legal_name_ok", "What is the legal name of the business?", "text", suggested="Harbor Light Woodworks", help="The name on the IRS letter that gave you your EIN.", needed_for=["941", "940", "w2"]),
        question("deposit_schedule", "How often do you pay payroll tax to the IRS?", "choice", help="Your payments to the IRS show it.",
                 choices=[["small", "With the form: less than $2,500 a quarter"], ["monthly", "Once a month"], ["semiweekly", "Within days of each payday"]], needed_for=["941"]),
        question("deposits", "How much payroll tax did you pay to the IRS for October to December?", "money", about="quarter:4", help="Your payments to the IRS for these months, also those made in January.", needed_for=["941"]),
        question("tip_items", "Which of these pay items are tips?", "many", choices=[["4", "Counter tips"], ["7", "Bonus"]], help="Tick none if nobody is paid tips.", needed_for=["941", "w2"]),
        question("state_id", "What is your employer number with Washington?", "text", about="state:WA", help="On letters from the state's payroll tax office.", needed_for=["w2"]),
        question("overtime_ok", "How much of Lena Ortiz's pay is the extra half for overtime?", "money", about="employee:1", suggested="66.59",
                 help="Half of the hourly rate for each hour over 40 in a week.", needed_for=["w2"]),
    ]  # fmt: skip


def form_941(quarter):
    return {
        "form": "941", "year": 2026, "period": f"Q{quarter}", "title": "Form 941: payroll tax of the quarter", "edition": "Rev. March 2026",
        "lines": [
            line("Name", "Name (not your trade name)", "Harbor Light Woodworks", "proposal", key="legal_name_ok", about="company", note="Use the legal name, as on the IRS letter that gave you the EIN."),
            line("1", "Number of employees who received wages, tips, or other compensation for the pay period including Dec. 12", "3"),
            line("2", "Wages, tips, and other compensation", "28450.00"),
            line("3", "Federal income tax withheld from wages, tips, and other compensation", "2210.40"),
            line("4", "If no wages, tips, and other compensation are subject to social security or Medicare tax", state="blank", note="Your wages are subject to both."),
            line("5a.1", "Taxable social security wages, column 1", "29650.00"),
            line("5a.2", "Taxable social security wages, column 2", "3676.60"),
            line("5b.1", "Taxable social security tips, column 1", state="ask", key="tip_items", about="company", note="First say which pay items are tips."),
            line("5c.1", "Taxable Medicare wages & tips, column 1", "29650.00"),
            line("5c.2", "Taxable Medicare wages & tips, column 2", "859.85"),
            line("5d.1", "Taxable wages & tips subject to Additional Medicare Tax withholding", state="blank", note="Nobody was paid more than $200,000."),
            line("5f", "Section 3121(q) Notice and Demand", state="blank", note="Only after a letter from the IRS about tips."),
            line("6", "Total taxes before adjustments. Add lines 3, 5e, and 5f", "6746.85"),
            line("7", "Current quarter’s adjustment for fractions of cents", "-0.02"),
            line("12", "Total taxes after adjustments and nonrefundable credits", "6746.83"),
            line("13", "Total deposits for this quarter", state="ask", key="deposits", about="quarter:4", note="Your books do not say which quarter a payment was for."),
            line("16", "Monthly schedule depositor", "X", part="Part 2"),
            line("16.month1", "Month 1", "2248.94", part="Part 2"),
            line("16.month2", "Month 2", "2248.94", part="Part 2"),
            line("16.month3", "Month 3", "2248.95", "proposal", part="Part 2", note="The last two cents of the rounding are here."),
        ],
        "checks": [["ok", "The three months add up to line 12."], ["ok", "Lines 5a to 5d add up."], ["warn", "A pay run of December 30 is still a draft. It is not in these figures."]],
        "differs": [["7", "0.02", "The app's own print counts the rounding of both shares. The form wants the employees' share only."]],
        "days": [["2026-10-15", "1124.47"], ["2026-10-30", "1124.47"], ["2026-11-13", "1124.47"]],
        "item": f"941:Q{quarter}", "mark": None, "links": [{"text": "Form 941 at the IRS", "url": IRS_941}],
    }  # fmt: skip


def form_w2(who):
    return {
        "form": "w2", "year": 2026, "period": None, "title": "Form W-2: Lena Ortiz", "edition": "2026",
        "lines": [
            line("a", "Employee’s social security number", state="blank", note="It ends in 6789. The whole number is under Employees: open the person."),
            line("", "Employee’s first name and initial", "Lena"),
            line("1", "Wages, tips, other compensation", "41200.00"),
            line("2", "Federal income tax withheld", "3180.00"),
            line("12", "Code TT: qualified overtime compensation", "66.59", "proposal", key="overtime_ok", about=f"employee:{who}", note="Half of the hourly rate for 7.25 hours. Please confirm."),
        ],
        "checks": [["ok", "Boxes 3 and 7 are not over the limit."]], "differs": [], "days": [],
        "item": "w2", "mark": None, "links": [{"text": "W-2 Online at Social Security", "url": SSA}],
    }  # fmt: skip


SORTS = [["nec", "Work for the business: 1099-NEC"], ["misc:1", "Rent: 1099-MISC, box 1"], ["none:corporation", "No form: it is a corporation"], ["none:goods", "No form: we bought goods, not work"]]


def sort_question(p):
    return question("sort_1099", f"Should {p['name']} get a 1099? You paid ${float(p['total']):,.2f}.", "choice", about=f"vendor:{p['vendor_id']}", choices=SORTS,
                    suggested=p["suggested"], value=p.get("said"), help="No 1099 is needed for a corporation, or when you bought goods and no work.", needed_for=["nec", "misc"], owner=True)  # fmt: skip


def usual_people():
    pay = [{"date": "2026-03-04", "what": "Bill payment", "number": "1044", "amount": "2100.00", "account": "Subcontractor Costs"}, {"date": "2026-07-19", "what": "Bill payment", "number": "1131", "amount": "2100.00", "account": "Subcontractor Costs"}]
    who = {"company": None, "tin_kind": "ssn", "w9": True, "address_ok": True, "missing": [], "payments": pay, "left_out": [], "no_pay": [], "came_in": [], "same": [], "limit": "2000.00",
           "sure": True, "exact": True, "why_not": None, "suggested": None, "answer": None, "asks_sort": False}  # fmt: skip
    return [
        who | {"vendor_id": 12, "name": "Mara Quill", "box": "nec:1a", "total": "4200.00", "needed": True, "marked": True, "tin": "4321"},
        who | {"vendor_id": 13, "name": "Tomas Reed", "company": "Reed Finishing", "box": "nec:1a", "total": "2950.00", "needed": True, "marked": True, "tin": None, "w9": False,
               "missing": ["No tax number.", "The address has no ZIP code."], "left_out": [{"date": None, "what": "Visa", "number": "", "amount": "300.00", "account": "Subcontractor Costs"}]},
        who | {"vendor_id": 14, "name": "Pier 9 Storage", "box": "misc:1", "total": "9600.00", "needed": True, "marked": False, "tin": None, "tin_kind": None,
               "sure": False, "suggested": "misc:1", "asks_sort": True},
        who | {"vendor_id": 15, "name": "Ada Finch", "box": "nec:1a", "total": "640.00", "needed": False, "marked": True, "tin": "1188"},
    ]  # fmt: skip


def usual_dates():
    def date(item, day, title, safer=None, **more):
        return {"item": item, "date": day, "safer": safer, "title": title, "for_whom": "", "state": None, "until": None, "mark": None, "late": False, "more": "", "link": None, "mine": True, "admin": item in ("bso", "941:Q4", "w2")} | more

    return [
        date("pack", "2027-01-15", "Give your accountant the tax pack"),
        date("bso", "2027-01-12", "Sign up with Social Security for W-2 Online", for_whom="to send W-2s", more="Social Security sends a code by mail. Allow several weeks."),
        date("941:Q4", "2027-02-01", "Form 941 for October to December", "2027-01-29", for_whom="to the IRS"),
        date("w2", "2027-02-01", "W-2s", "2027-01-29", for_whom="to your employees and to Social Security"),
        date("nec", "2027-02-01", "1099-NEC", "2027-01-29", for_whom="to your contractors and to the IRS"),
    ]


class Tax:
    def __init__(self, contractors="accountant", payroll="accountant", has=()):
        self.who = {"contractors": contractors, "payroll": payroll}
        self.has = {"contractors": True, "payroll": True} | dict(has)
        self.questions = usual_questions()
        self.people = usual_people()
        self.dates = usual_dates()
        self.checklist = [
            {"key": "w9", "text": "Ask Tomas Reed for a Form W-9. His tax ID is missing.", "go": "#/vendors/13", "n": 1, "more": W9["text"], "link": W9["link"]},
            {"key": "sort", "text": "Decide whether Pier 9 Storage gets a 1099.", "go": "#/tax-season/contractors", "n": 1, "more": "", "link": None},
            {"key": "draft", "text": "Finish or delete the pay run of December 30. It is still a draft.", "go": "#/payroll", "n": 1, "more": "", "link": None},
        ]
        self.for_accountant = []
        self.below = None
        self.copy = self.not_over = self.online_only = False
        self.warnings = []
        self.marks = {}
        self.password = "right-pass"
        self.admin = True
        self.calls = []
        self.old = set()  # keys of questions that another window has answered

    def overview(self, year):
        if year != 2026:
            return {"year": year, "supported": False, "copy": False, "not_over": False, "who_files": {}, "has": {}, "dates": [], "checklist": [], "questions": [], "for_accountant": [], "asked_on_w2": [], "online_only": False,
                    "warnings": [], "below": None, "marks": {}}  # fmt: skip
        if self.copy:
            return self.overview(0) | {"year": year, "supported": True, "copy": True, "who_files": {"contractors": None, "payroll": None}, "has": self.has}
        # as the server has it: only the days of this choice, and whose each is
        part = {"nec": "contractors", "pack": "", "company": ""}
        dates = []
        for d in self.dates:
            its = part.get(d["item"], "payroll")
            if d["item"] == "pack" and "accountant" not in self.who.values() or d["item"] == "bso" and self.who["payroll"] != "me" or its and not self.has[its]:
                continue
            mark = self.marks.get(d["item"])
            dates.append(d | {"mine": not its or self.who[its] == "me", "state": mark and mark["state"], "mark": mark and {k: mark[k] for k in ("state", "until", "note", "by", "at")}})
        if self.who["payroll"] == "payroll_company":
            dates.append(dates[0] | {"item": "company", "title": "Ask your payroll company whether your forms are on their way", "more": "Ask for a copy of each form.", "mine": True, "mark": None, "state": None})
        return {"year": year, "supported": True, "who_files": self.who, "has": self.has, "dates": dates, "checklist": self.checklist, "questions": self.questions + [sort_question(p) for p in self.people if p["asks_sort"] or p["answer"]],
                "for_accountant": self.for_accountant, "asked_on_w2": self.asked_on_w2(), "online_only": self.online_only, "below": self.below, "copy": False, "not_over": self.not_over, "warnings": self.warnings, "marks": self.marks}

    def asked_on_w2(self):
        n = len([q for q in self.questions if q["about"] == "employee:1" and q["value"] is None])
        return [{"employee_id": 1, "name": "Lena Ortiz", "n": n}] if n and self.admin and self.who["payroll"] == "me" else []

    def form(self, form, query):
        if form != "nec" and not self.admin:
            return 403, {"detail": "Payroll figures are for an administrator."}
        if form == "w2" and "who" not in query:
            return 200, {"people": [{"employee_id": 1, "name": "Lena Ortiz", "last4": "6789", "has_full_ssn": True, "missing": []},
                                    {"employee_id": 2, "name": "Sam Boyd", "last4": None, "has_full_ssn": False, "missing": ["No Social Security number."]}]}
        made = form_w2(query["who"]) if form == "w2" else form_941(int(query.get("period", "Q4")[1])) if form == "941" else None
        if made is None:
            return 404, {"detail": "Not Found"}
        said = {(q["about"], q["key"]): q["value"] for q in self.questions if q["value"] is not None}
        for row in made["lines"]:
            if (row["about"], row["key"]) in said and row["state"] in ("ask", "proposal"):
                value = said[row["about"], row["key"]]
                row.update(state="exact" if isinstance(value, str) and value != "unknown" else "blank", value=value if isinstance(value, str) and value != "unknown" else None, note=None)
        made["mark"] = self.marks.get(made["item"])
        made["item"] = made["item"] if form == "941" else None
        keys = {(row["about"], row["key"]) for row in made["lines"]}
        made["questions"] = [q for q in self.questions if (q["about"], q["key"]) in keys]
        return 200, made

    def handle(self, route):
        req, url = route.request, urlsplit(route.request.url)
        parts = url.path.removeprefix("/api/edition/tax/").split("/")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = json.loads(req.post_data) if req.post_data else None
        year, what = int(parts[0]), "/".join(parts[1:])
        if req.method != "GET":
            self.calls.append((req.method, what, body))
        if what == "pack":
            if body["full_tins"] and body.get("password") != self.password:
                return route.fulfill(status=403, json={"detail": "That is not your password."})
            self.marks["pack"] = self._pack_mark() | {"made": {"at": "2027-01-19T18:00:00+00:00", "changed": False}}
            return route.fulfill(status=200, body=b"PK", headers={"Content-Type": "application/zip", "Content-Disposition": 'inline; filename="Tax pack 2026 Harbor Light.zip"'})
        status, said = self._answer(req.method, what, year, query, body)
        return route.fulfill(status=status, json=said)

    def _pack_mark(self):
        """As pack_mark of the server has it: what was made, and what was given."""
        return self.marks.get("pack") or {"state": None, "until": None, "note": None, "by": None, "at": None, "changed": [], "early": False, "parts": {}, "made": None}

    def _answer(self, method, what, year, query, body):
        if not what:
            return 200, self.overview(year)
        if what == "answers":
            if any(a["key"] in self.old for a in body["answers"]):  # another window was first
                self.questions = [q for q in self.questions if q["key"] not in self.old]
                return 404, {"detail": "The books or the answers have changed, and this is not asked any more. Or an administrator answers it."}
            for a in body["answers"]:
                if a["key"].startswith("who_files_"):
                    self.who[a["key"].removeprefix("who_files_")] = a["value"]
                if a["key"] == "rest_to_accountant":
                    for q in self.questions:
                        if q["accountant"] and q["value"] is None:
                            q.update(value="unknown", left=True)
                for p in self.people:
                    if (a["about"], a["key"]) == (f"vendor:{p['vendor_id']}", "sort_1099"):
                        sure = a["value"] != "unknown"
                        p.update(asks_sort=not sure, answer=a["value"] if sure else None, needed=not a["value"].startswith("none"), box=a["value"] if sure else p["box"], said=a["value"])
                for q in self.questions:
                    if (q["about"], q["key"]) == (a["about"], a["key"]):
                        q.update(value=a["value"], left=False)
            return 200, {}
        if what == "marks" and body["item"] == "pack" and body["state"] in ("handed", "open"):
            its = {"by": "ana", "at": "2027-01-20T18:00:00+00:00"}
            given = {p: its for p in (("contractors", "payroll") if self.admin else ("contractors",))} if body["state"] == "handed" else {}
            whole = body["state"] == "handed" and (self.admin or self.who["payroll"] != "accountant")
            self.marks["pack"] = self._pack_mark() | {"state": "handed" if whole else None, "parts": given, "changed": [], "made": None if given else {"at": "2027-01-19T18:00:00+00:00", "changed": False}}
            return 200, {}
        if what == "marks":
            if body["state"] == "open":
                self.marks.pop(body["item"], None)
                return 200, {}
            self.marks[body["item"]] = {"state": body["state"], "until": body.get("until"), "note": body.get("note"), "by": "ana", "at": "2027-01-20T18:00:00+00:00", "changed": []}
            return 200, {}
        if what == "contractors":
            return 200, {"people": [{k: v for k, v in p.items() if k != "said"} for p in self.people], "w9": W9}
        if what.startswith("forms/"):
            return self.form(what.removeprefix("forms/"), query)
        return 404, {"detail": "Not Found"}
