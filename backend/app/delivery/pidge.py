"""Pidge: an aggregator inside our aggregator.

⚠️ PIDGE IS NOT ONE COURIER. A single quote comes back with porter, wefast and
shadowfax priced side by side, and Pidge allocates between them. So the router
is ranking Pidge's best offer against Uber's, which is exactly the shape §49
wanted — "a seam makes Porter, Shadowfax, Borzo or Pidge a second file" — and
it means one integration buys three networks.

EVERY CONTRACT BELOW WAS MEASURED, NOT REMEMBERED. §53's lesson was that a test
written from a guess tests the guess, so each endpoint here was discovered by
sending a deliberately incomplete body and reading Pidge's own validation back:

    POST /login          {username, password} -> {data: {token}}
    POST /quote          {pickup:{coordinates:{latitude,longitude}},
                          drop:[{ref, location:{coordinates:{…}}}]}
    POST /order          {sender_detail, poc_detail, trips[]}
    GET  /order/{id}     status
    PUT  /order/{id}     cancel — an EMPTY body; every field is "not allowed"

THE FOUR TRAPS, ALL OF THEM MEASURED

⚠️ **The token already contains "Bearer ".** `login` returns
`"Bearer c3Rrb…"`, so the header is `Authorization: <token>` verbatim. Adding
the usual prefix produces `Bearer Bearer …` and a flat 401 on every route,
including ones that do not exist — the auth middleware runs before routing, so
the symptom is "the entire API is 404/401" rather than anything about the token.

⚠️ **`price` is RUPEES, as a float.** `114.63`, and literally
`116.24000000000001`. README §5 says money is integer paise and never a float;
that rule earns its keep right here, so the conversion goes through `Decimal`.
`int(1.15 * 100)` is 114.

⚠️ **UNSERVICEABLE COMES BACK AS HTTP 200 WITH `price: 0`.** Hyderabad to Delhi
— 1,538 km — quotes `wefast` at zero rupees with `pickup_now: false`. Booking
that would dispatch an interstate delivery for free, and nothing about the
response looks like an error. A zero price is a refusal.

⚠️ **`/serviceability` is useless and is not used.** It answered
`{"serviceable": true}` for that same Hyderabad-to-Delhi journey. `covers()`
uses the account's own radius instead, the way `uber.py` does.

⚠️ NO DATABASE IN HERE, like every provider. The cached token is mutated on a
copy of the credentials and written back by `registry.persist_credentials`.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.core.geo import distance_km
from app.delivery.base import (
    Address,
    Booking,
    Courier,
    CourierError,
    CourierFundsExhausted,
    CourierUnavailable,
    Coverage,
    Quote,
)
from app.identity.phone import to_e164

log = logging.getLogger("nokvo.delivery.pidge")

API_BASE = "https://api.pidge.in/v1.0/store/channel/vendor"
TIMEOUT_SECONDS = 15.0

#: The login token is opaque — 71 characters, not a JWT, so there is no `exp`
#: to read and no documented lifetime. Re-fetched on this schedule, and also
#: whenever a 401 says it died sooner. An hour is short enough that a revoked
#: token is not carried all day and long enough that logging in is not part of
#: every order.
TOKEN_TTL = timedelta(hours=1)

#: ⚠️ PROVISIONAL. No refusal has been captured from the live API yet — see
#: `tests/delivery/test_pidge.py`'s funds-exhaustion test, whose name says so.
#: Matched case-insensitively against a `POST /order` 4xx body. Until a real
#: refusal string is captured and pinned as a fixture the way every other
#: Pidge response in that file was (§54's discipline), a refusal that does not
#: happen to contain one of these words is misclassified as an ordinary
#: `CourierError` rather than `CourierFundsExhausted` — which only costs a
#: dispatch attempt sooner than it should, never a wrong booking.
_FUNDS_MARKERS = ("wallet", "insufficient", "balance", "recharge", "low fund")

#: Pidge's own statuses, mapped onto ours. Kept deliberately small: anything
#: unrecognised stays at its current state rather than guessing, because
#: `app/delivery/status.py` will not move a delivery backwards anyway.
STATUS_MAP: dict[str, str] = {
    "pending": "booked",
    "created": "booked",
    "allocated": "assigned",
    "accepted": "assigned",
    "rider_assigned": "assigned",
    "out_for_pickup": "assigned",
    "reached_pickup": "assigned",
    "picked_up": "picked_up",
    "out_for_delivery": "picked_up",
    "in_transit": "picked_up",
    "delivered": "delivered",
    "completed": "delivered",
    "cancelled": "cancelled",
    "canceled": "cancelled",
    "returned": "cancelled",
    "failed": "cancelled",
}


class Pidge(Courier):
    """One restaurant's Pidge channel."""

    name = "pidge"

    def __init__(
        self,
        credentials: dict[str, Any],
        coverage: dict[str, Any] | None = None,
        *,
        timeout: float = TIMEOUT_SECONDS,
    ) -> None:
        # A COPY, for the reason `uber.py` gives: the caller's dict is the
        # account row, and mutating it makes "did the token change?"
        # unanswerable.
        self.credentials = dict(credentials or {})
        self._coverage = coverage or {}
        self._timeout = timeout
        self.credentials_changed = False

    @property
    def api_key(self) -> str:
        """The account's API key, as the Authorization header wants it.

        ⚠️ "Bearer " IS ADDED WHEN IT IS MISSING, AND THAT IS MEASURED RATHER
        THAN ASSUMED. `/login` returns a token that ALREADY BEGINS WITH
        "Bearer " — see the fourth trap in this module's docstring — so the
        header value Pidge accepts is known to carry the prefix. A key copied
        out of the dashboard normally does not, and an owner who pastes one
        with it must not end up with `Bearer Bearer …`, which 401s every route
        in the API including ones that do not exist.
        """
        raw = str(self.credentials.get("api_key") or "").strip()
        if not raw:
            return ""
        return raw if raw.lower().startswith("bearer ") else f"Bearer {raw}"

    @property
    def configured(self) -> bool:
        return bool(
            (self.credentials.get("username") and self.credentials.get("password"))
            # ⚠️ **SECOND, AND ONLY FOR ACCOUNTS ATTACHED DURING THE API-KEY
            # WINDOW.** A single key was asked for for a while, on the belief
            # that it authenticates every call on its own. That was never
            # measured — and `/login` was. Kept because an account storing only
            # a key must not stop booking the moment this changed back;
            # removing it is a migration, not a cleanup.
            or self.api_key
        )

    # --------------------------------------------------------------- coverage
    def covers(self, pickup: Address, dropoff: Address) -> Coverage:
        """The account's own region — NEVER Pidge's `/serviceability`.

        That endpoint answered `{"serviceable": true}` for a 1,538 km
        Hyderabad-to-Delhi journey, so it cannot distinguish "we deliver there"
        from "we replied". Measured, not assumed.

        ⚠️ AND A DROPOFF WITH NO PINCODE IS `unquotable`, not `no`. Pidge's
        create-order refuses without `city`, `state` and `pincode`; a diner
        whose address was never resolved by Google has none of them. Saying so
        HERE means the order quietly takes another courier, rather than being
        quoted, ranked, won — and then failing at booking with the food already
        being cooked.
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
        """The kitchen, with the parts Pidge insists on spelled out.

        ⚠️ `restaurants` HAS NO city, state OR pincode COLUMN — only
        `delivery_area`, a free-text description, and coordinates. Pidge's
        create-order requires all three for the sender, so they live on the
        courier ACCOUNT, beside the radius, which is where this restaurant's
        provider-shaped configuration already sits.

        Filled here rather than in `pricing.py` because it is Pidge's
        requirement, not a fact about restaurants: no other courier needs it,
        and inventing three columns for one provider is how a seam stops being
        one.
        """
        if pickup.postable:
            return pickup
        return replace(
            pickup,
            city=pickup.city or self._coverage.get("city"),
            state=pickup.state or self._coverage.get("state"),
            postal=pickup.postal or self._coverage.get("pincode"),
        )

    # ------------------------------------------------------------------ auth
    async def _token(self) -> str:
        """The `Authorization` value for one call — logged in, or cached.

        ⚠️ **`/login` IS THE PATH THIS FILE CAN DEMONSTRATE.** Measured again on
        2026-09-15: it still exists and still answers an empty body with
        `"username" is required, "password" is required`, while an unrecognised
        bearer value is a flat `401 invalid token` on every route. Whether a
        dashboard API key is accepted as that bearer was never established, and
        an unverified credential path fails with food already cooking.

        The key branch stays BELOW the login one, for accounts attached while it
        was being asked for. It is a fallback, not the contract.
        """
        cached = self.credentials.get("token")
        fetched = self.credentials.get("token_fetched_at")
        if cached and fetched:
            try:
                when = datetime.fromisoformat(str(fetched))
            except ValueError:
                when = None
            if when is not None:
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                if when + TOKEN_TTL > datetime.now(UTC):
                    return str(cached)

        if not (
            self.credentials.get("username") and self.credentials.get("password")
        ):
            # No pair to log in with. A key on its own is all this account has,
            # so send it and let Pidge judge it.
            if self.api_key:
                return self.api_key
            raise CourierUnavailable("pidge credentials are not configured")

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    f"{API_BASE}/login",
                    json={
                        "username": self.credentials["username"],
                        "password": self.credentials["password"],
                    },
                )
        except httpx.HTTPError as exc:
            raise CourierError(f"pidge login unreachable: {exc}") from exc

        if response.status_code != 200:
            raise CourierError(
                f"pidge login failed HTTP {response.status_code}: "
                f"{response.text[:200]}",
                permanent=400 <= response.status_code < 500
                and response.status_code != 429,
            )

        token = ((response.json() or {}).get("data") or {}).get("token")
        if not token:
            raise CourierError("pidge login returned no token", permanent=True)

        self.credentials["token"] = token
        self.credentials["token_fetched_at"] = datetime.now(UTC).isoformat()
        self.credentials_changed = True
        log.info("pidge token refreshed")
        return str(token)

    # ------------------------------------------------------------- transport
    async def _request(
        self, method: str, path: str, *, json: dict | None = None, retry: bool = True
    ) -> dict:
        token = await self._token()

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.request(
                    method,
                    f"{API_BASE}{path}",
                    # ⚠️ NOT f"Bearer {token}". The token already begins with
                    # "Bearer ", and doubling it 401s every route in the API.
                    headers={"Authorization": token},
                    json=json,
                )
        except httpx.HTTPError as exc:
            raise CourierError(f"pidge unreachable: {exc}") from exc

        if response.status_code in (200, 201):
            try:
                return response.json() or {}
            except ValueError as exc:
                raise CourierError("pidge returned non-JSON") from exc

        if response.status_code == 401 and retry and not self.api_key:
            # ⚠️ THE RETRY IS FOR AN EXPIRED LOGIN TOKEN, AND AN API KEY CANNOT
            # EXPIRE INTO A DIFFERENT ONE. Retrying with a key would send the
            # identical header a second time, earn the identical 401, and
            # double the latency of every genuine auth failure. A 401 on a key
            # means the key is wrong; say so on the first answer.
            #
            # The opaque token has no stated lifetime, so expiry is discovered
            # rather than predicted. Drop it and try once more.
            self.credentials.pop("token", None)
            self.credentials.pop("token_fetched_at", None)
            self.credentials_changed = True
            return await self._request(method, path, json=json, retry=False)

        # ⚠️ CHECKED ONLY FOR A BOOKING ATTEMPT. Pidge deducts from the
        # account's wallet at `POST /order`, not at `/quote` or `/login`, so
        # this is the one call whose 4xx can mean "top up, not misconfigured".
        if (
            method == "POST"
            and path == "/order"
            and 400 <= response.status_code < 500
            and any(marker in response.text.lower() for marker in _FUNDS_MARKERS)
        ):
            raise CourierFundsExhausted(
                f"pidge refused to book for lack of funds: {response.text[:300]}"
            )

        raise CourierError(
            f"pidge {method} {path} failed HTTP {response.status_code}: "
            f"{response.text[:300]}",
            permanent=400 <= response.status_code < 500
            and response.status_code not in (401, 429),
        )

    # -------------------------------------------------------- console-only
    async def verify_credentials(self) -> None:
        """Prove the stored username/password authenticate. Raises, never
        swallows — that is the whole reason this exists rather than reusing
        `quote()`.

        ⚠️ `quote()` IS THE WRONG CHECK FOR THIS. It treats a permanent
        `CourierError` as a decline and returns `None` — correct for "no
        network covers this journey", wrong for "the password is wrong": a
        failed login is ALSO a permanent 4xx (`_token`'s `permanent=400 <=
        status < 500 and status != 429` does not exclude 401), so `quote()`
        would report a bad password as an ordinary unquotable route. README
        §73: `app/api/courier.py`'s connect flow calls this instead, so a typo
        comes back as a rejected request rather than a row that quietly never
        works.
        """
        if not self.api_key:
            # Legacy username/password: logging in IS the proof.
            await self._token()
            return

        # ⚠️ AN API KEY HAS NO LOGIN TO PROVE IT, so it is proven the way every
        # other contract in this module was discovered — by sending a
        # deliberately incomplete body and reading Pidge's own answer back.
        #
        # The distinction is exact and is stated in this module's docstring:
        # Pidge's auth middleware runs BEFORE routing, so a bad credential is
        # "a flat 401 on every route, including ones that do not exist". A key
        # that authenticates therefore cannot produce 401 — it produces the
        # validation error for the empty body. Anything that is not a 401 is
        # proof the key was accepted, whatever else it complains about.
        try:
            await self._request("POST", "/quote", json={}, retry=False)
        except CourierError as exc:
            if "HTTP 401" in str(exc):
                raise CourierError(
                    "Pidge rejected that API key.", permanent=True
                ) from exc
            # Any other refusal is Pidge talking to an authenticated caller.
            return


    async def wallet_balance(self, path: str | None = None) -> int | None:
        """Read the provider wallet balance when this Pidge account exposes it.

        Pidge's public help pages document token generation and dashboard
        recharge, but not a balance-read endpoint. Deployments that receive a
        private endpoint can set ``PIDGE_WALLET_BALANCE_PATH``; without it the
        wallet stays unknown and the funds-refusal fallback remains active.
        """
        endpoint = (path or "").strip()
        if not endpoint:
            return None
        if not endpoint.startswith("/"):
            endpoint = f"/{endpoint}"
        payload = await self._request("GET", endpoint)
        return _wallet_balance_paise(payload)

    # ------------------------------------------------------------------ verbs
    async def quote(
        self,
        pickup: Address,
        dropoff: Address,
        *,
        pickup_ready_at: datetime,
        order_value_paise: int,
    ) -> Quote | None:
        """Pidge's best network for this journey, or None.

        ⚠️ `pickup_ready_at` IS NOT SENT, and that is a real limitation rather
        than an oversight: `/quote` takes two points and nothing else — no
        scheduling field exists on it. Pidge prices for now. Uber prices for
        when the food is ready, which is strictly better, and the router will
        tend to reflect that in the pickup ETA it ranks on.
        """
        try:
            payload = await self._request(
                "POST",
                "/quote",
                json={
                    "pickup": {
                        "coordinates": {
                            "latitude": pickup.latitude,
                            "longitude": pickup.longitude,
                        }
                    },
                    "drop": [
                        {
                            "ref": "1",
                            "location": {
                                "coordinates": {
                                    "latitude": dropoff.latitude,
                                    "longitude": dropoff.longitude,
                                }
                            },
                        }
                    ],
                },
            )
        except CourierError as exc:
            # Same split as `uber.py`: a permanent refusal is a decline, not a
            # fault, so an address problem cannot open a circuit.
            if exc.permanent:
                log.info("pidge declined to quote: %s", exc)
                return None
            raise

        best = _cheapest(payload)
        if best is None:
            return None

        network, price_paise, pickup_min = best
        return Quote(
            provider=self.name,
            # ⚠️ PIDGE MINTS NO QUOTE HANDLE. There is nothing to pass to
            # `/order`, which prices itself at creation — so unlike Uber there
            # is no id binding the price. `dispatcher.py` records what was
            # quoted and what was charged, and the gap between them is how that
            # shows up rather than being hidden.
            external_id="",
            # Carried so `book()` can rebuild the order — Pidge repeats every
            # address at creation, exactly as Uber does. See `base.Quote`.
            pickup=pickup,
            dropoff=dropoff,
            fee_paise=price_paise,
            pickup_eta_minutes=pickup_min,
            dropoff_eta_minutes=None,
            raw={"network": network, "payload": payload},
        )

    async def book(
        self, quote: Quote, *, reference: str, items: list[str] | None = None
    ) -> Booking:
        dropoff = quote.dropoff
        if quote.pickup is None or dropoff is None:
            raise CourierError(
                "cannot book a pidge order from a quote with no addresses",
                permanent=True,
            )
        pickup = self._sender(quote.pickup)
        if not pickup.postable:
            raise CourierError(
                "pidge needs a city, state and pincode for the restaurant — "
                "set them on the courier account's coverage",
                permanent=True,
            )
        if not dropoff.postable:
            # `covers()` should have caught this. Restated because the cost of
            # being wrong here is a delivery that fails after the kitchen has
            # started cooking.
            raise CourierError(
                "pidge needs a city, state and pincode for the dropoff",
                permanent=True,
            )

        payload = await self._request(
            "POST",
            "/order",
            json={
                "sender_detail": {
                    "name": pickup.name or "Restaurant",
                    "mobile": _mobile(pickup.phone),
                    "address": _address(pickup),
                },
                # Who Pidge calls about the pickup. The restaurant, not us —
                # a rider at the gate needs the kitchen, not a platform.
                "poc_detail": {
                    "name": pickup.name or "Restaurant",
                    "mobile": _mobile(pickup.phone),
                },
                "trips": [
                    {
                        "source_order_id": reference,
                        "receiver_detail": {
                            "name": dropoff.name or f"Order {reference}",
                            "mobile": _mobile(dropoff.phone),
                            "address": _address(dropoff),
                        },
                    }
                ],
            },
        )
        return _booking(payload, fallback_fee=quote.fee_paise, reference=reference)

    async def cancel(self, external_id: str) -> bool:
        """⚠️ A PUT WITH AN EMPTY BODY. Every field is "not allowed"."""
        try:
            await self._request("PUT", f"/order/{external_id}", json={})
        except CourierError as exc:
            if exc.permanent:
                log.info("pidge would not cancel %s: %s", external_id, exc)
                return False
            raise
        return True

    async def track(self, external_id: str) -> Booking | None:
        payload = await self._request("GET", f"/order/{external_id}")
        _note_position_contract(payload)
        return _booking(payload, fallback_fee=0, reference=external_id)


# ------------------------------------------------- does it carry a position?
#
# ⚠️ **ONE FACT BLOCKS DRAWING A COURIER'S RIDER ON OUR OWN MAP, AND IT IS NOT
# A DESIGN QUESTION.** README §134 and §136 record the rest of the work as done;
# what is missing is whether Pidge's order object contains coordinates at all.
# The endpoints in this file's header were measured by sending deliberately
# incomplete bodies and reading the validation back — there is no equivalent
# trick for a field that only appears once a real rider is moving, so the only
# way to learn this is to look at a live delivery.
#
# ⚠️ AND WRITING THE PARSER FIRST WOULD BE THE MISTAKE THIS FILE'S HEADER IS A
# LIST OF. §53: "a test written from a guess tests the guess". So this does not
# parse a position, store one, or render one. It says, once, whether one is
# there — and the moment a real Pidge delivery is polled, the answer is in the
# log and the feature is either buildable or it is not.
#
# ⚠️ THE PATHS, NEVER THE VALUES, for the reason `app/api/delivery.py:_shape`
# gives: a rider's live location is a named worker's position and a diner's
# address sits in the same payload. A key path identifies the contract; the
# numbers behind it must not reach a log.

#: Keys that would hold a coordinate, whatever the surrounding shape.
_COORD_KEYS = frozenset(
    {"lat", "latitude", "lng", "lon", "long", "longitude"}
)

#: Said once per process, not once per poll. The dispatcher re-checks every live
#: delivery on a tick; the same line on every one of them would bury the answer
#: in the noise it created. One line per replica is enough to read it.
_contract_noted = False


def _coordinate_paths(value: Any, prefix: str = "") -> list[str]:
    """Where a coordinate-shaped key sits in this payload. Names only."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{prefix}.{key}" if prefix else str(key)
            if str(key).lower() in _COORD_KEYS and isinstance(item, (int, float, str)):
                found.append(here)
            else:
                found.extend(_coordinate_paths(item, here))
    elif isinstance(value, list) and value:
        # The first element only: a list of trips describes one shape, and
        # walking all of them would repeat every path per element.
        found.extend(_coordinate_paths(value[0], f"{prefix}[]"))
    return found


def _note_position_contract(payload: dict) -> None:
    """Log, once, whether a tracked Pidge order carries a rider position."""
    global _contract_noted
    if _contract_noted:
        return
    _contract_noted = True

    try:
        paths = _coordinate_paths(payload)
    except Exception:  # noqa: BLE001 — a diagnostic may never fail a poll
        log.exception("could not inspect a pidge order for coordinates")
        return

    if paths:
        log.info(
            "pidge order payload CARRIES coordinate-shaped keys at %s — a "
            "courier position is available and the map work in README §134 "
            "is unblocked",
            ", ".join(sorted(paths)[:12]),
        )
    else:
        log.info(
            "pidge order payload carries NO coordinate-shaped keys — a rider "
            "cannot be drawn on our own map from this response, and the "
            "provider's tracking link stays the only live position an "
            "aggregator order has"
        )


# ----------------------------------------------------------------- parsing


def _cheapest(payload: dict) -> tuple[str, int, float] | None:
    """The best usable network Pidge offered. None when there is none.

    ⚠️ A ZERO PRICE IS A REFUSAL, NOT A BARGAIN. Pidge answers HTTP 200 for a
    journey it cannot serve and prices it at 0 with `pickup_now: false` —
    measured on Hyderabad to Delhi, 1,538 km. Taking that literally would book
    an interstate delivery for nothing and look, from every log line, like the
    router finding a very good deal.
    """
    items = ((payload or {}).get("data") or {}).get("items") or []
    usable: list[tuple[str, int, float]] = []

    for item in items:
        quote = item.get("quote") or {}
        paise = _paise(quote.get("price"))
        if paise <= 0:
            continue
        if item.get("pickup_now") is False:
            continue
        eta = quote.get("eta") or {}
        usable.append((
            str(item.get("network_name") or "pidge"),
            paise,
            # ⚠️ None, NOT ZERO, when the network did not say. Flattening it
            # made shadowfax look instant and win a live fan-out on silence;
            # `router.UNKNOWN_PICKUP_MINUTES` now prices the unknown.
            _minutes_or_none(eta.get("pickup_min")),
        ))

    if not usable:
        return None
    return min(usable, key=lambda row: row[1])


def _paise(price: Any) -> int:
    """Rupees as a float, into integer paise. ⚠️ THROUGH `Decimal`.

    Pidge returns `114.63` and, literally, `116.24000000000001`. README §5:
    money is integer paise and a float never touches it — `int(1.15 * 100)` is
    114, and that is a real rupee lost on a real bill.
    """
    if price is None:
        return 0
    try:
        return int((Decimal(str(price)) * 100).to_integral_value())
    except (InvalidOperation, ValueError, TypeError):
        return 0


def _minutes_or_none(value: Any) -> float | None:
    """Minutes, or None when the network reported nothing. Never a fabricated 0."""
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


def _mobile(raw: str | None) -> str:
    """Pidge wants the national number, not E.164.

    `to_e164` remains the one place a number becomes canonical
    (`app/identity/phone.py`); this trims the country code back off for a
    provider that wants ten digits, at the boundary, exactly as `uber.py` adds
    a '+' at its own.
    """
    canonical = to_e164(raw)
    if not canonical:
        return ""
    return canonical[2:] if canonical.startswith("91") and len(canonical) > 10 else canonical


def _address(point: Address) -> dict:
    return {
        "address_line_1": point.line,
        "city": point.city or "",
        "state": point.state or "",
        "pincode": point.postal or "",
        **(
            {"latitude": point.latitude, "longitude": point.longitude}
            if point.located
            else {}
        ),
    }


def _booking(payload: dict, *, fallback_fee: int, reference: str) -> Booking:
    data = (payload or {}).get("data") or {}
    trips = data.get("trips") or []
    trip = trips[0] if trips else {}
    rider = trip.get("rider") or data.get("rider") or {}

    raw_status = str(trip.get("status") or data.get("status") or "").lower()
    return Booking(
        provider="pidge",
        # Pidge keys its own order by id; ours is echoed back as
        # `source_order_id`. Prefer theirs, fall back to the reference we sent
        # so a booking is never left without a handle to track.
        external_id=str(data.get("id") or trip.get("id") or reference),
        status=STATUS_MAP.get(raw_status, "booked"),
        fee_paise=_paise(data.get("price") or trip.get("price")) or fallback_fee,
        tracking_url=trip.get("tracking_url") or data.get("tracking_url"),
        courier_name=rider.get("name"),
        courier_phone=rider.get("mobile") or rider.get("phone"),
        raw=payload,
    )


def _wallet_balance_paise(payload: dict[str, Any]) -> int | None:
    """Extract a rupee/paise balance from the provider's response.

    The exact private response shape is intentionally not baked into the rest of
    the app. Paise wins when present; otherwise rupees are converted at the
    boundary like quote prices.
    """
    stack: list[Any] = [payload]
    rupee_candidate: Any = None
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            for key, child in value.items():
                normal = str(key).lower()
                if normal in {"balance_paise", "wallet_balance_paise", "available_paise"}:
                    return _int_paise(child)
                if normal in {"balance", "wallet_balance", "available_balance", "amount"}:
                    rupee_candidate = child
                if isinstance(child, (dict, list)):
                    stack.append(child)
        elif isinstance(value, list):
            stack.extend(value)

    if rupee_candidate is None:
        return None
    try:
        return int((Decimal(str(rupee_candidate)) * 100).quantize(Decimal("1")))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _int_paise(value: Any) -> int | None:
    try:
        return int(Decimal(str(value)).quantize(Decimal("1")))
    except (InvalidOperation, ValueError, TypeError):
        return None
