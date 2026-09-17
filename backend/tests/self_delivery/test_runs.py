"""The trip: offered when the food is ready, started and finished by the rider.

WHAT THIS FEATURE IS. README §56 gave a restaurant a switch that turns the
courier router off, on the grounds that the kitchen has a driver standing in it.
Until now that was the end of the story — the order sat in the console until
somebody remembered it. This is the rest: the driver gets a link, the link moves
the order, and the order's status finally reflects where the food actually is.

THE TWO RULES THAT DECIDE EVERYTHING BELOW:

  * **The offer fires on the transition into `ready`, and nowhere else.** Not
    on accept, which is where a COURIER is booked — an aggregator needs the lead
    time and a rider does not. Not on a forward skip past `ready`, because a
    kitchen that jumps to `out_for_delivery` has said the food already left.
  * **A rider's word completes the order, where a courier's does not.**
    `app/delivery/status.py` refuses to let a third party close a restaurant's
    revenue line. A self-delivery rider is the restaurant.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models.order import OrderStatus
from app.models.self_delivery import DeliveryPing, DeliveryRun, RunStatus
from app.orders.service import OrderService
from app.self_delivery import runs, tokens


async def _runs_for(db, order_id: int) -> list[DeliveryRun]:
    return list(
        (
            await db.execute(
                select(DeliveryRun)
                .where(DeliveryRun.order_id == order_id)
                .order_by(DeliveryRun.id)
            )
        )
        .scalars()
        .all()
    )


async def _ready(db, restaurant, order):
    return await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.ready
    )


# ------------------------------------------------------------- when it offers


async def test_marking_food_ready_offers_it_to_the_rider(
    db, self_delivering, rider, make_order
):
    order = await make_order()

    await _ready(db, self_delivering, order)

    (run,) = await _runs_for(db, order.id)
    assert run.status is RunStatus.offered
    assert run.partner_id == rider.id
    # Snapshotted beside the foreign key, so correcting a typo in the partner
    # row tomorrow cannot rewrite who was messaged today.
    assert run.partner_phone == rider.phone


async def test_accepting_an_order_offers_nothing(
    db, self_delivering, rider, make_order
):
    """⚠️ THE COURIER HOOK FIRES HERE AND THIS ONE MUST NOT.

    A courier is booked the moment the kitchen accepts, because an aggregator
    needs lead time to send somebody. A rider is already in the building, and a
    link handed over twenty minutes early is one that goes stale on a phone
    while the food is still in a pan.
    """
    order = await make_order(status=OrderStatus.new)

    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.preparing
    )

    assert await _runs_for(db, order.id) == []


async def test_skipping_past_ready_offers_nothing(
    db, self_delivering, rider, make_order
):
    """A kitchen tapping straight to `out_for_delivery` has said the food left.

    Messaging a rider a link to *start* a delivery already under way would be
    nonsense — which is the opposite of `_queue_delivery`'s rule, where a skip
    still needs a courier. The difference is that this hook exists to catch the
    moment BETWEEN two states, and a skip is the absence of that moment.
    """
    order = await make_order()

    await OrderService(db).set_status(
        self_delivering.id, order.code, OrderStatus.out_for_delivery
    )

    assert await _runs_for(db, order.id) == []


async def test_a_restaurant_not_on_self_delivery_offers_nothing(
    db, restaurant, rider, make_order
):
    """The switch is the switch. A registered rider on a courier-routed
    restaurant is a list nobody messages.

    ⚠️ THE STATE UNDER TEST IS NO LONGER REACHABLE IN PRODUCTION (README §145).
    `Restaurant.self_delivery` defaults true and both `app/api/courier.py` and
    `app/api/admin.py` refuse to set it false, so this has to be written
    directly onto the row. The test stays because the GUARD stays: `runs.offer`
    still reads the column, and if couriers ever come back it is this line that
    keeps a Pidge-routed kitchen from messaging its own rider as well.
    """
    restaurant.self_delivery = False
    await db.commit()

    order = await make_order()

    await _ready(db, restaurant, order)

    assert await _runs_for(db, order.id) == []


async def test_no_active_rider_is_not_an_error(db, self_delivering, make_order):
    """⚠️ EVERY RESTAURANT LOOKED LIKE THIS ON THE DAY THIS SHIPPED.

    Raising here would break marking an order ready for all of them. The order
    moves; it simply sits at `ready` until somebody in the kitchen advances it,
    which is exactly the behaviour that existed before this feature.
    """
    order = await make_order()

    updated = await _ready(db, self_delivering, order)

    assert updated.status is OrderStatus.ready
    assert await _runs_for(db, order.id) == []


async def test_a_deactivated_rider_is_not_offered_anything(
    db, self_delivering, rider, make_order
):
    rider.active = False
    await db.commit()
    order = await make_order()

    await _ready(db, self_delivering, order)

    assert await _runs_for(db, order.id) == []


async def test_a_double_tapped_ready_writes_one_run(
    db, self_delivering, rider, make_order
):
    """`set_status` returns early when the status is unchanged, so the second
    tap never reaches the hook — with the partial unique index behind it."""
    order = await make_order()

    await _ready(db, self_delivering, order)
    await _ready(db, self_delivering, order)

    assert len(await _runs_for(db, order.id)) == 1


# ---------------------------------------------------------------- the link


async def test_the_plaintext_link_is_never_stored(
    db, self_delivering, rider, make_order
):
    """⚠️ THE PROPERTY THE WHOLE TOKEN DESIGN EXISTS FOR.

    A database read must not hand somebody a working delivery link. Only the
    HMAC is on the row, so the plaintext exists for the length of one send.
    """
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)

    token = runs.mint_link(run)
    await db.commit()

    assert run.token_hash is not None
    assert token not in run.token_hash
    assert run.token_hash == tokens.fingerprint(token)


async def test_minting_again_rotates_and_kills_the_old_link(
    db, self_delivering, rider, make_order
):
    """The console's "Send to rider" button is pressed precisely because the
    first message did not arrive, so rotating is the intent rather than a
    side effect."""
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)

    first = runs.mint_link(run)
    second = runs.mint_link(run)
    await db.commit()

    assert first != second
    assert await runs.resolve(db, second) is not None
    with pytest.raises(runs.RunNotFound):
        await runs.resolve(db, first)


async def test_a_started_run_will_not_re_mint(
    db, self_delivering, rider, make_order
):
    """Somebody demonstrably has a working link. Revoking it mid-delivery
    strands a rider at a door and helps nobody."""
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, token))

    with pytest.raises(runs.RunFinished):
        runs.mint_link(run)


async def test_an_unknown_token_is_not_found(db):
    with pytest.raises(runs.RunNotFound):
        await runs.resolve(db, "not-a-real-token")


async def test_an_empty_token_is_not_found(db):
    """A bare `/r/` must not resolve to whichever run has a null hash."""
    with pytest.raises(runs.RunNotFound):
        await runs.resolve(db, "")


async def test_an_expired_link_is_not_found(
    db, self_delivering, rider, make_order
):
    from datetime import UTC, datetime, timedelta

    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    run.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()

    with pytest.raises(runs.RunNotFound):
        await runs.resolve(db, token)


# --------------------------------------------------------- what the rider does


async def test_starting_moves_the_order_onto_the_road(
    db, self_delivering, rider, make_order
):
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()

    updated = await runs.start(db, await runs.resolve(db, token))

    assert updated.status is OrderStatus.out_for_delivery
    assert run.status is RunStatus.started
    assert run.started_at is not None


async def test_starting_twice_changes_nothing(
    db, self_delivering, rider, make_order
):
    """A rider on one bar of signal double-taps, and a reloading page retries.
    A repeated start is the normal case, not an attack."""
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()

    await runs.start(db, await runs.resolve(db, token))
    first_started = run.started_at
    await runs.start(db, await runs.resolve(db, token))

    assert run.started_at == first_started


async def test_delivering_completes_the_order(
    db, self_delivering, rider, make_order
):
    """⚠️ A COURIER'S `delivered` DOES NOT DO THIS, and the asymmetry is the
    point. `COUNTED` derives revenue from `OrderStatus`, so a third party must
    not close a restaurant's books. A self-delivery rider is the restaurant.
    """
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, token))

    updated = await runs.deliver(db, await runs.resolve(db, token))

    assert updated.status is OrderStatus.completed
    assert updated.completed_at is not None
    assert run.status is RunStatus.delivered


async def test_delivering_before_starting_is_refused(
    db, self_delivering, rider, make_order
):
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()

    with pytest.raises(runs.RunFinished):
        await runs.deliver(db, await runs.resolve(db, token))


async def test_a_link_stops_working_once_delivered(
    db, self_delivering, rider, make_order
):
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, token))
    await runs.deliver(db, await runs.resolve(db, token))

    # Still resolvable — the trip is history, not a secret — but finished.
    finished = await runs.resolve(db, token)
    assert finished.status is RunStatus.delivered
    with pytest.raises(runs.RunFinished):
        await runs.start(db, finished)


# ----------------------------------------------------------------- cancelling


async def test_cancelling_a_ready_order_revokes_the_riders_link(
    db, self_delivering, rider, make_order
):
    """⚠️ AN ORDER CAN BE CANCELLED AFTER ITS RIDER HAS BEEN MESSAGED.

    `_CANCELLABLE_FROM` includes `ready` — the food is on the pass, not on a
    bike — so a live link has to die in the same transaction as the
    cancellation. A link that outlives its order is a page telling somebody to
    deliver food that will never leave.
    """
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()

    await OrderService(db).cancel(self_delivering.id, order.code)

    await db.refresh(run)
    assert run.status is RunStatus.cancelled
    assert run.token_hash is None, "the hash is what actually revokes the link"
    with pytest.raises(runs.RunNotFound):
        await runs.resolve(db, token)


async def test_a_rider_starting_a_cancelled_order_is_told_so(
    db, self_delivering, rider, make_order
):
    """The race that actually happens: the kitchen cancels while the rider is
    walking to the bike, and the page they are holding is already stale."""
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    await db.commit()

    # The rider's page resolved the run BEFORE the cancellation landed.
    await OrderService(db).cancel(self_delivering.id, order.code)
    await db.refresh(run)
    run.status = RunStatus.offered  # as the stale page still believes

    with pytest.raises(runs.RunFinished, match="cancelled"):
        await runs.start(db, run)


# --------------------------------------------------------------------- pings


async def _started(db, self_delivering, make_order):
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)
    token = runs.mint_link(run)
    await db.commit()
    await runs.start(db, await runs.resolve(db, token))
    return run


async def test_a_position_is_recorded_while_the_trip_is_live(
    db, self_delivering, rider, make_order
):
    run = await _started(db, self_delivering, make_order)

    ping = await runs.record_ping(db, run, lat=17.41, lng=78.43, accuracy_m=12.0)

    assert ping is not None
    assert (await runs.last_ping(db, run.id)).lat == pytest.approx(17.41)


async def test_nothing_is_recorded_before_the_trip_starts(
    db, self_delivering, rider, make_order
):
    """⚠️ THE PRIVACY BOUNDARY, AND IT IS ENFORCED HERE RATHER THAN IN THE PAGE.

    This is a worker's location history. "The browser stopped asking" is not a
    guarantee — a tab left open, a queued offline retry, or anyone holding the
    token would keep writing.
    """
    order = await make_order()
    await _ready(db, self_delivering, order)
    (run,) = await _runs_for(db, order.id)

    assert await runs.record_ping(db, run, lat=17.41, lng=78.43) is None


async def test_nothing_is_recorded_after_delivery(
    db, self_delivering, rider, make_order
):
    """The trail covers the trip and nothing either side of it."""
    run = await _started(db, self_delivering, make_order)
    order_code = (await runs.deliver(db, run)).code
    assert order_code

    assert await runs.record_ping(db, run, lat=17.41, lng=78.43) is None
    assert (
        await db.execute(
            select(DeliveryPing).where(DeliveryPing.run_id == run.id)
        )
    ).scalars().all() == []


async def test_a_fix_too_vague_to_be_a_position_is_dropped(
    db, self_delivering, rider, make_order
):
    """A handset indoors reports kilometres of uncertainty while it waits for
    GPS, and a map that draws that as a dot is confidently wrong about where
    somebody's dinner is."""
    run = await _started(db, self_delivering, make_order)

    assert (
        await runs.record_ping(
            db, run, lat=17.41, lng=78.43, accuracy_m=runs.MAX_ACCURACY_M + 1
        )
        is None
    )


async def test_impossible_coordinates_are_dropped(
    db, self_delivering, rider, make_order
):
    run = await _started(db, self_delivering, make_order)

    assert await runs.record_ping(db, run, lat=91.0, lng=0.0) is None
    assert await runs.record_ping(db, run, lat=0.0, lng=181.0) is None
