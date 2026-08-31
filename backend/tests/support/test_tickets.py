"""A diner saying something went wrong, and what it costs to ignore them.

⚠️ SUPPORT IS NOT GATED ON DELIVERY, AND THE RATING IS. An order that never
turned up, a rider who cannot find the door, a missing item — every one of
those happens while the order is still live, and they are the whole reason
somebody opens the support screen. A box that only opened after completion
would be shut for the period it is most needed.

⚠️ AND AN UNANSWERED TICKET COSTS THE RESTAURANT VISIBILITY. That is the first
reputation signal in a sort that was previously distance and alphabet, so the
tests below pin the three properties that make it defensible: it is bounded, it
is reversible, and it sits below the prefix match.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.order import OrderStatus
from app.models.support import (
    CANCELLED_COMPLAINT_HOURS,
    COMPLAINT_WINDOW_HOURS as SUPPORT_WINDOW,
    MAX_PENALTY,
    SLA_HOURS,
    SupportTicket,
    TicketStatus,
)
from app.support import service as support


async def _aged(db, ticket, hours: float):
    """Push a ticket's clock back, the way a real one would age."""
    ticket.created_at = datetime.now(UTC) - timedelta(hours=hours)
    await db.commit()
    return ticket


# ------------------------------------------------------------------ raising


async def test_a_ticket_records_what_the_diner_typed_verbatim(db, make_order):
    """⚠️ NEVER SUMMARISED ON THE WAY IN. The restaurant has to act on it, and
    a paraphrase is a worse version of the sentence they need to read."""
    order = await make_order()

    ticket = await support.open_ticket(
        db, order, body="  Rider left it at the wrong flat. 401, not 402.  "
    )
    await db.commit()

    assert ticket.body == "Rider left it at the wrong flat. 401, not 402."
    assert ticket.status is TicketStatus.open
    assert ticket.diner_wa_id == order.diner_wa_id
    assert ticket.order_id == order.id


async def test_a_ticket_can_be_raised_before_the_order_arrives(db, make_order):
    """The case the whole design turns on."""
    order = await make_order(status=OrderStatus.preparing)

    ticket = await support.open_ticket(db, order, body="It's been 90 minutes.")
    await db.commit()

    assert ticket is not None
    assert order.status is not OrderStatus.completed


async def test_an_empty_issue_records_nothing(db, make_order):
    """A diner who opened the screen and submitted nothing has not reported
    anything. Not an error to put on their phone."""
    order = await make_order()

    assert await support.open_ticket(db, order, body="   ") is None
    assert await support.open_ticket(db, order, body="") is None


async def test_two_complaints_are_two_tickets(db, make_order):
    """⚠️ NOT DEDUPLICATED. A diner who writes twice has said two things,
    possibly the same thing more urgently, and collapsing them hides the
    second. What is bounded is the PENALTY, not the record."""
    order = await make_order()

    await support.open_ticket(db, order, body="Order is late")
    await support.open_ticket(db, order, body="Still nothing, an hour on")
    await db.commit()

    rows = (
        await db.execute(
            select(SupportTicket).where(SupportTicket.order_id == order.id)
        )
    ).scalars().all()
    assert len(rows) == 2


# ------------------------------------------------------------------ answering


async def test_answering_marks_it_handled_and_stamps_the_time(db, make_order):
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Missing the naan")

    support.answer(ticket, response="Sorry — refunding it now.", by="Asha")
    await db.commit()

    assert ticket.status is TicketStatus.answered
    assert ticket.answered_at is not None
    assert ticket.responded_by == "Asha"
    assert ticket.handled() is True
    assert ticket.overdue() is False


async def test_a_second_reply_does_not_reset_the_clock(db, make_order):
    """⚠️ RESPONSE TIME IS MEASURED TO THE FIRST ANSWER. A later reply on a long
    thread must not quietly erase how long the diner originally waited."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    support.answer(ticket, response="Looking into it")
    first = ticket.answered_at

    support.answer(ticket, response="Refunded")

    assert ticket.answered_at == first


async def test_an_empty_reply_is_refused(db, make_order):
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")

    with pytest.raises(support.SupportError):
        support.answer(ticket, response="   ")


async def test_closing_counts_as_handled_without_inventing_a_reply(
    db, make_order
):
    """⚠️ A REAL OUTCOME, NOT A SHORTCUT. Sorted out by phone, refunded, or
    nothing needed — without this the restaurant has to invent a reply to clear
    it, and that invented reply reaches a real diner."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Wrong order entirely")
    await _aged(db, ticket, SLA_HOURS + 5)

    support.close(ticket, by="Asha")
    await db.commit()

    assert ticket.status is TicketStatus.closed
    assert ticket.response is None
    assert ticket.handled() is True
    assert ticket.overdue() is False


# ------------------------------------------------------------------- overdue


async def test_a_fresh_ticket_is_not_overdue(db, make_order):
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    await db.commit()

    assert ticket.overdue() is False
    assert await support.overdue_count(db, order.restaurant_id) == 0


async def test_a_ticket_older_than_the_sla_is_overdue(db, make_order):
    """A day, because a kitchen closes overnight and a rule that punished them
    for sleeping is a rule they could not satisfy."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    await _aged(db, ticket, SLA_HOURS + 1)

    assert ticket.overdue() is True
    assert await support.overdue_count(db, order.restaurant_id) == 1


async def test_an_answered_ticket_is_never_overdue_however_old(db, make_order):
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    await _aged(db, ticket, SLA_HOURS * 10)
    support.answer(ticket, response="Sorry about that")
    await db.commit()

    assert ticket.overdue() is False
    assert await support.overdue_count(db, order.restaurant_id) == 0


# ------------------------------------------------------------------- penalty


@pytest.mark.parametrize(
    "overdue,expected",
    [(0, 0), (1, 1), (2, 1), (3, 2), (10, 2), (500, 2)],
)
def test_the_penalty_steps_and_is_bounded(overdue, expected):
    """⚠️ BOUNDED AT 2, AND THAT IS THE WHOLE DESIGN. A penalty that grew
    without limit would eventually be indistinguishable from delisting, and
    neither the restaurant nor a diner could tell "ranked down" from "closed".
    """
    assert support.penalty_for(overdue) == expected
    assert support.penalty_for(overdue) <= MAX_PENALTY


async def test_the_penalty_lifts_the_moment_a_ticket_is_answered(db, make_order):
    """⚠️ COMPUTED FROM LIVE ROWS, NOT ACCUMULATED INTO A STORED SCORE. There is
    nothing to forgive and nothing to decay — answering is the whole remedy."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    await _aged(db, ticket, SLA_HOURS + 2)
    rid = order.restaurant_id

    assert (await support.penalties_for(db, [rid])).get(rid, 0) == 1

    support.answer(ticket, response="Sorry")
    await db.commit()

    assert (await support.penalties_for(db, [rid])).get(rid, 0) == 0


async def test_a_restaurant_with_no_tickets_is_absent_rather_than_zero(
    db, restaurant
):
    """Every caller reads it with `.get(id, 0)`, which is also the honest
    default for a kitchen that has never had a complaint."""
    assert await support.penalties_for(db, [restaurant.id]) == {}


async def test_penalties_are_fetched_for_many_restaurants_at_once(
    db, restaurant, other_restaurant, make_order
):
    """One grouped query, because this runs on every discovery search — the
    busiest read path in the product and the only one with no login on it."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Late")
    await _aged(db, ticket, SLA_HOURS + 2)

    result = await support.penalties_for(
        db, [restaurant.id, other_restaurant.id]
    )

    assert result == {restaurant.id: 1}


async def test_an_empty_candidate_list_asks_the_database_nothing(db):
    assert await support.penalties_for(db, []) == {}


# ------------------------------------------------------- the complaint window
#
# ⚠️ A DEADLINE, NOT AN OPENING, AND THE DIRECTION IS THE WHOLE POINT. The
# window runs from the moment the tracker Flow arrives and shuts two hours after
# delivery. An order still cooking, still on a bike, or simply an hour late has
# NO deadline — those are the orders most worth complaining about, and a window
# that opened at delivery would be shut for every one of them.
#
# §57 gates the RATING on delivery for the opposite reason: a rating collected
# mid-cook rates the wait. The two rules point in different directions on
# purpose, and both are tested here so neither can quietly acquire the other's
# shape.


async def _delivered(db, order, *, hours_ago: float):
    order.status = OrderStatus.completed
    order.completed_at = datetime.now(UTC) - timedelta(hours=hours_ago)
    await db.commit()
    return order


async def test_a_live_order_has_no_deadline_at_all(db, make_order):
    """The case the direction of this rule exists for."""
    for status in (
        OrderStatus.new,
        OrderStatus.preparing,
        OrderStatus.ready,
        OrderStatus.out_for_delivery,
    ):
        order = await make_order(code=f"NDW{status.value[:4].upper()}")
        order.status = status
        await db.commit()

        assert support.complaints_close_at(order) is None
        assert support.can_complain(order) is True


async def test_an_hour_late_order_can_still_be_complained_about(db, make_order):
    """⚠️ THE ORDER THAT NEVER TURNED UP IS THE ONE WORTH COMPLAINING ABOUT.
    A window that opened at delivery would be shut for exactly this diner."""
    order = await make_order()
    order.status = OrderStatus.out_for_delivery
    order.created_at = datetime.now(UTC) - timedelta(hours=3)
    await db.commit()

    ticket = await support.open_ticket(db, order, body="Where is it?")
    await db.commit()

    assert ticket is not None


async def test_the_window_is_open_just_after_delivery(db, make_order):
    order = await _delivered(db, await make_order(), hours_ago=0.5)

    assert support.can_complain(order) is True
    assert await support.open_ticket(db, order, body="Cold") is not None


async def test_the_window_shuts_two_hours_after_delivery(db, make_order):
    order = await _delivered(db, await make_order(), hours_ago=SUPPORT_WINDOW + 0.5)

    assert support.can_complain(order) is False
    with pytest.raises(support.WindowClosed):
        await support.open_ticket(db, order, body="Too late now")


async def test_the_boundary_is_two_hours_exactly(db, make_order):
    order = await make_order()

    await _delivered(db, order, hours_ago=SUPPORT_WINDOW - 0.05)
    assert support.can_complain(order) is True

    await _delivered(db, order, hours_ago=SUPPORT_WINDOW + 0.05)
    assert support.can_complain(order) is False


async def test_a_cancelled_order_stays_open_through_the_evening(db, make_order):
    """⚠️ MEASURED FROM PLACEMENT, because nothing stamps a cancellation. The
    diner whose dinner was cancelled at 8pm is precisely the one who wants to
    say something, and refusing them would be the worst reading of this rule."""
    order = await make_order()
    order.status = OrderStatus.cancelled
    order.created_at = datetime.now(UTC) - timedelta(hours=3)
    await db.commit()

    assert support.can_complain(order) is True


async def test_a_cancelled_order_does_not_stay_open_forever(db, make_order):
    """Otherwise a cancellation from last March is a lever on this month's
    ranking."""
    order = await make_order()
    order.status = OrderStatus.cancelled
    order.created_at = datetime.now(UTC) - timedelta(
        hours=CANCELLED_COMPLAINT_HOURS + 1
    )
    await db.commit()

    assert support.can_complain(order) is False


async def test_a_completed_order_with_no_timestamp_falls_back_to_placement(
    db, make_order
):
    """Orders predating `completed_at`. The conservative reading closes the
    window on a data gap rather than leaving it open forever."""
    order = await make_order()
    order.status = OrderStatus.completed
    order.completed_at = None
    order.created_at = datetime.now(UTC) - timedelta(days=30)
    await db.commit()

    assert support.can_complain(order) is False


async def test_a_ticket_raised_in_time_is_unaffected_by_the_window_later(
    db, make_order
):
    """The deadline governs RAISING one, not answering it. A restaurant cannot
    wait two hours and have the complaint expire out from under the penalty."""
    order = await make_order()
    ticket = await support.open_ticket(db, order, body="Missing naan")
    await _delivered(db, order, hours_ago=SUPPORT_WINDOW + 5)
    await _aged(db, ticket, SLA_HOURS + 1)

    assert ticket.overdue() is True
    assert await support.overdue_count(db, order.restaurant_id) == 1
