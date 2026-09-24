"""A restaurant's own riders, as the console sends and receives them.

⚠️ "RIDER", NOT "PARTNER", ON THIS SURFACE — and the rename is the point of
having a module. The model is `DeliveryPartner`, but `/api/delivery/partner`
already means something else entirely: the restaurant's PIDGE ACCOUNT, with a
username, a password and a wallet. Two nouns one letter apart on one router,
one of them a person and the other a billing login, is how somebody eventually
disables the wrong thing. The database keeps its name; the API says what a
merchant would say.

These lived in `app/schemas/admin.py` while rider management was a NOKVO-staff
job. `app/api/admin.py` said what would end that: *"when the console grows an
operations screen this moves and the model does not."* It has, and it did.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.identity.phone import to_e164


def _rider_phone(value: str) -> str:
    """Digits only, then completed to E.164.

    Identical rule to `owner_phone` and for the identical reason: a rider
    reached by one spelling and stored as another is a link that goes nowhere,
    and the person typing it is standing in a restaurant rather than reading a
    spec. `to_e164` completes a bare ten-digit number; it does not reject one.
    """
    cleaned = value.strip()
    if not cleaned.isdigit():
        raise ValueError("must be digits only, with no '+' or spaces")
    if not 8 <= len(cleaned) <= 15:
        raise ValueError("must be between 8 and 15 digits")
    return to_e164(cleaned) or cleaned


class RiderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(max_length=20)

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str) -> str:
        return _rider_phone(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned


class RiderUpdate(BaseModel):
    """PATCH: only what was sent. `None` means "not changing this"."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    #: Deactivating is how a rider is removed — a run names the partner who took
    #: it, and deleting the row would erase who carried forty orders.
    active: bool | None = None

    @field_validator("phone")
    @classmethod
    def _phone(cls, value: str | None) -> str | None:
        return None if value is None else _rider_phone(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("must not be blank")
        return cleaned


class RiderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    phone: str
    active: bool
    created_at: datetime

    #: When NOKVO's own number sent them the Android app, or null when it has
    #: not yet. The console shows "app sent" against a rider so an owner can
    #: tell "they never got it" from "they got it and did not install it" —
    #: which are the two support calls this feature creates.
    app_invited_at: datetime | None = None
