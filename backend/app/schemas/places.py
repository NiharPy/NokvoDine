"""What `/api/places/*` returns — the console's window onto `app/chat/places.py`.

Mirrors `Suggestion`/`Resolved` field for field rather than serialising the
dataclasses directly, the same discipline `app/schemas/courier.py`'s docstring
states for `PartnerOut`: a response shape declared here is one that changing
`Places`'s internals cannot silently change underneath a caller.
"""

from __future__ import annotations

from pydantic import BaseModel


class PlaceSuggestion(BaseModel):
    place_id: str
    title: str
    subtitle: str


class AutocompleteOut(BaseModel):
    suggestions: list[PlaceSuggestion]


class PlaceDetailsOut(BaseModel):
    latitude: float
    longitude: float
    formatted_address: str
    area: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | None = None
