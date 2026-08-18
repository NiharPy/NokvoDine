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
                                  access to. It resolves to a proposed set of
                                  adds elsewhere, once that exists.

Each of those needs an order-level service that does not exist yet. Mapping them
to a cart operation to make the pipeline look complete would produce confidently
wrong behaviour, so they route to `None` and are reported as unimplemented.
"""

from __future__ import annotations

from app.cart.commands import CartOperation
from app.router.taxonomy import Intent

_MUTATIONS: dict[Intent, CartOperation] = {
    Intent.simple_cart_add: CartOperation.add,
    Intent.simple_cart_remove: CartOperation.remove,
    Intent.simple_cart_update: CartOperation.update,
    # Several distinct dishes in one message. The pipeline expands this into one
    # add per dish; the operation is still "add".
    Intent.multi_item_order: CartOperation.add,
}

# Recognised, but needing a service this layer does not have. Kept separate from
# "unmapped" so the pipeline can say "not supported yet" instead of answering as
# though the message were a question.
UNIMPLEMENTED: frozenset[Intent] = frozenset(
    {
        Intent.order_modification,
        Intent.simple_cancellation_request,
        Intent.reorder_request,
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
