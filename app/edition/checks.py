"""The app's own checks. (stub)"""


def run(steps, origin):
    return []


def undoable(step):
    return False


def why_keep(kind, record):
    return None


def last_email():
    return 0


def email_outcome(path, before, answer, since=None):
    return ("applied", None) if answer and answer.ok else ("unclear", "?")
