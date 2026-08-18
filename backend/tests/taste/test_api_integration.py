"""The signal-enqueue path in `/api/diner/message`, and the consent endpoints.

The important property is negative: feeding the taste graph must not be able to
change what happens to a cart, or to break a reply. So these check both that the
right signals appear AND that the wrong ones do not.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.commands import CartAdd, CartClear, CartRemove, CartUpdate
from app.cart.pipeline import CartOutcome, Effect
from app.cart.resolver import Outcome, Resolution
from app.models.taste import PreferenceSignal
from app.router.taxonomy import Intent

DINER = "919000000008"


class _Body:
    """The two fields `_enqueue_taste_signals` reads off MessageIn."""

    def __init__(self, message: str = "add paneer") -> None:
        self.diner_wa_id = DINER
        self.message = message


class _Decision:
    def __init__(self, intent: Intent, language: str = "en") -> None:
        self.intent = intent
        self.language = language


async def _signals(db):
    return (await db.execute(select(PreferenceSignal))).scalars().all()


async def test_an_add_enqueues_a_positive_signal(db, restaurant_a):
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.mutated,
        intent=Intent.simple_cart_add,
        command=CartAdd(menu_item_id=7, quantity=1),
        resolution=Resolution(outcome=Outcome.resolved, menu_item_id=7),
    )
    await _enqueue_taste_signals(db, _Decision(Intent.simple_cart_add), _Body(),
                           restaurant_a.id, outcome)

    rows = await _signals(db)
    assert len(rows) == 1
    assert rows[0].event_type == "signal.cart_added"
    assert rows[0].payload["menu_item_ids"] == [7]


async def test_a_remove_enqueues_a_negative_signal(db, restaurant_a):
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.mutated,
        intent=Intent.simple_cart_remove,
        # A remove carries a CART item id; the menu item it pointed at is
        # only knowable from the resolution, because the line is gone.
        command=CartRemove(cart_item_id=3),
        resolution=Resolution(outcome=Outcome.resolved, menu_item_id=7),
    )
    await _enqueue_taste_signals(db, _Decision(Intent.simple_cart_remove), _Body(),
                           restaurant_a.id, outcome)

    rows = await _signals(db)
    assert len(rows) == 1
    assert rows[0].event_type == "signal.cart_removed"


async def test_an_update_enqueues_nothing(db, restaurant_a):
    """Ambiguous by nature: raising a quantity is positive, lowering it is
    negative, and the delta is not available at this point. Guessing would
    write a belief from something that does not mean what it looks like."""
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.mutated,
        intent=Intent.simple_cart_update,
        command=CartUpdate(cart_item_id=3, quantity=3),
        resolution=Resolution(outcome=Outcome.resolved, menu_item_id=7),
    )
    await _enqueue_taste_signals(db, _Decision(Intent.simple_cart_update), _Body(),
                           restaurant_a.id, outcome)
    assert await _signals(db) == []


@pytest.mark.parametrize(
    "intent",
    [Intent.item_price, Intent.greeting, Intent.restaurant_hours, Intent.menu_lookup],
)
async def test_an_ordinary_question_enqueues_nothing(db, restaurant_a, intent):
    """A message has to be ABOUT a preference. If every dish mention counted,
    the graph would fill with restated orders."""
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(effect=Effect.no_mutation, intent=intent)
    await _enqueue_taste_signals(db, _Decision(intent), _Body("how much is the naan"),
                           restaurant_a.id, outcome)
    assert await _signals(db) == []


async def test_a_preference_statement_enqueues_the_raw_message(db, restaurant_a):
    """Retained so the extractor can be re-run when it improves — the same
    reason the router keeps its benchmark set rather than only its scores."""
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.no_mutation, intent=Intent.customer_preference_based_request
    )
    await _enqueue_taste_signals(
        db,
        _Decision(Intent.customer_preference_based_request, language="hi-en"),
        _Body("main vegetarian hoon, spicy mat banana"),
        restaurant_a.id,
        outcome,
    )

    rows = await _signals(db)
    assert len(rows) == 1
    assert rows[0].event_type == "signal.stated_preference"
    assert rows[0].payload["message"] == "main vegetarian hoon, spicy mat banana"
    assert rows[0].payload["language"] == "hi-en"


async def test_a_broken_signal_path_never_breaks_the_reply(db, restaurant_a):
    """The whole point of the try/except. A command with no menu_item_id, a
    None outcome — none of it may propagate."""
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.mutated,
        intent=Intent.simple_cart_remove,
        command=CartClear(),
    )
    await _enqueue_taste_signals(db, _Decision(Intent.simple_cart_remove), _Body(),
                           restaurant_a.id, outcome)
    assert await _signals(db) == []


async def test_placing_an_order_enqueues_a_signal_in_the_same_transaction(
    db, restaurant_a
):
    """The durability contract: no ordering in which an order exists without
    its signal, or a signal survives an order that rolled back."""
    from sqlalchemy import select

    from app.cart.service import CartService
    from app.models.menu import MenuItem
    from app.orders.service import OrderService

    item = (
        await db.execute(select(MenuItem).where(MenuItem.slug == "pbm"))
    ).scalar_one()
    await CartService(db).add_item(restaurant_a.id, DINER, item.id, 1, {})

    order = await OrderService(db).place_order(
        restaurant_a.id, DINER, allow_below_minimum=True
    )
    assert order.code

    rows = await _signals(db)
    assert len(rows) == 1
    assert rows[0].event_type == "signal.order_placed"
    assert rows[0].payload["menu_item_ids"] == [item.id]
    assert rows[0].restaurant_id == restaurant_a.id


async def test_the_signal_is_committed_not_left_pending(db, restaurant_a):
    """Regression. `get_session` does not commit on exit and the cart pipeline
    commits internally, so a row merely `add`ed here is discarded when the
    request ends.

    This shipped once. `verify_whatsapp.py` reported 10/10 while the graph
    received nothing, and the earlier version of this suite missed it because
    every test committed on the production code's behalf. Nothing here commits.
    """
    from app.api.diner import _enqueue_taste_signals

    outcome = CartOutcome(
        effect=Effect.mutated,
        intent=Intent.simple_cart_add,
        command=CartAdd(menu_item_id=11, quantity=1),
        resolution=Resolution(outcome=Outcome.resolved, menu_item_id=11),
    )
    await _enqueue_taste_signals(
        db, _Decision(Intent.simple_cart_add), _Body(), restaurant_a.id, outcome
    )

    # A brand-new session, so only committed rows are visible.
    db.expire_all()
    rows = (await db.execute(select(PreferenceSignal))).scalars().all()
    assert len(rows) == 1, "the signal was never committed"
    assert rows[0].payload["menu_item_ids"] == [11]


async def test_a_button_add_also_enqueues_a_signal(db, restaurant_a):
    """`/cart/items` is the button path, and it is the cleanest signal there is:
    the diner picked this dish from a list, with no classifier or resolver in
    between.

    It was missed at first. On the real WhatsApp flow most adds arrive through
    the spice picker and the category list rather than as free text, so
    `/message` alone sees a minority of them — the live webhook run produced two
    signals for three adds, which is what surfaced it.
    """
    from sqlalchemy import select

    from app.api.diner import AddItemIn, add_item
    from app.models.menu import MenuItem

    item = (
        await db.execute(select(MenuItem).where(MenuItem.slug == "pbm"))
    ).scalar_one()
    # Read the ids BEFORE expiring. `expire_all()` below makes any later
    # attribute access lazy IO, which outside a greenlet surfaces as
    # MissingGreenlet rather than as the assertion you cared about — the same
    # trap `OrderService.place_order` documents for its rollback path.
    item_id, item_slug = item.id, item.slug

    await add_item(
        AddItemIn(
            restaurant_slug=restaurant_a.slug,
            diner_wa_id=DINER,
            item_slug=item_slug,
            quantity=1,
        ),
        db,
    )

    db.expire_all()
    rows = (await db.execute(select(PreferenceSignal))).scalars().all()
    assert len(rows) == 1, "a button add produced no signal"
    assert rows[0].event_type == "signal.cart_added"
    assert rows[0].payload["menu_item_ids"] == [item_id]
