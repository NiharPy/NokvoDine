"""`/api/delivery/*` — a restaurant's own delivery setup: who carries the
food, and (if it is Pidge) the account that books it.

README §73. Tenant-scoped through `app/core/tenancy.py`, never through a body
or query parameter — the same rule `app/api/whatsapp.py`'s docstring states
and `tests/api/test_route_authz.py` enforces on the assembled app.

⚠️ THE PASSWORD IS WRITE-ONLY. `PUT /partner` accepts it; nothing this module
returns ever contains it — see `app/schemas/courier.py`'s docstring.

⚠️ THE PROBE RUNS BEFORE THE ROW IS WRITTEN. Same discipline `app/couriers.py`
states for the CLI's `attach`/`probe` split, collapsed into one request: a
typo in the password is a 400 with nothing stored, not a connected-looking row
that silently never books. It calls `Pidge.verify_credentials()`, not
`quote()` — `quote()` swallows a bad login into an ordinary decline, which
would make this probe worthless for the one thing it exists to catch.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core import crypto
from app.core.audit import record
from app.core.config import settings
from app.core.db import get_session
from app.core.money import rupees
from app.core.tenancy import RestaurantId
from app.delivery import registry
from app.delivery.base import CourierError
from app.delivery.pidge import Pidge
from app.delivery.wallet import sync_account
from app.core.audit import changed_fields
from app.models.delivery import CourierAccount, CourierProvider
from app.models.self_delivery import DeliveryPartner
from app.models.restaurant import SELF_DELIVERY_PER_KM_CAP_PAISE, Restaurant
from app.schemas.courier import (
    DeliveryWalletHold,
    DeliverySettingsOut,
    LocationIn,
    FulfilmentModesIn,
    ModeIn,
    PartnerConnectIn,
    PartnerEnableIn,
    partner_out,
)
from app.schemas.rider import RiderCreate, RiderOut, RiderUpdate
from app.wallet.service import wallet_for

log = logging.getLogger("nokvo.api.courier")

router = APIRouter(prefix="/api/delivery", tags=["delivery"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _now() -> datetime:
    return datetime.now(UTC)


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:  # pragma: no cover - FK holds; RestaurantId is trusted
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


async def _pidge_account(db: AsyncSession, restaurant_id: int) -> CourierAccount | None:
    return (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.restaurant_id == restaurant_id,
                CourierAccount.provider == CourierProvider.pidge,
            )
        )
    ).scalar_one_or_none()


def _mint_callback_token() -> str:
    """A secret for one restaurant's courier callback URL.

    `token_urlsafe(32)` is 43 characters of base64url over 256 bits of entropy,
    the same shape `checkout` and the tracking tokens use, and it fits the
    column with room to spare.
    """
    return secrets.token_urlsafe(32)


def callback_url_for(account: CourierAccount | None) -> str | None:
    """Where this account's provider should POST its status updates.

    ⚠️ BUILT HERE RATHER THAN IN THE SCHEMA, because it is assembled out of a
    deployment setting and a secret, and `app/schemas/courier.py` says of itself
    that it is never the place a credential could be mishandled.

    None when there is no token yet or no `PUBLIC_BASE_URL`: the console then
    shows nothing, which is better than a URL that 404s inside somebody else's
    dashboard.
    """
    if account is None or not account.callback_token:
        return None
    base = (settings.public_base_url or "").rstrip("/")
    if not base:
        return None
    return (
        f"{base}/api/webhooks/delivery/"
        f"{account.provider.value}/{account.callback_token}"
    )


def _coverage_from(restaurant: Restaurant) -> dict:
    """Pidge's coverage vocabulary, built from the restaurant's own address.

    ⚠️ ONE FUNCTION, BECAUSE TWO CALLERS MUST NOT DISAGREE. Connecting an
    account writes this, and changing the address rewrites it; if those two
    built the dict differently, a restaurant that moved would keep booking from
    wherever it was when it connected. Empty keys are omitted rather than sent
    as null — `Pidge._sender` falls back per field, and a null overwrites a
    perfectly good pickup value with nothing.
    """
    coverage: dict = {}
    if restaurant.latitude is not None and restaurant.longitude is not None:
        coverage["latitude"] = restaurant.latitude
        coverage["longitude"] = restaurant.longitude
    if restaurant.delivery_radius_km:
        coverage["radius_km"] = restaurant.delivery_radius_km
    for source, key in (
        ("city", "city"), ("state", "state"), ("postal_code", "pincode"),
    ):
        value = getattr(restaurant, source, None)
        if value:
            coverage[key] = value
    return coverage


async def _settings_out(
    db: AsyncSession, restaurant: Restaurant, account: CourierAccount | None
) -> DeliverySettingsOut:
    credential = None
    if account is not None and account.credentials_encrypted:
        try:
            stored = crypto.decrypt_json(account.credentials_encrypted)
            # ⚠️ THE SECRET IS WHAT IS MASKED, NOT THE USERNAME. The point of
            # this field is to let an owner tell WHICH credential is stored and
            # see it change when they replace it — and on a reconnect the
            # username is usually the same while the password is not. Masking
            # the username would show them an unchanged string after a
            # successful replacement. `api_key` is read second, for accounts
            # attached during the window when a key was asked for instead.
            credential = stored.get("password") or stored.get("api_key")
        except crypto.CredentialsUnavailable:
            # A rotated key, not a reason to fail the whole page — the same
            # call `app/delivery/registry.py:build_courier` makes and logs
            # rather than raises.
            log.warning(
                "courier pidge credentials unreadable for restaurant %s",
                restaurant.id,
            )

    hold = None
    if not restaurant.self_delivery:
        purse = await wallet_for(db, restaurant.id)
        if purse is not None and purse.balance_paise > 0:
            hold = DeliveryWalletHold(
                balance_paise=purse.balance_paise,
                message=(
                    "Spend your delivery wallet down before switching to your "
                    f"own rider: {rupees(purse.balance_paise)} left. It is "
                    "prepaid for NOKVO's delivery partners and cannot be "
                    "carried over."
                ),
            )

    return DeliverySettingsOut(
        topup_url=settings.pidge_topup_url or None,
        self_delivery=restaurant.self_delivery,
        fulfilment_modes=restaurant.fulfilment_modes,
        self_delivery_per_km_paise=restaurant.self_delivery_per_km_paise,
        partner=partner_out(
            account,
            credential=credential,
            topup_url=settings.pidge_topup_url,
            callback_url=callback_url_for(account),
        ),
        wallet_hold=hold,
        latitude=restaurant.latitude,
        longitude=restaurant.longitude,
        delivery_radius_km=restaurant.delivery_radius_km,
        pickup_address=restaurant.pickup_address,
        city=restaurant.city,
        state=restaurant.state,
        postal_code=restaurant.postal_code,
        prep_time_minutes=restaurant.prep_time_minutes,
        acceptance_sla_minutes=restaurant.acceptance_sla_minutes,
    )


@router.get("", response_model=DeliverySettingsOut)
async def get_settings(db: SessionDep, restaurant_id: RestaurantId) -> DeliverySettingsOut:
    restaurant = await _restaurant(db, restaurant_id)
    account = await _pidge_account(db, restaurant_id)
    if account is not None:
        await sync_account(db, account, restaurant)
        await db.commit()
        await db.refresh(account)
    return await _settings_out(db, restaurant, account)


@router.patch("/fulfilment", response_model=DeliverySettingsOut)
async def set_fulfilment_modes(
    body: FulfilmentModesIn,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> DeliverySettingsOut:
    """Whether this kitchen delivers, does collection, or both.

    ⚠️ **NO REFUSAL HERE, AND THAT IS DELIBERATE.** `set_mode` below refuses to
    turn self-delivery off because there is no third party left to carry the
    food — an order in that state is cooked with nobody assigned. Collection
    has no such hole: `takeaway_only` means nobody carries it because nobody is
    meant to, and the diner is told so before they pay.

    ⚠️ AND SWITCHING TO `takeaway_only` LEAVES CARTS ALONE. A diner halfway
    through a delivery order keeps the mode their cart already holds; the offer
    governs what is OFFERED next, not what was already answered. Re-pricing a
    cart underneath somebody is how a total changes between the screen they
    read and the button they press.
    """
    restaurant = await _restaurant(db, restaurant_id)
    restaurant.fulfilment_modes = body.fulfilment_modes
    await db.commit()
    await db.refresh(restaurant)
    return await _settings_out(db, restaurant)


@router.patch("/mode", response_model=DeliverySettingsOut)
async def set_mode(
    body: ModeIn, db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    """Who delivers. The same two rules `app/api/admin.py:update_restaurant`
    enforces for staff, checked here on the RESULTING state for the identical
    reason: "turn self-delivery on" and "set the fee" can arrive in either
    order, and a rule written against the request body would pass one that
    enables the switch while the column is still NULL."""
    restaurant = await _restaurant(db, restaurant_id)
    before_self_delivery = restaurant.self_delivery
    before_rate = restaurant.self_delivery_per_km_paise

    # ⚠️ THE ONLY REMAINING MODE, REFUSED AT THE EDGE. README §145 took every
    # courier out of rotation, so "not self-delivery" no longer selects a third
    # party — it selects nobody, and an order placed in that state is cooked
    # with no rider assigned and nothing written down to show it. This is a 400
    # rather than a silent coercion to true because the caller asked for
    # something specific and should be told it is gone, not quietly overruled.
    if not body.self_delivery:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "NOKVO Dine delivers in-house only — there is no delivery partner "
            "to switch to. Your own rider carries every order; the fee you "
            "charge for it is the one setting here.",
        )

    restaurant.self_delivery = body.self_delivery
    if body.self_delivery_per_km_paise is not None:
        restaurant.self_delivery_per_km_paise = body.self_delivery_per_km_paise

    if restaurant.self_delivery and restaurant.self_delivery_per_km_paise is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Set a delivery rate before saving. Send "
            "self_delivery_per_km_paise as well — paise per kilometre, 0 for "
            f"free delivery, up to {SELF_DELIVERY_PER_KM_CAP_PAISE} paise "
            "(₹10) per km.",
        )

    # ⚠️ §58's WALLET RULE IS DELIBERATELY GONE FROM THIS ENDPOINT. It used to
    # refuse the switch while the delivery wallet held anything, on the
    # reasoning that prepaid money is committed to couriers and a kitchen
    # spends it down first and then goes in-house.
    #
    # With README §145 there is nothing left to spend it on, which inverts the
    # rule: keeping it would refuse the ONLY mode that still exists, and the
    # restaurant could not take a delivery order at all until money it can no
    # longer use went to zero. A balance is now simply owed back — migration
    # `c81f4a27e6d3` refuses to run while any wallet holds one, so by the time
    # this code is live every balance has already been settled by a human.

    if (restaurant.self_delivery, restaurant.self_delivery_per_km_paise) != (
        before_self_delivery, before_rate,
    ):
        record(
            db,
            actor=user,
            action="restaurant.delivery_mode_changed",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "self_delivery": {
                    "from": str(before_self_delivery), "to": str(restaurant.self_delivery)
                },
            },
        )
        await db.commit()
        await db.refresh(restaurant)

    account = await _pidge_account(db, restaurant_id)
    return await _settings_out(db, restaurant, account)


@router.patch("/location", response_model=DeliverySettingsOut)
async def set_location(
    body: LocationIn, db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    """Where deliveries are measured from. See `LocationIn`'s docstring for
    why the two columns move together.

    Every field is `None` by default and left untouched when omitted, the
    same "omit to leave unchanged" convention `ModeIn.self_delivery_per_km_paise`
    uses — this endpoint is a general settings PATCH, unlike `/mode`, which is
    the switch itself and always sent in full.
    """
    if (body.latitude is None) != (body.longitude is None):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Send both latitude and longitude, or neither — one alone cannot "
            "be measured from.",
        )

    restaurant = await _restaurant(db, restaurant_id)
    before = (
        restaurant.latitude, restaurant.longitude, restaurant.delivery_radius_km,
        restaurant.pickup_address, restaurant.city, restaurant.state,
        restaurant.postal_code,
    )

    if body.latitude is not None:
        restaurant.latitude = body.latitude
        restaurant.longitude = body.longitude
    if body.delivery_radius_km is not None:
        restaurant.delivery_radius_km = body.delivery_radius_km
    for field in ("pickup_address", "city", "state", "postal_code"):
        value = getattr(body, field)
        if value is not None:
            setattr(restaurant, field, value)

    after = (
        restaurant.latitude, restaurant.longitude, restaurant.delivery_radius_km,
        restaurant.pickup_address, restaurant.city, restaurant.state,
        restaurant.postal_code,
    )
    if after != before:
        record(
            db,
            actor=user,
            action="restaurant.location_changed",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={"latitude": str(after[0]), "longitude": str(after[1]),
                    "delivery_radius_km": str(after[2]),
                    "pickup_address": str(after[3])},
        )
        # ⚠️ THE COURIER'S COVERAGE FOLLOWS THE ADDRESS, or a restaurant that
        # moved keeps having riders sent to where it used to be. The account
        # stores a snapshot because that is what `Pidge` reads; this is what
        # keeps the snapshot true.
        account = await _pidge_account(db, restaurant_id)
        if account is not None:
            account.coverage = _coverage_from(restaurant)
        await db.commit()
        await db.refresh(restaurant)

    account = await _pidge_account(db, restaurant_id)
    return await _settings_out(db, restaurant, account)


@router.put("/partner", response_model=DeliverySettingsOut)
async def connect_partner(
    body: PartnerConnectIn, db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    """Connect, or replace, THIS restaurant's own Pidge account.

    The owner's route. `app/api/admin.py` has a staff one that reaches the same
    `connect_pidge` below with an id from the path — see that route for why the
    two cannot be one.
    """
    return await connect_pidge(db, restaurant_id=restaurant_id, body=body, actor=user)


async def connect_pidge(
    db: AsyncSession,
    *,
    restaurant_id: int,
    body: PartnerConnectIn,
    actor,
) -> DeliverySettingsOut:
    """Connect, or replace, a restaurant's own Pidge account.

    ⚠️ PROVEN BEFORE IT IS STORED. `verify_credentials()` is asked first, on a
    throwaway `Pidge` instance nothing has written yet; only a pass reaches
    `db.add`/`db.commit`. `enabled` stays exactly what it was — connecting is
    not agreeing to use it, the same distinction `courier_accounts.enabled`'s
    docstring draws and `app/couriers.py attach` already respects.

    ⚠️ EXTRACTED FROM THE ROUTE BECAUSE THE TENANT ARRIVES TWO WAYS. An owner is
    scoped by `RestaurantId`, which reads `user.restaurant_id`; a NOKVO rep
    finishing an onboarding has no `restaurant_id` at all and would get a 409
    from it — the same reason `app/api/places.py` refuses to use that dependency.
    So the id is a parameter here and each route decides how it earned one.
    Everything below this line is identical for both, deliberately: two copies
    of a credential path is two places to forget the probe.
    """
    if not crypto.configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Delivery partner credentials cannot be stored on this deployment "
            "right now. Try again shortly, or contact support.",
        )

    restaurant = await _restaurant(db, restaurant_id)

    credentials = {"username": body.username, "password": body.password}

    # ⚠️ FROM THE RESTAURANT, NEVER FROM THE REQUEST. The form used to ask for
    # a centre, a radius and a city/state/pincode that the settings page had
    # already collected — two records of one fact, and the address a rider was
    # actually sent to was whichever got typed second.
    coverage = _coverage_from(restaurant)
    if "latitude" not in coverage:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Set where you deliver from in Settings first — Pidge needs a "
            "pickup point before it can quote or book.",
        )

    probe = Pidge(credentials, coverage)
    try:
        await probe.verify_credentials()
    except CourierError as exc:
        # ⚠️ **LOGGED, BECAUSE THIS USED TO HAPPEN INVISIBLY.** The 400 below
        # carries Pidge's own words to whoever is standing at the form — and
        # `from None` then dropped the chain, so a rejected connect left NO
        # trace on the server at all. The only record was a toast the operator
        # had already dismissed, and answering "why did Pidge refuse?" an hour
        # later meant asking them what they remembered seeing.
        #
        # ⚠️ THE REASON IS KEPT VERBATIM AND THE CREDENTIALS ARE NOT LOGGED.
        # Pidge distinguishes "username does not exist" from a wrong password,
        # and those need completely different answers — one is the wrong KIND
        # of credential, the other a typo. The same rule `_call` states for
        # Cashfree: the refusal is addressed to whoever has to fix it, and a
        # paraphrase loses the specificity.
        log.warning(
            "pidge refused credentials for restaurant %s: %s",
            restaurant_id,
            str(exc)[:300],
        )
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Pidge would not accept those credentials: {exc}",
        ) from None

    account = await _pidge_account(db, restaurant_id)
    is_new = account is None
    if account is None:
        account = CourierAccount(
            restaurant_id=restaurant_id, provider=CourierProvider.pidge, enabled=False
        )
        db.add(account)

    # `probe.credentials`, not the bare dict above. It carries whatever the
    # probe learned — nothing extra for an API key, and a freshly minted login
    # token for a legacy account, which is what stops the first real dispatch
    # paying for a second login.
    account.credentials_encrypted = crypto.encrypt_json(probe.credentials)
    # ⚠️ **MINTED ONCE, AND DELIBERATELY NOT ROTATED ON A RECONNECT.** This token
    # is half of a URL that lives inside the restaurant's Pidge account. Somebody
    # re-entering their password — which is what a reconnect usually is — must
    # not silently invalidate a callback URL they already registered there, or
    # updates would stop arriving with nothing on either side saying why.
    # Rotation is its own explicit action; see `regenerate_callback`.
    if not account.callback_token:
        account.callback_token = _mint_callback_token()
    account.coverage = coverage
    account.verified_at = _now()
    account.last_error = None
    # A fresh connection or a re-saved one earns a clean slate: the circuit
    # breaker and any funds hold were about the OLD credentials or a refusal
    # that may no longer apply.
    account.consecutive_failures = 0
    account.circuit_open_until = None
    account.funds_exhausted_at = None
    account.funds_warned_at = None
    account.balance_paise = None
    account.balance_checked_at = None

    await sync_account(db, account, restaurant)

    record(
        db,
        actor=actor,
        action="courier_account.connected" if is_new else "courier_account.reconnected",
        target_type="courier_account",
        # `None` for a new row: nothing has assigned it an id until the
        # `commit` below flushes it. A reconnect already has one.
        target_id=account.id,
        detail={"provider": CourierProvider.pidge.value},
    )
    await db.commit()
    await db.refresh(account)

    return await _settings_out(db, restaurant, account)


@router.patch("/partner", response_model=DeliverySettingsOut)
async def set_partner_enabled(
    body: PartnerEnableIn, db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    restaurant = await _restaurant(db, restaurant_id)
    account = await _pidge_account(db, restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Connect a Pidge account first."
        )

    if account.enabled != body.enabled:
        record(
            db,
            actor=user,
            action="courier_account.enabled_changed",
            target_type="courier_account",
            target_id=account.id,
            detail={"enabled": {"from": str(account.enabled), "to": str(body.enabled)}},
        )
        account.enabled = body.enabled
        await db.commit()
        await db.refresh(account)

    return await _settings_out(db, restaurant, account)


@router.delete("/partner", response_model=DeliverySettingsOut)
async def disconnect_partner(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    restaurant = await _restaurant(db, restaurant_id)
    account = await _pidge_account(db, restaurant_id)
    if account is not None:
        record(
            db,
            actor=user,
            action="courier_account.disconnected",
            target_type="courier_account",
            target_id=account.id,
            detail={"provider": CourierProvider.pidge.value},
        )
        await db.delete(account)
        await db.commit()

    return await _settings_out(db, restaurant, None)


@router.post("/partner/callback", response_model=DeliverySettingsOut)
async def regenerate_callback(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    """Mint a fresh callback URL for this restaurant's own courier account.

    ⚠️ **THE OLD URL STOPS WORKING THE MOMENT THIS RETURNS, AND THE PROVIDER
    STILL HOLDS IT.** Status updates therefore stop arriving until the new one
    is registered inside their Pidge account. That is exactly what makes a
    leaked URL revocable, and exactly why `connect_pidge` does NOT rotate on a
    reconnect — re-entering a password must not quietly break a registration
    somebody made weeks ago.

    It is also how an account connected before callback tokens existed gets one,
    without asking its owner to retype credentials that are already verified.
    """
    restaurant = await _restaurant(db, restaurant_id)
    account = await _pidge_account(db, restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Connect your Pidge account first — there is nothing for a callback "
            "to be about yet.",
        )

    account.callback_token = _mint_callback_token()
    record(
        db,
        actor=user,
        action="courier_account.callback_regenerated",
        target_type="courier_account",
        target_id=account.id,
        # ⚠️ THE TOKEN IS NOT IN THE DETAIL. An audit row is read by more people
        # than hold the secret, and "it changed" is the whole fact worth
        # recording — `app/core/audit.py`'s rule about `last_error` never
        # carrying credentials, applied to the thing itself.
        detail={"provider": CourierProvider.pidge.value},
    )
    await db.commit()
    await db.refresh(account)

    return await _settings_out(db, restaurant, account)


@router.post("/partner/probe", response_model=DeliverySettingsOut)
async def probe_partner(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> DeliverySettingsOut:
    """Re-verify the stored credentials. Also the console's "I've topped up"
    button: a pass clears a funds hold immediately rather than making a
    restaurant wait out `FUNDS_COOLING` (`app/delivery/dispatcher.py`)."""
    restaurant = await _restaurant(db, restaurant_id)
    account = await _pidge_account(db, restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Connect a Pidge account first."
        )

    courier = registry.build_courier(account)
    if courier is None or not isinstance(courier, Pidge):
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Stored credentials are unreadable. Reconnect your Pidge account.",
        )

    try:
        await courier.verify_credentials()
    except CourierError as exc:
        account.last_error = str(exc)[:500]
        await db.commit()
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Pidge refused the probe: {exc}"
        ) from None

    account.verified_at = _now()
    account.last_error = None
    # The whole point of a manual probe: prove funds are back rather than
    # waiting for `FUNDS_COOLING` to elapse on its own.
    account.funds_exhausted_at = None
    account.funds_warned_at = None
    registry.persist_credentials(account, courier)
    await sync_account(db, account, restaurant)
    await db.commit()
    await db.refresh(account)

    return await _settings_out(db, restaurant, account)


# ------------------------------------------------------------------- riders
#
# ⚠️ `/riders`, ON A ROUTER WHERE `/partner` ALREADY MEANS THE PIDGE ACCOUNT.
# The model is `DeliveryPartner` and it stays that way; the URL says what a
# merchant would say. Two nouns one letter apart on one router — one a person,
# one a billing login with a wallet attached — is how somebody eventually
# disables the wrong thing at seven on a Friday.
#
# ⚠️ AND NO `restaurant_id` ANYWHERE IN THE SIGNATURE. These moved here from
# `/api/admin/restaurants/{id}/partners`, where taking that parameter is both
# allowed and required. Here it is forbidden: `tests/api/test_route_authz.py`
# walks the assembled app and fails the build if any route outside `/api/admin`
# accepts one. The tenant comes from the signed-in user and nothing else, which
# is what makes a cross-tenant leak structurally impossible rather than merely
# unlikely — see `app/core/tenancy.py`.


async def _rider(
    db: AsyncSession, restaurant_id: int, rider_id: int
) -> DeliveryPartner:
    """One rider of THIS restaurant, or 404.

    Scoped by restaurant as well as id. `RestaurantId` makes the tenant
    untamperable, but the id in the path is still a number a signed-in merchant
    can change, and 404 — not 403 — for another tenant's rider is the house
    rule: a distinct 403 would confirm that the id exists somewhere.
    """
    rider = (
        await db.execute(
            select(DeliveryPartner).where(
                DeliveryPartner.id == rider_id,
                DeliveryPartner.restaurant_id == restaurant_id,
            )
        )
    ).scalar_one_or_none()
    if rider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such rider.")
    return rider


@router.get("/riders", response_model=list[RiderOut])
async def list_riders(
    db: SessionDep, restaurant_id: RestaurantId
) -> list[DeliveryPartner]:
    """Every rider, active or not.

    Deactivated ones are returned rather than filtered out: they are what the
    console needs in order to offer "bring them back", and a rider who is off
    this week is not the same fact as one who never existed.
    """
    return list(
        (
            await db.execute(
                select(DeliveryPartner)
                .where(DeliveryPartner.restaurant_id == restaurant_id)
                .order_by(DeliveryPartner.active.desc(), DeliveryPartner.created_at)
            )
        )
        .scalars()
        .all()
    )


@router.post(
    "/riders", response_model=RiderOut, status_code=status.HTTP_201_CREATED
)
async def add_rider(
    body: RiderCreate,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> DeliveryPartner:
    """Put a rider on the roster.

    ⚠️ A REPEATED NUMBER REACTIVATES RATHER THAN 409s. `uq_partner_phone` makes
    a second row impossible, and the realistic way an owner hits it is
    re-adding somebody who left in March — for whom the right answer is "they
    are back", not an error about a row the console never showed them. A number
    that is already ACTIVE is a genuine duplicate and is refused, because
    silently succeeding would suggest something changed.
    """
    existing = (
        await db.execute(
            select(DeliveryPartner).where(
                DeliveryPartner.restaurant_id == restaurant_id,
                DeliveryPartner.phone == body.phone,
            )
        )
    ).scalar_one_or_none()

    if existing is not None and existing.active:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{existing.name} is already registered on this number.",
        )

    if existing is not None:
        existing.active = True
        existing.name = body.name
        rider = existing
        action = "partner.reactivated"
    else:
        rider = DeliveryPartner(
            restaurant_id=restaurant_id, name=body.name, phone=body.phone
        )
        db.add(rider)
        action = "partner.added"

    await db.flush()
    record(
        db,
        actor=user,
        action=action,
        target_type="delivery_partner",
        target_id=rider.id,
        detail={"restaurant_id": restaurant_id, "name": rider.name},
    )
    await db.commit()
    await db.refresh(rider)
    return rider


@router.post("/riders/{rider_id}/app", response_model=RiderOut)
async def resend_app(
    rider_id: int,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> DeliveryPartner:
    """Send this rider the Android app again.

    ⚠️ IT NULLS A COLUMN RATHER THAN SENDING ANYTHING, and that is the whole
    design. `app/self_delivery/invite.py` owns the send, so a resend inherits
    its retries, its rate limiting and its "NOKVO's number, never the
    restaurant's" rule for free — and a Meta outage cannot fail the button an
    owner just pressed.

    Idempotent: pressing it twice before the loop ticks sends one message, not
    two, because the loop claims the row.
    """
    rider = (
        await db.execute(
            select(DeliveryPartner).where(
                DeliveryPartner.id == rider_id,
                DeliveryPartner.restaurant_id == restaurant_id,
            )
        )
    ).scalar_one_or_none()

    if rider is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such rider.")
    if not rider.active:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This rider is not active. Bring them back first.",
        )

    rider.app_invited_at = None
    record(
        db,
        actor=user,
        action="partner.app_resent",
        target_type="delivery_partner",
        target_id=rider.id,
        detail={"restaurant_id": restaurant_id},
    )
    await db.commit()
    await db.refresh(rider)
    return rider


@router.patch("/riders/{rider_id}", response_model=RiderOut)
async def update_rider(
    rider_id: int,
    body: RiderUpdate,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> DeliveryPartner:
    """Rename, renumber, or bring a rider back.

    ⚠️ CHANGING THE NUMBER DOES NOT REDIRECT A LINK ALREADY SENT.
    `delivery_runs.partner_phone` snapshots what was messaged, exactly as
    `orders.delivery_address_text` snapshots where an order went, so correcting
    a typo tomorrow does not rewrite who was actually contacted today.
    """
    rider = await _rider(db, restaurant_id, rider_id)

    sent = {
        k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None
    }
    before = {field: getattr(rider, field) for field in sent}

    if "phone" in sent and sent["phone"] != rider.phone:
        clash = (
            await db.execute(
                select(DeliveryPartner).where(
                    DeliveryPartner.restaurant_id == restaurant_id,
                    DeliveryPartner.phone == sent["phone"],
                    DeliveryPartner.id != rider.id,
                )
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"{clash.name} already has that number.",
            )

    for field, value in sent.items():
        setattr(rider, field, value)

    moved = changed_fields(before, sent)
    if moved:
        record(
            db,
            actor=user,
            action="partner.updated",
            target_type="delivery_partner",
            target_id=rider.id,
            detail={"restaurant_id": restaurant_id, **moved},
        )

    await db.commit()
    await db.refresh(rider)
    return rider


@router.delete("/riders/{rider_id}", response_model=RiderOut)
async def remove_rider(
    rider_id: int,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> DeliveryPartner:
    """Take a rider off the roster. DEACTIVATES; never deletes.

    ⚠️ A DELETE THAT DOES NOT DELETE, and the verb is the honest one for what
    the console is asking. `delivery_runs.partner_id` is `ON DELETE SET NULL`,
    so a real delete would quietly anonymise every delivery this person ever
    made — and "who carried order ND4K2P9" is the question asked when something
    went wrong with it. The row stays; `active` is what the offer path reads.
    """
    rider = await _rider(db, restaurant_id, rider_id)

    if rider.active:
        rider.active = False
        record(
            db,
            actor=user,
            action="partner.deactivated",
            target_type="delivery_partner",
            target_id=rider.id,
            detail={"restaurant_id": restaurant_id, "name": rider.name},
        )
        await db.commit()
        await db.refresh(rider)
    return rider
