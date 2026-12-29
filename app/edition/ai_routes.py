"""/api/edition/ai: which AI helps, whose books these are, what it may cost,
and the switch that turns it all off."""

import json
from datetime import date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from app.edition import ai_local, ai_use, store
from app.edition.routes import _approver
from app.edition.bodies import StrictModel
from app.services import ai_service

router = APIRouter(prefix="/api/edition/ai", tags=["edition"], include_in_schema=False)


class Consent(StrictModel):
    who: str = Field(..., min_length=1, max_length=120)
    date: date


class Choices(StrictModel):
    off: bool | None = None
    books: Literal["own", "client", ""] | None = None
    consent: Consent | None = None  # null takes it back
    pages: bool | None = None  # an AI may read papers PraxeumBooks cannot read itself
    assistant_photos: bool | None = None  # Claude Code may see pages with no words found on them
    month_limit: Decimal | None = Field(None, ge=0, le=Decimal(100000), decimal_places=2)  # null: the usual one
    local_url: str | None = Field(None, max_length=300)  # "" or null forgets it
    local_scope: Literal["computer", "network"] | None = None
    local_on_server: bool | None = None
    local_api_key: str | None = Field(None, max_length=4096)  # for the address in use, or the one given with it; "" or null takes it away


class Place(StrictModel):
    url: str = Field(..., min_length=1, max_length=300)
    scope: Literal["computer", "network"] = "network"
    local_api_key: str = Field("", max_length=4096)  # typed for this address, and not saved by a look


class Trial(StrictModel):
    url: str = Field(..., min_length=1, max_length=300)
    model: str = Field(..., min_length=1, max_length=200)
    scope: Literal["computer", "network"] | None = None  # none: as saved
    local_api_key: str = Field("", max_length=4096)


@router.get("")
def show(request: Request):
    admin = request.session.get("role") == "admin"
    local = store.settings("ai_local_url", "ai_local_scope")
    return {
        **ai_use.state(),
        "providers": ai_service.provider_list(),
        "local": {
            "url": (local["ai_local_url"] or "") if admin else "",
            "scope": local["ai_local_scope"] or "computer",
            "server": ai_local.on_server(),
            "allowed": ai_local.allowed_here(),
            "key": admin and bool(ai_local.saved_key(_saved_place())),  # whether there is one, never more
        },
        "admin": admin,
    }


def _saved_place():
    try:
        return ai_local.address()
    except ai_local.BadAddress:
        return None


@router.put("")
def choose(body: Choices, request: Request):
    # a bookkeeper may stop it, and only an administrator starts it again
    given = body.model_fields_set
    actor = _approver(request, admin=not (given == {"off"} and body.off))
    ai_local.note_own_port(request)
    new = {}
    if "off" in given:
        new["ai_off"] = "1" if body.off else "0"
        if not body.off:  # the restore has been answered
            new["ai_restored"] = None
    if "books" in given:
        new["ai_books"] = body.books or ""
    if "consent" in given:
        if body.consent and not body.consent.who.strip():
            raise HTTPException(422, "Who agreed? Enter the person's name.")
        if body.consent and body.consent.date > date.today():
            raise HTTPException(422, "The day the client agreed cannot be in the future.")
        new["ai_consent"] = body.consent and json.dumps({"who": body.consent.who.strip(), "date": body.consent.date.isoformat()})
    if body.pages:
        now = ai_use.state()
        if now["provider"] == ai_local.KEY and now["model"] and ai_local.sees(now["model"]) is False:
            raise HTTPException(422, ai_local.BLIND)
    if "pages" in given:
        new["ai_pages"] = "1" if body.pages else "0"
    if "assistant_photos" in given:
        new["ai_assistant_photos"] = "1" if body.assistant_photos else "0"
    if "month_limit" in given:
        new["ai_month_limit"] = "" if body.month_limit is None else str(body.month_limit)
    if "local_on_server" in given:
        new["ai_local_on_server"] = "1" if body.local_on_server else "0"
    place, key = _saved_place(), None
    if given & {"local_url", "local_scope"}:
        saved = store.settings("ai_local_url", "ai_local_scope")
        url = body.local_url if "local_url" in given else saved["ai_local_url"]
        scope = body.local_scope or saved["ai_local_scope"] or "computer"
        if url and url.strip():
            try:
                here = ai_local.parse(url, scope)
                ai_local.resolve(here, allowed=body.local_on_server if "local_on_server" in given else None)
            except ai_local.BadAddress as exc:
                raise HTTPException(422, str(exc)) from None
            url = here.place
        else:
            here = None
        if here is None or place is None or here.place != place.place:
            key = ""  # a key is its own address's, and does not go along to another
        place = here
        new.update(ai_local_url=(url or "").strip(), ai_local_scope=scope)
    if "local_api_key" in given:
        try:
            key = ai_local.read_key(body.local_api_key)
        except ai_local.BadAddress as exc:
            raise HTTPException(422, str(exc)) from None
        if key and place is None:
            raise HTTPException(422, "Find your AI program first: a key belongs to one address.")
    if key is not None and (key or store.setting(ai_local.KEY_SETTING)):
        ai_local.keep_key(key, place, actor)
    for name, value in new.items():
        store.save_setting(name, value, actor)
    from app.routes import analytics

    analytics._clear_ai_cache()  # an analysis kept from before is not shown under the new choice
    return show(request)


@router.get("/local/find")
def find(request: Request):
    _approver(request, admin=True)
    ai_local.note_own_port(request)
    try:
        return ai_local.find()
    except ai_local.BadAddress as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/local/look")
def look(body: Place, request: Request):
    """The models at an address that is not in use: nothing is saved."""
    _approver(request, admin=True)
    return _at_the_program(request, body.url, body.scope, body.local_api_key, lambda: {"models": ai_local.look(body.url, body.scope, body.local_api_key)})


@router.post("/local/test")
def test(body: Trial, request: Request):
    actor = _approver(request, admin=True)
    model, scope = body.model.strip(), body.scope or store.setting("ai_local_scope") or "computer"

    def tried():
        got = ai_local.test(body.url, model, scope, body.local_api_key)
        ai_local.keep_trial(body.url, scope, model, got, actor)
        return got

    return _at_the_program(request, body.url, scope, body.local_api_key, tried)


def _at_the_program(request: Request, url: str, scope: str, key: str, ask) -> dict:
    ai_local.note_own_port(request)
    try:
        return ask()
    except ai_local.BadAddress as exc:
        raise HTTPException(422, str(exc)) from None
    except ai_service.AIProviderError as exc:
        if getattr(exc, "status", None) in (401, 403):  # no failure: the page asks for the key
            sent = bool(key.strip()) or bool(ai_local.saved_key(ai_local.parse(url, scope)))
            return {"models": [], "wants_key": True, "sentence": ai_local.key_words(sent)}
        raise HTTPException(502, str(exc)) from None
