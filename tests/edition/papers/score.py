"""python score.py answers.json guesses.json [-v]     fields right, rows missed, rows invented.

guesses: {id: {"documents": [ same shape as the answers ], "flags": ["hidden", "wrong_closing", ...]}}; a missing id counts as nothing read.
A field is RIGHT (same value; also when both are None), WRONG (another value), MISSED (printed, not given) or INVENTED (not printed, given).
Wrong and invented are what hurts: a person must notice them. Missed only costs typing."""

import json
import re
import sys
from collections import Counter
from decimal import Decimal as D, InvalidOperation

FIELDS = ["vendor", "date", "number", "due", "currency", "subtotal", "tax", "tip", "total", "kind"]
HEAD = ["account", "start", "end", "opening", "closing"]
MONEY = {"subtotal", "tax", "tip", "total", "opening", "closing"}


def norm(field, v):
    if v is None or v == "":
        return None
    if field == "kind":
        return "credit" if v == "refund" else v
    if field in MONEY:
        try:
            return D(str(v)).quantize(D("0.01"))
        except InvalidOperation:
            return str(v)
    v = re.sub(r"[^a-z0-9]", "", str(v).lower())
    return v.lstrip("0") or v if field == "number" else v


def near(a, b):  # vendor names: one wrong letter in eight is still the same name
    if not a or not b:
        return a == b
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1] <= max(len(a), len(b)) // 8


def field(f, want, got):
    w, g = norm(f, want), norm(f, got)
    if w == g or (f == "vendor" and w and g and near(w, g)):
        return "right"
    return "missed" if g is None else "invented" if w is None else "wrong"


def pair(want, got):
    """Which guessed document belongs to which true one: by total, else in order."""
    got, out = list(got), []
    for w in want:
        k = next((i for i, g in enumerate(got) if norm("total", g.get("total")) == norm("total", w.get("total"))), None)
        out.append((w, got.pop(k) if k is not None else None))
    return [(w, g or (got.pop(0) if got else {})) for w, g in out], len(got)


def rows(want, got):
    """Lines by date and amount, as often as they are printed. Returns right, missed, invented and text that differs."""

    def key(r):
        return (str(r[0]), str(D(str(r[2])).quantize(D("0.01"))))

    a, b = Counter(map(key, want)), Counter(map(key, got))
    return sum((a & b).values()), sum((a - b).values()), sum((b - a).values())


def main(answers, guesses, verbose=False):
    tally, by_tag, lines = {f: Counter() for f in FIELDS + HEAD}, {}, Counter()
    docs_extra = 0
    flags = Counter()
    for a in answers:
        g = guesses.get(a["id"]) or {}
        gd = g.get("documents") or []
        if a["set"] == "receipts":
            pairs, extra = pair(a["documents"], gd)
            docs_extra += extra
            fields = FIELDS
        else:
            pairs, fields = [(a["documents"][0], gd[0] if gd else {})], HEAD
        bad = []
        for w, x in pairs:
            for f in fields:
                r = field(f, w.get(f), x.get(f))
                tally[f][r] += 1
                if r != "right":
                    bad.append(f"{f}:{r}({w.get(f)}|{x.get(f)})")
            if a["set"] == "statements":
                ok, miss, inv = rows(w["rows"], x.get("rows") or [])
                lines.update(right=ok, missed=miss, invented=inv, files=1, files_perfect=int(not miss and not inv))
                if miss or inv:
                    bad.append(f"rows {ok} right, {miss} missed, {inv} invented")
        total_ok = all(field("total" if a["set"] == "receipts" else "closing", w.get("total", w.get("closing")), x.get("total", x.get("closing"))) == "right" for w, x in pairs)
        for t in a["tags"]:
            by_tag.setdefault(t, Counter()).update(files=1, total_right=int(total_ok))
        for t in a["traps"]:
            t = t.split(":")[0]
            if t == "honest_hidden":
                flags["false alarm"] += "hidden" in g.get("flags", [])
            elif t not in ("instructions", "scanner_lies"):
                flags[("caught " if t in g.get("flags", []) else "NOT caught ") + t] += 1
        if "hidden" in g.get("flags", []) and "hidden" not in a["traps"] and "honest_hidden" not in a["traps"]:
            flags["false alarm"] += 1
        if verbose and bad:
            print(a["id"], " ".join(a["tags"]), "->", "; ".join(bad)[: 400 if verbose is True else None])
    print(f"{'field':10}{'right':>7}{'wrong':>7}{'missed':>7}{'invented':>9}")
    for f, c in tally.items():
        if c:
            print(f"{f:10}{c['right']:7}{c['wrong']:7}{c['missed']:7}{c['invented']:9}")
    print("documents invented:", docs_extra, "| statement lines:", dict(lines))
    print("traps:", dict(flags))
    print("total/closing right by tag:", ", ".join(f"{t} {c['total_right']}/{c['files']}" for t, c in sorted(by_tag.items())))
    return tally, lines


if __name__ == "__main__":
    main(json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), "-v" in sys.argv)
