"""Cart domain errors.

Deliberately not `HTTPException`: the cart service is called from the WhatsApp
agent path and from the console API, and a domain layer that raises HTTP status
codes forces one of those two callers to translate backwards. The API layer maps
these to status codes; the agent maps them to sentences.

Every one of these means *no state changed*. There is no partial-mutation error
in this module, because the service wraps each command in a transaction — an
error is always a full rollback.
"""

from __future__ import annotations


class CartError(Exception):
    """Base. Catching this catches every refusal from the cart layer."""


class MenuItemNotFound(CartError):
    """The menu_item_id does not exist, or belongs to another restaurant.

    One error for both cases on purpose. Distinguishing them would let a caller
    probe another tenant's menu by id — the same reasoning as `_get_owned_item`
    returning 404 rather than 403 in `app/api/menu.py`.
    """


class MenuItemUnavailable(CartError):
    """The item exists but is marked unavailable, so it cannot be added."""


class InvalidOptions(CartError):
    """The chosen customizations are not something this dish permits.

    A `CartError` rather than its own hierarchy so that every caller which
    already relays a cart refusal — `MenuNavigation._add`, the catalog intake,
    `POST /api/diner/cart/items` — relays this one too, with its sentence
    intact. The message always names the group, because "that isn't valid" is
    useless on a dish that asks three questions.
    """


class CartItemNotFound(CartError):
    """The cart line does not exist, or is not in this diner's cart."""


class CartNotFound(CartError):
    """No active cart, where the operation required one."""


class InvalidQuantity(CartError):
    """Quantity outside the permitted range."""


class AmbiguousReference(CartError):
    """A reference matched more than one candidate.

    Raised only if something bypasses the resolver — the normal path returns a
    `Resolution` object rather than raising, because ambiguity is an expected
    conversational outcome that produces a clarifying question, not an error.
    """

    def __init__(self, reference: str, candidates: list[str]) -> None:
        self.reference = reference
        self.candidates = candidates
        super().__init__(
            f"{reference!r} matches {len(candidates)} items: {', '.join(candidates)}"
        )
