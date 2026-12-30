"""Whom or what a name means: a customer, a vendor, an item, an account.

The assistant's tools take names, never ids: an id a model made up would be
somebody else's record. What it writes is looked up here, and wishes.py holds
the name of the record that was found against the person's own words with the
same rules.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import sqlalchemy as sa
from sqlalchemy.orm import selectinload

from app.models.accounts import Account, AccountType
from app.models.classes import TxnClass
from app.models.contacts import Customer, Vendor
from app.models.items import Item
from app.models.jobs import Job
from app.services.account_label import account_label
from app.services.possible_duplicates import similar_payees

MOST = 5  # names given back when several could be meant
LONGEST = 200

# In the names of businesses these say what they do, not who they are: "tools"
# in the person's words does not name Quarry Tools.
PLAIN = frozenset(
    "and or of for the a an in at on to by from with und y et de la le el "
    "inc incorporated corp corporation co company ltd limited llc llp lp pllc plc gmbh ag sa bv pty "
    "group holdings partners partner associates sons son brothers bros daughters family "
    "supply supplies tool tools store stores shop shops market markets mart outlet warehouse depot center centre "
    "service services solutions systems consulting consultants consultant contractor contractors contracting construction builders building buildings "
    "office offices rental rentals rent property properties management realty real estate "
    "food foods restaurant cafe coffee bakery bar grill kitchen catering grocery groceries "
    "gas fuel oil station auto car cars truck trucking transport transportation shipping freight delivery travel hotel hotels inn airlines air "
    "electric electrical electricity power energy water sewer trash waste internet phone telephone wireless mobile cable media "
    "insurance bank credit union financial finance tax taxes law legal accounting bookkeeping payroll "
    "cleaning cleaners laundry repair repairs plumbing heating cooling roofing painting landscaping lawn garden gardens flooring glass lumber hardware paper print printing printers "
    "software computer computers technology technologies tech digital design designs studio studios marketing advertising "
    "medical dental health care clinic pharmacy school church city county state national american america us usa new old "
    "north south east west general global international first one best top pro customer client vendor supplier "
    "work works job jobs project material materials parts part equipment goods product products item items order orders "
    "bill bills invoice invoices payment payments check cash card expense receipt lunch dinner meals".split()
)

_DROPPED = frozenset("and the inc incorporated corp corporation co company ltd limited llc llp lp pllc plc gmbh".split())


def words_of(text) -> tuple:
    """A text as the words compared: no case, accents or punctuation, and
    "Ann's" as "ann". A number keeps its place: "7 Eleven" is not "Eleven"."""
    plain = unicodedata.normalize("NFKD", str(text or "").casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return tuple(re.findall(r"[^\W_]+", re.sub(r"['\u2019`](?:s\b)?", "", plain)))


def said_words(text) -> set:
    """The words of what a person typed, "Millers" for Miller included."""
    found = set(words_of(text))
    return found | {w[:-1] for w in found if len(w) > 3 and w.endswith("s")}


def one_of(word: str) -> str:
    """"hours" as "hour", "boxes" as "box"."""
    word = (word or "").lower()
    if len(word) > 4 and word.endswith(("xes", "ches", "shes", "sses")):
        return word[:-2]
    return word[:-1] if len(word) > 2 and word.endswith("s") and not word.endswith("ss") else word


def telling(name) -> tuple:
    """The words of a name that say who it is; () for a name of plain words
    and numbers alone ("Office Supply Co", "84 Lumber")."""
    return tuple(w for w in words_of(name) if len(w) > 1 and w not in PLAIN and not w.isdigit())


def _all_of(name) -> tuple:
    return tuple(w for w in words_of(name) if w not in _DROPPED) or words_of(name)


def names_it(said: set, name) -> bool:
    """Whether one telling word of the name is among these words; all of its
    words, when none of them is telling."""
    if own := telling(name):
        return any(w in said for w in own)
    return in_full(said, name)


def in_full(said: set, name) -> bool:
    """Whether everything that tells who it is stands there. A number alone,
    an account's or an item's code, is not named by an amount like it."""
    own = telling(name) or _all_of(name)
    return bool(own) and not all(w.isdigit() for w in own) and all(w in said for w in own)


def nearly(said: set, name) -> str | None:
    """The word a person mistyped for this name: "Miler" for Miller."""
    for own in telling(name):
        if len(own) < 4:
            continue
        for word in sorted(said, key=len, reverse=True):
            if len(word) > 3 and word not in PLAIN and word[0] == own[0] and SequenceMatcher(None, word, own).ratio() >= 0.8:
                return word
    return None


@dataclass
class Found:
    id: int | None
    name: str | None
    how: str  # one | guess | several | none
    others: list = field(default_factory=list)  # the names it could be, at most MOST


def every(db, kind: str) -> list:
    """[(id, name, [every name it goes by])] of what is in use."""
    if kind == "customer":
        rows = db.scalars(sa.select(Customer).options(selectinload(Customer.parent)).where(Customer.is_active.isnot(False)).order_by(Customer.id))
        return [(r.id, r.full_name, [r.full_name, r.name, *([r.company] if r.company else [])]) for r in rows]
    if kind == "vendor":
        rows = db.execute(sa.select(Vendor.id, Vendor.name, Vendor.company).where(Vendor.is_active.isnot(False)).order_by(Vendor.id))
        return [(r.id, r.name, [r.name, *([r.company] if r.company else [])]) for r in rows]
    if kind == "item":
        rows = db.execute(sa.select(Item.id, Item.name, Item.code).where(Item.is_active.isnot(False)).order_by(Item.id))
        return [(r.id, r.name, [r.name, *([r.code] if r.code else [])]) for r in rows]
    if kind == "class":
        rows = db.execute(sa.select(TxnClass.id, TxnClass.name).where(TxnClass.is_archived.isnot(True)).order_by(TxnClass.id))
        return [(r.id, r.name, [r.name]) for r in rows]
    if kind == "job":
        rows = db.scalars(sa.select(Job).options(selectinload(Job.customer)).where(Job.is_active.isnot(False)).order_by(Job.id))
        return [(r.id, r.name, [r.name, *([f"{r.customer.name}: {r.name}"] if r.customer else [])]) for r in rows]
    bank = kind == "bank"
    q = sa.select(Account).where(Account.is_active.isnot(False), Account.bank_kind.isnot(None) if bank else Account.bank_kind.is_(None))
    rows = db.scalars(q.order_by(Account.account_number, Account.id)).all()
    if kind == "spending":
        rows = [a for a in rows if AccountType(a.account_type) in (AccountType.EXPENSE, AccountType.COGS)]
    out = []
    for a in rows:
        path = shown_account(a)
        out.append((a.id, path, [path, a.name, *([a.account_number, account_label(a.account_number, a.name, sep=" ")] if a.account_number else [])]))
    return out


def shown_account(account) -> str:
    from app.services.account_names import account_path

    return account_path(account).replace(":", ": ")


def find(db, kind: str, text) -> Found:
    """kind: customer, vendor, item, account (a category), bank, job, class.

    one      the same name, or the only one that has all the words
    guess    the only one like it: a word cut short or mistyped
    several  a person has to say which
    """
    text = " ".join(str(text or "").split())
    wanted = words_of(text)
    if not wanted or len(text) > LONGEST:
        return Found(None, None, "none")
    if kind == "account":  # what money is spent on comes first
        found = _among(every(db, "spending"), text, wanted)
        return found if found.how != "none" else _among(every(db, "account"), text, wanted)
    return _among(every(db, kind), text, wanted)


def _among(rows: list, text: str, wanted: tuple) -> Found:
    looks = (
        ("one", lambda n: words_of(n) == wanted),
        ("one", lambda n: bool(_bare(text)) and _bare(n) == _bare(text)),
        ("one", lambda n: set(wanted) <= set(words_of(n))),
        ("guess", lambda n: similar_payees(text, n) or _cut_short(wanted, words_of(n))),
        ("guess", lambda n: _mistyped(wanted, words_of(n))),
    )
    for how, fits in looks:
        found = [(i, name) for i, name, called in rows if any(fits(n) for n in called)]
        if len(found) == 1:
            return Found(*found[0], how)
        if found:
            return Found(None, None, "several", [name for _, name in found[:MOST]])
    return Found(None, None, "none")


def _bare(name) -> tuple:
    return tuple(w for w in words_of(name) if w not in _DROPPED)


def _cut_short(wanted: tuple, own: tuple) -> bool:
    """"Mill" for Miller & Sons: each word begins one of the name's."""
    return all(len(w) > 2 and any(o.startswith(w) for o in own) for w in wanted)


def _mistyped(wanted: tuple, own: tuple) -> bool:
    long_ = [w for w in wanted if len(w) > 3 and w not in PLAIN]
    return bool(long_) and all(any(o[0] == w[0] and SequenceMatcher(None, w, o).ratio() >= 0.8 for o in own if len(o) > 3) for w in long_)


def the_same(db, kind: str, name) -> int | None:
    """The one vendor or customer in use with this very name, however people
    spell it. The names compared are their own, not their company's."""
    wanted = _bare(name) or words_of(name)
    same = [i for i, _, called in every(db, kind) if wanted and (_bare(called[0]) or words_of(called[0])) == wanted]
    return same[0] if len(same) == 1 else None


def with_known(steps: list, kind: str, record_id: int) -> list:
    """The same entry for a customer or vendor that is there by now, without
    the step that adds them."""
    from app.edition import paper

    if kind == "vendor":
        return paper.with_known_vendor(steps, record_id)
    new = next((n for n, s in enumerate(steps, 1) if s["template"] == "/api/customers"), 0)
    return paper._moved([s for s in steps if s["template"] != "/api/customers"], lambda n: None if n == new else n - (n > new > 0), record_id)
