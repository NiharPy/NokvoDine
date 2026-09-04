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

    #: Whether the lookup itself worked.
    #:
    #: ⚠️ THE FIELD THAT SEPARATES "NO SUCH PLACE" FROM "GOOGLE REFUSED US", and
    #: the console needs both. `Places._request` collapses every failure — a key
    #: restricted to the wrong IP, the wrong API enabled, a quota, a timeout —
    #: into an empty result so a diner's order never dies over it. Without this
    #: flag the console inherits that silence: an operator types an address into
    #: what looks like a plain text box, nothing ever drops down, and there is
    #: nothing on screen or in the response to say why.
    #:
    #: True with an empty `suggestions` list is a real answer: Google looked and
    #: knows of no such place.
    available: bool = True


class PlaceDetailsOut(BaseModel):
    latitude: float
    longitude: float
    formatted_address: str
    area: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | None = None
