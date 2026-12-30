"""What the Beeon.net edition adds to SlowBooks Pro, in one place.

Upstream's files call in here at a few points (the "hooks") and hold as little
of ours as possible, so that an upstream release merges without repairs:

    H1  app/main.py        install(app), just before the gzip layer
    H2  app/main.py        gate(request), where an API token is known
    H3  app/main.py        the /api/mcp line in _role_allows
    H4  index.html         the scripts and styles of /static/edition/
    H7  app/services/accountants_copy.py   store.forget_in_copy, before its commit

Nine of upstream's modules get functions of ours in the place of their own, at
the start, with no line changed: app.services.ai_service, app.routes.analytics
and app.services.ai_actions (ai_use.install, ai_local.install, analyses.install),
app.cash_reading (ask_tools.install), app.services.file_store, replace_transaction, backup_files and
app.routes.accountants_copy (documents.install),
and bank_dedupe (statements.install). So do the QuickBooks imports (quickbooks.install). The prints of the tax forms come from
app/edition/templates (tax/prints.install).

tests/edition/test_hooks.py fails when an update loses one of them, and test_ai_use.py, test_analyses.py, test_documents.py, test_quickbooks.py or test_statements_contract.py when a function put
in is no longer the one the app calls.
"""


def install(app) -> None:
    """Called once, before app.main registers its own middleware: the edition's
    layer is then the innermost one, inside the sign-in gate and inside gzip,
    where it sees who is asking and the plain text of every answer."""
    from app.edition import ai_local, ai_routes, ai_use, analyses, ask_routes, ask_tools, claude_routes, document_routes, documents, gatekeeper, layer, mcp_door, memorized, month_routes, quickbooks, reminder_routes, reminders, routes, schedule_routes, statement_routes, statements, store, tax_routes
    from app.edition.tax import prints

    app.add_exception_handler(store.NewerThanThisApp, lambda _request, exc: gatekeeper.refuse(str(exc), 503))
    app.add_middleware(layer.EditionLayer)
    app.include_router(mcp_door.router)
    app.include_router(routes.router)
    app.include_router(schedule_routes.router)
    app.include_router(ai_routes.router)
    app.include_router(statement_routes.router)
    statements.install()
    ai_local.install()
    ai_use.install()
    analyses.install()
    ask_tools.install()
    documents.install()
    app.include_router(document_routes.router)
    app.include_router(claude_routes.router)
    app.include_router(ask_routes.router)
    app.include_router(tax_routes.router)
    prints.install()
    app.include_router(reminder_routes.router)
    app.include_router(month_routes.router)
    reminders.install()
    quickbooks.install()
    memorized.install()
    ask_routes.open_to_accountants()


async def gate(request, path: str):
    """H2: an API token's request, before its role is looked at. None lets it
    go on; anything else is the answer."""
    from app.edition import gatekeeper

    return await gatekeeper.judge(request)
