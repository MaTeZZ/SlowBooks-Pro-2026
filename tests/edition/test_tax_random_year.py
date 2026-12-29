"""Books made by chance, with truthful answers, against a ledger of what really
happened that is kept beside them: whatever the page calls certain is right,
a form that is due is never missing, and nothing that was said gets lost when
vendors are renamed, added or gone.

TAX_SEEDS=100-160 TAX_STEPS=60 runs more of them."""

import csv
import io
import os
import random
import zipfile
from collections import defaultdict
from datetime import date
from decimal import Decimal as D

import pytest
import sqlalchemy as sa

from app.edition.tax import contractors, season
from app.services.accounting import create_journal_entry
from tests.edition.tax_books import Workshop

_FIRST, _LAST = map(int, os.environ.get("TAX_SEEDS", "1-2").split("-"))
STEPS = int(os.environ.get("TAX_STEPS", "40"))


class Year:
    def __init__(self, shop, db, seed):
        self.shop, self.db, self.r = shop, db, random.Random(seed)
        make = lambda number, name, kind="asset", **more: shop.post("/api/accounts", account_number=number, name=name, account_type=kind, **more)["id"]  # noqa: E731
        self.deposits, self.petty = make("1810", "Security Deposits"), make("1020", "Petty Cash")
        self.crane = make("6511", "Equipment Rental", "expense")
        self.venmo = make("1095", "Venmo Business", detail_type="bank", bank_kind="bank")
        self.amex = make("2991", "American Express", "liability")  # a card that nobody marked as one
        self.bank, self.bills, self.own, self.equipment, self.travel, self.repairs = (shop.ids[n] for n in ("1000", "2000", "3000", "1500", "6140", "6600"))
        # who does what: rent and work, a landlord, and work alone, once on an account that sounds like rent
        self.kinds = {"Nora Finch": (shop.rent, shop.work), "Pier Nine": (shop.rent,), "Tomas Reed": (shop.work,), "Ivy Marsh": (shop.work, self.repairs), "Crane Carl": (self.crane,), "Gale Holt": (shop.work,)}
        self.names = {}  # {id: the name now}
        for name in self.kinds:
            self.names[shop.vendor(name, vendor_1099_type="MISC" if name == "Pier Nine" else None, vendor_1099_misc_box=self.r.choice([None, "1"]) if name == "Pier Nine" else None)] = name
        self.first = dict(self.names)
        self.truth, self.log, self.spare = [], [], iter(("Finch", "Zelle", "Reed Refund", "Tomas", "Ivy Marsh Check", "Marsh", "Carl Crane Check", "Holt Gale", "Gale Holt Refund", "Nine Zelle"))
        shop.files("accountant")

    def rent(self, vendor, account) -> bool:
        return self.first[vendor] == "Pier Nine" or self.first[vendor] == "Nora Finch" and account in (self.shop.rent, self.crane)

    def latest(self, table):
        self.db.rollback()
        found = self.db.execute(sa.text(f"SELECT MAX(id) FROM {table}")).scalar()
        self.db.rollback()
        return found

    def keep(self, kind, vendor, account, amount, pay=True, counts=True, card=False, back=None):
        """`vendor`: who got it, or gave it, in truth."""
        id_ = f"{kind}{self.latest({'p': 'bill_payments', 't': 'transactions', 'd': 'deposit_other_lines'}[kind])}"
        self.truth.append({"id": id_, "v": vendor, "a": account, "m": D(amount), "pay": pay, "counts": counts, "card": card, "back": back, "void": False, "on": self.on})
        self.log.append(self.truth[-1])

    def money(self, low=20, high=1800):
        return D(self.r.randint(low * 100, high * 100)) / 100

    def entry(self, vendor, amount, account, on, text, by=None):
        self.shop.post("/api/banking/transactions", account_id=by or self.bank, date=on, amount=str(amount), category_account_id=account, payee=text, **({"vendor_id": vendor} if vendor else {}))

    def step(self):
        r, shop = self.r, self.shop
        v = r.choice(list(self.names))
        name, on, amount = self.names[v], f"2026-{r.randint(2, 12):02d}-{r.randint(1, 28):02d}", self.money()
        self.on = on
        account = r.choice(self.kinds[self.first[v]])
        odd = r.random() < 0.15  # a deposit, a machine, or costs paid back
        pay = True
        if odd:
            account, pay = r.choice([(self.deposits, False), (self.equipment, True), (self.travel, r.random() < 0.5)])
        what = r.choice(["expense", "expense", "bill", "bill", "entry", "card", "text", "nobody", "back", "back", "back", "last year", "deposit back", "void", "rename", "new", "change", "way", "back from nobody", "customer", "owed before"])
        if what == "expense":
            by, counts = r.choice([(self.bank, True)] * 5 + [(self.petty, True), (shop.card, False), (shop.paypal, False), (self.venmo, False), (self.amex, False)])
            shop.post("/api/expenses", date=on, vendor_id=v, expense_account_id=account, paid_from_account_id=by, amount=str(amount))
            self.keep("t", v, account, amount, pay, counts, by == self.amex)
        elif what == "bill":
            shop.n += 1
            bill = shop.post("/api/bills", vendor_id=v, bill_number=f"B{shop.n}", date=on, lines=[{"account_id": account, "description": "x", "quantity": 1, "rate": str(amount)}])
            due = amount
            if r.random() < 0.3:  # a credit settles a part of it
                part = (amount / 4).quantize(D("0.01"))
                credit = shop.post("/api/vendor-credits", vendor_id=v, date=on, lines=[{"account_id": account, "description": "x", "quantity": 1, "rate": str(part)}])
                shop.post(f"/api/vendor-credits/{credit['id']}/apply", bill_id=bill["id"], amount=str(part))
                due -= part
            shop.post("/api/bill-payments", vendor_id=v, date=on, amount=str(due), allocations=[{"bill_id": bill["id"], "amount": str(due)}])
            self.keep("p", v, account, due, pay)
        elif what in ("entry", "card"):
            card = what == "card" and r.random() < 0.6
            self.entry(v, -amount, account, on, f"DEBIT CARD PURCHASE {name}" if what == "card" else f"CHECK {r.randint(100, 999)}")
            self.keep("t", v, account, amount, pay, not card, card)
        elif what == "text":  # his name in the text alone, and now and then he did not get it
            his, text = r.random() < 0.7, f"PAID {self.names[v].upper()} REF {r.randint(1, 99)}"
            if r.random() < 0.6:
                self.entry(None, -amount, account, on, text)
            else:
                shop.post("/api/journal", date=on, description=text, lines=[{"account_id": account, "debit": str(amount), "credit": "0"}, {"account_id": r.choice([self.own, self.petty]), "debit": "0", "credit": str(amount)}])
            other = r.choice([None, *(o for o in self.names if o != v)]) if account not in (self.deposits, self.equipment) else None
            self.keep("t", v if his else other, account, amount, pay)
            self.truth[-1] |= {"wrong": not his and v, "text": text}  # the text names somebody else, and only he can be asked
        elif what == "way":  # from the bank, and how it was sent is in the text
            way, app = r.choice([("ZELLE TO", False), ("PAYPAL INST XFER", True), ("VENMO PAYMENT", True), ("CASH APP*", True)])
            named = r.random() < 0.5
            account = account if named else r.choice([shop.work, self.repairs])
            self.entry(v if named else None, -amount, account, on, f"{way} {r.randint(100, 999)}")
            self.keep("t", v if named else r.choice([None, *self.names]), account, amount, pay or not named, not app, app)
        elif what == "back from nobody":
            account = r.choice(self.kinds[self.first[v]])
            who, amount = r.choice([v, None]), self.money(5, 600)
            if r.random() < 0.5:
                shop.post("/api/deposits", date=on, deposit_to_account_id=self.bank, total=str(amount), other_lines=[{"account_id": account, "amount": str(amount), "memo": "refund"}])
                self.keep("d", who, account, -amount, back=bool(who))
            else:
                self.entry(None, amount, account, on, "REFUND")
                self.keep("t", who, account, -amount, back=bool(who))
            self.truth[-1]["nameless"] = True
        elif what == "customer":  # he buys here too: money goes back to him, or his check does
            who = shop.post("/api/customers?force=true", name=name)["id"]
            paid = shop.post("/api/payments", customer_id=who, date=on, amount=str(amount), method="check", deposit_to_account_id=self.bank)["id"]
            if r.random() < 0.5:
                shop.post(f"/api/payments/{paid}/refund", date=on, account_id=self.bank, reference=f"to {name}")
            else:
                shop.post(f"/api/payments/{paid}/return", date=on)
            self.log.append(("customer", v, str(amount)))
        elif what == "owed before":  # a journal entry of another program, paid here
            account = r.choice([*self.kinds[self.first[v]], self.own])
            entry = create_journal_entry(self.db, date(2026, 1, 2), "owed", [{"account_id": account, "debit": amount, "credit": D(0)}, {"account_id": self.bills, "debit": D(0), "credit": amount}], source_type="qbo_export_import")
            entry.vendor_id = v
            self.db.commit()
            line = self.db.execute(sa.text(f"SELECT id FROM transaction_lines WHERE transaction_id = {entry.id} AND account_id = {self.bills}")).scalar()
            self.db.rollback()
            shop.post("/api/bill-payments", vendor_id=v, date=on, amount=str(amount), allocations=[], ledger_applications=[{"transaction_line_id": line, "amount": str(amount)}])
            self.keep("p", v, account, amount)
        elif what == "nobody":
            account = r.choice([shop.work, self.repairs])
            self.entry(None, -amount, account, on, f"CHECK {r.randint(1000, 9999)}")
            self.keep("t", r.choice([None, *self.names]), account, amount)
        elif what in ("back", "last year", "deposit back"):
            if what == "last year":  # before anything was paid this year
                on = f"2026-01-{r.randint(1, 28):02d}"
            amount = self.money(5, 600)
            account = self.deposits if what == "deposit back" else account if not odd else r.choice(self.kinds[self.first[v]])
            how = r.choice(["slip", "entry", "text", "bills", "credit", "app"]) if what != "deposit back" else r.choice(["slip", "entry", "text"])
            if how == "credit":
                shop.post("/api/vendor-credits", vendor_id=v, date=on, lines=[{"account_id": account, "description": "x", "quantity": 1, "rate": str(amount)}])
            if how == "slip":
                shop.post("/api/deposits", date=on, deposit_to_account_id=self.bank, total=str(amount), other_lines=[{"account_id": account, "amount": str(amount), "vendor_id": v, "memo": "back"}])
            else:
                text = f"{name} REFUND" if how == "text" else None
                self.entry(None if how == "text" else v, amount, self.bills if how in ("bills", "credit") else account, on, f"{name} REFUND", self.venmo if how == "app" else None)
            self.keep("d" if how == "slip" else "t", v, account, -amount, what == "back", what == "back" and how != "app", back=what == "back")
            if how == "text":
                self.truth[-1]["text"] = text
        elif what == "void":
            live = [t for t in self.truth if not t["void"]]
            if live:
                t = r.choice(live)
                i = t["id"][1:]
                source = self.db.execute(sa.text(f"SELECT source_type FROM transactions WHERE id = {i}")).scalar() if t["id"][0] == "t" else None
                slip = self.db.execute(sa.text(f"SELECT deposit_transaction_id FROM deposit_other_lines WHERE id = {i}")).scalar() if t["id"][0] == "d" else None
                self.db.rollback()
                path = {"p": f"/api/bill-payments/{i}/void", "d": f"/api/deposits/{slip}/void", "t": {"expense": f"/api/expenses/{i}/void", "bank_entry": f"/api/banking/entries/{i}/void", "manual": f"/api/journal/{i}/void"}.get(source)}[t["id"][0]]
                done = shop.client.post(path, json={})
                assert done.status_code == 200, (path, done.text)
                t["void"] = True
                self.log.append(("void", t["id"]))
        elif what == "rename":
            new = r.choice([f"{self.first[v]} LLC", f"{self.first[v].split()[1]} and Sons", self.first[v], f"{self.first[v].split()[0]} Works"])
            if new not in self.names.values():
                shop.put(f"/api/vendors/{v}", name=new)
                self.names[v] = new
                self.log.append(("rename", v, new))
        elif what == "new":  # somebody whose name is in the bank's words
            new = next(self.spare, None)
            if new:
                shop.post("/api/vendors", name=new)
                self.log.append(("new", new))
        elif what == "change":  # another sum in a bank entry
            live = [t for t in self.truth if not t["void"] and t["id"][0] == "t" and self.db.execute(sa.text(f"SELECT source_type FROM transactions WHERE id = {t['id'][1:]}")).scalar() == "bank_entry"]
            self.db.rollback()
            if live:
                t, new = r.choice(live), self.money(5, 900)
                t["m"] = new if t["m"] > 0 else -new
                shop.put(f"/api/banking/entries/{t['id'][1:]}", amount=str(-t["m"]))
                self.log.append(("change", t["id"], str(t["m"])))

    # -- the owner answers

    def word(self, q, mark):
        """The truth about one payment that a question names."""
        t = next(t for t in self.truth if t["id"] == mark.split(":")[0])
        root, who = q.key.split(":")[0].split("=")[0], q.about.partition(":")[2]
        if root == "unnamed_1099":
            return str(t["v"]) if t["v"] else "no"
        his = str(t["v"]) == who
        yes = {"also_paid": his, "came_back": his and bool(t["back"]), "card_paid": t["card"], "was_pay": t["pay"], "all_one": his and self.first[t["v"]] != "Nora Finch"}[root]
        return "yes" if yes else "no"

    def answer(self, most=80):
        for _ in range(most):
            q = next((q for q in season.questions(season.Case(self.db, 2026), True) if q.value in (None, "")), None)
            self.db.rollback()
            if q is None or q.key == "legal_name_ok":
                return
            root, who = q.key.split(":")[0], q.about.partition(":")[2]
            if q.covers and root not in ("pay_app_account",):
                words = {mark: self.word(q, mark) for mark in q.covers[1]}
                said = [f"{mark}={word}" for mark, word in words.items()] if q.kind == "payments" else next(iter(words.values()))
            elif root == "sort_1099":
                first = self.first.get(int(who))
                said = "none:other" if first is None else "misc:1" if first == "Pier Nine" else "both" if first == "Nora Finch" and "both" in dict(q.choices) else "nec"
                if first == "Nora Finch" and said == "nec":  # rent alone so far
                    rent = {self.rent(t["v"], t["a"]) for t in self.truth if t["v"] == int(who) and t["pay"] and t["counts"] and not t["void"] and t["m"] > 0}
                    said = "misc:1" if rent == {True} else "nec"
            else:
                said = {"pay_app_account": [c for c, _ in q.choices], "withheld_24": "no", "others_1099": ["none"]}[root]
            self.shop.say((q.about, q.key, said))
        raise AssertionError("the questions never end")

    # -- and what the page says

    def sums(self, vendor, refunds=True):
        out = defaultdict(D)
        for t in self.truth:
            if t.get("nameless") and not any(p["v"] == t["v"] and p["a"] == t["a"] and p["m"] > 0 and p["counts"] and not p["void"] and p["on"] <= t["on"] for p in self.truth):
                continue  # nothing was paid there before it: money back of last year
            if t["v"] == vendor and t["pay"] and t["counts"] and not t["void"] and (refunds or t["m"] > 0):
                out["misc:1" if self.rent(vendor, t["a"]) else "nec:1a"] += t["m"]
        return {box: amount for box, amount in out.items() if amount}

    def check(self, answered: bool) -> int:
        case = season.Case(self.db, 2026)
        rows, points, sure = case.rows, dict(contractors.points(case.rows)), 0
        named = contractors._by_name(self.db)
        # paid under the name of somebody who gets no form, so nobody was asked
        unseen = {t["v"] for t in self.truth if t.get("wrong") and not t["void"] and "no" not in [w for m, w in contractors.words_of(case.given, f"vendor:{t['wrong']}", "also_paid").items() if m.startswith(t["id"] + ":")]}
        self.db.rollback()
        for t in self.truth:  # by a text that names him no more, or not alone, and nobody was asked in time
            words = {w for (_, key), kept in case.given.items() if key.endswith("@") and isinstance(kept, dict) for m, w in kept.items() if m.startswith(t["id"] + ":")}
            if t.get("text") and not t["void"] and not words and named(t["text"]) != t["v"]:
                unseen.add(t["v"])
        for v, name in self.names.items():
            mine, true, gross = [p for p in rows if p["vendor_id"] == v], self.sums(v), self.sums(v, False)
            about = (name, v, {p["box"]: p["total"] for p in mine}, "true", true, "without refunds", gross, [p["missing"] for p in mine], *self.log)
            about = "\n".join(map(str, about))
            if v in unseen:
                continue
            if answered:  # a form that is due is never missing
                due = {box for box, amount in true.items() if amount >= 2000}
                assert due <= {p["box"] for p in mine if p["needed"]}, about
            for p in mine:
                assert sum((r["amount"] for r in p["payments"]), D(0)) == sum(x["total"] for x in mine), about
                if p["of"].doubt or p["of"].nameless:
                    assert not p["exact"], about
            if mine and all(p["exact"] for p in mine):
                sure += 1
                little = len(true) == 2 and min(true.values()) * 10 <= sum(true.values())  # goes with the larger part
                if any(p["needed"] for p in mine) and not little:
                    assert {p["box"]: p["total"] for p in mine if p["total"]} == true, about
                assert sum(p["total"] for p in mine) == sum(true.values()), about  # below the limit nobody has said what it was for
                assert all(p["needed"] == (p["total"] >= 2000) for p in mine), about
            elif mine and answered and any(p["needed"] for p in mine):
                x = mine[0]["of"]
                assert (x.doubt or x.with_it) and name in points, about  # nothing else is open, and the accountant hears of it
                assert sum(p["total"] for p in mine) - x.in_doubt - x.nameless <= sum(true.values()) + sum((-t["m"] for t in self.truth if t["v"] == v and not t["void"] and t["m"] < 0), D(0)), about
                assert sum(true.values()) <= sum(p["total"] for p in mine) <= sum(gross.values()), about
        return sure


@pytest.mark.parametrize("seed", range(_FIRST, _LAST + 1))
def test_whatever_is_certain_is_true(client, seed_accounts, db_session, seed):
    shop = Workshop(client, db_session)
    year, sure = Year(shop, db_session, seed), 0
    for _ in range(STEPS):
        year.step()
        if year.r.random() < 0.6:
            year.answer()
            sure += year.check(True)
        else:
            sure += year.check(False)
    year.answer()
    print(seed, "certain", sure, "at the end", year.check(True))
    # the page, the forms and the pack say the same
    now = shop.get("2026/contractors")["people"]
    with zipfile.ZipFile(io.BytesIO(shop.pack().content)) as z:
        read = lambda name: list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))))  # noqa: E731
        assert sorted((p["name"], p["total"]) for p in now) == sorted((r["Name"], r["Amount"]) for r in read("contractors.csv"))
        paid = defaultdict(D)
        for r in read("contractor-payments.csv"):
            paid[r["Name"]] += D(r["Amount"]) if r["Counted"] == "yes" else 0
        questions = " ".join(r["Question"] for r in read("questions.csv"))
    for p in now:
        assert paid[p["name"]] == sum(D(x["total"]) for x in now if x["name"] == p["name"])
        if p["needed"] and not p["sure"]:
            assert f"came back from {p['name']}" in questions or f"{p['name']} gets a 1099" in questions
        if p["box"]:
            form, line = p["box"].split(":")
            made = shop.get(f"2026/forms/{form}?who={p['vendor_id']}")
            row = next(ln for ln in made["lines"] if ln["part"] == "Amounts" and ln["line"] == line)
            assert (row["value"], row["state"]) == (p["total"], "exact" if p["exact"] else "proposal")
            assert not [text for level, text in made["checks"] if level == "stop"]
