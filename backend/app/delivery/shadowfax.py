"""Shadowfax Hyperlocal: a courier with no quote endpoint, and what follows.

⚠️ THE CENTRAL FACT ABOUT THIS PROVIDER: **SHADOWFAX WILL NOT QUOTE YOU.**

Uber has `/delivery_quotes`. Pidge has `/quote`. Shadowfax has neither, and not
because it was missed — the whole documented API was read
(`sfxmarketplace.docs.apiary.io`, blueprint pulled and grepped) and there is no
endpoint anywhere that returns a delivery price or a rider ETA:

    /v1/serviceability/                  pincode pair -> yes/no. No price.
    /v3/clients/orders/                  create. Prices nothing, returns an AWB.
    /v4/clients/orders/{awb}/track/      status history. No fee.
    /v1/clients/order_update/            edit customer details.

Shadowfax hyperlocal merchants are on a **negotiated rate card**, agreed once
with an account manager, not queried per order. That is the actual commercial
arrangement, so it is the one modelled here: the rate card lives on the account
and `quote()` reads it.

⚠️ THIS IS NOT A FABRICATED PRICE, AND THE DISTINCTION IS THE WHOLE POINT.
Inventing a plausible fee would be the §53 mistake with money attached — the
router would rank a number nobody agreed to, and `deliveries.booked_fee_paise`
would diverge from `quoted_fee_paise` on every single order with no explanation.
A rate card is the merchant's REAL contracted price, entered by whoever
negotiated it. When none is configured this courier DECLINES rather than
guessing, which is the same fail-closed rule `app/core/crypto.py:14-17` states
for an unset credential.

TWO CONSEQUENCES, BOTH GOOD

  * **`quote()` makes no network call at all.** It cannot miss `dispatch.py`'s
    2.0s fan-out deadline, cannot time out, and cannot open a circuit. It is
    free to ask, which is the property `covers()` exists to buy for everyone
    else.
  * **`pickup_eta_minutes` is `None`, honestly.** Shadowfax does not report
    when a rider reaches the kitchen, so this does not pretend to know.
    `router.UNKNOWN_PICKUP_MINUTES` prices that ignorance at a pessimistic 20
    minutes — a constant that exists BECAUSE shadowfax-through-Pidge returns a
    null `pickup_min` and won a live fan-out on silence. Direct Shadowfax is
    now scored by exactly the same rule as Shadowfax through Pidge, which is
    the only defensible way to rank the same rider twice.

⚠️ **WE CAN ALREADY REACH SHADOWFAX THROUGH PIDGE**, and both may be in one
fan-out. `app/delivery/pidge.py` prices porter, wefast and shadowfax side by
side, so the router can find itself ranking `shadowfax` against `pidge` whose
winning network is also shadowfax. That is not a bug and must not be
de-duplicated: the two are different commercial paths to the same rider, at
different prices, and picking the cheaper is the entire job. The `decision` JSON
records `network` for the Pidge side, so which one won is answerable later.

⚠️ **TWO ENDPOINTS LOOK LIKE A CANCEL AND ONLY ONE IS.**
`/v3/clients/orders/cancel/` is real. The marketplace API's
`/v1/clients/order_update/` is not — it answers `200 {"message":"Request
accepted."}` to a status of `"banana"` and changes nothing. See `cancel()`.

⚠️ NO DATABASE IN HERE, like every provider.

CONTRACT PROVENANCE. Auth, hosts, the order-state vocabulary, the create body
and the push-callback shape are all from Shadowfax's own published blueprint and
are quoted verbatim in `tests/delivery/test_shadowfax.py`. What is NOT verified
against a live account is that a hyperlocal merchant is provisioned on these
same marketplace routes — no Shadowfax credentials exist in this deployment yet,
so nothing here has been run against the real API. `python -m app.couriers probe`
is how that gets settled before any diner's order depends on it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.core.geo import distance_km
from app.delivery.base import (
    Address,
    Booking,
    Courier,
    CourierError,
    CourierUnavailable,
    Coverage,
    Quote,
)
from app.identity.phone import to_e164

log = logging.getLogger("nokvo.delivery.shadowfax")

#: Both hosts, from the blueprint's own table. Staging is a real environment
#: with its own token, not a flag on production — booking against the wrong one
#: either dispatches a rider nobody wanted or silently does nothing at all.
API_BASE = "https://dale.shadowfax.in/api"
API_BASE_STAGING = "https://dale.staging.shadowfax.in/api"

TIMEOUT_SECONDS = 15.0

#: Shadowfax's order states, from the blueprint's `status_id` table, mapped onto
#: ours. Deliberately partial: the e-commerce vocabulary carries a lot of states
#: a point-to-point food delivery never reaches (`recd_at_an_intermediate_dc`,
#: `reopen_ndr`, `item_manifested`), and anything unrecognised leaves the
#: delivery where it is rather than guessing. `app/delivery/status.py` will not
#: move a delivery backwards anyway, so an unmapped state is inert, not lossy.
#:
#: ⚠️ `picked` IS THE MOMENT THE FOOD LEAVES THE KITCHEN, and mapping it to
#: `picked_up` is what advances the ORDER to `out_for_delivery` — the diner's
#: "on its way" message. Everything after it maps to `picked_up` too, so a hub
#: scan cannot walk the order backwards.
STATUS_MAP: dict[str, str] = {
    "new": "booked",
    "assigned_for_seller_pickup": "assigned",
    "ofp": "assigned",
    "picked": "picked_up",
    "recd_at_rev_hub": "picked_up",
    "received_at_pickup_hub": "picked_up",
    "recd_at_fwd_hub": "picked_up",
    "recd_at_fwd_dc": "picked_up",
    "recd_at_an_intermediate_dc": "picked_up",
    "in_transit": "picked_up",
    "assigned_for_delivery": "picked_up",
    "ofd": "picked_up",
    "delivered": "delivered",
    "cancelled_by_customer": "cancelled",
    # Return-to-seller means the food came back to the kitchen. For the DINER
    # that is a delivery that did not happen, which is `cancelled` — there is no
    # separate "returned" state and inventing one would change `TERMINAL`.
    "rts": "cancelled",
    "rts_d": "cancelled",
    "rts_nd": "cancelled",
    "lost": "cancelled",
}


class Shadowfax(Courier):
    """One restaurant's Shadowfax Hyperlocal account."""

    name = "shadowfax"

    def __init__(
        self,
        credentials: dict[str, Any],
        coverage: dict[str, Any] | None = None,
        *,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        # A COPY, for the reason `uber.py` gives. Nothing here refreshes a
        # token — Shadowfax's is static — so `credentials_changed` is never
        # raised, but the attribute exists because `registry.persist_credentials`
        # asks every courier and a missing attribute would be an AttributeError
        # on a path that must not fail.
        self.credentials = dict(credentials or {})
        self._coverage = coverage or {}
        self._timeout = timeout
        self.credentials_changed = False

    @property
    def configured(self) -> bool:
        """The token alone. ⚠️ NOT the rate card.

        A missing rate card is a pricing gap, not a broken account: `book()`,
        `track()` and `covers()` all work without one, and an existing delivery
        must keep being tracked even if someone clears the pricing. It surfaces
        as a decline in `quote()`, where it is logged and visible to `probe`.
        """
        return bool(self.credentials.get("api_token"))

    @property
    def _base(self) -> str:
        return API_BASE_STAGING if self.credentials.get("staging") else API_BASE

    # --------------------------------------------------------------- coverage
    def covers(self, pickup: Address, dropoff: Address) -> Coverage:
        """The account's own radius, plus the pincodes Shadowfax insists on.

        ⚠️ `/v1/serviceability/` IS NOT CALLED, and that is a deliberate
        repetition of the rule `covers()` is for: it is a network round trip,
        and a `covers()` that makes a request defeats its own purpose
        (`base.py:Courier.covers`). It is also pincode-pair only, so it answers
        a coarser question than the radius already does.

        A MISSING PINCODE IS `unquotable`, NOT `no` — the Pidge lesson. Create
        requires a 6-digit `pincode` at BOTH ends, so a diner whose address
        Google never resolved cannot be booked. Saying so here means the order
        quietly takes another courier, instead of being quoted, ranked, won, and
        then failing at booking with the food already cooking.
        """
        if not (pickup.located and dropoff.located):
            return Coverage.unquotable
        if not (dropoff.postable and self._sender(pickup).postable):
            return Coverage.unquotable

        centre_lat = self._coverage.get("latitude")
        centre_lng = self._coverage.get("longitude")
        radius_km = self._coverage.get("radius_km")
        if centre_lat is None or centre_lng is None or not radius_km:
            return Coverage.yes

        for point in (pickup, dropoff):
            km = distance_km(centre_lat, centre_lng, point.latitude, point.longitude)
            if km is None or km > float(radius_km):
                return Coverage.no
        return Coverage.yes

    def _sender(self, pickup: Address) -> Address:
        """The kitchen, with the parts Shadowfax insists on spelled out.

        Identical reasoning to `pidge.py:_sender`, and identical storage:
        `restaurants` has no city/state/pincode columns, so they sit on the
        courier account beside the radius. Two providers needing the same three
        fields is now a pattern rather than a one-off, and it is still not a
        reason to add three columns to `restaurants` for a fact only couriers
        care about.
        """
        if pickup.postable:
            return pickup
        return replace(
            pickup,
            city=pickup.city or self._coverage.get("city"),
            state=pickup.state or self._coverage.get("state"),
            postal=pickup.postal or self._coverage.get("pincode"),
        )

    # ------------------------------------------------------------- transport
    async def _send(
        self, method: str, path: str, *, json: dict | None = None
    ) -> httpx.Response:
        """The transport, with no interpretation.

        Split out because `cancel()` cannot use `_request`: its verdict is a
        `responseCode` in the BODY that disagrees with the HTTP status — a 200
        can carry 304, and a 400 can carry 500. A helper that raises on the
        status code would throw away the answer.
        """
        if not self.configured:
            raise CourierUnavailable("shadowfax credentials are not configured")
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                return await client.request(
                    method,
                    f"{self._base}{path}",
                    # ⚠️ "Token", NOT "Bearer". Verified live: Bearer, a bare
                    # token and no header all 401.
                    headers={
                        "Authorization": f"Token {self.credentials['api_token']}"
                    },
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise CourierError(f"shadowfax unreachable: {exc}") from exc

    async def _request(
        self, method: str, path: str, *, json: dict | None = None
    ) -> dict:
        """One place a Shadowfax failure becomes a `CourierError`.

        Same transient/permanent split as the other two: a transport failure is
        never permanent because nothing refused the request, and a 4xx that is
        not 429 will fail identically on retry.

        ⚠️ NO 401 CARVE-OUT, unlike Uber and Pidge. Their tokens are fetched and
        can be stale, so a 401 is recoverable by getting another. Shadowfax's is
        issued by a human and mailed over; a 401 means it is wrong or revoked,
        and retrying is just a second wrong request.
        """
        response = await self._send(method, path, json=json)

        if response.status_code in (200, 201):
            try:
                payload = response.json() or {}
            except ValueError as exc:
                raise CourierError("shadowfax returned non-JSON") from exc
            if not isinstance(payload, dict):
                raise CourierError("shadowfax returned a non-object body")
            # ⚠️ HTTP 200 IS NOT SUCCESS ON ITS OWN. The blueprint's own 200
            # examples carry an `errors` field, and the Pidge lesson — a 200
            # with `price: 0` for a 1,538 km journey — is that a provider's
            # status code and its verdict are different questions.
            errors = payload.get("errors")
            if errors:
                raise CourierError(
                    f"shadowfax {method} {path} refused: {str(errors)[:300]}",
                    permanent=True,
                )
            return payload

        raise CourierError(
            f"shadowfax {method} {path} failed HTTP {response.status_code}: "
            f"{response.text[:300]}",
            permanent=400 <= response.status_code < 500
            and response.status_code != 429,
        )

    # ------------------------------------------------------------------ verbs
    async def quote(
        self,
        pickup: Address,
        dropoff: Address,
        *,
        pickup_ready_at: datetime,
        order_value_paise: int,
    ) -> Quote | None:
        """The contracted rate card, applied to this journey. NO NETWORK CALL.

        ⚠️ `pickup_ready_at` IS NOT USED, and cannot be: there is nothing to
        send it to. Uber prices for when the food is ready, Pidge prices for
        now, and Shadowfax prices from a table that does not know what time it
        is. Stated rather than left to be noticed, because it is a real
        limitation of this courier and not an oversight here.

        Returns None — a decline, not an error — when there is no rate card, or
        when the journey falls outside the one that was agreed.
        """
        card = self._coverage.get("rate_card") or {}
        if not card:
            log.info(
                "shadowfax has no rate card configured; declining to quote. "
                "Set one with `python -m app.couriers attach --rate-card-*`."
            )
            return None

        km = distance_km(
            pickup.latitude, pickup.longitude, dropoff.latitude, dropoff.longitude
        )
        if km is None:
            # `covers()` should have caught this. Restated because a fabricated
            # zero-kilometre journey would price at the base fare and win.
            return None

        # ⚠️ STRAIGHT-LINE, AND THE RATE CARD MUST BE WRITTEN FOR IT.
        # `distance_km` is haversine; a rider drives roads. Measured in
        # Hyderabad this session, road distance ran about 1.4x straight-line, so
        # a card whose per-km rate was copied off a road-distance contract
        # under-prices every delivery by roughly that factor. `road_factor`
        # exists so the correction is a stated number on the account rather than
        # a discrepancy someone finds in the monthly invoice.
        billable_km = km * float(card.get("road_factor") or 1.0)

        max_km = card.get("max_km")
        if max_km and billable_km > float(max_km):
            log.info(
                "shadowfax rate card stops at %s km; %.1f km declined",
                max_km, billable_km,
            )
            return None

        fee = _rate(card, billable_km)
        if fee <= 0:
            # A zero fee is the Pidge refusal signature, and it means the same
            # thing here: nothing real was priced.
            return None

        return Quote(
            provider=self.name,
            # ⚠️ NO QUOTE HANDLE, and unlike Pidge not even a notional one:
            # nothing was reserved with Shadowfax, so there is no id and no TTL.
            # The price is contractual and does not expire, which is why
            # `expires_at` is left None rather than invented.
            external_id="",
            pickup=pickup,
            dropoff=dropoff,
            fee_paise=fee,
            # ⚠️ None, NOT ZERO. Shadowfax reports no rider ETA anywhere in its
            # API. `router.UNKNOWN_PICKUP_MINUTES` prices the unknown; a zero
            # here would make this courier look instantaneous and win every
            # fan-out on silence, which is the exact bug the shadowfax network
            # inside Pidge already caused once.
            pickup_eta_minutes=None,
            dropoff_eta_minutes=None,
            raw={
                "rate_card": card,
                "straight_line_km": round(km, 2),
                "billable_km": round(billable_km, 2),
                # Stashed for `book()`, which has to declare the value of the
                # FOOD and only receives a `Quote`. See `_order_value`.
                "order_value_paise": int(order_value_paise or 0),
            },
        )

    async def book(self, quote: Quote, *, reference: str, items: list[str] | None = None) -> Booking:
        """Create the order. `POST /v3/clients/orders/`.

        ⚠️ `rts_details` IS REQUIRED AND IT IS THE RESTAURANT. "Return to
        seller" is an e-commerce idea — where an undelivered parcel goes — and
        for food that is back to the kitchen it came from. Sending the diner's
        address here (the shape the field names suggest) would tell Shadowfax to
        return a failed delivery to the person who never received it.

        ⚠️ `payment_mode` IS ALWAYS PREPAID AND `cod_amount` ALWAYS ZERO. There
        is no payment system in this codebase — `app/orders/notify.py` tells a
        cancelled diner "You haven't been charged" — so asking a rider to
        collect cash would create a settlement obligation to Shadowfax that
        nothing here could reconcile. The diner settles with the restaurant, as
        they do today.
        """
        dropoff = quote.dropoff
        if quote.pickup is None or dropoff is None:
            raise CourierError(
                "cannot book a shadowfax order from a quote with no addresses",
                permanent=True,
            )
        pickup = self._sender(quote.pickup)
        for label, point in (("restaurant", pickup), ("dropoff", dropoff)):
            if not point.postable:
                raise CourierError(
                    f"shadowfax needs a city, state and pincode for the {label}",
                    permanent=True,
                )

        try:
            payload = await self._request(
                "POST",
                "/v3/clients/orders/",
                json=self._create_body(pickup, dropoff, quote, reference, items),
            )
        except CourierError as exc:
            # ⚠️ THE RETRY THAT WOULD HAVE ORPHANED A REAL DELIVERY. Measured on
            # staging: creating twice with one `client_order_id` is REFUSED, and
            # the refusal names the AWB of the order that already exists:
            #
            #     "Order for COID : NDDUPTEST01 is already created with
            #      AWB : SF1811301303OKP"
            #
            # Good news and a trap together. Shadowfax will not double-dispatch,
            # but our create is not idempotent from OUR side: if the first
            # request succeeded and its response was lost — a timeout, a
            # redeploy mid-flight — `dispatcher.py` retries, gets a PERMANENT
            # error, and gives up on a delivery that is genuinely happening. A
            # rider collects the food and nothing in this system is tracking it.
            #
            # So the AWB is recovered from the message and the existing order
            # adopted. `_read` on the way in is the same idea: at-least-once
            # delivery means the second attempt has to be able to find the
            # first.
            existing = _existing_awb(str(exc))
            if existing is None:
                raise
            log.warning(
                "shadowfax order %s already exists as %s; adopting it rather "
                "than failing the retry", reference, existing,
            )
            tracked = await self.track(existing)
            if tracked is not None:
                # `track()` reports fee 0 — Shadowfax never states one — so the
                # contracted price is put back, exactly as a fresh book would.
                return replace(tracked, fee_paise=quote.fee_paise)
            return Booking(
                provider=self.name, external_id=existing,
                status="booked", fee_paise=quote.fee_paise,
            )

        return _booking(payload, fallback_fee=quote.fee_paise, reference=reference)

    def _create_body(
        self,
        pickup: Address,
        dropoff: Address,
        quote: Quote,
        reference: str,
        items: list[str] | None,
    ) -> dict:
        """The create body, split out so `book()` reads as its error handling."""
        return {
            "order_details": {
                "client_order_id": reference,
                # ⚠️ RUPEES, NOT PAISE. Shadowfax's own example is
                # `"product_value": 515` against `"price": 4500.0` — a
                # rupee figure. Converted at the boundary through Decimal,
                # the way `pidge.py:_paise` converts the other direction.
                "product_value": _rupees(_order_value(quote)),
                "payment_mode": "Prepaid",
                "cod_amount": 0,
            },
            "customer_details": {
                "name": dropoff.name or f"Order {reference}",
                "contact": _contact(dropoff.phone),
                "address_line_1": dropoff.line,
                "city": dropoff.city,
                "state": dropoff.state,
                "pincode": _pincode(dropoff.postal),
                "latitude": _coord(dropoff.latitude),
                "longitude": _coord(dropoff.longitude),
            },
            "pickup_details": {
                "name": pickup.name or "Restaurant",
                "contact": _contact(pickup.phone),
                "address_line_1": pickup.line,
                "city": pickup.city,
                "state": pickup.state,
                "pincode": _pincode(pickup.postal),
                "latitude": _coord(pickup.latitude),
                "longitude": _coord(pickup.longitude),
            },
            # Where the food goes if it cannot be delivered: back to the
            # kitchen. See the docstring.
            "rts_details": {
                "name": pickup.name or "Restaurant",
                "contact": _contact(pickup.phone),
                "address_line_1": pickup.line,
                "city": pickup.city,
                "state": pickup.state,
                "pincode": _pincode(pickup.postal),
            },
            "product_details": _products(items, reference),
        }

    async def cancel(self, external_id: str) -> bool:
        """Call off a booked delivery. `POST /v3/clients/orders/cancel/`.

        ⚠️ **I FIRST SHIPPED THIS AS `return False`, AND THAT WAS WRONG.** The
        endpoint is real; it is documented in the *unified* blueprint rather
        than the marketplace one, and I had only read the marketplace one. The
        marketplace API's `order_update` looks like a cancel and is not — it
        answered `200 {"message":"Request accepted."}` to a status of
        `"banana"` and left the order untouched — and finding that lie is what
        made "there is no cancel" feel confirmed instead of unchecked.

        ⚠️ **THE VERDICT IS `responseCode` IN THE BODY, NOT THE HTTP STATUS.**
        They disagree on purpose:

            200 + responseCode 200   cancelled
            200 + responseCode 304   QUEUED — it is out for pickup or in transit,
                                     and will be cancelled at the next facility
            400 + responseCode 400   bad AWB, or too late (already delivered)
            400 + responseCode 500   transient; Shadowfax says "try again"

        Reading `response.status_code` alone gets the queued case backwards
        (a real cancellation reported as a failure) and the 500 case backwards
        (a retryable blip reported as a permanent no).

        ⚠️ AND ONE MORE THE DOCUMENTATION DOES NOT MENTION: a just-created order
        answers `400 "Order is being processed. Please try cancelling after
        sometime"`. That is transient dressed as permanent — see below.

        Measured on staging: cancelling twice is safe and idempotent — the
        second answers "Pickup request is already cancelled" — and `request_id`
        accepts either the AWB **or** our own `client_order_id`.
        """
        response = await self._send(
            "POST",
            "/v3/clients/orders/cancel/",
            json={
                "request_id": external_id,
                # Required by the contract, and it is what a human reads in
                # Shadowfax's dashboard when they ask why the rider was stood
                # down. Ours is always the same reason: we called it off.
                "cancel_remarks": "Cancelled by the restaurant",
            },
        )

        try:
            payload = response.json() or {}
        except ValueError:
            payload = {}
        code = payload.get("responseCode")
        message = str(payload.get("responseMsg") or response.text[:200])

        if code in (200, 304):
            # 304 is "queued for cancellation" — the shipment is moving and will
            # be stopped at the next facility. That IS a cancellation, just not
            # an instant one, and reporting it as a failure would have the
            # dispatcher book a second courier for food nobody is carrying.
            log.info("shadowfax cancelled %s: %s", external_id, message)
            return True

        if code == 500 or response.status_code >= 500 or _retryable(message):
            # ⚠️ NOT AN ANSWER, SO NOT A `False`. Two cases land here and the
            # second is invisible in every blueprint — found only by cancelling
            # a delivery seconds after booking it:
            #
            #     400  "Order is being processed. Please try cancelling
            #           after sometime"
            #
            # A freshly created order is not yet cancellable. It arrives as a
            # 400, which reads exactly like "too late" — and `False` means "the
            # food is already delivered, there is nothing to undo". Returning
            # that here would tell the dispatcher a live delivery could not be
            # stopped when three seconds later it could. Measured: the same
            # AWB cancels cleanly on the retry.
            raise CourierError(
                f"shadowfax could not process the cancellation of "
                f"{external_id} yet: {message}"
            )

        # Bad AWB, or too late — the food is already delivered and there is
        # nothing to undo. `Courier.cancel` defines False as exactly this.
        log.info("shadowfax would not cancel %s: %s", external_id, message)
        return False

    async def track(self, external_id: str) -> Booking | None:
        """`GET /v4/clients/orders/{awb}/track/`. The reconciler's method."""
        payload = await self._request(
            "GET", f"/v4/clients/orders/{external_id}/track/?format=json"
        )
        return _booking(payload, fallback_fee=0, reference=external_id)


# ----------------------------------------------------------------- pricing


def _rate(card: dict, km: float) -> int:
    """The rate card, in integer paise. ⚠️ THROUGH `Decimal`.

    A base fare covering the first `base_km`, then `per_km_paise` beyond it,
    floored at `min_paise`. Deliberately the simplest shape that matches how
    hyperlocal contracts are actually written; anything richer is a slab table,
    and a slab table nobody has been given cannot be tested against reality.

    README §5: money is integer paise and a float never touches it. The distance
    is unavoidably a float, so the multiplication happens in `Decimal` and lands
    on an integer once — `int(1.15 * 100)` being 114 is the failure this rule
    exists to prevent, and it costs a real rupee on a real bill.
    """
    try:
        base = Decimal(str(card.get("base_paise") or 0))
        base_km = Decimal(str(card.get("base_km") or 0))
        per_km = Decimal(str(card.get("per_km_paise") or 0))
        distance = Decimal(str(km))
    except (InvalidOperation, ValueError, TypeError):
        log.warning("shadowfax rate card is not numeric: %r", card)
        return 0

    extra = max(Decimal(0), distance - base_km)
    total = base + (extra * per_km)

    minimum = card.get("min_paise")
    if minimum:
        try:
            total = max(total, Decimal(str(minimum)))
        except (InvalidOperation, ValueError, TypeError):
            pass

    return int(total.to_integral_value())


def _rupees(paise: int) -> int:
    """Integer paise into whole rupees, for the one field that wants them.

    Truncating, not rounding: `product_value` is a declared value for the
    rider's liability, and rounding it UP would over-declare. The paise are not
    lost — nothing is billed off this number.
    """
    return int(Decimal(int(paise or 0)) / 100)


def _order_value(quote: Quote) -> int:
    """What the rider is carrying, in paise.

    ⚠️ NOT THE DELIVERY FEE. `product_value` is the value of the FOOD, and
    `Quote` does not carry it — `Courier.quote` takes `order_value_paise` but
    the quote it returns has no field for it, because no other provider needs it
    at booking time. Recovered from the raw bundle where `quote()` stashed it,
    and zero when absent, which declares nothing rather than declaring the
    delivery fee as the value of the meal.
    """
    return int((quote.raw or {}).get("order_value_paise") or 0)


#: The refusal Shadowfax returns when a `client_order_id` has been used
#: before. Captured from staging verbatim:
#:
#:     Order for COID : NDDUPTEST01 is already created with AWB : SF1811301303OKP
_DUPLICATE = re.compile(r"already created with AWB\s*:\s*([A-Za-z0-9]+)")


#: Shadowfax's transient cancellation refusals, which arrive as HTTP 400 and
#: are indistinguishable from a permanent one by status code alone.
_RETRYABLE_CANCEL = (
    "being processed",
    "try cancelling after sometime",
    "please try again",
)


def _retryable(message: str) -> bool:
    """Whether a 400 from the cancel route is actually "not yet"."""
    lowered = (message or "").lower()
    return any(hint in lowered for hint in _RETRYABLE_CANCEL)


def _existing_awb(message: str) -> str | None:
    """The AWB buried in a duplicate-create refusal, or None.

    Parsing an error string is ugly and it is the only handle offered: the
    refusal carries no structured field, and the alternative is abandoning a
    delivery that is really happening. See `book()`.
    """
    found = _DUPLICATE.search(message or "")
    return found.group(1) if found else None


# ----------------------------------------------------------------- parsing


def _contact(raw: str | None) -> str:
    """Ten digits. Shadowfax requires "10 (minimum) digit phone number".

    `to_e164` stays the one place a number becomes canonical
    (`app/identity/phone.py`); this trims the country code back off at the
    boundary, exactly as `pidge.py:_mobile` does and as `uber.py:_phone` adds a
    '+' at its own. A BOUNDARY CONVERSION, NOT A SECOND NORMALISER.
    """
    canonical = to_e164(raw)
    if not canonical:
        return ""
    if canonical.startswith("91") and len(canonical) > 10:
        return canonical[2:]
    return canonical


def _pincode(postal: str | None) -> int | None:
    """A 6-digit pincode as a NUMBER — the blueprint types it as one.

    None when it is not six digits, so a malformed value fails Shadowfax's own
    validation with a clear message rather than being coerced into a plausible
    wrong number.
    """
    digits = "".join(c for c in (postal or "") if c.isdigit())
    return int(digits) if len(digits) == 6 else None


def _coord(value: float | None) -> str | None:
    """Latitude and longitude are STRINGS in this API ("12.0000")."""
    return None if value is None else f"{value:.6f}"


def _products(items: list[str] | None, reference: str) -> list[dict]:
    """The manifest, as Shadowfax's `product_details` array.

    At least one entry is required and `sku_name` is mandatory within it, so an
    order whose lines never reached us still books — under its own code, which
    is what is printed on the bag and what the rider will be asked for.
    """
    lines = [line for line in (items or []) if line]
    if not lines:
        lines = [f"Order {reference}"]
    # `price` is required per product. Zero rather than a split of the order
    # total: the food's value is declared once in `order_details.product_value`,
    # and dividing it across lines would invent per-item prices we do not have.
    return [{"sku_name": line, "price": 0} for line in lines]


def _booking(payload: dict, *, fallback_fee: int, reference: str) -> Booking:
    """Create and track responses share a shape closely enough for one reader.

    Create returns `{"data": {...}}`; track returns `{"order_details": {...}}`.
    Both carry `awb_number` and `status`, which is everything a `Booking` needs.
    """
    data = (payload or {}).get("data") or (payload or {}).get("order_details") or {}

    raw_status = str(data.get("status") or "").lower()
    return Booking(
        provider="shadowfax",
        # ⚠️ THE AWB IS THE HANDLE, not the id. `deliveries.external_id` is what
        # `track()` and the push callback are both keyed on, and the callback
        # sends `awb_number` — so storing the numeric `id` here would leave
        # every webhook unmatchable.
        external_id=str(data.get("awb_number") or reference),
        status=STATUS_MAP.get(raw_status, "booked"),
        # Shadowfax never states a delivery fee — it is the contracted rate
        # card, which is what we quoted. Carried through so
        # `deliveries.booked_fee_paise` is the real agreed price rather than
        # zero.
        fee_paise=fallback_fee,
        tracking_url=data.get("customer_track_url"),
        # ⚠️ UNDOCUMENTED, AND FOUND ONLY BY CALLING IT. `rider_name` and
        # `rider_contact` appear in the live v4 track response and in NO version
        # of the published blueprint. They are null until a rider is allocated,
        # which is exactly why reading the docs alone would have concluded this
        # provider never names its courier — and the console would have shown a
        # restaurant an empty "who is coming" for the life of the integration.
        courier_name=data.get("rider_name") or None,
        courier_phone=data.get("rider_contact") or None,
        raw=payload,
    )
