"""What the console sees of its delivery setup, and what it may send.

README §73. Three independent things share this surface: WHO delivers
(`self_delivery`, moved here from staff-only `PATCH /api/admin/restaurants/
{id}` so an owner can flip it themselves), WHERE FROM (`latitude`/`longitude`/
`delivery_radius_km`, moved here the same way — see `LocationIn`), and Pidge,
the one courier a restaurant can connect itself.

⚠️ `PartnerConnectIn.api_key` NEVER COMES BACK. `PartnerOut` is built field by
field from the account row rather than from the ORM instance, the same
discipline `app/schemas/whatsapp.py`'s docstring states for `ConnectionOut` —
so a credential can never be added to the model later and serialised to a
browser by accident.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.delivery import CourierAccount, CourierProvider
from app.models.restaurant import (
    SELF_DELIVERY_PER_KM_CAP_PAISE,
    FulfilmentModes,
)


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

    #: The same picker that yields the coordinates yields these, and the
    #: console used to throw them away — so a restaurant that had said where it
    #: is still had to type its city, state and pincode again to connect a
    #: courier. They travel together because they describe one place; sending
    #: coordinates without them is how the two halves drift apart.
    pickup_address: str | None = Field(default=None, max_length=400)
    city: str | None = Field(default=None, max_length=80)
    state: str | None = Field(default=None, max_length=80)
    postal_code: str | None = Field(default=None, max_length=12)


class FulfilmentModesIn(BaseModel):
    """Whether this kitchen delivers, does collection, or both.

    ⚠️ ITS OWN ENDPOINT RATHER THAN A FIELD ON `ModeIn`, because that switch
    answers "who carries the food" and refuses anything but the kitchen's own
    rider. This answers "does anybody carry it at all", which is a different
    question with a different refusal — and folding them together would put
    two unrelated 400s behind one PATCH.
    """

    model_config = ConfigDict(extra="forbid")

    fulfilment_modes: FulfilmentModes


class ModeIn(BaseModel):
    """Who delivers. Always sent in full — this endpoint IS the switch, not a
    general-purpose field update, so there is no "not being changed" case for
    `self_delivery` the way `app/schemas/admin.py`'s PATCH has."""

    self_delivery: bool
    #: What the kitchen charges PER KILOMETRE, in paise (README §146).
    #:
    #: Required the moment `self_delivery` is true and the restaurant has never
    #: set one — `app/api/courier.py` enforces this on the RESULTING state,
    #: exactly as `app/api/admin.py:update_restaurant` already does. `None`
    #: here means "leave whatever is already stored".
    self_delivery_per_km_paise: int | None = Field(
        default=None, ge=0, le=SELF_DELIVERY_PER_KM_CAP_PAISE
    )


class PartnerConnectIn(BaseModel):
    """A restaurant's own Pidge API key. Nothing else.

    ⚠️ IT NO LONGER CARRIES AN ADDRESS, AND THAT IS THE POINT. Coverage is
    Pidge's own vocabulary — a centre, a radius, and the city/state/pincode its
    create-order refuses to book without — and this form used to ask for every
    one of them. The restaurant had already given us its address on the
    settings page; asking again made two records of one fact, and the one a
    rider is sent to was whichever was typed second.

    `app/api/courier.py:connect_pidge` now builds coverage from the restaurant
    row, and `set_location` rewrites it when the address changes.
    """

    #: ⚠️ **WRITE-ONLY, AND THE PAIR PIDGE ACTUALLY AUTHENTICATES.** Neither
    #: ever comes back — see the module docstring.
    #:
    #: A single `api_key` replaced these for a while, on the belief that Pidge's
    #: dashboard key authenticates every call on its own. That was never
    #: measured, and `/login` was: as of 2026-09-15 it still exists and still
    #: answers an empty body with `"username" is required, "password" is
    #: required`, while any unrecognised bearer value is a flat
    #: `401 invalid token`. The login exchange is the contract this file can
    #: demonstrate, so it is the one asked for.
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class PartnerEnableIn(BaseModel):
    enabled: bool


class PartnerOut(BaseModel):
    provider: CourierProvider
    connected: bool
    #: e.g. `"••••4f2a"` — enough for an owner to tell which key is stored,
    #: never enough to reuse. Built here, never from a raw field, so there is
    #: one place this masking can be gotten right.
    credential_masked: str | None = None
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

    #: THIS RESTAURANT'S OWN callback URL, to be registered inside its own Pidge
    #: account. ⚠️ NEVER THE PLATFORM ONE: `DELIVERY_CALLBACK_TOKEN` is a single
    #: secret for the whole deployment, and a restaurant holding it could push a
    #: status onto any other restaurant's delivery. This URL names one account,
    #: so it is theirs to see and theirs to leak. Null when no token has been
    #: minted or `PUBLIC_BASE_URL` is unset — the console shows nothing rather
    #: than a URL that goes nowhere.
    callback_url: str | None = None


class DeliveryWalletHold(BaseModel):
    """Why the console renders the in-house switch disabled, when it is.

    `app/api/admin.py`'s §58 rule, surfaced here instead of waited for as a
    failed PATCH — see this session's decision to explain it in the UI rather
    than let an owner discover it as a 400.
    """

    balance_paise: int
    message: str


class DeliverySettingsOut(BaseModel):
    #: Pidge's own dashboard. ⚠️ TOP-LEVEL, NOT ONLY ON `PartnerOut`, because
    #: the console needs it BEFORE an account exists: getting the API key means
    #: going to Pidge, so the connect form has to be able to point there too.
    #: `PartnerOut.topup_url` stays for the wallet-email path that already
    #: reads it; the console renders this one in both places so there is a
    #: single URL on screen.
    topup_url: str | None = None
    self_delivery: bool
    #: Which ways this kitchen will hand food over. Served here rather than on
    #: its own endpoint because the console's delivery settings page is already
    #: where an owner goes to say how food leaves the building.
    fulfilment_modes: FulfilmentModes = FulfilmentModes.delivery_only
    #: Paise per kilometre, not per delivery (README §146). The console reads
    #: `delivery_radius_km` beside it, because the rate alone does not tell an
    #: owner what their diners will actually pay.
    self_delivery_per_km_paise: int | None = None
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
    #: Read back so the console can show the address a courier will be sent to
    #: rather than a pair of coordinates nobody can check by eye.
    pickup_address: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None

    #: How long this kitchen says it needs, and how long an order may sit
    #: unaccepted before `app/orders/sla.py` cancels it.
    #:
    #: ⚠️ **SERVED HERE FOR THE REASON `fulfilment_modes` IS — this is the
    #: console's one read of how a kitchen operates — AND BECAUSE THE ORDER
    #: BOARD CANNOT HONESTLY INVENT THEM.** The board now shows a `new` order's
    #: clock escalating toward the minute it will be swept, and `sla.py` is
    #: explicit that the timeout is per restaurant: "One global constant would
    #: impose a service level on kitchens that never agreed to it." A countdown
    #: computed from an assumed 20 minutes would be a false factual claim on
    #: screen for every kitchen set to anything else.
    #:
    #: Both are NOT NULL on `restaurants` with defaults, so neither is optional
    #: here — a board that had to handle "unknown" would be back to guessing.
    prep_time_minutes: int = 0
    acceptance_sla_minutes: int = 20


def credential_masked(value: str | None) -> str | None:
    """The LAST four characters, and never the length.

    ⚠️ THE END, NOT THE BEGINNING — the opposite of the username masking this
    replaced, and the change matters now that the value is a secret rather
    than a login name. `f"{value[:3]}***"` handed out the first three
    characters of an API key, which is three characters of a credential given
    to anyone who can open the page. The tail identifies the key to the person
    who pasted it and is worth nothing to anyone else.

    A fixed number of dots, so the length stays hidden either way — a masked
    value that leaks length narrows a guess.
    """
    if not value:
        return None
    return f"••••{value[-4:]}"


def partner_out(
    account: CourierAccount | None,
    *,
    credential: str | None,
    topup_url: str | None,
    callback_url: str | None = None,
) -> PartnerOut | None:
    """`credential` is decrypted by the caller — this module never imports
    `app.core.crypto`, so a schema file is never the place a credential could
    be mishandled."""
    if account is None:
        return None
    return PartnerOut(
        provider=account.provider,
        connected=True,
        credential_masked=credential_masked(credential),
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
        callback_url=callback_url,
    )
