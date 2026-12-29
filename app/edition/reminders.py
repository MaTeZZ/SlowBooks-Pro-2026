"""Payment reminders: written for the person, sent on their yes. Not made yet."""


def install() -> None:
    """Called once, when the app starts."""


def summary(db) -> dict:
    """What the assistant may say of customers who are late."""
    return {"prepared": 0, "customers": [], "why": "This version of PraxeumBooks prepares no payment reminders."}
