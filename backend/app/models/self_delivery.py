"""The restaurant's own rider: who they are, and what happened on one trip.

⚠️ THIS IS NOT `app/models/delivery.py`, AND THE SEPARATION IS THE POINT.
README §56's whole invariant is that a self-delivery order writes **no
`deliveries` row at all** — nobody is quoted, nobody is booked, and there is no
third party to absorb a difference from because there is no third party. Putting
a rider's trip in the courier module is how that invariant gets quietly broken
by somebody who opens the file six months from now and sees a table that looks
close enough. Two modules, two vocabularies, one obvious answer to "is a courier
involved here".

It is the same argument `app/models/delivery.py:3` makes about `DeliveryStatus`
never becoming `OrderStatus`, applied one level out.

FOUR TABLES, AND EACH ANSWERS ONE QUESTION.

    delivery_partners   who does this restaurant's own delivering
    delivery_runs       one rider, one order, one trip — and the rider's link
    delivery_pings      where they were, while the trip was live
    order_feedback      what the diner said about it afterwards
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def _now() -> datetime:
    return datetime.now(UTC)


class DeliveryPartner(Base):
    """One person who delivers for one restaurant.

    DEACTIVATED, NEVER DELETED. A run names the partner who took it, and a
    kitchen removing a rider who left last month must not erase who carried
    forty orders. `active` is what the offer path filters on; the row stays.
    """

    __tablename__ = "delivery_partners"
    __table_args__ = (
        # One row per person per restaurant. The phone IS the identity here —
        # it is what the link is sent to — so two rows sharing one would make
        # "which rider got this order" unanswerable.
        UniqueConstraint("restaurant_id", "phone", name="uq_partner_phone"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    name: Mapped[str] = mapped_column(String(120))

    #: E.164 digits, no '+', matching `restaurants.owner_phone` and
    #: `login_codes.phone`. Normalised through `app/identity/phone.py:to_e164`
    #: at the API, never trusted as typed — a rider's number reached by one
    #: spelling and stored as another is a link that silently goes nowhere.
    phone: Mapped[str] = mapped_column(String(20), index=True)

    active: Mapped[bool] = mapped_column(Boolean, default=True)

    #: When NOKVO's own number sent this rider the Android app.
    #:
    #: ⚠️ NULL MEANS "OWES AN INVITE", WHICH IS ALSO WHAT RESEND MEANS. Every
    #: rider who existed before the app did starts null and is invited on the
    #: next tick, and the console's resend button simply nulls it again —
    #: which is why there is no attempt counter beside it. A send that fails
    #: leaves the column null and is retried; a send that succeeds stamps it
    #: and is never repeated.
    app_invited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    runs: Mapped[list["DeliveryRun"]] = relationship(back_populates="partner")


class RunStatus(str, enum.Enum):
    """Where one rider's trip got to.

    ⚠️ ITS OWN ENUM. Not `OrderStatus` — `app/models/order.py:72` derives
    `COUNTED` from that one, so a run state added there would silently rewrite
    a restaurant's revenue. Not `DeliveryStatus` either: half of that enum
    (`quoted`, `booked`, `assigned`) describes negotiating with a third party,
    and there is no third party here. A rider is offered a job, starts it, and
    finishes it.
    """

    #: The link has been minted and the message queued. Nobody has opened it.
    offered = "offered"
    #: The rider tapped **Start delivery**. The order is `out_for_delivery` and
    #: pings are being accepted.
    started = "started"
    delivered = "delivered"
    #: The order was cancelled, or a second rider was offered it. The link stops
    #: working immediately — see `app/self_delivery/runs.py`.
    cancelled = "cancelled"


#: A trip still in play. One definition, so "is somebody already carrying this"
#: has one answer — read by the partial unique index below and by the offer
#: path. Mirrors `LIVE` in `app/models/delivery.py`.
LIVE_RUN: tuple[RunStatus, ...] = (RunStatus.offered, RunStatus.started)

TERMINAL_RUN: tuple[RunStatus, ...] = (RunStatus.delivered, RunStatus.cancelled)


class DeliveryRun(Base):
    """One rider carrying one order, and the link that lets them say so."""

    __tablename__ = "delivery_runs"
    __table_args__ = (
        # ONE LIVE RIDER PER ORDER, history beside it. Copied in shape from
        # `uq_live_delivery_per_order`: re-offering an order after a rider gave
        # up is a legitimate second row, but two people carrying the same food
        # is not something a retry should be able to produce.
        Index(
            "uq_live_run_per_order",
            "order_id",
            unique=True,
            sqlite_where=text("status IN ('offered','started')"),
            postgresql_where=text("status IN ('offered','started')"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    #: SET NULL, not CASCADE. Deleting a partner must never delete the record
    #: of the deliveries they made — the same reasoning `order_items.
    #: menu_item_id` carries for a deleted dish.
    partner_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_partners.id", ondelete="SET NULL"), index=True
    )

    #: WHAT THE RIDER'S NUMBER WAS WHEN THIS WENT OUT. Snapshotted beside the
    #: foreign key for the same reason `orders.delivery_address_text` is: the
    #: partner row is editable, and "which number did we actually message" must
    #: still be answerable after somebody corrects a typo next week.
    partner_phone: Mapped[str | None] = mapped_column(String(20))

    #: ⚠️ THE LINK, HASHED. Never the token itself — HMAC keyed with the app
    #: secret, exactly as `login_codes.code_hash`, so a database read does not
    #: hand somebody a working delivery link. `app/self_delivery/tokens.py`.
    #:
    #: ⚠️ NULLABLE, AND THAT IS WHAT MAKES THE SEND ASYNCHRONOUS. The run is
    #: written inside `set_status`'s transaction, where no network call is
    #: allowed; the link is minted later, by whoever is about to hand it over.
    #: Storing only a hash means the plaintext cannot be recovered afterwards —
    #: so it is minted at the moment it is needed and exists in memory for the
    #: length of one send, exactly as `Issued.code` does for a login code.
    #: NULL therefore reads as "offered, nobody has been given a link yet".
    #:
    #: ⚠️ MINTING AGAIN ROTATES IT AND KILLS THE OLD LINK. That is the intended
    #: behaviour of the console's "Send to rider" button — it is pressed
    #: precisely because the first message did not arrive — and it is refused
    #: once the run is `started`, because by then somebody demonstrably has a
    #: working link and taking it away mid-delivery helps nobody.
    token_hash: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )

    status: Mapped[RunStatus] = mapped_column(
        Enum(RunStatus, name="run_status", native_enum=False),
        default=RunStatus.offered,
        index=True,
    )

    #: A link that outlives the shift is a standing key in somebody's chat
    #: history. Checked on every request, not merely at hand-out.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    offered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --------------------------------------------- what happened to the message
    #
    # THREE STATES, NOT TWO, and the split is `app/models/login_code.py`'s
    # lesson paid for once already: Graph returning 200 means QUEUED, not
    # delivered. A WABA with no currency configured accepted every send and
    # dropped all of them, and the only reason anybody found out was that these
    # were separate columns. A rider who never got their link is the same
    # failure with food going cold behind it.
    message_id: Mapped[str | None] = mapped_column(String(128), index=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_msg_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    partner: Mapped["DeliveryPartner | None"] = relationship(back_populates="runs")
    pings: Mapped[list["DeliveryPing"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="DeliveryPing.recorded_at",
    )

    def live(self) -> bool:
        return self.status in LIVE_RUN

    @property
    def notified_at(self) -> datetime | None:
        """When Graph ACCEPTED the message. Read by the console.

        Named for what the console is asking — "has the rider been told" — while
        the column keeps `accepted_at`'s narrower meaning, because accepted is
        not delivered and the two must not blur into one word on the row itself.
        """
        return self.accepted_at


class DeliveryPing(Base):
    """Where the rider was, once.

    ⚠️ THIS IS A WORKER'S LOCATION HISTORY. It is written only while the run is
    `started` and the endpoint refuses one the moment it is `delivered`, so the
    trail covers the trip and nothing either side of it. That boundary is the
    whole privacy design and it is enforced in `app/self_delivery/runs.py`, not
    trusted to the browser that stops calling.

    Append-only: a corrected position is a later ping, never an edit of an
    earlier one.

    ⚠️ THE ROW COUNT IS DRIVEN BY DISTANCE, NOT BY A TIMER. The rider's page
    reports once it has covered `MOVED_M`, with a ten-second ceiling behind it,
    so a delivery costs a few hundred rows while moving and almost none while
    parked — where a fixed interval spent the same rows on both. That is what
    makes the diner's map read as live; the trail the diner is actually shown is
    bounded separately and much more tightly, in `tracking.trail_of`.
    """

    __tablename__ = "delivery_pings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("delivery_runs.id", ondelete="CASCADE"), index=True
    )

    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)

    #: What the handset claimed, in metres. Kept because a 2km-accurate fix and
    #: a 5m one are different facts and a map that draws them identically is
    #: lying — the diner's page reads this to decide whether to show a position
    #: at all.
    accuracy_m: Mapped[float | None] = mapped_column(Float)

    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )

    run: Mapped["DeliveryRun"] = relationship(back_populates="pings")


class OrderFeedback(Base):
    """What the diner said, once the food arrived.

    ONE ROW PER ORDER, enforced by the unique constraint rather than by the
    form. The Flow can be reopened from WhatsApp for as long as the message
    exists, and a second submission is a correction of the first, not a second
    opinion.
    """

    __tablename__ = "order_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), unique=True, index=True
    )
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: 1–5. Bounded at the API, not by a CHECK constraint, for the reason
    #: `d5b83f1c9a47` records: these columns carry no constraints today and
    #: adding one here alone would be a rule enforced in exactly one place.
    rating: Mapped[int] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
