"""What the Beeon.net edition adds to SlowBooks Pro, in one place.

Upstream's files call in here at a few points (the "hooks") and hold as little
of ours as possible, so that an upstream release merges without repairs:

    H1  app/main.py        install(app), just before the gzip layer
    H2  app/main.py        gate(request), where an API token is known
    H3  app/main.py        the /api/mcp line in _role_allows
    H4  index.html         the scripts and styles of /static/edition/
    H7  app/services/accountants_copy.py   store.forget_in_copy, before its commit

tests/edition/test_hooks.py fails when an update loses one of them.
"""


def install(app) -> None:
    """Called once, before app.main registers its own middleware: the edition's
    layer is then the innermost one, inside the sign-in gate and inside gzip,
    where it sees who is asking and the plain text of every answer."""
    from app.edition import ask_routes, gatekeeper, layer, mcp_door, routes, schedule_routes, store

    app.add_exception_handler(store.NewerThanThisApp, lambda _request, exc: gatekeeper.refuse(str(exc), 503))
    app.add_middleware(layer.EditionLayer)
    app.include_router(mcp_door.router)
    app.include_router(routes.router)
    app.include_router(schedule_routes.router)
    app.include_router(ask_routes.router)
    ask_routes.open_to_accountants()


async def gate(request, path: str):
    """H2: an API token's request, before its role is looked at. None lets it
    go on; anything else is the answer."""
    from app.edition import gatekeeper

    return await gatekeeper.judge(request)
