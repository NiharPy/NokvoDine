"""What the rider's page and the diner's page are told.

⚠️ THESE ARE THE ONLY SCHEMAS IN THE PROJECT SERVED TO AN UNAUTHENTICATED
CALLER HOLDING A BEARER TOKEN, so what they include is a disclosure decision
rather than a convenience one. Each field below is here because somebody
carrying food to a door cannot do the job without it, and `OrderOut` is
deliberately not reused: it carries the diner's WhatsApp id, the SLA warning
stamp, the cancellation attribution and the courier row, none of which is a
rider's business and all of which would arrive by default.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.order import OrderStatus
from app.models.self_delivery import RunStatus


class RunItemOut(BaseModel):
    """A line on the ticket, as the rider needs to check the bag."""

    model_config = ConfigDict(from_attributes=True)

    name: str
    qty: int
    #: The options a diner chose, flattened to their names. The rider is
    #: checking a bag, not pricing it, so `options_paise` is left out.
    options: list[str] = Field(default_factory=list)


class RunOut(BaseModel):
    """Everything the rider's page shows, and nothing else."""

    status: RunStatus
    order_status: OrderStatus

    code: str
    restaurant_name: str

    items: list[RunItemOut]
    #: What the diner is paying, in paise. Shown because a rider collecting cash
    #: needs the number, and because "is this the right order" is answered
    #: faster by a total than by a list.
    total_paise: int
    delivery_paise: int

    address: str | None
    lat: float | None
    lng: float | None

    #: A Maps deep link, built server-side. The page could assemble it, but
    #: then the fallback rule — coordinates when geocoded, the typed address
    #: otherwise — would live in TypeScript, away from the columns that decide
    #: it.
    directions_url: str | None

    #: So a rider stuck at a locked gate can call. E.164, no '+'.
    diner_phone: str
    diner_name: str | None

    expires_at: datetime


class PingIn(BaseModel):
    """One position from `navigator.geolocation`.

    Bounds are checked here AND in `runs.record_ping`. Not redundant: the
    schema refuses malformed input at the edge, while the service rule — a fix
    vaguer than two kilometres is not a position — is a domain decision that
    must hold for every caller, including the tests that never go through HTTP.
    """

    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy: float | None = Field(default=None, ge=0)


class RunLink(BaseModel):
    """A freshly minted rider link, returned to the console EXACTLY once.

    ⚠️ THE PLAINTEXT TOKEN IS IN HERE AND NOWHERE ELSE. It is not stored, not
    logged, and cannot be fetched again — asking for it a second time mints a
    different one and kills this.
    """

    url: str
    partner_name: str | None
    partner_phone: str | None
    #: `wa.me` with the message pre-filled, so the console's "Send to rider"
    #: button is one tap from the restaurant's own phone. This is the path that
    #: works today; see `app/core/config.py:self_delivery_template`.
    whatsapp_url: str | None
    expires_at: datetime


# ------------------------------------------------------------- the diner's view


class TrackOut(BaseModel):
    """What the diner's tracking page shows.

    ⚠️ NARROWER THAN `OrderOut`, AND THE OMISSIONS ARE THE DESIGN. The diner
    already knows what they ordered, so the value here is entirely in the two
    things WhatsApp answers badly: where the food is, and where the rider is.
    Everything the console needs to run a business — the SLA stamp, the
    cancellation attribution, the courier's fees — is absent.
    """

    code: str
    status: OrderStatus
    #: The words the diner is told, from `STATUS_LABELS` — never the enum value.
    #: "out_for_delivery" reaching a phone is wire format, not English.
    status_label: str
    restaurant_name: str

    total_paise: int
    address: str | None

    #: Where the rider is, and ONLY while the trip is live. Null before they
    #: start and null the moment they finish — a named worker's position is
    #: shown for the length of the delivery they agreed to, and not after.
    #:
    #: ⚠️ NULL FOR EVERY COURIER DELIVERY, AND NOT BECAUSE THE TRIP IS OVER. We
    #: store no coordinates for an aggregator at all — see
    #: `courier_tracking_url`, which is the only live position such an order
    #: has. A page that reads "is there a rider" off these two fields will show
    #: none for a Pidge delivery, which is exactly how this was missed.
    rider_lat: float | None = None
    rider_lng: float | None = None
    #: Straight-line, and named so. A road distance needs a routing call per
    #: poll, and "is it close" is answered by either.
    rider_km_away: float | None = None
    #: WHOEVER IS CARRYING IT — the restaurant's own rider or a courier's. First
    #: name only either way; the diner needs somebody to greet at the door.
    rider_name: str | None = None

    #: The courier's own live page. ⚠️ THE ONLY LIVE POSITION AN AGGREGATOR
    #: ORDER HAS, because nothing here stores one: Uber sends coordinates that
    #: `app/api/delivery.py` deliberately drops, and Pidge's measured API has no
    #: location endpoint. Null when the provider gave us no link.
    courier_tracking_url: str | None = None
    #: "Pidge", "Uber" — never the enum value, for `status_label`'s reason.
    #: Present only when there is a link to open or a rider to expect, so a
    #: dispatch nobody has accepted yet does not render an empty card.
    courier_label: str | None = None

    #: Whether the feedback form should be open — only once the food arrived. A
    #: rating collected mid-cook is a rating of the wait.
    can_review: bool
    my_rating: int | None = None
    my_comment: str | None = None


class FeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)
