"""An item in plain words. (stub)"""


class BadField(ValueError):
    """A field the card does not have, or a value it cannot take."""


def describe(steps):
    return {"title": "An entry", "rows": [], "lines": [], "fields": [], "amount": None}


def with_fields(steps, fields):
    return steps
