"""What a delivery will cost this diner, asked once, at checkout.

THE SEAM BETWEEN A CART AND A COURIER. `dispatch.select_courier` answers "who
should carry this?"; this module answers "and what do we bill for it?", and
builds the two `Address` objects both questions need out of the three shapes
this application stores a location in — a `Restaurant`, an `Order`, and a
`DinerAddress`.

⚠️ QUOTING FAILS SOFT, ALWAYS. No courier, no coverage, every quote timing out,
the whole delivery subsystem misconfigured: the answer is `None` and the caller
falls back to the restaurant's own fee. This is the rule `app/chat/places.py`
already follows for Google, and it matters more here — a courier API having a
bad afternoon must not stop a restaurant taking orders. Nothing in this module
raises.

⚠️ AND IT IS ASKED ONCE, AT CHECKOUT — not on every cart view. A quote is a
billable third-party call keyed on (address, time), and the cart is looked at
far more often than it is ordered.

⚠️ NO COURIER IS IN ROTATION TODAY (README §145), SO THE HALF OF THIS FILE THAT
RUNS IS THE OTHER ONE. `self_delivery_fee_paise` below is what actually prices
every delivery on the platform: the kitchen's own rider, billed per kilometre
(README §146). The courier seam above it is kept whole and quotes nobody.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import geo
from app.delivery.base import Address
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.delivery.pricing")


@dataclass(frozen=True, slots=True)
class CheckoutQuote:
    """A courier's price, and enough context to explain it to a person."""

    fee_paise: int
    provider: str
    pickup_eta_minutes: float = 0.0
    dropoff_eta_minutes: float = 0.0

    @property
    def minutes(self) -> int:
        """Roughly how long until it is at the door, for the diner.

        `dropoff_eta_minutes` ALONE. It already includes the courier's trip to
        the kitchen — Uber's `duration` is measured from the quote, not from
        pickup — so adding `pickup_eta_minutes` to it counts that leg twice and
        tells a diner 119 minutes about a 94-minute delivery.
        """
        return int(round(self.dropoff_eta_minutes))


# ------------------------------------------------------------- addresses
#
# Three sources, one shape. Written here rather than at each call site so that
# a courier can never be handed a pickup that names the restaurant and a
# dropoff that does not, or coordinates from one and a line from the other.


def pickup_from(restaurant: Restaurant) -> Address:
    """Where the food is. `delivery_area` is the nearest thing to a street.

    `Restaurant` has no address line of its own — `delivery_area` is a
    human-written description of where it serves — so the name is the fallback.
    A courier that needs more than that will refuse the quote, which is the
    honest outcome rather than a guess.
    """
    return Address(
        line=restaurant.delivery_area or restaurant.name,
        latitude=restaurant.latitude,
        longitude=restaurant.longitude,
        name=restaurant.name,
        phone=restaurant.whatsapp_phone,
    )


def dropoff_from_order(order) -> Address:
    """Where a placed order is going, from its own frozen copy.

    The ORDER's columns, never the address book's row. `DinerAddress.snapshot`
    exists so that editing or deleting a saved address cannot rewrite where a
    past order went, and reading the live row here would undo that.
    """
    parts = order.delivery_address or {}
    return Address(
        line=order.delivery_address_text or "",
        latitude=order.delivery_lat,
        longitude=order.delivery_lng,
        name=order.diner_name,
        phone=order.diner_wa_id,
        # From the order's own frozen copy. `DinerAddress.snapshot()` omits
        # empty keys rather than writing nulls, so these are simply absent on
        # an address nobody resolved — and a courier that needs them says so
        # through `covers()`.
        city=parts.get("city"),
        state=parts.get("state"),
        postal=parts.get("pincode"),
    )


def dropoff_from_address(address, diner_wa_id: str, name: str | None = None) -> Address:
    """Where an order about to be placed is going.

    Takes a `DinerAddress`, saved or transient — a diner who unticked "save this
    address" has a row-less object with `id is None`, and it must quote exactly
    the same as a saved one.
    """
    return Address(
        line=address.line,
        latitude=address.latitude,
        longitude=address.longitude,
        name=name,
        phone=diner_wa_id,
        city=getattr(address, "city", None),
        # `DinerAddress.state` (Google's `administrative_area_level_1`) is null
        # whenever nothing has geocoded this address. Null here means Pidge
        # reports `unquotable` and the order takes another courier — the honest
        # outcome for an address nobody resolved.
        state=getattr(address, "state", None),
        postal=getattr(address, "pincode", None),
    )


# ------------------------------------------------------- the kitchen's own fee
#
# README §146. No courier is involved in any of this: it is what a restaurant
# charges to send its own rider, and it is arithmetic, not a quote. It lives
# here anyway, next to `quote_at_checkout`, because "what does delivery cost"
# must have ONE place to be asked — a second answer written next to the cart
# would be the flat fee's whole failure mode all over again.


def journey_km(restaurant, address) -> float | None:
    """Kitchen to door, in kilometres, or None when that is not knowable.

    ⚠️ STRAIGHT-LINE, AND DELIBERATELY SO. A rider travels further than this —
    `app/couriers.py` puts the road factor at about 1.4 in Hyderabad — so the
    error is always in the diner's favour, and it is a number both sides can
    check on a map. Applying a road factor would make the bill depend on a
    constant nobody outside this file has ever seen.

    None means NOT PRICEABLE, never zero: a restaurant with no coordinates or
    an address Google has not seen has no distance, and calling that nought
    kilometres would put every unlocatable diner next door to the kitchen for
    free. Same rule `app/core/geo.py` states for the function underneath.
    """
    if address is None:
        return None
    return geo.distance_km(
        getattr(restaurant, "latitude", None),
        getattr(restaurant, "longitude", None),
        getattr(address, "latitude", None),
        getattr(address, "longitude", None),
    )


def self_delivery_fee_paise(restaurant, distance_km: float | None) -> int:
    """What this restaurant charges to carry an order that far. Integer paise.

    ⚠️ THE ONLY PLACE THE RATE IS EVER MULTIPLIED. `CartService.calculate_totals`
    calls it and nothing else does — every screen, receipt and invoice reads the
    result from `CartTotals`, so there is one definition of a delivery charge in
    the application, the way there is one definition of the tax.

    ⚠️ NO DISTANCE MEANS NO CHARGE, AND THE CALLER MUST SAY SO. NULL rate
    ("never configured") and an unknown distance both come back 0, which is the
    same answer the flat fee gave for NULL and for the same reason: billing a
    diner a number nobody chose is worse than billing them nothing. What must
    not happen is a screen printing that 0 as "delivery included" — `CartTotals`
    carries `delivery_per_km_paise` precisely so a renderer can tell "free" from
    "not priced yet".

    Decimal, not float: this multiplies money (README §5). `distance_km` is
    already rounded to 100 m by `app/core/geo.py`, so the product is exact to a
    tenth of a paisa and the rounding below only ever settles that.
    """
    rate = getattr(restaurant, "self_delivery_per_km_paise", None)
    if not rate or distance_km is None or distance_km <= 0:
        return 0
    fee = (Decimal(str(rate)) * Decimal(str(distance_km))).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP
    )
    return max(0, int(fee))


# ---------------------------------------------------------------- quoting


async def quote_at_checkout(
    db: AsyncSession,
    restaurant: Restaurant,
    diner_wa_id: str,
    address,
    *,
    order_value_paise: int,
) -> CheckoutQuote | None:
    """What a courier would charge to take this there. None means "flat fee".

    NONE IS NOT AN ERROR and is by far the most common answer today: no
    restaurant has a courier account, so every call returns it after one
    indexed query and no network at all.

    THE QUOTE IS FOR WHEN THE FOOD IS READY, not for now — the same
    `pickup_ready_at` the dispatcher uses when it books minutes later, so the
    two numbers describe the same journey and the variance between them means
    something.

    ⚠️ THIS COMMITS. `select_courier` writes circuit-breaker state to the
    account rows without committing, on the rule that the decision and its
    consequences land in one transaction with whatever the caller is doing.
    Checkout's caller commits its own session stage moments later, but a quote
    that timed out must not depend on that to be recorded — a courier that is
    down should be down for the next diner too.
    """
    from app.delivery.dispatch import select_courier

    try:
        selection = await select_courier(
            db,
            restaurant.id,
            pickup_from(restaurant),
            dropoff_from_address(address, diner_wa_id),
            pickup_ready_at=datetime.now(UTC)
            + timedelta(minutes=restaurant.prep_time_minutes or 0),
            order_value_paise=order_value_paise,
        )
        await db.commit()
    except Exception:  # noqa: BLE001 — a quote may never fail an order
        log.exception("checkout quote failed for restaurant %s", restaurant.id)
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001 — nothing left to salvage
            log.exception("could not roll back after a failed quote")
        return None

    if not selection.found:
        log.info(
            "no courier quote for restaurant %s: %s",
            restaurant.id,
            selection.decision.get("skipped")
            or selection.decision.get("note")
            or "no candidate",
        )
        return None

    quote = selection.winner.quote
    return CheckoutQuote(
        fee_paise=int(quote.fee_paise),
        provider=quote.provider,
        pickup_eta_minutes=quote.pickup_eta_minutes or 0.0,
        dropoff_eta_minutes=quote.dropoff_eta_minutes or 0.0,
    )
