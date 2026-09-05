"""Telling a restaurant that a diner has complained.

⚠️ THE GAP THIS CLOSES IS NAMED IN `app/models/restaurant.py`: "a ticket reaches
the restaurant through the console and nowhere else — which is a real gap,
because a rep who never opens the console never finds out, and the ranking
penalty punishes exactly that." `restaurants.support_email` has been collected
since the column existed, for the day a sender did.

⚠️ BEST EFFORT, AND THE TICKET IS ALREADY COMMITTED BEFORE THIS RUNS. A mail
provider that is slow, refusing, or unconfigured must cost the diner nothing:
their complaint is recorded and visible in the console either way. Nothing here
raises, and the return value is for logs and tests rather than for a caller to
branch on.
"""

from __future__ import annotations

import logging

from app.core.config import settings
from app.messaging.mailer import Mailer, build_mailer
from app.models import Restaurant, SupportTicket

log = logging.getLogger("nokvo.support.notify")


def _console_url() -> str:
    base = (settings.public_base_url or "").strip().rstrip("/")
    return f"{base}/support" if base else "the NOKVO Dine console"


def compose(restaurant: Restaurant, ticket: SupportTicket, order_code: str) -> tuple[str, str]:
    """The subject and body, as (subject, plain_text).

    ⚠️ THE DINER'S PHONE NUMBER IS NOT IN IT. The restaurant already has it —
    it came with the order and is in the console — and `support_email` may be a
    shared mailbox, a forwarding alias, or a phone somebody left signed in at a
    counter. Putting a diner's number into a channel we do not control widens
    where it lives for no gain, and the customer Privacy Policy says we share
    what is needed to fulfil the order rather than whatever is convenient.

    The complaint text IS included: without it the mail says only "go and look",
    which is the notification a busy kitchen learns to ignore.
    """
    subject = f"A diner reported a problem with order {order_code}"

    greeting = f"Hello {restaurant.support_name}," if restaurant.support_name else "Hello,"
    body = (
        f"{greeting}\n\n"
        f"A diner has reported a problem with order {order_code} at {restaurant.name}.\n\n"
        f"What they said:\n\n"
        f"  {ticket.body}\n\n"
        f"Reply to them from the console: {_console_url()}\n\n"
        # ⚠️ SAID PLAINLY, BECAUSE THERE IS NO INBOUND MAIL. Nothing reads
        # replies to this address, and a restaurant that answers by hitting
        # reply would believe it had answered a diner who never hears from
        # them — which is worse than the silence this email exists to fix, and
        # it costs them their support standing as well.
        "Replying to this email does not reach the diner — answer in the "
        "console, which is what they see.\n\n"
        "— NOKVO Dine"
    )
    return subject, body


async def ticket_raised(
    restaurant: Restaurant,
    ticket: SupportTicket,
    order_code: str,
    *,
    mailer: Mailer | None = None,
) -> bool:
    """Email the restaurant about one new ticket. Never raises.

    Returns whether the provider accepted it — False covers "no address on
    file", "no mail configured" and "Azure refused it", deliberately, because
    no caller can tell those apart or do anything different about them.
    """
    address = (restaurant.support_email or "").strip()
    if not address:
        # Not a warning: most restaurants have not given one, and a log line
        # per ticket for the ordinary case is noise that hides the real ones.
        log.info(
            "no support email on restaurant %s; ticket %s is console-only",
            restaurant.id,
            ticket.id,
        )
        return False

    subject, body = compose(restaurant, ticket, order_code)
    sender = mailer or build_mailer()

    try:
        return await sender.send(to=address, subject=subject, plain_text=body)
    except Exception:  # noqa: BLE001 - a mail failure must not reach the caller
        # ⚠️ BROAD ON PURPOSE. `Mailer.send` promises not to raise, and this is
        # the belt for the day an implementation forgets — the caller is a
        # WhatsApp webhook that has already committed the ticket and answered
        # the diner, and there is nothing here worth failing that for.
        log.exception("support notification failed for ticket %s", ticket.id)
        return False
