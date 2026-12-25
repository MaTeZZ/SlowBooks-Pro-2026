"""What the Beeon.net edition adds to SlowBooks Pro, in one place.

Upstream's files call in here at a few points (the "hooks") and hold as little
of ours as possible, so that an upstream release merges without repairs:

    H1  app/main.py        install(app), just before the gzip layer
    H3  app/main.py        the /api/mcp line in _role_allows
    H4  index.html         one script tag, /static/edition/edition.js

tests/edition/test_hooks.py fails when an update loses one of them.
"""


def install(app) -> None:
    """Called once, before app.main registers its own middleware: the edition's
    layer is then the innermost one, inside the sign-in gate and inside gzip,
    where it sees who is asking and the plain text of every answer."""
    from app.edition import masking, mcp_door

    app.add_middleware(masking.HideFromAI)
    app.include_router(mcp_door.router)
