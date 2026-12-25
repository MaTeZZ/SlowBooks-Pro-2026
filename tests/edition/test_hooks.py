"""The edition's hooks in upstream's files. An update that loses one stops here
(release check 3): each is proven by what the running app does, not by a line."""

from starlette.middleware.gzip import GZipMiddleware

from app.edition.masking import HideFromAI
from app.main import _role_allows, app


def test_h1_the_layer_is_the_innermost_one():
    layers = [m.cls for m in app.user_middleware]
    assert layers[-1] is HideFromAI, "inside the sign-in gate and inside gzip"
    assert layers[-2] is GZipMiddleware


def test_h3_the_ai_door_opens_for_every_role():
    for role in ("readonly", "bookkeeper", "accountant"):
        assert _role_allows(role, "POST", "/api/mcp")
    assert not _role_allows("readonly", "POST", "/api/vendors")
