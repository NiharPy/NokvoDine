"""Expiry at the boundary between an abandoned checkout and real money."""
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.billing import cashfree
from app.models.notification import Notification
from app.models.order import OrderStatus, CancelledBy
from app.models.outbox import OutboxEvent
from app.orders import payments
from app.orders.sla import PAYMENT_WINDOW_MINUTES, SLASweeper
from tests.orders.test_payments import make_order, gateway  # noqa: F401


async def abandoned(db, restaurant):
    order = await make_order(db, restaurant)
    order.created_at = datetime.now(UTC) - timedelta(minutes=PAYMENT_WINDOW_MINUTES + 1)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()
    return order


async def test_expiry_writes_one_event_and_honest_notification(db, sessions, restaurant, gateway):
    order = await abandoned(db, restaurant)
    sweeper = SLASweeper(sessions)
    assert (await sweeper.sweep_once())["expired"] == 1
    assert (await sweeper.sweep_once())["expired"] == 0
    await db.refresh(order)
    assert order.status == OrderStatus.cancelled
    assert order.cancelled_by == CancelledBy.system
    events = (await db.scalars(select(OutboxEvent).where(OutboxEvent.aggregate_id == order.code))).all()
    assert len(events) == 1
    assert events[0].event_type == "order.cancelled"
    messages = (await db.scalars(select(Notification).where(Notification.order_code == order.code))).all()
    assert len(messages) == 1
    assert "payment window" in messages[0].body
    assert "haven't been charged" not in messages[0].body
    assert "restaurant did not" not in messages[0].body
    assert gateway.refunds == []


async def test_late_success_is_refunded_without_reopening_order(db, sessions, restaurant, gateway):
    order = await abandoned(db, restaurant)
    await SLASweeper(sessions).sweep_once()
    fields = {"status": "SUCCESS", "payment_id": "late1"}
    await payments.apply_payment(db, order.payment_txnid, fields)
    await payments.apply_payment(db, order.payment_txnid, fields)
    await db.refresh(order)
    assert order.status == OrderStatus.cancelled
    assert order.paid_at is not None
    assert order.refunded_at is not None
    assert gateway.refunds == [(order.payment_txnid, payments.refund_id_for(order), order.total_paise)]
    assert gateway.splits == []


async def test_refund_outage_remains_retryable_after_expiry(db, sessions, restaurant, gateway, monkeypatch):
    order = await abandoned(db, restaurant)
    sweeper = SLASweeper(sessions)
    await sweeper.sweep_once()
    real_refund = cashfree.refund
    monkeypatch.setattr(cashfree, "refund", AsyncMock(side_effect=cashfree.CashfreeError("unavailable")))
    await payments.apply_payment(db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "late2"})
    await db.refresh(order)
    assert order.refund_error
    assert order.refunded_at is None
    monkeypatch.setattr(cashfree, "refund", real_refund)
    await sweeper.sweep_once()
    await db.refresh(order)
    assert order.refunded_at is not None
    assert order.refund_error is None
    assert len(gateway.refunds) == 1


async def test_waiting_for_payment_does_not_use_kitchen_acceptance_window(db, sessions, restaurant, gateway):
    order = await abandoned(db, restaurant)
    await payments.apply_payment(db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "timely"})
    result = await SLASweeper(sessions).sweep_once()
    assert result["warned"] == result["cancelled"] == result["expired"] == 0
    await db.refresh(order)
    assert order.status == OrderStatus.new


@pytest.mark.parametrize("kind", ["fresh", "demo", "paid"])
async def test_expiry_preserves_orders_outside_its_scope(db, sessions, restaurant, gateway, kind):
    order = await abandoned(db, restaurant)
    if kind == "fresh": order.created_at = datetime.now(UTC)
    if kind == "demo": order.is_demo = True
    if kind == "paid": order.paid_at = datetime.now(UTC)
    await db.commit()
    assert (await SLASweeper(sessions).sweep_once())["expired"] == 0
    await db.refresh(order)
    assert order.status == OrderStatus.pending_payment


async def test_payment_link_cannot_be_minted_past_deadline(db, restaurant, gateway):
    order = await abandoned(db, restaurant)
    restaurant.cashfree_vendor_id = "rest1"
    with pytest.raises(cashfree.CashfreeError, match="window has closed"):
        await payments.checkout(db, order, restaurant)
    assert gateway.orders == []


async def test_capture_and_order_transition_roll_back_together(db, restaurant, gateway, monkeypatch):
    from app.orders.service import OrderService

    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()
    monkeypatch.setattr(OrderService, "set_status", AsyncMock(side_effect=RuntimeError("interrupted")))
    with pytest.raises(RuntimeError, match="interrupted"):
        await payments.apply_payment(db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "atomic"})
    await db.rollback()
    await db.refresh(order)
    assert order.status == OrderStatus.pending_payment
    assert order.paid_at is None


async def test_two_sweepers_claim_each_expiry_once(sqlite_file_db, gateway):
    import asyncio
    from app.models.restaurant import Restaurant

    _, sessions = sqlite_file_db
    async with sessions() as db:
        restaurant = Restaurant(name="Expiry kitchen", slug="expiry-kitchen")
        db.add(restaurant)
        await db.commit()
        order = await abandoned(db, restaurant)
        code = order.code
    results = await asyncio.gather(SLASweeper(sessions).sweep_once(), SLASweeper(sessions).sweep_once())
    assert sum(result["expired"] for result in results) == 1
    async with sessions() as db:
        messages = (await db.scalars(select(Notification).where(Notification.order_code == code))).all()
        assert len(messages) == 1
