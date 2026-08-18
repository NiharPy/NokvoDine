"""The projector, the signal log's retention contract, and the erasure path.

Retention is the decision here that would be unrecoverable if it were wrong:
edges hold a collapsed sum, and a sum cannot be un-summed. If a signal row is
deleted after projection, the extractor can never be re-run and the
collaborative phase has nothing to bootstrap from. So it is pinned by a test
rather than by a comment.
"""

from __future__ import annotations

from sqlalchemy import select

from app.models.taste import (
    DinerTasteEdge,
    Polarity,
    PreferenceSignal,
    SignalStatus,
)
from app.taste import consent, signals
from app.taste.graph import get_or_create_diner, record
from app.taste.projector import PreferenceProjector

DINER = "919000000004"


class StubExtractor:
    """Returns what it was told to. Keeps the suite offline and deterministic."""

    def __init__(self, nodes: list[dict] | None = None) -> None:
        self.nodes = nodes or []
        self.calls = 0

    async def extract(self, text: str, language: str = "en") -> list[dict]:
        self.calls += 1
        return self.nodes


async def _menu_item_ids(db, restaurant):
    from app.models.menu import MenuItem

    return list(
        (
            await db.execute(
                select(MenuItem.id).where(MenuItem.restaurant_id == restaurant.id)
            )
        )
        .scalars()
        .all()
    )


async def test_an_order_becomes_taste_edges_with_no_model_involved(
    db, sessions, restaurant_a
):
    """Revealed preference is the strongest signal AND the cheapest.

    The dish already carries its taste edges from `MenuTasteMapper`, so
    projecting an order is a join. No extractor is passed here at all.
    """
    ids = await _menu_item_ids(db, restaurant_a)
    db.add(
        signals.for_cart_change(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            menu_item_ids=ids[:1], added=True,
        )
    )
    await db.commit()

    projector = PreferenceProjector(sessions)
    assert await projector.drain_once() == 1

    edges = (await db.execute(select(DinerTasteEdge))).scalars().all()
    assert edges, "an order produced no taste edges"
    assert {e.node_key for e in edges} >= {"paneer", "creamy"}
    assert all(e.source_restaurant_id == restaurant_a.id for e in edges)


async def test_a_projected_signal_is_kept_not_deleted(db, sessions, restaurant_a):
    """RETENTION. The one thing here that cannot be undone if it is wrong."""
    ids = await _menu_item_ids(db, restaurant_a)
    db.add(
        signals.for_cart_change(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            menu_item_ids=ids[:1], added=True,
        )
    )
    await db.commit()

    await PreferenceProjector(sessions).drain_once()

    rows = (await db.execute(select(PreferenceSignal))).scalars().all()
    assert len(rows) == 1, "the signal log must not be drained away"
    assert rows[0].status is SignalStatus.processed
    assert rows[0].processed_at is not None
    assert rows[0].payload.get("menu_item_ids"), "the payload must survive too"


async def test_the_signal_envelope_matches_the_outbox_shape(db, restaurant_a):
    """Phase 3 promotes this log to a topic. Matching the envelope now makes
    that a publisher swap rather than a reshaping of stored rows."""
    from app.models.outbox import OutboxEvent

    signal = signals.for_cart_change(
        diner_wa_id=DINER, restaurant_id=restaurant_a.id,
        menu_item_ids=[1], added=True,
    )
    db.add(signal)
    await db.commit()

    outbox = OutboxEvent(
        event_type="order.placed", restaurant_id=restaurant_a.id,
        aggregate_type="order", aggregate_id="ND000001", payload={},
    )
    db.add(outbox)
    await db.commit()

    assert signal.envelope().keys() == outbox.envelope().keys()
    assert signal.envelope()["aggregate_type"] == "diner"
    assert signal.envelope()["aggregate_id"] == DINER


async def test_the_partition_key_is_the_diner_not_the_restaurant(db, restaurant_a):
    """One person's signals must stay ordered: "I'm vegetarian" followed by
    "actually I eat chicken now" has no restaurant in common."""
    signal = signals.for_cart_change(
        diner_wa_id=DINER, restaurant_id=restaurant_a.id,
        menu_item_ids=[1], added=True,
    )
    assert signal.partition_key == DINER


async def test_a_processed_signal_is_not_projected_twice(db, sessions, restaurant_a):
    ids = await _menu_item_ids(db, restaurant_a)
    db.add(
        signals.for_cart_change(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            menu_item_ids=ids[:1], added=True,
        )
    )
    await db.commit()

    projector = PreferenceProjector(sessions)
    assert await projector.drain_once() == 1
    before = {
        (e.node_key, e.weight, e.evidence_count)
        for e in (await db.execute(select(DinerTasteEdge))).scalars().all()
    }

    assert await projector.drain_once() == 0, "a processed signal was re-drained"
    db.expire_all()
    after = {
        (e.node_key, e.weight, e.evidence_count)
        for e in (await db.execute(select(DinerTasteEdge))).scalars().all()
    }
    assert before == after


async def test_a_statement_goes_through_the_extractor_and_the_vocabulary_filter(
    db, sessions, restaurant_a
):
    """An extractor that hallucinates produces nothing, not something wrong."""
    extractor = StubExtractor(
        [
            {"node": "veg", "polarity": "likes", "confidence": 0.95},
            {"node": "definitely-not-a-real-concept", "polarity": "likes",
             "confidence": 0.99},
        ]
    )
    db.add(
        signals.for_statement(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            message="I'm vegetarian by the way",
        )
    )
    await db.commit()

    assert await PreferenceProjector(sessions, extractor).drain_once() == 1
    assert extractor.calls == 1

    keys = {
        e.node_key for e in (await db.execute(select(DinerTasteEdge))).scalars().all()
    }
    assert keys == {"veg"}, f"an invented concept became an edge: {keys - {'veg'}}"


async def test_a_statement_edge_is_marked_stated(db, sessions, restaurant_a):
    """`stated` is what lets a single mention count. It has to be set."""
    db.add(
        signals.for_statement(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id, message="no mushroom",
            nodes=[{"node": "mushroom", "polarity": "avoids", "confidence": 0.9}],
        )
    )
    await db.commit()

    await PreferenceProjector(sessions).drain_once()
    edge = (
        await db.execute(
            select(DinerTasteEdge).where(DinerTasteEdge.node_key == "mushroom")
        )
    ).scalar_one()
    assert edge.stated is True
    assert edge.polarity is Polarity.avoids


async def test_one_bad_signal_does_not_stop_the_batch(db, sessions, restaurant_a):
    """A malformed row is parked with its error; the rest keep flowing."""
    ids = await _menu_item_ids(db, restaurant_a)

    broken = signals.for_statement(
        diner_wa_id=DINER, restaurant_id=restaurant_a.id, message="hi"
    )
    db.add(broken)
    db.add(
        signals.for_cart_change(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            menu_item_ids=ids[:1], added=True,
        )
    )
    await db.commit()

    class Exploding:
        async def extract(self, text, language="en"):
            raise RuntimeError("model is down")

    projector = PreferenceProjector(sessions, Exploding())
    assert await projector.drain_once() == 1, "the healthy signal should still project"

    db.expire_all()
    rows = {
        r.event_type: r
        for r in (await db.execute(select(PreferenceSignal))).scalars().all()
    }
    assert rows["signal.stated_preference"].status is SignalStatus.pending
    assert rows["signal.stated_preference"].attempts == 1
    assert "model is down" in (rows["signal.stated_preference"].last_error or "")
    assert rows["signal.cart_added"].status is SignalStatus.processed


async def test_a_signal_that_yields_nothing_is_marked_empty_not_failed(
    db, sessions, restaurant_a
):
    """A persistently silent extractor should be visible as itself, not as an
    error rate."""
    db.add(
        signals.for_statement(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id, message="hello there"
        )
    )
    await db.commit()

    projector = PreferenceProjector(sessions, StubExtractor([]))
    await projector.drain_once()

    row = (await db.execute(select(PreferenceSignal))).scalar_one()
    assert row.status is SignalStatus.empty
    assert projector.empty_count == 1


# ------------------------------------------------------------------- erasure
async def test_forget_me_removes_edges_and_the_retained_log(
    db, sessions, restaurant_a
):
    """DPDP erasure is a hard delete. Retention makes this matter more, not less
    — the signal log is the richer record of the two."""
    ids = await _menu_item_ids(db, restaurant_a)
    db.add(
        signals.for_cart_change(
            diner_wa_id=DINER, restaurant_id=restaurant_a.id,
            menu_item_ids=ids, added=True,
        )
    )
    await db.commit()
    await PreferenceProjector(sessions).drain_once()
    await consent.grant(db, DINER)

    db.expire_all()
    assert (await db.execute(select(DinerTasteEdge))).scalars().all()
    assert (await db.execute(select(PreferenceSignal))).scalars().all()

    removed = await consent.forget(db, DINER)
    assert removed > 0

    db.expire_all()
    assert (await db.execute(select(DinerTasteEdge))).scalars().all() == []
    assert (await db.execute(select(PreferenceSignal))).scalars().all() == []

    state = await consent.status(db, DINER)
    assert state["shares"] is False
    assert state["may_ask"] is False, "erasure must not restart the consent prompt"


async def test_declining_is_remembered_so_the_diner_is_not_asked_again(
    db, restaurant_a
):
    await consent.decline(db, DINER)
    state = await consent.status(db, DINER)
    assert state["shares"] is False
    assert state["may_ask"] is False
    assert await consent.should_ask(db, DINER) is False


async def test_consent_is_only_offered_after_a_real_order(db, restaurant_a):
    """Timing decision, as a test: asking before delivering value converts badly
    and clutters the one greeting that has to work."""
    from app.models.order import Order, OrderStatus

    assert await consent.should_ask(db, DINER) is False

    db.add(
        Order(
            restaurant_id=restaurant_a.id, code="ND000042", diner_wa_id=DINER,
            status=OrderStatus.new, subtotal_paise=30000, tax_paise=1500,
            delivery_paise=3900, total_paise=35400, is_demo=False,
        )
    )
    await db.commit()

    assert await consent.should_ask(db, DINER) is True


async def test_a_demo_order_does_not_trigger_the_consent_prompt(db, restaurant_a):
    from app.models.order import Order, OrderStatus

    db.add(
        Order(
            restaurant_id=restaurant_a.id, code="ND000043", diner_wa_id=DINER,
            status=OrderStatus.new, subtotal_paise=30000, tax_paise=1500,
            delivery_paise=3900, total_paise=35400, is_demo=True,
        )
    )
    await db.commit()
    assert await consent.should_ask(db, DINER) is False
