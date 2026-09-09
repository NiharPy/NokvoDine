"""Which router intents are cart mutations — and, more importantly, which are not.

This table is the only place the classifier's vocabulary meets the executor's.
It is a mapping, not a second classifier: no message is inspected here, and
adding a routing rule to this file would recreate exactly the duplicated
routing architecture we are removing from `agent.py`.

The default is **no mutation**. Every intent absent from `_MUTATIONS` produces
`None`, which the pipeline turns into a read-only answer. That direction of
default matters: a new intent added to the taxonomy tomorrow cannot silently
gain the power to change a cart.

Three intents are deliberately *not* mapped despite sounding transactional:

  `order_modification`          — an order that has already been placed, or how
                                  food is cooked. Neither is cart state.
  `simple_cancellation_request` — cancels an ORDER. Emptying a cart is a
                                  different, lesser act, and conflating them
                                  would let "cancel my order" silently discard a
                                  cart while the real order stood.
  `reorder_request`             — needs order history, which this layer has no
                                  access to.

That reasoning still stands, and none of them is mapped here. What changed on
2026-08-18 is where the first two go instead: `app/orders/lifecycle.py` now
handles them, dispatched in `app/api/diner.py` BEFORE this pipeline is reached.
They are order operations, not cart operations, and routing them through a layer
whose whole job is cart arithmetic would have been the mistake the paragraph
above warns about.

`order_modification` joined them on 2026-08-19. Its answer is a refusal rather
than an edit — see `OrderLifecycle.plan_modification` for why cancel-and-replace
was rejected — and the far commoner case, a cart edit wearing the wrong label, is
corrected by `reconcile.py` Rule E before this table is ever consulted.
"""

from __future__ import annotations

from app.cart.commands import CartOperation
from app.router.taxonomy import Intent

_MUTATIONS: dict[Intent, CartOperation] = {
    Intent.simple_cart_add: CartOperation.add,
    Intent.simple_cart_remove: CartOperation.remove,
    Intent.simple_cart_update: CartOperation.update,
    # Several distinct dishes in one message.
    #
    # ⚠️ THIS COMMENT USED TO SAY "the pipeline expands this into one add per
    # dish", and for months nothing did — `pipeline.py` called `propose()`
    # ONCE, so a multi-item message resolved to nothing and came back as "I
    # couldn't tell which item you meant". The expansion is real now, but it
    # lives in `app/cart/batch.py` and only when `ordering_batch_enabled` is on
    # for the tenant; with the flag off this mapping still yields a single add.
    # The operation is "add" either way.
    Intent.multi_item_order: CartOperation.add,
}

# Recognised, but needing a service this layer does not have. Kept separate from
# "unmapped" so the pipeline can say "not supported yet" instead of answering as
# though the message were a question.
# Nothing is unimplemented any more. `order_modification` joined ORDER_LEVEL
# on 2026-08-19: the common case is a cart edit the classifier mislabelled
# (corrected by `reconcile.py` Rule E before this table is consulted), and
# the genuine case is a real order the lifecycle layer declines to edit.
#
# Kept rather than deleted because the pipeline branch it drives is a real
# guarantee: an intent that reaches the cart layer with no mapped operation
# and no other home must SAY so, not fall through to being answered as
# though it were a question.
UNIMPLEMENTED: frozenset[Intent] = frozenset()

# Handled by `app/orders/lifecycle.py`, dispatched before this pipeline. Listed
# here so `test_every_intent_is_accounted_for` style checks can see that these
# are neither cart mutations nor unimplemented — they are somebody else's job.
ORDER_LEVEL: frozenset[Intent] = frozenset(
    {
        Intent.simple_cancellation_request,
        Intent.reorder_request,
        Intent.order_modification,
    }
)


def operation_for(intent: Intent) -> CartOperation | None:
    """The cart mutation this intent implies, or None if it implies none."""
    return _MUTATIONS.get(intent)


def is_mutation(intent: Intent) -> bool:
    return intent in _MUTATIONS


def mutating_intents() -> frozenset[Intent]:
    """Used by the transactional-safety tests to enumerate the risky set."""
    return frozenset(_MUTATIONS)
