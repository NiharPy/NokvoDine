"""What a courier is, from this system's point of view.

THE SEAM, DRAWN THE WAY THE OTHER TWO ARE. `app/channels/base.py` and
`app/catalog/provider.py` are both an `abc.ABC` with a `name`, a `configured`
property and an exception carrying `permanent: bool`. This is the third, and
deviating from that shape would be the surprising choice.

ONE DIFFERENCE, AND IT IS THE WHOLE POINT. The other two registries answer "who
carries this tenant's messages" and "who holds this tenant's catalog" — one
provider each. This one answers "who *could* deliver this order", and the answer
is a list. A router that cannot see several couriers at once is not a router.

⚠️ NO DATABASE IN HERE. A courier talks to its API and returns plain data;
`app/delivery/dispatch.py` owns every write. Same rule as
`app/onboarding/provider.py:9-13`, and it is what makes the scoring in
`router.py` a pure function over these dataclasses.

⚠️ MONEY IS INTEGER PAISE, like everywhere else (README §5). A courier quote is
an external number, but it is a COST, and it arrives here already converted —
`uber.py` does the division at the boundary the way `app/catalog/product.py`
does, because "the invariant does not get an exception just because the wire
format has a decimal point in it".
"""

from __future__ import annotations

import abc
import enum
from dataclasses import dataclass, field
from datetime import datetime


class CourierError(RuntimeError):
    """A courier refused, or could not be reached.

    `permanent` splits "will fail identically on retry" from "try again later",
    exactly as `SendError` and `CatalogError` do. A transport failure is never
    permanent, because nothing refused the request — it never reached anyone who
    could refuse it.
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class CourierUnavailable(CourierError):
    """This deployment cannot use this courier at all.

    Missing credentials, an unconfigured account, a provider whose surface is
    not implemented. Always permanent, and distinct from "this courier declined
    this particular delivery" — which is an empty quote, not an error.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, permanent=True)


class Coverage(enum.Enum):
    """Whether a courier can be asked about this delivery at all.

    ⚠️ THREE STATES, NOT TWO, AND THE THIRD IS THE INTERESTING ONE.

    `app/chat/address.py:too_far` deliberately answers "deliverable" when either
    point has no coordinates, so that "we have not geocoded you yet" can never
    become "we do not deliver to you". For COVERAGE the same degradation is
    backwards: an address with no coordinates cannot be quoted by anyone, and
    treating it as covered would send every ungeocoded order into a fan-out that
    is guaranteed to come back empty — slowly.

    `unquotable` therefore takes the flat-fee path immediately rather than
    silently passing the pre-filter.
    """

    yes = "yes"
    no = "no"
    unquotable = "unquotable"


@dataclass(frozen=True, slots=True)
class Address:
    """A pickup or dropoff, as a courier needs it.

    Deliberately not the ORM row. `app/models/address.py:DinerAddress` is one of
    two sources — a restaurant is the other, and it has no `DinerAddress` — so
    the seam takes the shape both can produce.
    """

    line: str
    latitude: float | None = None
    longitude: float | None = None
    name: str | None = None
    phone: str | None = None

    @property
    def located(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass(frozen=True, slots=True)
class Quote:
    """One courier's answer: what it costs and how soon.

    `external_id` is the provider's own quote handle, and it is what `book()`
    is given. Quotes expire — Uber's are minutes — so `expires_at` is carried
    rather than assumed, and `dispatch.py` re-quotes rather than booking a dead
    one.

    THE TWO NUMBERS THE ROUTER SCORES ON are `fee_paise` and
    `pickup_eta_minutes`. The second IS driver proximity: a courier's honest
    answer to "how long until someone is at this kitchen" is worth more than any
    distance we could compute ourselves, because only they know where their
    drivers are.
    """

    provider: str
    external_id: str
    fee_paise: int
    pickup_eta_minutes: float
    dropoff_eta_minutes: float | None = None
    expires_at: datetime | None = None
    #: The provider's untouched response, for debugging a decision months later.
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Booking:
    """A courier that has accepted the job."""

    provider: str
    external_id: str
    status: str
    fee_paise: int
    tracking_url: str | None = None
    courier_name: str | None = None
    courier_phone: str | None = None
    pickup_eta: datetime | None = None
    dropoff_eta: datetime | None = None
    raw: dict = field(default_factory=dict)


class Courier(abc.ABC):
    """One delivery provider, for one restaurant.

    Deliberately small, the same way `Channel` is: a courier does not get to
    decide what an order looks like, only how it reaches a driver. Anything
    richer would invite provider-specific order construction, which is exactly
    the leak `app/channels/gupshup.py:10-12` warns about.
    """

    #: Stable identifier, stored on every `deliveries` row. Never displayed.
    name: str = "courier"

    @property
    @abc.abstractmethod
    def configured(self) -> bool:
        """Whether this courier could be called at all.

        False means "no credentials", never "auth off" — the registry drops it
        rather than calling it, and `app/core/crypto.py:14-17` records why an
        unset credential must refuse rather than degrade.
        """

    @abc.abstractmethod
    def covers(self, pickup: Address, dropoff: Address) -> Coverage:
        """Can this courier be ASKED about this delivery?

        LOCAL AND CHEAP — no network. This is the pre-filter that stops a
        fan-out spending a call on a provider that does not serve the city, and
        a `covers()` that made a request would defeat its own purpose.
        """

    @abc.abstractmethod
    async def quote(
        self,
        pickup: Address,
        dropoff: Address,
        *,
        pickup_ready_at: datetime,
        order_value_paise: int,
    ) -> Quote | None:
        """What this courier would charge, and how soon a driver arrives.

        `None` means "I will not do this one" — a refusal, not a failure, and
        not an error. A courier with no driver free is a normal Tuesday.
        Raise `CourierError` only when something actually broke.

        `pickup_ready_at` is when the food will be ready, not now. Booking a
        driver for a dish with twenty minutes of cooking left buys nothing and
        annoys the driver; Uber Direct's quote takes exactly this field.
        """

    @abc.abstractmethod
    async def book(self, quote: Quote, *, reference: str) -> Booking:
        """Turn a quote into a delivery. `reference` is the order code."""

    @abc.abstractmethod
    async def cancel(self, external_id: str) -> bool:
        """Call off a booked delivery. False when it was already too late."""

    @abc.abstractmethod
    async def track(self, external_id: str) -> Booking | None:
        """Where is it now?

        The reconciler's method. Webhooks are the primary signal and this is the
        backstop, because a missed webhook must not strand an order — the same
        reasoning that made `OnboardingReconciler` exist.
        """
