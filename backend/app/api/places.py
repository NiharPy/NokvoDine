"""`/api/places/*` — Google Places, proxied, for the console.

⚠️ THE KEY NEVER REACHES A BROWSER. `frontend/lib/api.ts`'s `trackingMapUrl()`
already draws this line for the same reason: a Google key is a server-side
credential, and a `NEXT_PUBLIC_*` copy would publish it to every viewer. This
router is that same proxy pattern applied to autocomplete/details instead of
a static map image — the console does plain fetch-and-debounce against this,
never against Google directly.

Thin on purpose. Every real decision — the never-raise contract, the field
parsing, the session-token shape — already lives in `app/chat/places.py` and
is tested there (`tests/cart/test_places_client.py`); this module only shapes
its output into a stable response schema (`app/schemas/places.py`) and gates
it behind a session, the same as any other console route.

Not tenant-scoped. Both the staff admin console (`RestaurantForm.tsx`, used
for restaurants a given staff account has no `restaurant_id` link to) and the
restaurant self-service settings page call this, and it returns no tenant
data — a place suggestion is not owned by anyone — so `RestaurantId`
(`app/core/tenancy.py`) would incorrectly 409 the staff form. `CurrentUser`
is enough: anyone signed in, staff or restaurant, may look addresses up.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status

from app.api.auth import CurrentUser
from app.chat.places import Places
from app.schemas.places import AutocompleteOut, PlaceDetailsOut, PlaceSuggestion

router = APIRouter(prefix="/api/places", tags=["places"])

_places = Places()


@router.get("/autocomplete", response_model=AutocompleteOut)
async def autocomplete(
    user: CurrentUser,
    input: str = Query(min_length=1, max_length=200),
    session_token: str = Query(min_length=1, max_length=100),
    lat: float | None = None,
    lng: float | None = None,
) -> AutocompleteOut:
    # ⚠️ `suggest_or_none`, NOT `suggest`. This is the CONSOLE, where a person
    # is waiting on the answer and can act on the difference between "Google
    # knows of no such place" and "Google refused us". The diner path keeps the
    # lossy `suggest`, because there an outage must degrade an address flow
    # rather than fail an order — see `app/chat/places.py`.
    suggestions = await _places.suggest_or_none(
        input, latitude=lat, longitude=lng, session_token=session_token
    )
    if suggestions is None:
        return AutocompleteOut(suggestions=[], available=False)
    return AutocompleteOut(
        suggestions=[
            PlaceSuggestion(
                place_id=s.place_id, title=s.title, subtitle=s.subtitle
            )
            for s in suggestions
        ]
    )


@router.get("/details", response_model=PlaceDetailsOut)
async def details(
    user: CurrentUser,
    place_id: str = Query(min_length=1, max_length=200),
    session_token: str = Query(min_length=1, max_length=100),
) -> PlaceDetailsOut:
    resolved = await _places.details(place_id, session_token=session_token)
    if resolved is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Google could not resolve that place. Try searching again.",
        )
    return PlaceDetailsOut(
        latitude=resolved.latitude,
        longitude=resolved.longitude,
        formatted_address=resolved.formatted_address,
        area=resolved.area,
        city=resolved.city,
        state=resolved.state,
        pincode=resolved.pincode,
    )
