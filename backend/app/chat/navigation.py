"""Tapping through the menu: categories, dishes, spice.

The half of the conversation that is navigation rather than language. A diner
who taps "Breads" has not said anything the classifier should interpret —
`cat:breads` is an id this application minted, and routing it through an LLM
would be both wasteful and unreliable.

So these are handled BEFORE the router, the same way the catalog flow's buttons
are. Anything not recognised here falls through to the normal path untouched.

WHAT IT DOES NOT DO. Adding to a cart goes through `CartService` exactly as a
typed request does — availability check, variant folding, the concurrent-insert
savepoint. There is one cart implementation, and tapping a dish does not get a
second one.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.errors import CartError
from app.cart.service import CartService
from app.channels import payloads
from app.chat import render
from app.core.money import rupees
from app.models.menu import MenuCategory, MenuItem
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.chat.navigation")


async def categories_of(db: AsyncSession, restaurant_id: int) -> list[MenuCategory]:
    return list(
        (
            await db.execute(
                select(MenuCategory)
                .where(MenuCategory.restaurant_id == restaurant_id)
                .options(selectinload(MenuCategory.items))
                .order_by(MenuCategory.sort_order, MenuCategory.id)
            )
        )
        .scalars()
        .all()
    )


async def welcome(db: AsyncSession, restaurant: Restaurant) -> list[dict]:
    return render.welcome(restaurant, await categories_of(db, restaurant.id))


async def menu(db: AsyncSession, restaurant: Restaurant, page: int = 0) -> list[dict]:
    listed = render.category_list(
        restaurant, await categories_of(db, restaurant.id), page
    )
    if listed is None:
        return [payloads.text("", "Our menu isn't set up yet — sorry about that.")]
    return [listed]


class MenuNavigation:
    """Handles one tap. Returns the replies to send, or None if not ours."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)

    async def handle(
        self, restaurant: Restaurant, diner_wa_id: str, reply_id: str
    ) -> list[dict] | None:
        action, args = render.parse(reply_id)

        if action == render.MORE:
            page = int(args[0]) if args and args[0].isdigit() else 0
            return await menu(self._db, restaurant, page)

        if action == render.CATEGORY and args:
            return await self._category(restaurant, args[0])

        if action == render.ITEM and args:
            return await self._item(restaurant, diner_wa_id, args[0])

        if action == render.SPICE and len(args) >= 2:
            return await self._spice(restaurant, diner_wa_id, args[0], args[1])

        return None

    # ----------------------------------------------------------------- steps
    async def _category(self, restaurant: Restaurant, slug: str) -> list[dict]:
        category = (
            await self._db.execute(
                select(MenuCategory)
                .where(
                    MenuCategory.restaurant_id == restaurant.id,
                    MenuCategory.slug == slug,
                )
                .options(selectinload(MenuCategory.items))
            )
        ).scalar_one_or_none()
        if category is None:
            return await menu(self._db, restaurant)

        items = sorted(category.items, key=lambda i: (i.sort_order, i.id))
        listed = render.item_list(category, items)
        if listed is None:
            return [payloads.text("", f"Nothing in {category.title} right now.")]
        return [listed]

    async def _owned(self, restaurant_id: int, slug: str) -> MenuItem | None:
        return (
            await self._db.execute(
                select(MenuItem).where(
                    # Scoped by restaurant, always: an id minted for one tenant
                    # must never resolve against another's menu.
                    MenuItem.restaurant_id == restaurant_id,
                    MenuItem.slug == slug,
                )
            )
        ).scalar_one_or_none()

    async def _item(
        self, restaurant: Restaurant, diner_wa_id: str, slug: str
    ) -> list[dict]:
        item = await self._owned(restaurant.id, slug)
        if item is None:
            return await menu(self._db, restaurant)
        if not item.available:
            return [render.unavailable(item)]

        # A customizable dish is SHOWN and asked about; it is not added until
        # the spice is known, so a diner who abandons the question does not end
        # up with a line they never confirmed.
        if "spice" in (item.customizable or []):
            return render.dish_card(item, ask_spice=True)

        return await self._add(restaurant, diner_wa_id, item, None)

    async def _spice(
        self, restaurant: Restaurant, diner_wa_id: str, slug: str, level: str
    ) -> list[dict]:
        if level not in render.SPICE_LEVELS:
            return []
        item = await self._owned(restaurant.id, slug)
        if item is None:
            return await menu(self._db, restaurant)
        return await self._add(restaurant, diner_wa_id, item, level)

    async def _add(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        item: MenuItem,
        spice: str | None,
    ) -> list[dict]:
        try:
            await self._carts.add_item(
                restaurant.id,
                diner_wa_id,
                item.id,
                1,
                {"spice": spice} if spice else None,
            )
        except CartError as exc:
            log.info("tap-add refused: %s", exc)
            return [render.unavailable(item)]

        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant.id)
        label = item.name + (f" ({spice})" if spice else "")

        confirmation = payloads.buttons(
            "",
            f"Added *{label}* — {rupees(item.price_paise)}\n\n"
            f"Cart total so far: {rupees(totals.total_paise)}\n\nAnything else?",
            [
                {"id": f"{render.MORE}:0", "title": "See menu"},
                {"id": render.CART, "title": "🛒 Review order"},
                {"id": render.CHECKOUT, "title": "Place order"},
            ],
        )

        # The photo goes out AHEAD of the confirmation when there was no spice
        # step, because the spice card already carried it.
        if spice is None and item.image_url:
            return render.dish_card(item, ask_spice=False) + [confirmation]
        return [confirmation]


class CartNavigation:
    """The cart as something you tap rather than read.

    Every mutation goes through `CartService`, so quantity limits, ownership
    and availability are enforced exactly as they are for a typed request. This
    class decides what to SHOW; it never decides what is true.
    """

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)

    async def _view(self, restaurant_id: int, diner_wa_id: str):
        """(lines, totals) in the shape the renderer expects."""
        from app.api.diner import _cart_out

        out = await _cart_out(self._db, restaurant_id, diner_wa_id)
        return out.items, out.totals

    async def summary(self, restaurant_id: int, diner_wa_id: str) -> list[dict]:
        lines, totals = await self._view(restaurant_id, diner_wa_id)
        return [render.cart_summary(lines, totals)]

    async def handle(
        self, restaurant: Restaurant, diner_wa_id: str, reply_id: str
    ) -> list[dict] | None:
        action, args = render.parse(reply_id)
        line_id = int(args[0]) if args and args[0].isdigit() else None

        if action == render.CART:
            return await self.summary(restaurant.id, diner_wa_id)

        if action == render.EDIT:
            lines, _ = await self._view(restaurant.id, diner_wa_id)
            if not lines:
                return await self.summary(restaurant.id, diner_wa_id)
            return [render.cart_line_list(lines)]

        if action == render.LINE and line_id:
            return await self._show_line(restaurant.id, diner_wa_id, line_id)

        if action in (render.INC, render.DEC, render.DEL) and line_id:
            return await self._change(restaurant, diner_wa_id, action, line_id)

        if action == render.CHECKOUT:
            return await self._checkout(restaurant, diner_wa_id)

        return None

    # ----------------------------------------------------------------- steps
    async def _show_line(
        self, restaurant_id: int, diner_wa_id: str, line_id: int
    ) -> list[dict]:
        lines, totals = await self._view(restaurant_id, diner_wa_id)
        found = next((l for l in lines if l.cart_item_id == line_id), None)
        if found is None:
            # Removed, or never theirs. Falling back to the summary is the
            # honest answer — it shows what the cart actually holds now.
            return [render.cart_summary(lines, totals)]
        return [render.line_controls(found, totals)]

    async def _change(
        self, restaurant: Restaurant, diner_wa_id: str, action: str, line_id: int
    ) -> list[dict]:
        lines, _ = await self._view(restaurant.id, diner_wa_id)
        found = next((l for l in lines if l.cart_item_id == line_id), None)
        if found is None:
            return await self.summary(restaurant.id, diner_wa_id)

        try:
            if action == render.DEL or (
                action == render.DEC and found.quantity <= 1
            ):
                # "One less" at a quantity of one is a removal. Refusing it and
                # saying "minimum is 1" would be technically correct and
                # useless — the diner is plainly telling us they want it gone.
                await self._carts.remove_item(restaurant.id, diner_wa_id, line_id)
                lines, totals = await self._view(restaurant.id, diner_wa_id)
                return [render.cart_summary(lines, totals)]

            await self._carts.update_item_quantity(
                restaurant.id,
                diner_wa_id,
                line_id,
                found.quantity + (1 if action == render.INC else -1),
            )
        except CartError as exc:
            log.info("cart tap refused: %s", exc)
            lines, totals = await self._view(restaurant.id, diner_wa_id)
            return [render.cart_summary(lines, totals)]

        # Re-show the SAME controls so + can be pressed repeatedly without
        # navigating back each time.
        return await self._show_line(restaurant.id, diner_wa_id, line_id)

    async def _checkout(self, restaurant: Restaurant, diner_wa_id: str) -> list[dict]:
        from app.orders.service import (
            BelowMinimum,
            EmptyCart,
            NotAdmissible,
            OrderError,
            OrderService,
        )

        try:
            order = await OrderService(self._db).place_order(restaurant.id, diner_wa_id)
        except EmptyCart:
            return [payloads.text("", "Your cart is empty.")]
        except BelowMinimum as exc:
            short = getattr(exc, "short_paise", 0)
            return [
                payloads.text(
                    "",
                    f"You're {rupees(short)} short of the minimum order — "
                    "add a little more and I'll send it through.",
                )
            ]
        except NotAdmissible as exc:
            # Relayed verbatim: the specific reason is the value of a refusal.
            return [payloads.text("", str(exc))]
        except OrderError:
            log.exception("tap checkout failed")
            return [
                payloads.text(
                    "",
                    "Something went wrong sending that to the kitchen — nothing "
                    "has been ordered. Please try again.",
                )
            ]

        return [
            payloads.text(
                "",
                f"Order *{order.code}* is with the kitchen — "
                f"{rupees(order.total_paise)}. I'll let you know as soon as they "
                "start cooking.",
            )
        ]


# ------------------------------------------------------- "show me my cart"
#
# The taxonomy has no cart-view intent — `simple_cart_add/remove/update` all
# describe CHANGING a cart, and "what's in my cart" classifies as `unknown`
# (measured: confidence 0.40–0.55 across phrasings). So the composer answered
# it in prose, which is how a cart that has buttons ended up as a paragraph.
#
# Handled deterministically HERE rather than by adding an intent, for the same
# reason taps are: this is navigation. It is also a closed set of about a dozen
# phrasings, so a classifier adds cost and failure modes to a problem that a
# frozenset solves exactly.
#
# ⚠️ MATCHED WHOLE, NEVER BY SUBSTRING. "add 2 naan to my cart" contains "my
# cart" and is emphatically a mutation; swallowing it here would silently stop
# adding things to carts. Every phrase below is compared against the entire
# normalised message.

_CART_VIEW = frozenset({
    "cart", "my cart", "the cart", "show cart", "show my cart", "view cart",
    "view my cart", "see cart", "see my cart", "open cart", "open my cart",
    "whats in my cart", "what is in my cart", "whats in the cart",
    "what is in the cart", "whats in my order", "what is in my order",
    "my order", "show my order", "order summary", "cart summary",
    "basket", "my basket", "show basket", "show my basket",
    "total", "my total", "order total", "how much", "how much is it",
})

_STRIP = str.maketrans("", "", "?!.,'’\"")


def looks_like_cart_view(text: str | None) -> bool:
    """Is this purely a request to SEE the cart?

    Conservative by construction: an unrecognised phrasing falls through to the
    router and gets the old prose answer, which is a worse reply but never a
    wrong action.
    """
    if not text:
        return False
    normalised = " ".join(text.lower().translate(_STRIP).split())
    return normalised in _CART_VIEW


# ----------------------------------------------------------- the cart as a Flow
#
# One screen, every quantity, one submit. Replaces the summary → Edit → line →
# stepper path for carts that fit, and falls back to it for ones that do not.

import secrets as _secrets  # noqa: E402

from app.chat import flow as flowmod  # noqa: E402
from app.models.messaging import DinerSession  # noqa: E402

# `DinerSession.stage` holds the flow token and the slot map between send and
# submit. The column is free-form by design, and this is exactly the kind of
# short-lived conversational state it was built for — a separate table for one
# in-flight form would be a table that has to be cleaned up.
FLOW_STAGE = "cart_flow"


async def _session(db: AsyncSession, restaurant_id: int, diner_wa_id: str):
    found = (
        await db.execute(
            select(DinerSession).where(
                DinerSession.restaurant_id == restaurant_id,
                DinerSession.diner_wa_id == diner_wa_id,
            )
        )
    ).scalar_one_or_none()
    if found is None:
        found = DinerSession(restaurant_id=restaurant_id, diner_wa_id=diner_wa_id)
        db.add(found)
    return found


class CartFlow:
    """Sends the cart as a Flow, and applies what comes back."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)
        self._nav = CartNavigation(db)

    async def offer(self, account, restaurant: Restaurant, diner_wa_id: str):
        """The flow message, or None when a flow is not the right surface.

        Returning None rather than raising is deliberate: no flow configured, a
        cart too big for the slots, an empty cart — none of those are errors,
        they are reasons to use the button cart instead.
        """
        if not getattr(account, "cart_flow_id", None):
            return None

        lines, totals = await self._nav._view(restaurant.id, diner_wa_id)  # noqa: SLF001
        if not flowmod.fits(lines):
            return None

        built = flowmod.screen_data(lines, totals)
        # Unguessable, and minted per send. It is the ONLY thing tying a
        # submitted form back to the cart it was rendered from, so a predictable
        # value would let one diner's submission be replayed against another's.
        token = _secrets.token_urlsafe(24)

        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = FLOW_STAGE
        session.pending_flow = {"flow_token": token, "slots": built["slots"]}
        await self._db.commit()

        return payloads.flow(
            "",
            flow_id=account.cart_flow_id,
            flow_token=token,
            cta="Review & order",
            body=(
                f"*Your order* — {rupees(totals.total_paise)}\n\n"
                "Tap below to set quantities and place your order."
            ),
            screen=flowmod.SCREEN,
            data=built["data"],
            # Draft flows deliver only to people holding a role on the app.
            # Publishing is blocked by Meta integrity on this WABA, so draft is
            # what makes it testable at all today.
            draft=True,
        )

    async def submitted(
        self, restaurant: Restaurant, diner_wa_id: str, response: dict
    ) -> list[dict]:
        """A completed form. Apply the quantities, then place the order."""
        session = await _session(self._db, restaurant.id, diner_wa_id)
        stored = session.pending_flow or {}

        token = response.get("flow_token")
        if not stored or token != stored.get("flow_token"):
            # Replayed, or from a flow we did not send. Show the cart rather
            # than acting on it — the diner still gets somewhere useful.
            log.warning("flow submission with an unrecognised token")
            return await self._nav.summary(restaurant.id, diner_wa_id)

        slots = {k: int(v) for k, v in (stored.get("slots") or {}).items()}
        wanted = flowmod.read_response(response, slots)

        for cart_item_id, quantity in wanted.items():
            try:
                if quantity == 0:
                    await self._carts.remove_item(
                        restaurant.id, diner_wa_id, cart_item_id
                    )
                else:
                    await self._carts.update_item_quantity(
                        restaurant.id, diner_wa_id, cart_item_id, quantity
                    )
            except CartError as exc:
                log.info("flow line refused: %s", exc)

        # The token is single-use. Clearing it is what stops the same submission
        # being applied twice if WhatsApp redelivers it.
        session.stage = "new"
        session.pending_flow = None
        await self._db.commit()

        lines, _ = await self._nav._view(restaurant.id, diner_wa_id)  # noqa: SLF001
        if not lines:
            return [payloads.text("", "Your cart is empty now — nothing was ordered.")]

        # Submitting the form IS the confirmation; the diner tapped "Place
        # order" inside it. Going straight to placement is the whole point.
        return await self._nav._checkout(restaurant, diner_wa_id)  # noqa: SLF001
