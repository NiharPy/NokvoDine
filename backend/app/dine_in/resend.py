"""Sending a table its menu Flow again, from the console (README §209).

The dine-in Flow is offered when somebody scans the sticker, and §191 says a
second round gets it offered again "after this one is placed, which is what a
round is". What had no answer was the table that lost it some other way: a diner
who closed the form and scrolled past it, a phone that scanned before anybody
sat down, a group that ordered an hour ago and wants dessert without finding an
old message. Staff can see the table; this is the button.

⚠️ **IT SENDS DIRECTLY RATHER THAN QUEUEING, AND THAT IS FORCED.**
`app/messaging/notifier.py` owns every outbound message in this product and §205
argued hard for using it — "a console route that sent directly would be a second
sender with neither the window nor the STOP list". A Flow message cannot travel
through that queue: `Notification.body` is `Text`, and what has to go out here is
an interactive payload with a flow id, a token and a CTA.

So this is the second sender, and what makes it defensible is that it asks the
SAME questions of the SAME data: `gate.within_window` — moved out of `Notifier`
for exactly this — and `gate.paused`. Nothing here has its own idea of policy.

⚠️ **AND EVERY PHONE AT THE TABLE GETS ONE.** A sitting shares a cart, so a form
sent to one member is a form the others cannot use — §205 made the same call
about the bill for the same reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import registry
from app.channels.base import SendError
from app.messaging import gate
from app.models.restaurant import Restaurant
from app.models.table import RestaurantTable, TableSitting
from app.models.whatsapp import WhatsAppAccount

log = logging.getLogger("nokvo.dine_in.resend")


class NobodySeated(Exception):
    """Asked to resend to a table with no open sitting, or no phones at it."""


@dataclass(frozen=True)
class Resent:
    """Who got the form, and who did not, and why.

    ⚠️ **COUNTS, NEVER NUMBERS.** A staff member needs to know a send did not
    happen and which rule stopped it; they do not need their diners' phone
    numbers echoed back onto a console screen, and `RestaurantRow` already
    states that rule for the staff list.

    ⚠️ **AND A ZERO IS NOT A FAILURE, IT IS AN ANSWER.** A table whose diners
    last wrote two days ago cannot be messaged at all — that is Meta's policy,
    not a fault — and a button that reported "done" would send staff looking for
    a message that was never attempted.
    """

    sent: int
    outside_window: int
    paused: int
    failed: int


async def to_table(
    db: AsyncSession, restaurant: Restaurant, table: RestaurantTable
) -> Resent:
    """Send the dine-in menu Flow to every phone at this table.

    ⚠️ **EACH DINER GETS THEIR OWN TOKEN, AND THE OLD ONE STOPS WORKING.**
    `table_flow.offer` mints a token per send and overwrites
    `DinerSession.flow_v2_token` — the opposite of `order_flow_v3._send`, which
    reuses a live one so an older message in the chat still opens. For a RESEND
    that rotation is the behaviour somebody is asking for: the message staff just
    sent is the live one, and the stale form above it should not also open a
    cart. It is worth knowing rather than discovering.

    ⚠️ **AND IT DOES NOT TOUCH THE CART.** This re-offers the menu; it does not
    clear what the table has already added. A "redo" that emptied the cart would
    throw away a round somebody is part-way through ordering, which is not what
    the word means to the person pressing it.
    """
    from app.chat import table_flow

    sitting = await db.scalar(
        select(TableSitting).where(
            TableSitting.table_id == table.id, TableSitting.closed_at.is_(None)
        )
    )
    if sitting is None:
        raise NobodySeated("Nobody is sitting at this table.")

    from app.dine_in import sittings

    members = sorted(await sittings.labels(db, sitting.id))
    if not members:
        # A sitting opens on a scan, so this is the gap between the scan and
        # the member row — or a sitting opened by staff. Either way there is no
        # phone to send to, and saying so beats reporting a successful send of
        # nothing.
        raise NobodySeated("No phone has scanned this table yet.")

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none()
    if account is None or not account.table_flow_id:
        raise NobodySeated(
            "This restaurant has no dine-in Flow provisioned yet."
        )

    sent = outside = held = failed = 0
    channel = await registry.provider_for(db, restaurant.id)

    for diner in members:
        if not await gate.within_window(db, diner):
            # ⚠️ NEVER ATTEMPTED. `Notifier`'s rule, in its words: "a policy
            # boundary, not a failure". A free-form send outside the window
            # earns a rejection, and repeated violations risk the integration.
            outside += 1
            log.info(
                "table %s resend skipped for one diner: outside the 24h window",
                table.id,
            )
            continue
        if await gate.paused(db, restaurant.id, diner):
            # The owner is running this conversation by hand right now.
            held += 1
            continue

        payload = await table_flow.offer(
            db, account, restaurant, diner, table.label
        )
        if payload is None:
            # `table_flow.offer` records WHY through `_flow_skipped` — a flag,
            # an unprovisioned flow, a menu too large. Counted as a failure
            # here because from the console's side nothing went out.
            failed += 1
            continue
        try:
            await channel.send(payload)
        except SendError:
            failed += 1
            log.exception("could not resend the dine-in menu for table %s", table.id)
            continue
        sent += 1

    log.info(
        "table %s menu resent: %s sent, %s outside the window, %s paused, %s failed",
        table.id, sent, outside, held, failed,
    )
    return Resent(sent=sent, outside_window=outside, paused=held, failed=failed)
