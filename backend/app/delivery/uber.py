"""Uber Direct: quotes, deliveries, and a token that must not be fetched twice.

⚠️ THE ACCESS TOKEN LASTS THIRTY DAYS AND MUST BE CACHED. Uber's own
authentication guide says so — "should be cached and re-used across requests
until (or shortly before) expiration" — and fetching one per call is the obvious
mistake, because the OAuth exchange looks like part of the request. It is not:
it is a monthly event that a naive client turns into a per-order one, doubling
every latency the router was built to minimise.

⚠️ NO DATABASE IN HERE, so this cannot cache the token itself. The credentials
bundle is passed in, this mutates its own copy, and `credentials_changed` tells
the caller — which holds the session — to write it back encrypted. Same rule as
`app/onboarding/provider.py:9-13`: a provider talks to its API and returns plain
data.

MONEY. Uber returns `fee` in the currency's MINOR unit, which for INR is paise —
so no conversion, and deliberately no float anywhere near it. The one place a
decimal string would appear is the other direction (`app/catalog/product.py`),
and the same rule holds: the invariant does not get an exception because a wire
format has a decimal point in it.

COVERAGE IS OURS, NOT THEIRS. Uber has no "do you serve this address" endpoint
short of asking for a quote, so `covers()` reads the account's stored region.
Getting that wrong costs a wasted call; asking Uber would cost one every time,
which is the thing `covers()` exists to avoid.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.core.geo import distance_km
from app.identity.phone import to_e164
from app.delivery.base import (
    Address,
    Booking,
    Coverage,
    Courier,
    CourierError,
    CourierUnavailable,
    Quote,
)

log = logging.getLogger("nokvo.delivery.uber")

AUTH_URL = "https://auth.uber.com/oauth/v2/token"
API_BASE = "https://api.uber.com/v1"

#: The only scope Direct needs.
SCOPE = "eats.deliveries"

#: Refresh this far before expiry rather than at it. A token that expires
#: mid-request is an avoidable 401, and a day is nothing against thirty.
TOKEN_MARGIN = timedelta(days=1)

#: Uber's own timeout, not the router's. `dispatch.py` imposes a much tighter
#: deadline on the fan-out; this is the ceiling for a call nobody is waiting on,
#: like a cancellation.
TIMEOUT_SECONDS = 15.0

#: Uber's delivery statuses, mapped to ours. `pickup` and `dropoff` both mean a
#: courier is moving, which is `assigned` until the food is actually collected.
STATUS_MAP: dict[str, str] = {
    "pending": "booked",
    "pickup": "assigned",
    "pickup_complete": "picked_up",
    "dropoff": "picked_up",
    "delivered": "delivered",
    "canceled": "cancelled",
    "returned": "cancelled",
}


class UberDirect(Courier):
    """One restaurant's Uber Direct account."""

    name = "uber_direct"

    def __init__(
        self,
        credentials: dict[str, Any],
        coverage: dict[str, Any] | None = None,
        *,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        # A COPY. The caller's dict is what sits on the account row; mutating it
        # in place would make "did the token change?" unanswerable.
        self.credentials = dict(credentials or {})
        self._coverage = coverage or {}
        self._timeout = timeout
        self.credentials_changed = False

    @property
    def configured(self) -> bool:
        return bool(
            self.credentials.get("client_id")
            and self.credentials.get("client_secret")
            and self.credentials.get("customer_id")
        )

    # --------------------------------------------------------------- coverage
    def covers(self, pickup: Address, dropoff: Address) -> Coverage:
        """Whether this account's region contains both ends.

        `unquotable` when either point has no coordinates — see
        `app/delivery/base.py:Coverage` on why that is not "no".
        """
        if not (pickup.located and dropoff.located):
            return Coverage.unquotable

        centre_lat = self._coverage.get("latitude")
        centre_lng = self._coverage.get("longitude")
        radius_km = self._coverage.get("radius_km")
        if centre_lat is None or centre_lng is None or not radius_km:
            # No region configured. Uber is the authority on its own coverage
            # and will refuse the quote if it does not serve the address, so an
            # unconfigured account asks rather than assuming — one wasted call
            # beats silently never dispatching.
            return Coverage.yes

        for point in (pickup, dropoff):
            km = distance_km(centre_lat, centre_lng, point.latitude, point.longitude)
            if km is None or km > float(radius_km):
                return Coverage.no
        return Coverage.yes

    # ------------------------------------------------------------------ auth
    async def _token(self) -> str:
        """A valid access token, from cache when possible.

        The cache is the credentials bundle itself, so it survives a restart and
        is shared across replicas the moment the caller persists it — unlike an
        in-process cache, which every worker fills separately.
        """
        cached = self.credentials.get("access_token")
        expires_raw = self.credentials.get("token_expires_at")
        if cached and expires_raw:
            try:
                expires = datetime.fromisoformat(str(expires_raw))
            except ValueError:
                expires = None
            if expires is not None:
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=UTC)
                if expires - TOKEN_MARGIN > datetime.now(UTC):
                    return str(cached)

        if not self.configured:
            raise CourierUnavailable("uber direct credentials are not configured")

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    AUTH_URL,
                    data={
                        "client_id": self.credentials["client_id"],
                        "client_secret": self.credentials["client_secret"],
                        "grant_type": "client_credentials",
                        "scope": SCOPE,
                    },
                )
        except httpx.HTTPError as exc:
            raise CourierError(f"uber auth unreachable: {exc}") from exc

        if response.status_code != 200:
            raise CourierError(
                f"uber auth failed HTTP {response.status_code}: {response.text[:200]}",
                # A refused credential will be refused identically next time.
                permanent=400 <= response.status_code < 500
                and response.status_code != 429,
            )

        body = response.json()
        token = body.get("access_token")
        if not token:
            raise CourierError("uber auth returned no access_token", permanent=True)

        # `expires_in` is documented as 30 days. Trusted, but bounded — a
        # provider that one day returns a year would otherwise have us cache a
        # token past any revocation.
        seconds = min(int(body.get("expires_in") or 0), 30 * 24 * 3600) or 3600
        self.credentials["access_token"] = token
        self.credentials["token_expires_at"] = (
            datetime.now(UTC) + timedelta(seconds=seconds)
        ).isoformat()
        self.credentials_changed = True
        log.info("uber direct token refreshed, valid %d hours", seconds // 3600)
        return str(token)

    # ------------------------------------------------------------- transport
    async def _request(
        self, method: str, path: str, *, json: dict | None = None
    ) -> dict:
        """One place an Uber failure becomes a `CourierError`.

        The transient/permanent split matches `app/channels/meta.py`: a
        transport failure is never permanent because nothing refused the
        request, a 4xx that is not 429 will fail identically on retry, and a
        401 is carved out because a rotated token is recoverable by fetching
        another.
        """
        token = await self._token()
        url = f"{API_BASE}/customers/{self.credentials['customer_id']}{path}"

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise CourierError(f"uber unreachable: {exc}") from exc

        if response.status_code in (200, 201):
            try:
                return response.json()
            except ValueError as exc:
                raise CourierError("uber returned non-JSON") from exc

        permanent = (
            400 <= response.status_code < 500 and response.status_code != 429
        )
        if response.status_code == 401:
            # The cached token was revoked or rotated. Drop it so the next
            # attempt fetches a fresh one rather than replaying a dead one.
            self.credentials.pop("access_token", None)
            self.credentials.pop("token_expires_at", None)
            self.credentials_changed = True
            permanent = False

        raise CourierError(
            f"uber {method} {path} failed HTTP {response.status_code}: "
            f"{response.text[:300]}",
            permanent=permanent,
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
        """What Uber would charge, and how soon a driver reaches the kitchen.

        `pickup_ready_dt` is what makes booking at acceptance work: the quote is
        for when the food is READY, not for now, so a driver is not sent to wait
        through twenty-five minutes of cooking.
        """
        body = {
            "pickup_address": pickup.line,
            "dropoff_address": dropoff.line,
            "pickup_latitude": pickup.latitude,
            "pickup_longitude": pickup.longitude,
            "dropoff_latitude": dropoff.latitude,
            "dropoff_longitude": dropoff.longitude,
            "pickup_ready_dt": _iso(pickup_ready_at),
            "manifest_total_value": order_value_paise,
        }
        # ⚠️ E.164 HERE TOO, NOT ONLY IN `book()`. These went out raw, and Uber
        # refused every one of them:
        #
        #     {"dropoff_phone_number": "dropoff phone number is not valid."}
        #
        # And it refused them INVISIBLY: a 400 is permanent, `quote()` treats a
        # permanent error as a decline, so the router reported "no courier
        # available" and checkout fell back to the flat fee. Nothing logged an
        # error, and every quote on the platform would have failed this way.
        if _phone(pickup.phone):
            body["pickup_phone_number"] = _phone(pickup.phone)
        if _phone(dropoff.phone):
            body["dropoff_phone_number"] = _phone(dropoff.phone)

        try:
            payload = await self._request("POST", "/delivery_quotes", json=body)
        except CourierError as exc:
            # A PERMANENT refusal is a decline, not a fault: Uber saying it will
            # not serve this address is the same answer as having no driver, and
            # counting it against the courier would open a circuit over an
            # address problem.
            if exc.permanent:
                log.info("uber declined to quote: %s", exc)
                return None
            raise

        fee = payload.get("fee")
        if fee is None:
            return None

        return Quote(
            provider=self.name,
            external_id=str(payload.get("id") or ""),
            # Carried onto the quote because booking needs them again — a
            # `quote_id` alone is refused. See `base.Quote.pickup`.
            pickup=pickup,
            dropoff=dropoff,
            # Already the minor unit. For INR that is paise, so no conversion —
            # and no float on the way through.
            fee_paise=int(fee),
            # `pickup_duration` is minutes until a courier reaches the
            # KITCHEN — the proximity signal the router ranks on. `duration` is
            # minutes until it reaches the DOOR, and already includes the
            # pickup leg, so the two must never be added together.
            pickup_eta_minutes=_minutes(payload.get("pickup_duration")),
            dropoff_eta_minutes=_minutes(payload.get("duration")),
            expires_at=_parse(payload.get("expires")),
            raw=payload,
        )

    async def book(
        self, quote: Quote, *, reference: str, items: list[str] | None = None
    ) -> Booking:
        """Create the delivery. ⚠️ A `quote_id` ON ITS OWN IS REFUSED.

        The first version of this sent `{"quote_id", "external_id"}` and would
        have failed on every single order in production. Uber says so plainly:

            {"code": "invalid_params", "metadata": {
                "pickup_address": "This field is required.",
                "pickup_name": "This field is required.",
                "pickup_phone_number": "This field is required.",
                "dropoff_address": "This field is required.",
                "dropoff_name": "This field is required.",
                "dropoff_phone_number": "This field is required.",
                "manifest": "Please provide at least one manifest item description"}}

        Everything a quote already described has to be repeated, which is why
        `Quote` carries its own pickup and dropoff.
        """
        pickup = quote.pickup
        dropoff = quote.dropoff
        if pickup is None or dropoff is None:
            raise CourierError(
                "cannot book an uber delivery from a quote with no addresses",
                permanent=True,
            )

        body: dict[str, Any] = {
            "quote_id": quote.external_id,
            "external_id": reference,
            "pickup_address": pickup.line,
            "pickup_name": pickup.name or "Restaurant",
            "pickup_phone_number": _phone(pickup.phone),
            "dropoff_address": dropoff.line,
            # Uber requires a name for the person at the door. A diner who never
            # told us theirs still has an order, so the code stands in — it is
            # what the courier will ask for, and it is on the bag.
            "dropoff_name": dropoff.name or f"Order {reference}",
            "dropoff_phone_number": _phone(dropoff.phone),
            "manifest_items": _manifest(items),
        }

        # ⚠️ THE COORDINATES ARE NOT OPTIONAL WHEN A `quote_id` IS PRESENT.
        # Uber geocodes the address strings independently on create, lands
        # somewhere fractionally different from the quote, and refuses the whole
        # delivery:
        #
        #     {"param_details": "delivery location changed"}
        #
        # Measured: strings alone -> 400; strings plus these -> 201 at the
        # quoted fee. Dropping `quote_id` instead also works, and is WRONG —
        # create then re-prices (₹167.98 against a quoted ₹172.29), so the
        # diner is billed a number they never agreed to, which is the whole
        # thing `render.confirm_higher_delivery` exists to prevent.
        for prefix, point in (("pickup", pickup), ("dropoff", dropoff)):
            if point.located:
                body[f"{prefix}_latitude"] = point.latitude
                body[f"{prefix}_longitude"] = point.longitude

        if self.credentials.get("test_mode"):
            # ⚠️ ROBO COURIER. A test account simulates the whole lifecycle —
            # pending, pickup, delivered — with no human dispatched anywhere.
            # Set per ACCOUNT rather than per deployment so that a row is
            # self-describing: nobody has to work out later whether restaurant
            # 97's deliveries in August were real.
            body["test_specifications"] = {
                "robo_courier_specification": {"mode": "auto"}
            }

        payload = await self._request("POST", "/deliveries", json=body)
        return _booking(self.name, payload)

    async def cancel(self, external_id: str) -> bool:
        try:
            await self._request("POST", f"/deliveries/{external_id}/cancel")
        except CourierError as exc:
            # Too late to cancel is an answer, not a failure — the food is
            # already moving and there is nothing to undo.
            if exc.permanent:
                log.info("uber would not cancel %s: %s", external_id, exc)
                return False
            raise
        return True

    async def track(self, external_id: str) -> Booking | None:
        payload = await self._request("GET", f"/deliveries/{external_id}")
        return _booking(self.name, payload)


# ----------------------------------------------------------------- parsing


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _minutes(value: Any) -> float:
    """⚠️ UBER'S DURATIONS ARE ALREADY MINUTES. Do not divide.

    This function divided by 60 for a day, on the assumption — never checked
    against a real response — that a duration on a wire is seconds. A live
    quote settles it:

        "created": "2026-08-30T07:33:29Z",
        "duration": 94,
        "dropoff_eta": "2026-08-30T09:07:44Z"

    which is created + 94 MINUTES, to the second. `pickup_duration: 25` is 25
    minutes to reach the kitchen, not 25 seconds — no courier has ever reached
    a kitchen in 25 seconds.

    THE BUG WAS INVISIBLE AND EXPENSIVE. Every ETA came out sixty times too
    small, so `router.py`'s `eta_minutes × lateness_paise_per_minute` term
    contributed ₹1 where it should contribute ₹75 — and "how close is a driver
    to the restaurant", one of the four signals this router was built to weigh,
    silently stopped counting. Nothing failed. The diner was also told "about 2
    minutes to you" about a 94-minute delivery.
    """
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _phone(raw: str | None) -> str:
    """E.164 WITH the '+', because Uber refuses anything else.

    ⚠️ THIS IS A BOUNDARY CONVERSION, NOT A SECOND NORMALISER.
    `app/identity/phone.py` is "the one place a phone number becomes canonical"
    and holds the country-code assumption; this only adds the '+' that the rest
    of this system deliberately does not store. Reimplementing the digit rules
    here is how `917569672503` and `7569672503` came to mean two different
    restaurants in the first place.

    Both shapes reach this function for real: `diner_wa_id` is a bare WhatsApp
    id (`919876543210`, no plus) and `restaurants.whatsapp_phone` may still be
    a ten-digit national number. Uber accepts neither.
    """
    canonical = to_e164(raw)
    if not canonical:
        # Blank rather than a guess, so Uber refuses loudly. A delivery nobody
        # can be phoned about is one a courier abandons at the gate.
        return ""
    return f"+{canonical}"


def _manifest(items: list[str] | None) -> list[dict]:
    """What is in the bag. Never empty — Uber refuses that outright."""
    names = [str(i).strip()[:100] for i in (items or []) if str(i).strip()]
    if not names:
        names = ["Food order"]
    return [{"name": name, "quantity": 1} for name in names[:20]]


def _booking(provider: str, payload: dict) -> Booking:
    courier = payload.get("courier") or {}
    return Booking(
        provider=provider,
        external_id=str(payload.get("id") or ""),
        status=STATUS_MAP.get(str(payload.get("status") or ""), "booked"),
        fee_paise=int(payload.get("fee") or 0),
        tracking_url=payload.get("tracking_url"),
        courier_name=courier.get("name"),
        courier_phone=courier.get("phone_number"),
        pickup_eta=_parse(payload.get("pickup_eta")),
        dropoff_eta=_parse(payload.get("dropoff_eta")),
        raw=payload,
    )
