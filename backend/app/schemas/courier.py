"""What the console sees of its delivery setup, and what it may send.

README §73. Three independent things share this surface: WHO delivers
(`self_delivery`, moved here from staff-only `PATCH /api/admin/restaurants/
{id}` so an owner can flip it themselves), WHERE FROM (`latitude`/`longitude`/
`delivery_radius_km`, moved here the same way — see `LocationIn`), and Pidge,
the one courier a restaurant can connect itself.

⚠️ `PartnerConnectIn.password` NEVER COMES BACK. `PartnerOut` is built field by
field from the account row rather than from the ORM instance, the same
discipline `app/schemas/whatsapp.py`'s docstring states for `ConnectionOut` —
so a credential can never be added to the model later and serialised to a
browser by accident.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.delivery import CourierAccount, CourierProvider
from app.models.restaurant import SELF_DELIVERY_FEE_CAP_PAISE


class LocationIn(BaseModel):
    """A restaurant's own dropoff point and how far it will travel from it.

    The two halves of `app/chat/address.py`'s "too far to deliver" check
    (`too_far`/`delivery_distance_km`), moved here from staff-only
    `PATCH /api/admin/restaurants/{id}` for the same reason `ModeIn` was:
    an owner should be able to set where they are without a NOKVO staff
    member doing it for them. Bundled together rather than split across two
    endpoints because they answer one question — "how far can we deliver" —
    and a console page setting one without the other would leave the radius
    check reading a mismatched pair.
    """

    latitude: float | None = None
    longitude: float | None = None
    delivery_radius_km: float | None = Field(default=None, gt=0, le=100)


class ModeIn(BaseModel):
    """Who delivers. Always sent in full — this endpoint IS the switch, not a
    general-purpose field update, so there is no "not being changed" case for
    `self_delivery` the way `app/schemas/admin.py`'s PATCH has."""

    self_delivery: bool
    #: Required the moment `self_delivery` is true and the restaurant has never
    #: set one — `app/api/courier.py` enforces this on the RESULTING state,
    #: exactly as `app/api/admin.py:update_restaurant` already does. `None`
    #: here means "leave whatever is already stored", which lets a request that
    #: only flips the switch back to Pidge omit it.
    self_delivery_fee_paise: int | None = Field(
        default=None, ge=0, le=SELF_DELIVERY_FEE_CAP_PAISE
    )


class PartnerConnectIn(BaseModel):
    """A restaurant's own Pidge credentials, plus where it delivers from.

    Coverage is Pidge's own vocabulary (`app/couriers.py:cmd_attach` builds the
    identical dict from CLI flags) — a centre, a radius, and the city/state/
    pincode Pidge's create-order refuses to book without.
    """

    username: str = Field(min_length=1, max_length=200)
    #: Write-only. See the module docstring.
    password: str = Field(min_length=1, max_length=200)

    radius_km: float | None = Field(default=None, gt=0, le=100)
    latitude: float | None = None
    longitude: float | None = None
    city: str | None = Field(default=None, max_length=80)
    state: str | None = Field(default=None, max_length=80)
    pincode: str | None = Field(default=None, max_length=12)


class PartnerEnableIn(BaseModel):
    enabled: bool


class PartnerOut(BaseModel):
    provider: CourierProvider
    connected: bool
    #: e.g. `"nokvo_r***"` — enough for an owner to recognise their own login,
    #: never enough to reuse. Built in `app/api/courier.py`, never from a raw
    #: field, so there is one place this masking can be gotten right.
    username_masked: str | None = None
    enabled: bool = False
    verified_at: datetime | None = None
    last_error: str | None = None
    coverage: dict = Field(default_factory=dict)
    circuit_open_until: datetime | None = None

    # ---------------------------------------------------------- their wallet
    #
    # ⚠️ NOT `delivery_wallets` — a wallet on Pidge's OWN account. See
    # `app/models/delivery.py:CourierAccount`.
    funds_exhausted_at: datetime | None = None
    funds_warned_at: datetime | None = None
    #: ⚠️ NULL MEANS "WE CANNOT SEE IT", NEVER ZERO. Populated only when
    #: `PIDGE_WALLET_BALANCE_PATH` points at a provider endpoint.
    balance_paise: int | None = None
    balance_checked_at: datetime | None = None
    topup_url: str | None = None


class DeliveryWalletHold(BaseModel):
    """Why the console renders the in-house switch disabled, when it is.

    `app/api/admin.py`'s §58 rule, surfaced here instead of waited for as a
    failed PATCH — see this session's decision to explain it in the UI rather
    than let an owner discover it as a 400.
    """

    balance_paise: int
    message: str


class DeliverySettingsOut(BaseModel):
    self_delivery: bool
    self_delivery_fee_paise: int | None = None
    partner: PartnerOut | None = None
    #: Present only while switching to in-house would be refused. `None` is
    #: "nothing is stopping you", not "unknown".
    wallet_hold: DeliveryWalletHold | None = None
    #: The restaurant's own location, set through `PATCH /location`. Read
    #: here so the console settings page can show what is already stored
    #: rather than starting blank on every visit.
    latitude: float | None = None
    longitude: float | None = None
    delivery_radius_km: float | None = None


def username_masked(username: str | None) -> str | None:
    """The first three characters and nothing else. Never the length either —
    a masked value that leaks length narrows a guess."""
    if not username:
        return None
    return f"{username[:3]}***"


def partner_out(
    account: CourierAccount | None,
    *,
    username: str | None,
    topup_url: str | None,
) -> PartnerOut | None:
    """`username` is decrypted by the caller — this module never imports
    `app.core.crypto`, so a schema file is never the place a credential could
    be mishandled."""
    if account is None:
        return None
    return PartnerOut(
        provider=account.provider,
        connected=True,
        username_masked=username_masked(username),
        enabled=account.enabled,
        verified_at=account.verified_at,
        last_error=account.last_error,
        coverage=account.coverage or {},
        circuit_open_until=account.circuit_open_until,
        funds_exhausted_at=account.funds_exhausted_at,
        funds_warned_at=account.funds_warned_at,
        balance_paise=account.balance_paise,
        balance_checked_at=account.balance_checked_at,
        topup_url=topup_url,
    )
