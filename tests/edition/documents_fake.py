"""Papers and statements as contracts3 has them, kept in memory, for the
screens' tests: over inbox_fake's Inbox, with pages drawn here so that a
place on the page is really where the word is. Everything is made up."""

import io
import json
import re
from functools import lru_cache
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

from tests.edition.inbox_fake import OK, Inbox, item, step

W, H = 612, 792
WHEN = "2026-12-24T17:42:00+00:00"


@lru_cache
def _font(size):
    return ImageFont.load_default(size)


def box(x, y, text, size=11):
    x0, y0, x1, y1 = _font(size).getbbox(text)
    return [x + x0, y + y0, x + x1, y + y1]


@lru_cache(maxsize=32)
def picture(words, width=W, height=H):
    """`words`: ((x, y, text, size), ...) in points."""
    im = Image.new("RGB", (width * 2, height * 2), "white")
    draw = ImageDraw.Draw(im)
    for x, y, text, size in words:
        draw.text((x * 2, y * 2), text, "#222222", _font(size * 2))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=70)
    return out.getvalue()


RECEIPT = (
    (150, 40, "SHELL", 26), (120, 80, "1188 Harbor Road, Astoria", 12), (60, 130, "Date 12/22/2026", 14),
    (60, 170, "Regular 11.21 gal", 14), (300, 170, "39.98", 14), (60, 200, "Tax", 14), (300, 200, "2.52", 14),
    (60, 240, "TOTAL", 18), (300, 240, "42.50", 18), (60, 290, "Visa ending 5512", 12),
)
BILL = (
    (60, 50, "Harbor Paper Co.", 22), (60, 80, "44 Mill Street, Astoria", 11), (400, 50, "INVOICE 10482", 14), (400, 80, "Date: Dec 19, 2026", 11),
    (400, 98, "Due: Jan 18, 2027", 11), (60, 170, "Toner, black, 2 boxes", 11), (480, 170, "210.00", 11), (60, 190, "Copy paper, 12 packs", 11), (480, 190, "84.00", 11),
    (380, 240, "Subtotal", 11), (480, 240, "294.00", 11), (380, 258, "Tax", 11), (480, 258, "24.20", 11), (380, 282, "Total due", 14), (480, 282, "318.20", 14),
)


def field(words, text, value=None, sure=True, page=1):
    x, y, whole, size = next(w for w in words if text in w[2])
    before = _font(size).getlength(whole[: whole.index(text)])
    return {"printed": text, "value": value or text, "sure": sure, "page": page, "box": box(x + before, y, text, size)}


def paper(ref, name, state="read", words=(RECEIPT,), size=(420, 640), **more):
    made = {
        "ref": ref, "name": name, "mime": "image/jpeg", "state": state, "why": None, "code": None, "kind": None, "origin": "drop", "received_at": WHEN, "received_by": "ana",
        "vendor": None, "number": None, "date": None, "amount": None, "item": None, "lines": None, "entry": None, "how": "app", "pages": len(words), "facts": {}, "marks": {},
        "page_list": [{"n": n + 1, "width": size[0], "height": size[1], "source": "text", "read": True} for n in range(len(words))], "_words": words,
    } | more
    return made | {"shown": more.get("shown") or shown(made)}


def shown(p):
    if p["state"] in ("waiting", "reading", "aside"):
        return p["state"]
    if p["state"] == "stuck" or p["why"] or not p["item"]:
        return "needs_you"
    return {"applied": "entered", "undone": "undone", "rejected": "not_entered"}.get(p["item"]["state"], "in_inbox")


def waits(ref):
    return {"ref": ref, "state": "needs_you"}


SHORT = ("ref", "name", "mime", "origin", "state", "shown", "why", "code", "kind", "how", "received_at", "received_by", "pages", "vendor", "number", "date", "amount", "item", "lines", "entry")


def receipt_paper(ref="PSHELL", **more):
    return paper(ref, "shell-receipt.jpg", kind="receipt", vendor="Shell", date="2026-12-22", amount="42.50", item=waits("SHELL2"), facts={
        "vendor": field(RECEIPT, "SHELL", "Shell"), "date": field(RECEIPT, "12/22/2026", "2026-12-22"), "subtotal": field(RECEIPT, "39.98"),
        "tax": field(RECEIPT, "2.52"), "total": field(RECEIPT, "42.50"),
    }) | more


def bill_paper(ref="PHARBR", **more):
    return paper(ref, "harbor-paper-10482.pdf", words=(BILL, BILL), size=(W, H), kind="bill", vendor="Harbor Paper Co.", date="2026-12-19", amount="318.20", item=waits("HARBR3"), facts={
        "vendor": field(BILL, "Harbor Paper Co."), "number": field(BILL, "10482"), "date": field(BILL, "Dec 19, 2026", "2026-12-19"), "due": field(BILL, "Jan 18, 2027", "2027-01-18"),
        "tax": field(BILL, "24.20"), "total": field(BILL, "318.20", page=1),
    }) | more


def _card_field(key, label, type_, value, required=True):
    return {"key": key, "label": label, "type": type_, "value": value, "required": required}


def receipt_item(ref="SHELL2", document="PSHELL", title="Expense: Shell, $42.50", **more):
    return item(ref, title, "42.50", ["Fuel up $42.50", "Checking down $42.50"], origin="document", proposer="PraxeumBooks", document=document, party="Shell", **{
        "checks": [{**OK, "text": "The paper adds up to $42.50, and this entry comes to the same."}, {**OK, "text": "You have used Shell before."},
                   {**OK, "text": "Nothing like it is in your books already."}],
        "card": {"rows": [{"label": "Vendor", "value": "Shell"}, {"label": "Amount", "value": "$42.50"}],
                 "fields": [_card_field("1.body.date", "Date", "date", "2026-12-22"), _card_field("1.body.payee", "Payee", "text", "Shell"),
                            _card_field("1.body.expense_account_id", "Category", "account", 1), _card_field("1.body.amount", "Amount", "money", "42.50"),
                            _card_field("1.body.paid_from_account_id", "Paid from", "account", 1), _card_field("1.body.reference", "Reference", "text", None, False),
                            _card_field("1.body.memo", "Memo", "longtext", None, False)]},
    } | more)


def bill_item(ref="HARBR3", document="PHARBR", **more):
    return item(ref, "Bill: Harbor Paper Co., $381.20", "381.20", ["Office supplies up $381.20", "You owe Harbor Paper Co. $381.20 more"], origin="document", proposer="PraxeumBooks",
                document=document, kind="bill", date="2026-12-19", state="needs_you", tier="single", reason="The paper says $318.20. This entry comes to $381.20.", **{
        "steps": [step(1, "/api/bills")],
        "checks": [{"level": "stop", "code": "paper_total", "text": "The paper says $318.20. This entry comes to $381.20.", "field": "1.body.lines.0.amount"},
                   {**OK, "text": "You have used Harbor Paper Co. before."}],
        "card": {"fields": [_card_field("1.body.bill_number", "Bill number", "text", "10482", False), _card_field("1.body.date", "Date", "date", "2026-12-19"),
                            _card_field("1.body.due_date", "Due", "date", "2027-01-18", False), _card_field("1.body.lines.0.account_id", "Line 1, category", "account", 1, False),
                            _card_field("1.body.lines.0.amount", "Line 1, amount", "money", "381.20", False)]},
    } | more)


# -- a statement -----------------------------------------------------------------

LINES = (
    ("2026-09-01", "RENT HARBOR PROPERTIES", "-1200.00", "post", 4), ("2026-09-02", "DEPOSIT ANDERS CAFE", "450.00", "there", None), ("2026-09-03", "SHELL OIL 5744", "-42.50", "post", 5),
    ("2026-09-04", "SQ *TIDE COFFEE", "-9.80", "ask", None), ("2026-09-08", "ZELLE TO M REYES", "-300.00", "ask", None), ("2026-09-11", "CITY POWER AND LIGHT", "-118.32", "post", 6),
    ("2026-09-15", "OLYMPIC TOOLS", "-64.10", "ask", None), ("2026-09-22", "INTEREST PAID", "0.41", "post", 7),
)


def statement(lines=LINES, opening="5000.00", per_page=40):
    """(what GET statements/{ref} answers, the words of each page)"""
    made, pages, balance = [], [], float(opening)
    for n, (day, words, amount, fate, account) in enumerate(lines):
        if n % per_page == 0:
            pages.append([(50, 40, "Tideland Bank   Checking account ending 4417", 12), (50, 60, "September 1 to September 30, 2026", 10)])
        y = 90 + n % per_page * 16
        balance += float(amount)
        pages[-1] += [(50, y, f"{day[5:7]}/{day[8:]}", 10), (110, y, words, 10), (400, y, amount, 10), (500, y, f"{balance:.2f}", 10)]
        made.append({"n": n + 1, "page": len(pages), "y": y + 6, "date": day, "payee": words, "words": words, "amount": amount, "balance": f"{balance:.2f}", "check_no": None, "fate": fate,
                     "how": {"ask": "no_category", "there": "on_page", "post": "history"}[fate],
                     "why": {"ask": "No rule and no earlier entry of yours says what this is.", "there": "It is on your bank page already.", "post": "As in your last 3 entries for this name."}[fate],
                     "account_id": account, "account": NAMES.get(account), "vendor_id": None, "vendor": None, "decision": None, "question": False, "added": False, "was": {}})
    said = {"ref": "STATE4", "title": "Checking 4417, September 2026", "content_hash": "1" * 64, "document": "PSTATE", "state": "needs_you", "banks": [{"id": 1, "name": "Checking", "last4": "4417", "card": False}, {"id": 2, "name": "Savings", "last4": "9020", "card": False}],
            "account": {"last4": "4417", "card": False, "start": "2026-09-01", "end": "2026-09-30", "opening": opening, "closing": f"{balance:.2f}", "bank_account_id": 1, "name": "Checking"}, "removed": [],
            "checks": [{"level": "ok", "code": "sum", "text": "The opening balance and the lines make the closing balance."},
                       {"level": "ok", "code": "running", "text": f"{len(made)} of {len(made)} running balances follow."}], "lines": made}
    return said, tuple(tuple(p) for p in pages)


def statement_item(ref="STATE4", **more):
    return item(ref, "Statement: Checking 4417, September 2026", None, [], origin="document", proposer="PraxeumBooks", kind="statement", tier="single", document="PSTATE", date="2026-09-30",
                **{"state": "needs_you", "reason": "3 lines need you.", "steps": [step(1, "/api/bank-import/import-csv/1")], "content_hash": "1" * 64} | more)


ACCOUNTS = [{"id": 1, "name": "Checking", "account_number": "1000"}, {"id": 4, "name": "Rent", "account_number": "6100"}, {"id": 5, "name": "Fuel", "account_number": "6200"},
            {"id": 6, "name": "Utilities", "account_number": "6300"}, {"id": 7, "name": "Interest income", "account_number": "4900"}, {"id": 8, "name": "Meals", "account_number": "6400"},
            {"id": 9, "name": "Tools", "account_number": "6500"}]


NAMES = {a["id"]: a["name"] for a in ACCOUNTS}


class Papers(Inbox):
    def __init__(self, items=None, papers=None):
        super().__init__([receipt_item(), bill_item(), statement_item()] if items is None else items)
        self.statement, pages = statement()
        self.papers = papers if papers is not None else [
            receipt_paper(), bill_paper(), paper("PSTATE", "tideland-september.pdf", words=pages, size=(W, H), kind="statement", item=waits("STATE4")),
            paper("PLOCKD", "january-bill.pdf", "stuck", why="This file is locked with a password.", code="password", pages=0, page_list=[]),
            paper("PQUOTE", "quote-roof.jpg", "read", why="This looks like a quote, not a bill.", kind="other"),
        ]
        self.took = []      # names of the files sent
        self.after = 0      # how many looks at the list a paper is read in
        self.refuse_file = {}  # name: (status, sentence)
        self.no_entry = None   # why "enter" makes nothing of a paper
        self.folder = {"available": True, "on": False, "folder": None, "offered": "C:\\Users\\Ana\\Documents\\PraxeumBooks\\Harbor Studio", "only_in_cloud": 0, "problems": []}
        self.always = {"rule": {"id": 1}, "sentence": "From now on, money out with \"OLYMPIC TOOLS\" goes to Tools. It fits 14 lines you entered before."}

    def paper(self, ref):
        return next((p for p in self.papers if p["ref"] == ref), None)

    def handle(self, route):
        req, url = route.request, urlsplit(route.request.url)
        path = url.path.removeprefix("/api/edition")
        picture_of = re.fullmatch(r"/documents/(\w+)/pages/(\d+)", path)
        if picture_of:
            p = self.paper(picture_of[1])
            size = p["page_list"][0]
            if p.get("_locked"):  # its password was forgotten when the app closed
                return route.fulfill(status=423, json={"detail": "This PDF is locked with a password. Type the password to open it."})
            route.fulfill(status=200, content_type="image/jpeg", body=picture(p["_words"][int(picture_of[2]) - 1], size["width"], size["height"]))
        elif (req.method, path) == ("POST", "/documents"):
            name = re.search(rb'filename="([^"]*)"', req.post_data_buffer)[1].decode()
            self.took.append(name)
            status, said = self.refuse_file.get(name) or self._take(name)
            route.fulfill(status=status, json=said if status < 400 else {"detail": said})
        else:
            super().handle(route)

    def _take(self, name):
        had = next((p for p in self.papers if p["name"] == name), None)
        if had:
            return 200, {"ref": had["ref"], "state": had["state"], "again": True, "said": "This paper is in your books already."}
        self.papers.append(paper(f"N{len(self.papers):05}", name, "waiting", _looks=self.after))
        return 200, {"ref": self.papers[-1]["ref"], "state": "waiting", "again": False}

    def read(self, p):
        """What the reading makes of a paper: a card for it."""
        p.update(state="read", shown="in_inbox", item=waits("I" + p["ref"][1:]), kind="receipt", vendor="Shell", amount="42.50", date="2026-12-22", facts=receipt_paper()["facts"])
        self.items.append(receipt_item(p["item"]["ref"], p["ref"]))

    def _look(self):
        """The queue goes on by one paper at each look at the list."""
        for p in self.papers:
            if p["state"] in ("waiting", "reading"):
                if p["_looks"] <= 0:
                    self.read(p)
                else:
                    p.update(state="reading", shown="reading", _looks=p["_looks"] - 1)
                return

    def _answer(self, method, path, query, body):
        parts = path.strip("/").split("/")
        if parts[0] == "documents":
            return self._documents(method, parts[1:], query, body)
        if parts[0] == "statements":
            return self._statement(method, parts[2:], body)
        if path == "/folder":
            if method == "PUT":
                self.folder.update(on=body["on"], folder=body.get("folder") or self.folder["folder"])
            return 200, self.folder
        said = super()._answer(method, path, query, body)
        if path == "/inbox" and query["group"] == "open":
            self._look()
            free = [{k: p[k] for k in SHORT} | {"not_shown": p.get("not_shown", False)} for p in self.papers if p["shown"] in ("needs_you", "waiting", "reading")]
            said[1]["items"] = [i for i in self.items if i["state"] not in ("applied", "rejected", "undone")]
            said[1]["documents"] = free
        elif path == "/count":
            said[1]["waiting"] += sum(p["shown"] == "needs_you" for p in self.papers)
        return said

    def _documents(self, method, parts, query, body):
        if not parts:
            found = [p for p in self.papers if (query.get("state") or p["shown"]) == p["shown"] and query.get("year", "2026") == "2026" and (query.get("vendor") or "").lower() in (p["vendor"] or "").lower()
                     and all(w in json.dumps([p["_words"], p["name"], p["vendor"]]).lower() for w in (query.get("q") or "").lower().split())]
            start = int(query.get("before") or 0)
            rows = [{k: p[k] for k in SHORT} for p in found[start:start + 100]]
            return 200, {"documents": rows, "next": start + 100 if len(found) > start + 100 else None, "kept": {"files": len(self.papers), "bytes": 200000 * len(self.papers)}}
        p = self.paper(parts[0])
        if p is None:
            return 404, {"detail": "There is no such paper in this company."}
        if method == "DELETE":
            self.papers.remove(p)
            return 200, {"ref": p["ref"]}
        if method == "GET":
            return 200, {k: v for k, v in p.items() if not k.startswith("_")}
        what = parts[1]
        if what == "password" and "_locked" in p:  # it was read already: the password is kept, and tried by the next page
            p["_locked"] = body["password"] != "letmein"
            return 200, {k: v for k, v in p.items() if not k.startswith("_")}
        if what == "password" and body["password"] != "letmein":
            return 403, {"detail": "That is not this file's password."}
        if what in ("again", "password"):
            p.update(state="waiting", shown="waiting", why=None, code=None, _looks=self.after)
        elif what == "aside":
            p.update(state="aside", shown="aside")
        elif what == "enter" and self.no_entry:
            p.update(why=self.no_entry)
        elif what == "enter":
            p.update(item=waits("I" + p["ref"][1:]), kind=body["kind"], state="read", shown="in_inbox", why=None)
            self.items.append(receipt_item(p["item"]["ref"], p["ref"], state="needs_you", title=f"New {body['kind']}", reason="Fill in what is missing."))
        return 200, {k: v for k, v in p.items() if not k.startswith("_")}

    def _statement(self, method, parts, body):
        s = self.statement
        if method == "GET":
            state = next(i for i in self.items if i["kind"] == "statement")["state"]
            done = {"reconcile": {"account_id": 1, "statement_date": s["account"]["end"], "statement_balance": s["account"]["closing"]}} if state == "applied" else {}
            return 200, s | done
        if parts[0] == "account":
            s["account"]["bank_account_id"] = body["bank_account_id"]
            s["checks"] = [c for c in s["checks"] if c["code"] != "which_account"]
        elif parts[0] == "always":
            if self.always.get("rule"):  # it decides the lines like it, too
                like = next(x for x in s["lines"] if x["n"] == body["n"])
                for x in s["lines"]:
                    if x["payee"] == like["payee"] and x["fate"] == "ask":
                        x.update(fate="post", how="rule", account_id=like["account_id"], account=like["account"], why="Your rule.")
            return 200, self.always
        else:
            if body["content_hash"] != s["content_hash"]:
                return 409, {"detail": "This statement changed after it was shown to you. Look at it again."}
            for c in body["changes"]:
                if c.get("removed") is False:
                    s["lines"] += [x for x in s["removed"] if x["n"] == c["n"]]
                    s["removed"] = [x for x in s["removed"] if x["n"] != c["n"]]
                    continue
                line = next(x for x in s["lines"] if x["n"] == c["n"])
                if c.get("account_id"):
                    line.update(account_id=c["account_id"], account=NAMES[c["account_id"]], fate="post", how="person", why="You chose this category.")
                elif "decision" in c:
                    fate, how = {"same": ("there", "match"), "list": ("list", "chosen")}.get(c["decision"], ("ask", "no_category"))
                    line.update(fate=fate, how=how, account_id=None, question=False, decision=c["decision"])
                else:
                    line.update(was={k: line[k] for k in ("date", "amount", "payee") if k in c}, **{k: v for k, v in c.items() if k != "n"})
            gone = body.get("remove", [])
            s["removed"] += [x for x in s["lines"] if x["n"] in gone]
            s["lines"] = [x for x in s["lines"] if x["n"] not in gone]
            s["account"].update({k: body[k] for k in ("opening", "closing") if body.get(k)})
            for a in body.get("add", []):
                s["lines"].append({**s["lines"][-1], "n": max(x["n"] for x in s["lines"]) + 1, "fate": "ask", "how": "no_category", "account_id": None, "words": a["payee"], "why": "", "y": 0, "added": True, **a})
        s["title"] = f"Checking 4417, September 2026: {len(s['lines'])} lines, {sum(x['fate'] == 'ask' for x in s['lines'])} need you"
        s["content_hash"] = "".join(chr(ord("0") + (int(c) + 1) % 10) for c in s["content_hash"])
        next(i for i in self.items if i["kind"] == "statement")["content_hash"] = s["content_hash"]
        return 200, s
