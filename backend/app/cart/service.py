"""CartService — the one place cart state changes and the one place totals exist.

Replaces `agent.py`'s `add_to_cart` / `cart_totals` pair, which were correct for
a single-process demo and had no remove, no quantity update and no persistence.
There must be exactly one implementation of cart arithmetic; the demo's now
calls this through the diner API rather than keeping its own.

Three rules this module enforces, all of which used to be conventions:

**Prices come from the database, always.** `_price_of` reads
`menu_items.price_paise` on every write. No method here accepts a price
argument, so a caller — model, agent or API client — has no way to supply one.

**Money is integer paise, and totals are computed the way the diner was shown
them.** `calculate_totals` reproduces `agent.py:cart_totals` exactly: subtotal,
tax rounded once over the subtotal, delivery charged only on a non-empty cart.
`tax_rate` is `Numeric` in the database and is converted through `Decimal` — a
float multiply would drift on large orders, and this multiplies money.

**Every mutation is one transaction.** Each public method commits or raises;
none leaves a partial change behind. `add_item` in particular is a read-then-
write that two concurrent webhook deliveries can interleave, so it relies on the
`uq_cart_line` constraint rather than on having checked first.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.commands import MAX_QUANTITY
from app.cart.errors import (
    CartItemNotFound,
    CartNotFound,
    InvalidQuantity,
    MenuItemNotFound,
    MenuItemUnavailable,
)
from app.models.cart import Cart, CartItem, CartStatus
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.cart")


@dataclass(frozen=True)
class CartTotals:
    """Every number the diner is shown. All integer paise."""

    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    total_paise: int
    item_count: int
    meets_minimum: bool
    minimum_paise: int


def variant_key_for(customizations: dict[str, str]) -> str:
    """Canonical, order-independent string form of a line's options.

    Sorted so {"spice": "hot"} written in either key order produces one line
    rather than two. This is what `uq_cart_line` compares, so it must be a pure
    function of the customizations and nothing else.
    """
    if not customizations:
        return ""
    return ";".join(f"{k}={customizations[k]}" for k in sorted(customizations))


class CartService:
    """Owns cart state for one database session.

    Construct per request/message, not per process: it holds a session, and a
    shared session across concurrent WhatsApp deliveries would interleave
    transactions.
    """

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    # ------------------------------------------------------------- read paths
    async def get_cart(
        self, restaurant_id: int, diner_wa_id: str, *, create: bool = False
    ) -> Cart | None:
        cart = (
            await self._db.execute(
                select(Cart)
                # Explicit eager load rather than relying on the relationship's
                # lazy="selectin". After a rollback the identity-mapped Cart is
                # expired, and the implicit post-load then runs outside the
                # awaited greenlet and raises MissingGreenlet. Naming it in the
                # statement makes the load part of this await.
                .options(selectinload(Cart.items))
                .where(
                    Cart.restaurant_id == restaurant_id,
                    Cart.diner_wa_id == diner_wa_id,
                    Cart.status == CartStatus.active,
                )
            )
        ).scalar_one_or_none()

        if cart is not None or not create:
            return cart

        cart = Cart(restaurant_id=restaurant_id, diner_wa_id=diner_wa_id)
        self._db.add(cart)
        try:
            await self._db.commit()
        except IntegrityError:
            # Lost the race against a concurrent delivery. The other one's cart
            # is as good as ours, so take it — this is why the partial unique
            # index exists rather than a check-then-insert.
            await self._db.rollback()
            return await self.get_cart(restaurant_id, diner_wa_id)
        await self._db.refresh(cart)
        return cart

    async def calculate_totals(self, cart: Cart | None, restaurant_id: int) -> CartTotals:
        """Authoritative totals. The only place these numbers are produced."""
        restaurant = await self._db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise CartNotFound(f"restaurant {restaurant_id} does not exist")

        items = list(cart.items) if cart is not None else []
        subtotal = sum(i.unit_price_paise * i.quantity for i in items)

        # Decimal, not float: this multiplies money. Rounded once over the
        # subtotal — matching agent.py — rather than per line, which would
        # accumulate a different total.
        rate = Decimal(str(restaurant.tax_rate or 0))
        tax = int(
            (Decimal(subtotal) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        delivery = int(restaurant.delivery_fee_paise or 0) if items else 0
        minimum = int(restaurant.min_order_paise or 0)

        return CartTotals(
            subtotal_paise=subtotal,
            tax_paise=tax,
            delivery_paise=delivery,
            total_paise=subtotal + tax + delivery,
            item_count=sum(i.quantity for i in items),
            meets_minimum=subtotal >= minimum,
            minimum_paise=minimum,
        )

    # ------------------------------------------------------------ write paths
    async def add_item(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        menu_item_id: int,
        quantity: int = 1,
        customizations: dict[str, str] | None = None,
    ) -> CartItem:
        """Add a line, or increase the matching line's quantity.

        Matching means same item AND same customizations, which is what
        `variant_key` encodes — "paneer tikka mild" does not absorb into
        "paneer tikka hot".
        """
        self._check_quantity(quantity)
        customizations = customizations or {}
        item = await self._owned_menu_item(restaurant_id, menu_item_id)
        if not item.available:
            raise MenuItemUnavailable(f"{item.name} is not available right now")

        cart = await self.get_cart(restaurant_id, diner_wa_id, create=True)
        assert cart is not None  # create=True either returns or raises
        key = variant_key_for(customizations)

        existing = (
            await self._db.execute(
                select(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.menu_item_id == menu_item_id,
                    CartItem.variant_key == key,
                )
            )
        ).scalar_one_or_none()

        if existing is not None:
            self._check_quantity(existing.quantity + quantity)
            existing.quantity += quantity
            # Re-snapshot: the diner is being shown a new total right now, so it
            # should reflect today's menu price rather than the price at first add.
            existing.unit_price_paise = item.price_paise
            await self._db.commit()
            await self._db.refresh(existing)
            await self._refresh_cart(cart.id)
            return existing

        line = CartItem(
            cart_id=cart.id,
            menu_item_id=menu_item_id,
            quantity=quantity,
            unit_price_paise=item.price_paise,  # database is authoritative
            variant_key=key,
            customizations=customizations,
        )
        # SAVEPOINT for the same reason as `IdempotencyGuard.claim`: losing this
        # race is expected, and a session-wide rollback would expire every object
        # the caller holds, turning a benign retry into a MissingGreenlet on the
        # next attribute access.
        savepoint = await self._db.begin_nested()
        self._db.add(line)
        try:
            await savepoint.commit()
            await self._db.commit()
        except IntegrityError:
            # A concurrent delivery inserted the same line first. Fold into it
            # instead of failing the diner's request.
            await savepoint.rollback()
            return await self.add_item(
                restaurant_id, diner_wa_id, menu_item_id, quantity, customizations
            )
        await self._db.refresh(line)
        await self._refresh_cart(cart.id)
        return line

    async def update_item_quantity(
        self, restaurant_id: int, diner_wa_id: str, cart_item_id: int, quantity: int
    ) -> CartItem:
        self._check_quantity(quantity)
        line = await self._owned_cart_item(restaurant_id, diner_wa_id, cart_item_id)
        line.quantity = quantity
        await self._db.commit()
        await self._db.refresh(line)
        await self._refresh_cart(line.cart_id)
        return line

    async def remove_item(
        self, restaurant_id: int, diner_wa_id: str, cart_item_id: int
    ) -> str:
        """Delete a line. Returns the item name, so the caller can confirm it."""
        line = await self._owned_cart_item(restaurant_id, diner_wa_id, cart_item_id)
        menu_item = await self._db.get(MenuItem, line.menu_item_id)
        name = menu_item.name if menu_item else "item"
        cart_id = line.cart_id
        await self._db.delete(line)
        await self._db.commit()
        await self._refresh_cart(cart_id)
        return name

    async def clear_cart(self, restaurant_id: int, diner_wa_id: str) -> int:
        """Empty the cart. Returns how many lines went, for the confirmation."""
        cart = await self.get_cart(restaurant_id, diner_wa_id)
        if cart is None:
            return 0
        removed = (
            await self._db.execute(
                delete(CartItem).where(CartItem.cart_id == cart.id)
            )
        ).rowcount or 0
        await self._db.commit()
        await self._refresh_cart(cart.id)
        return removed

    async def mark_ordered(self, restaurant_id: int, diner_wa_id: str) -> None:
        """Close the cart after checkout, freeing the active-cart slot.

        Not a delete: the cart is the provenance of an order, and the partial
        unique index is written so a closed cart stops blocking a new one.
        """
        cart = await self.get_cart(restaurant_id, diner_wa_id)
        if cart is None:
            return
        cart.status = CartStatus.ordered
        await self._db.commit()

    async def _refresh_cart(self, cart_id: int) -> None:
        """Reload a cart's lines after a mutation.

        The session is created with `expire_on_commit=False` (see
        `app/core/db.py`), so a commit does NOT invalidate an already-loaded
        `Cart.items` collection. Without this, a `get_cart` following a mutation
        in the same session returns the identity-mapped cart with its stale
        lines — and `calculate_totals` would then bill the diner for a line that
        had just been removed.
        """
        cart = await self._db.get(Cart, cart_id)
        if cart is not None:
            await self._db.refresh(cart, attribute_names=["items"])

    # -------------------------------------------------------------- internals
    @staticmethod
    def _check_quantity(quantity: int) -> None:
        if quantity < 1:
            # Removal is `remove_item`. Quantity 0 arriving here means a caller
            # routed a destructive operation through the non-destructive path.
            raise InvalidQuantity("quantity must be at least 1; use remove_item")
        if quantity > MAX_QUANTITY:
            raise InvalidQuantity(f"quantity may not exceed {MAX_QUANTITY}")

    async def _owned_menu_item(self, restaurant_id: int, menu_item_id: int) -> MenuItem:
        item = await self._db.get(MenuItem, menu_item_id)
        # Same 404-for-both rule as the console API: distinguishing "missing"
        # from "another tenant's" is a cross-tenant probe.
        if item is None or item.restaurant_id != restaurant_id:
            raise MenuItemNotFound(f"menu item {menu_item_id} not found")
        return item

    async def _owned_cart_item(
        self, restaurant_id: int, diner_wa_id: str, cart_item_id: int
    ) -> CartItem:
        line = await self._db.get(CartItem, cart_item_id)
        if line is None:
            raise CartItemNotFound(f"cart item {cart_item_id} not found")
        cart = await self._db.get(Cart, line.cart_id)
        if (
            cart is None
            or cart.restaurant_id != restaurant_id
            or cart.diner_wa_id != diner_wa_id
            or cart.status is not CartStatus.active
        ):
            # Belongs to a different diner, tenant, or a closed cart.
            raise CartItemNotFound(f"cart item {cart_item_id} not found")
        return line
