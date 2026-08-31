"""The ticket routes, and the one thing answering them is really for.

⚠️ ANSWERING IS WHAT LIFTS THE RANKING PENALTY. These are not a mailbox — they
are the only way a restaurant behind on support gets its visibility back, which
is why closing without a reply has to be a first-class outcome rather than a
workaround.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.db import get_session
from app.models.notification import Notification, NotificationKind
from app.models.support import SLA_HOURS, TicketStatus
from app.support import service as support


@pytest_asyncio.fixture
async def client(db, restaurant):
    from fastapi import FastAPI

    from app.api.auth import current_user
    from app.api.support import router
    from app.core.tenancy import current_restaurant_id
    from app.models import User, UserRole
    from app.models.user import normalize_name

    # NOT PERSISTED. The routes read `user.name` and nothing else, and the cart
    # suite's fixtures deliberately do not create `users` — widening that shared
    # table list to satisfy one attribute read would make every suite that
    # imports it carry a dependency none of them have.
    user = User(name=normalize_name("Asha"), password_hash="x", role=UserRole.owner)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_restaurant_id] = lambda: restaurant.id
    app.dependency_overrides[current_user] = lambda: user

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


@pytest_asyncio.fixture
async def ticket(db, make_order):
    order = await make_order()
    row = await support.open_ticket(db, order, body="Rider left it at 401")
    await db.commit()
    await db.refresh(row)
    return row


async def _age(db, ticket, hours: float):
    ticket.created_at = datetime.now(UTC) - timedelta(hours=hours)
    await db.commit()


async def test_the_list_shows_what_the_diner_said(client, ticket):
    body = (await client.get("/api/support/tickets")).json()

    assert len(body) == 1
    assert body[0]["body"] == "Rider left it at 401"
    assert body[0]["status"] == "open"
    assert body[0]["order_code"] == "NDSUP01"


async def test_open_tickets_sort_before_handled_ones(client, db, make_order):
    """⚠️ OLDEST OPEN FIRST — the opposite of the orders board, where newest is
    what is being cooked. Here the oldest open ticket is the one closest to
    costing them visibility."""
    old = await support.open_ticket(
        db, await make_order(code="NDSUP02"), body="first"
    )
    new = await support.open_ticket(
        db, await make_order(code="NDSUP03"), body="second"
    )
    support.answer(old, response="dealt with")
    await db.commit()

    body = (await client.get("/api/support/tickets")).json()

    assert [t["body"] for t in body] == ["second", "first"]


async def test_the_summary_names_what_being_behind_costs(client, db, ticket):
    """A penalty a restaurant cannot see is one they cannot act on — and just
    an unexplained drop in orders."""
    await _age(db, ticket, SLA_HOURS + 2)

    body = (await client.get("/api/support/summary")).json()

    assert body == {"open": 1, "overdue": 1, "ranking_penalty": 1}


async def test_replying_marks_it_answered_and_queues_the_message(
    client, db, ticket
):
    response = await client.post(
        f"/api/support/tickets/{ticket.id}/respond",
        json={"response": "So sorry — we've refunded it."},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "answered"
    # `normalize_name` lowercases — usernames are matched case-insensitively
    # at sign-in, so the stored form is the normalised one.
    assert response.json()["responded_by"] == "asha"

    queued = (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.support_reply
            )
        )
    ).scalars().all()
    assert len(queued) == 1
    assert "refunded" in queued[0].body
    assert queued[0].diner_wa_id == ticket.diner_wa_id


async def test_the_reply_is_keyed_on_the_ticket_not_the_order(
    client, db, make_order
):
    """⚠️ A RESTAURANT MAY ANSWER TWO TICKETS ON ONE ORDER. An event key that
    collapsed them would silently drop the second reply."""
    order = await make_order()
    first = await support.open_ticket(db, order, body="late")
    second = await support.open_ticket(db, order, body="and cold")
    await db.commit()

    await client.post(
        f"/api/support/tickets/{first.id}/respond", json={"response": "sorry"}
    )
    await client.post(
        f"/api/support/tickets/{second.id}/respond", json={"response": "refunded"}
    )

    queued = (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.support_reply
            )
        )
    ).scalars().all()
    assert len({n.event_key for n in queued}) == 2


async def test_an_empty_reply_is_refused(client, ticket):
    response = await client.post(
        f"/api/support/tickets/{ticket.id}/respond", json={"response": "   "}
    )
    assert response.status_code == 422


async def test_closing_handles_it_without_sending_anything(client, db, ticket):
    """Sorted out by phone. Without this the restaurant has to invent a reply,
    and that invented reply reaches a real diner."""
    response = await client.post(f"/api/support/tickets/{ticket.id}/close")

    assert response.status_code == 200
    assert response.json()["status"] == "closed"
    assert response.json()["response"] is None

    queued = (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.support_reply
            )
        )
    ).scalars().all()
    assert queued == []


async def test_closing_still_lifts_the_penalty(client, db, ticket, restaurant):
    await _age(db, ticket, SLA_HOURS + 2)
    assert await support.overdue_count(db, restaurant.id) == 1

    await client.post(f"/api/support/tickets/{ticket.id}/close")

    assert await support.overdue_count(db, restaurant.id) == 0


async def test_another_restaurants_ticket_is_invisible(
    client, db, other_restaurant, make_order
):
    """404, not 403 — the rule the rest of the tenant-scoped routes follow, so
    the endpoint is not an oracle for what exists."""
    from app.models.order import Order
    from app.models.support import SupportTicket

    order = Order(
        restaurant_id=other_restaurant.id,
        code="NDOTHER1",
        diner_wa_id="919000000003",
        status="preparing",
        subtotal_paise=1, tax_paise=0, delivery_paise=0, total_paise=1,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    theirs = SupportTicket(
        restaurant_id=other_restaurant.id,
        order_id=order.id,
        diner_wa_id="919000000003",
        body="not yours",
    )
    db.add(theirs)
    await db.commit()
    await db.refresh(theirs)

    assert (await client.get("/api/support/tickets")).json() == []
    assert (
        await client.post(
            f"/api/support/tickets/{theirs.id}/respond", json={"response": "hi"}
        )
    ).status_code == 404
    assert (
        await client.post(f"/api/support/tickets/{theirs.id}/close")
    ).status_code == 404
