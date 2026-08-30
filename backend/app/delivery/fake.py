"""A courier that does not exist, for tests and local development.

WHY THIS IS APPLICATION CODE AND NOT A TEST FIXTURE. `CourierProvider.fake` is a
member of the enum a database column is constrained on, so a fake that lived
only in `tests/` could not be stored — and the router would then be developed
against something the schema refuses. It is also what makes the whole seam
runnable with no credentials at all: a developer with no Uber account still gets
a working dispatch path.

It is the `Courier` ABC's canary too. Subclassing is the point — the same
reasoning `tests/channels/conftest.py:255` gives for `FakeChannel(Channel)`:
"add a member to `Channel` and every test using this fails loudly at
construction rather than quietly exercising an interface that no longer exists."

DETERMINISTIC. The fee and the ETA are derived from the distance, so a test can
assert a number without stubbing one, and two runs of the same scenario rank the
same way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.geo import distance_km
from app.delivery.base import Address, Booking, Coverage, Courier, Quote

#: What the fake charges: a flat pickup fee plus a per-kilometre rate. Round
#: numbers so a failing assertion is readable rather than a hunt through
#: floating point.
BASE_PAISE = 3000
PER_KM_PAISE = 1200

#: Minutes to reach a kitchen, plus travel at a plausible city speed.
BASE_PICKUP_MINUTES = 6.0
MINUTES_PER_KM = 2.5

#: Beyond this the fake declines, so "no courier will take it" is reachable in a
#: test without any mocking.
MAX_KM = 20.0


class FakeCourier(Courier):
    """Quotes off the map and always says yes, unless told otherwise."""

    name = "fake"

    def __init__(
        self,
        *,
        fee_paise: int | None = None,
        pickup_eta_minutes: float | None = None,
        refuse: bool = False,
        available: bool = True,
        track_status: str = "pending",
    ) -> None:
        self._fee = fee_paise
        self._eta = pickup_eta_minutes
        self._refuse = refuse
        self._available = available
        #: What `track()` reports. The reconciler's whole job is turning a poll
        #: into a status change, and it cannot be tested against a courier
        #: whose answer never moves.
        self._track_status = track_status
        #: Every call, for tests that care that a courier was NOT asked — which
        #: is what the coverage pre-filter and the circuit breaker are for.
        self.quotes: list[tuple[Address, Address]] = []
        #: When each quote was asked to have a driver at the kitchen. Recorded
        #: because "the quote is for when the food is READY, not for now" is
        #: the reason booking happens at acceptance, and it is otherwise
        #: unobservable.
        self.ready_at: list[datetime] = []
        self.bookings: list[Quote] = []
        #: What each booking said it was carrying. Uber refuses an empty
        #: manifest, so a caller that forgets one must fail here too.
        self.manifests: list[list[str]] = []
        self.cancellations: list[str] = []
        self.tracked: list[str] = []

    @property
    def configured(self) -> bool:
        return self._available

    def covers(self, pickup: Address, dropoff: Address) -> Coverage:
        if not (pickup.located and dropoff.located):
            # Not "no". An address nobody geocoded cannot be quoted by anyone,
            # and saying "no" here would read as "we do not serve you".
            return Coverage.unquotable
        km = distance_km(
            pickup.latitude, pickup.longitude, dropoff.latitude, dropoff.longitude
        )
        if km is None:
            return Coverage.unquotable
        return Coverage.yes if km <= MAX_KM else Coverage.no

    async def quote(
        self,
        pickup: Address,
        dropoff: Address,
        *,
        pickup_ready_at: datetime,
        order_value_paise: int,
    ) -> Quote | None:
        self.quotes.append((pickup, dropoff))
        self.ready_at.append(pickup_ready_at)
        if self._refuse:
            # A refusal, not an error: this courier has nobody free.
            return None

        km = (
            distance_km(
                pickup.latitude, pickup.longitude, dropoff.latitude, dropoff.longitude
            )
            or 0.0
        )
        return Quote(
            provider=self.name,
            external_id=f"fake-quote-{len(self.quotes)}",
            pickup=pickup,
            dropoff=dropoff,
            fee_paise=(
                self._fee if self._fee is not None
                else BASE_PAISE + round(km * PER_KM_PAISE)
            ),
            pickup_eta_minutes=(
                self._eta if self._eta is not None
                else BASE_PICKUP_MINUTES
            ),
            dropoff_eta_minutes=BASE_PICKUP_MINUTES + km * MINUTES_PER_KM,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            raw={"km": round(km, 2)},
        )

    async def book(
        self, quote: Quote, *, reference: str, items: list[str] | None = None
    ) -> Booking:
        self.bookings.append(quote)
        self.manifests.append(list(items or []))
        return Booking(
            provider=self.name,
            external_id=f"fake-delivery-{reference}",
            status="pending",
            fee_paise=quote.fee_paise,
            tracking_url=f"https://example.invalid/track/{reference}",
            raw={"reference": reference},
        )

    async def cancel(self, external_id: str) -> bool:
        self.cancellations.append(external_id)
        return True

    async def track(self, external_id: str) -> Booking | None:
        self.tracked.append(external_id)
        return Booking(
            provider=self.name,
            external_id=external_id,
            status=self._track_status,
            fee_paise=0,
        )
