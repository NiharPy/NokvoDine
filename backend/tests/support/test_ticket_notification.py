"""What the restaurant is told when a diner complains, and what it is not.

⚠️ EVERY TEST HERE IS ABOUT NOT MAKING THINGS WORSE. The ticket is committed
before any of this runs, the diner has already been answered, and a restaurant
that never gave an email address is the ordinary case rather than a fault.
"""

from __future__ import annotations

import pytest

from app.models import Restaurant, SupportTicket, TicketStatus
from app.support import notify


class Recording:
    """A `Mailer` that remembers instead of sending."""

    def __init__(self, *, accept: bool = True) -> None:
        self.accept = accept
        self.sent: list[dict] = []

    async def send(self, *, to, subject, plain_text, reply_to=None) -> bool:
        self.sent.append(
            {"to": to, "subject": subject, "plain_text": plain_text, "reply_to": reply_to}
        )
        return self.accept


class Exploding:
    async def send(self, **kwargs) -> bool:
        raise RuntimeError("the provider fell over")


def _restaurant(**over) -> Restaurant:
    fields = {
        "id": 7,
        "slug": "spice-route",
        "name": "Spice Route Kitchen",
        "support_email": "kitchen@example.com",
        "support_name": "Anil",
    }
    fields.update(over)
    return Restaurant(**fields)


def _ticket(body: str = "The biryani was cold and the raita was missing.") -> SupportTicket:
    return SupportTicket(
        id=42, restaurant_id=7, order_id=1, diner_wa_id="919000000001",
        body=body, status=TicketStatus.open,
    )


async def test_the_restaurant_is_emailed():
    mailer = Recording()

    assert await notify.ticket_raised(_restaurant(), _ticket(), "ND123456", mailer=mailer)

    message = mailer.sent[0]
    assert message["to"] == "kitchen@example.com"
    assert "ND123456" in message["subject"]
    # The complaint itself, because "go and look" is the notification a busy
    # kitchen learns to ignore.
    assert "biryani was cold" in message["plain_text"]
    assert "Anil" in message["plain_text"]


async def test_the_diners_phone_number_is_never_in_the_email():
    """⚠️ THE RESTAURANT ALREADY HAS IT — it came with the order and is in the
    console. `support_email` may be a shared mailbox or a forwarding alias, and
    widening where a diner's number lives buys nothing."""
    mailer = Recording()
    ticket = _ticket()

    await notify.ticket_raised(_restaurant(), ticket, "ND123456", mailer=mailer)

    assert ticket.diner_wa_id not in mailer.sent[0]["plain_text"]
    assert "9000000001" not in mailer.sent[0]["plain_text"]


async def test_the_email_says_replying_to_it_reaches_nobody():
    """⚠️ THERE IS NO INBOUND MAIL. A restaurant that answers by hitting reply
    would believe it had answered a diner who never hears from them — worse
    than the silence this email exists to fix, and it costs them their support
    standing too."""
    mailer = Recording()

    await notify.ticket_raised(_restaurant(), _ticket(), "ND123456", mailer=mailer)

    assert "does not reach the diner" in mailer.sent[0]["plain_text"]
    # And no reply-to is set, so a client cannot offer a route that goes nowhere.
    assert mailer.sent[0]["reply_to"] is None


@pytest.mark.parametrize(
    "address", [None, "", "   "], ids=["null", "empty", "whitespace"]
)
async def test_a_restaurant_with_no_address_is_not_an_error(address):
    """Most kitchens have not given one. A warning per ticket for the ordinary
    case is noise that hides the real ones."""
    mailer = Recording()

    result = await notify.ticket_raised(
        _restaurant(support_email=address), _ticket(), "ND123456", mailer=mailer
    )

    assert result is False
    assert mailer.sent == []


async def test_a_provider_refusal_is_reported_not_raised():
    assert (
        await notify.ticket_raised(
            _restaurant(), _ticket(), "ND123456", mailer=Recording(accept=False)
        )
        is False
    )


async def test_a_mailer_that_raises_cannot_reach_the_caller():
    """⚠️ THE BELT FOR THE DAY AN IMPLEMENTATION FORGETS ITS OWN PROMISE. The
    caller is a webhook that has already committed the ticket and answered the
    diner; there is nothing here worth failing that for."""
    assert (
        await notify.ticket_raised(
            _restaurant(), _ticket(), "ND123456", mailer=Exploding()
        )
        is False
    )


async def test_the_greeting_survives_a_restaurant_with_no_support_name():
    mailer = Recording()

    await notify.ticket_raised(
        _restaurant(support_name=None), _ticket(), "ND123456", mailer=mailer
    )

    assert mailer.sent[0]["plain_text"].startswith("Hello,")
