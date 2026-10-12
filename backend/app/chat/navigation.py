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
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.errors import CartError, InvalidOptions
from app.cart.options import default_selection, groups_for
from app.cart.service import CartService
from app.channels import payloads
from app.chat import render
from app.chat.flow_publish import known_draft
from app.chat.address import (
    AddressBook,
    AddressResolver,
    from_json as address_from_json,
    looks_like_an_address,
    to_json as address_json,
    too_far,
)
from app.delivery.pricing import quote_at_checkout
from app.dine_in import sittings
from app.core.money import rupees
from app.core.observability import ADDRESS_VERIFICATION_RETRIES
from app.models.menu import MenuCategory, MenuItem
from app.models.order import FulfilmentMode
from app.models.restaurant import FulfilmentModes, Restaurant
from app.models.table import TableSitting
from app.models.whatsapp import WhatsAppAccount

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


async def welcome(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str | None = None
) -> list[dict]:
    """The greeting, asking how the food should be handed over when it can.

    ⚠️ **ASKED HERE BECAUSE THIS IS THE MESSAGE THAT WAS BEING SENT ANYWAY.**
    §169 put the choice on the cart's buttons and gave the reason: a question as
    its own message costs every diner a turn. The greeting is also a message
    already going out, and it is the first one — so the answer is known before
    the first dish is added, and the bill is right the first time the diner sees
    it rather than re-pricing itself at checkout.

    `diner_wa_id` is optional so that a caller with no diner in hand still gets
    a greeting; without it there is no cart to read, so nothing is asked.
    """
    return render.welcome(
        restaurant,
        await categories_of(db, restaurant.id),
        ask_mode=await unanswered_fulfilment(db, restaurant, diner_wa_id),
    )


async def unanswered_fulfilment(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str | None
) -> bool:
    """Whether this diner still owes this kitchen an answer about fulfilment.

    False for every `delivery_only` and `takeaway_only` kitchen — there is no
    question — which is what keeps the greeting on all of them exactly the
    message it has always been.
    """
    if diner_wa_id is None or not restaurant.fulfilment_modes.asks():
        return False
    # ⚠️ READ, NOT CREATED. A greeting must not write a cart row — and a diner
    # with no cart has plainly not answered, which is the same answer.
    cart = await CartService(db).get_cart(restaurant.id, diner_wa_id)
    return cart is None or not cart.fulfilment_chosen


async def _table_menu_again(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str
) -> list[dict] | None:
    """The dine-in form, re-offered to one seated diner. None if not seated.

    ⚠️ **IT RESOLVES THE SEAT FRESH, RATHER THAN TRUSTING THE BUTTON.** A reply
    id lives in a chat forever: a diner tapping "Order more" an hour after staff
    closed the table is asking for a form that would write into a sitting nobody
    is at. `sittings.seated_at` is the same predicate `CartService.get_cart`
    reads on every message, and §190's rule is that the seat is resolved per
    message precisely so a closed table stops sharing a cart.

    ⚠️ **AND IT SENDS TO THE TAPPER ONLY**, which is the difference from
    `app/dine_in/resend.py`. That is staff saying "the table lost the menu" and
    goes to every phone; this is one diner asking for it, and three other people
    at the table did not.
    """
    from app.chat import table_flow
    from app.dine_in import sittings

    sitting_id = await sittings.seated_at(db, restaurant.id, diner_wa_id)
    if sitting_id is None:
        return None

    sitting = await db.get(TableSitting, sitting_id)
    label = (
        sitting.table.label
        if sitting is not None and sitting.table is not None
        else "your table"
    )
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none()
    if account is None:
        return None

    try:
        form = await table_flow.offer(db, account, restaurant, diner_wa_id, label)
    except Exception:  # noqa: BLE001 — the chat path is a working menu
        log.exception("could not re-offer the table flow; falling back")
        return None
    return None if form is None else [form]


async def _menu_flow(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str, page: int = 0
) -> list[dict] | None:
    """The best menu FORM this tenant can render, or None for the category list.

    ⚠️ **ONE LADDER, AND IT IS THE ONE `order_from` ALREADY DESCRIBED.** v3's
    MENU screen shows the kitchen's own categories with a photograph on every
    row and carries the order all the way to a placed one; `menu_picker` shows
    eight dishes a page as dropdown labels and hands back to the chat. Newer
    rung first, and each rung works without the one above it.

    ⚠️ **EVERY CALLER MUST TREAT `None` AS "SEND THE LIST", NOT AS AN ERROR.**
    Both rungs decline for ordinary reasons — a flag, a menu too large for one
    screen, a WABA with no flow provisioned — and each one records which, so
    "why did this restaurant get a list" stays answerable (§68).

    ⚠️ AND IT IS CALLED EXACTLY WHERE `menu_picker.offer` WAS CALLED, which is
    deliberate: `offer` MINTS A FLOW TOKEN and commits, so a caller that invokes
    it and drops the result leaves a token for a form nobody was sent.
    """
    from app.chat import order_flow_v3
    from app.chat.menu_picker import offer as picker

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none()

    if account is not None:
        try:
            browsed = await order_flow_v3.browse(
                db, account, restaurant, diner_wa_id
            )
            if browsed is not None:
                return [browsed]
        except Exception:  # noqa: BLE001 — fall to the rung below
            # The rung below is a working menu. An exception here must cost the
            # diner a nicer form, never the ability to order — `webhooks.py`
            # wraps the checkout rungs the same way and for the same reason.
            log.exception("could not send the v3 menu; falling back")

    return await picker(db, restaurant, diner_wa_id, page)


async def greeting(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str
) -> list[dict]:
    """Everything a greeting answers with: who this is, the question, the menu.

    ⚠️ **ONE PLACE, BECAUSE THE ADD-ITEMS FLOW USED TO REPLACE THE GREETING
    ENTIRELY.** `webhooks._rich_reply` tried the Flow first and returned it
    alone, so a restaurant in the batch pilot greeted nobody — and since §170
    would also never have asked how the food is handed over, because the message
    carrying that question is the one the Flow displaced. The welcome goes out
    either way now; what the Flow replaces is the category LIST beneath it.
    """
    # ⚠️ **ASKED BEFORE THE FLOW IS EVEN OFFERED, AND THE ORDER IS LOAD-BEARING.**
    # Since README §183 a greeting that asks the fulfilment question sends
    # nothing else — the menu follows the answer. `offer()` is not merely
    # discarded in that case, it is never called: it MINTS A FLOW TOKEN and
    # commits it to the session, so calling it and dropping the result would
    # leave a token for a Flow nobody was sent, waiting for a submission that
    # can never arrive.
    ask = await unanswered_fulfilment(db, restaurant, diner_wa_id)
    if ask:
        return render.welcome(restaurant, [], ask_mode=True)

    offered = await _menu_flow(db, restaurant, diner_wa_id)
    if offered is None:
        return await welcome(db, restaurant, diner_wa_id)
    # No categories: the Flow IS the menu here, so `render.welcome` returns its
    # text message alone rather than a list nobody needs twice.
    return [*render.welcome(restaurant, [], ask_mode=False), *offered]


async def menu(db: AsyncSession, restaurant: Restaurant, page: int = 0) -> list[dict]:
    listed = render.category_list(
        restaurant, await categories_of(db, restaurant.id), page
    )
    if listed is None:
        return [payloads.text("", "Our menu isn't set up yet — sorry about that.")]
    return [listed]


async def order_from(
    db: AsyncSession, restaurant: Restaurant, diner_wa_id: str
) -> list[dict]:
    """Something to order from: the add-items Flow, or the category list.

    ONE LADDER, in one place. A diner who answers the greeting's fulfilment
    question has to land where a greeting itself would have left them — not on a
    poorer menu because a second function forgot the Flow existed.
    """
    offered = await _menu_flow(db, restaurant, diner_wa_id)
    return offered if offered is not None else await menu(db, restaurant)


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
            session = await _session(self._db, restaurant.id, diner_wa_id)
            picker_page = _slot(session, "menu").get("page", 0)
            if len(args) == 2 and args[0] == "page" and args[1].isdigit():
                picker_page = int(args[1])
            # The page is `menu_picker`'s idea and v3 has no use for it: its
            # MENU screen carries every category at once, so "see more" is
            # answered by the whole menu rather than by the next eight dishes.
            offered = await _menu_flow(
                self._db, restaurant, diner_wa_id, picker_page
            )
            if offered is not None:
                return offered
            if args == ["last"]:
                session = await _session(self._db, restaurant.id, diner_wa_id)
                slug = _slot(session, "menu").get("category")
                if slug:
                    return await self._category(restaurant, slug)
            page = int(args[0]) if args and args[0].isdigit() else 0
            return await menu(self._db, restaurant, page)

        if action == render.TABLE_MENU:
            # ⚠️ **§191 SAID THIS ALREADY HAPPENED (README §209).** Its words:
            # "a diner wanting a SECOND ROUND gets the Flow offered again after
            # this one is placed, which is what a round is". `table_flow.offer`
            # was called from one place — the scan branch in `webhooks.py` — so
            # a table could order once and then had to go and find the sticker
            # again. This is the tap that closes it.
            offered = await _table_menu_again(self._db, restaurant, diner_wa_id)
            if offered is not None:
                return offered
            # Not seated any more, or the form declined. The ordinary menu is
            # the honest fallback — `order_from` is the same ladder a greeting
            # uses — and `table_flow.offer` has already recorded why.
            return await order_from(self._db, restaurant, diner_wa_id)

        if action == render.CATEGORY and args:
            session = await _session(self._db, restaurant.id, diner_wa_id)
            _put_slot(session, "menu", {"category": args[0]})
            await self._db.commit()
            return await self._category(restaurant, args[0])

        if action == render.ITEM and args:
            return await self._item(restaurant, diner_wa_id, args[0])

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
        # the questions are answered, so a diner who abandons them does not end
        # up with a line they never confirmed.
        #
        # This used to read `if "spice" in (item.customizable or [])` and offer
        # three hardcoded buttons. The rule survives the generalisation; the
        # vocabulary does not.
        groups = await groups_for(self._db, item.id)
        if groups:
            return render.offer_customization(
                item,
                groups,
                # No "as it comes" when a group is required — there would be
                # nothing coherent to add, which is what required means.
                can_skip=not any(g.required for g in groups),
            )

        return await self._add(restaurant, diner_wa_id, item, None)

    async def _add(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        item: MenuItem,
        selection: dict | None = None,
        *,
        card_shown: bool = False,
        quantity: int = 1,
    ) -> list[dict]:
        """Add one of this dish, with whatever was chosen.

        `selection` is `{group_id: option_ids}` and is priced inside
        `CartService.add_item` — nothing here computes money. A refusal from
        `price_options` arrives as a `CartError` like any other and carries a
        sentence naming the group, so it is relayed rather than swallowed.
        """
        try:
            await self._carts.add_item(
                restaurant.id, diner_wa_id, item.id, quantity, selection or None
            )
        except InvalidOptions as exc:
            # Names the group. "That isn't available" would be useless on a dish
            # that asks three questions.
            return [payloads.text("", str(exc))]
        except CartError as exc:
            log.info("tap-add refused: %s", exc)
            return [render.unavailable(item)]

        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant.id)
        from app.chat.checkout import resume
        resumed = await resume(self._db, restaurant, diner_wa_id)
        if resumed is not None:
            return resumed
        confirmation = await addition_summary(self._db, restaurant, diner_wa_id)

        # The photo goes out AHEAD of the confirmation when there was no
        # customization step, because that card already carried it.
        #
        # ⚠️ `card_shown` IS TOLD, NOT INFERRED FROM `selection`. This read
        # `if not selection`, and `{}` is exactly what two customization paths
        # produce: `default_selection(groups)` when no option carries
        # `is_default`, and `read_response(...)` when every group is optional
        # and the diner picked nothing. Both diners HAD seen the card — the
        # photo is its `header_image` — so they got the picture twice.
        return confirmation


async def add_items(db, restaurant, diner_wa_id: str) -> list[dict]:
    """The tappable menu that rides beside every order summary.

    ⚠️ THIS REPLACES A DINER TURN, WHICH IS THE WHOLE REASON IT EXISTS. The
    "Add more" button it supersedes did nothing but ask for the menu, and on a
    tenant with `menu_flow_id` set it did that by opening the paged quantity
    FLOW — so adding one naan cost a tap, a round trip, a form, and a submit.

    Ranked by what people actually order, filled out in menu order. Returns
    `[]` rather than an empty list message when there is nothing to offer.
    """
    from app.orders.popularity import most_ordered

    basis, ranked = await most_ordered(db, restaurant, limit=payloads.MAX_LIST_ROWS)
    chosen = list(ranked)
    seen = {item.id for item in chosen}
    if len(chosen) < payloads.MAX_LIST_ROWS:
        rest = (
            (
                await db.execute(
                    select(MenuItem)
                    .where(
                        MenuItem.restaurant_id == restaurant.id,
                        MenuItem.available.is_(True),
                    )
                    .order_by(MenuItem.sort_order, MenuItem.id)
                    .limit(payloads.MAX_LIST_ROWS * 2)
                )
            )
            .scalars()
            .all()
        )
        for item in rest:
            if item.id not in seen:
                chosen.append(item)
                seen.add(item.id)
            if len(chosen) >= payloads.MAX_LIST_ROWS:
                break
        # Padding the ranking with menu order means the section can no longer
        # claim to be a ranking. Say what is true of the whole list, not of the
        # rows that happen to be first.
        if ranked and len(chosen) > len(ranked):
            basis = "none"

    listed = render.add_items_list(chosen, basis)
    return [listed] if listed is not None else []


async def addition_summary(db, restaurant, diner_wa_id: str) -> list[dict]:
    """The order, then the menu — two messages, no turn between them.

    ⚠️ **A THIN WRAPPER SINCE §170, AND THAT IS THE POINT.** It built the pair
    by hand, which made it a SECOND way the cart is shown — and
    `CartNavigation.summary` claims in its own docstring to be the only one. The
    two drifted the moment the summary's buttons started depending on a column
    only one of them read: this one would have asked "delivery or collection?"
    again, one message after the diner answered.
    """
    return await CartNavigation(db).summary(restaurant.id, diner_wa_id)


#: How long a quoted delivery fee is held while the diner decides. Couriers
#: quote against live supply, so a price accepted an hour later is a different
#: price; past this the confirmation is discarded and the journey re-quoted
#: rather than billed at a stale number.
_QUOTE_HOLD = timedelta(minutes=15)


@dataclass(frozen=True, slots=True)
class _Priced:
    """What quoting concluded: a fee to use, or a question to ask.

    Both empty is the ordinary answer — no courier could price it, so the flat
    fee stands and nothing about the checkout changes.
    """

    fee_paise: int | None = None
    ask: list[dict] | None = None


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
        """The order, and the menu beside it. THE ONLY WAY THE CART IS SHOWN.

        Four call sites used to build this pair by hand and only one of them
        would have grown the menu list, so the diner's options depended on how
        they arrived at their own cart. Going through one method is what makes
        "whenever the order is shown" true rather than aspirational.
        """
        lines, totals = await self._view(restaurant_id, diner_wa_id)
        restaurant = await self._db.get(Restaurant, restaurant_id)
        # Read BEFORE the summary is built: the offer decides the buttons, and
        # a kitchen we could not load offers no choice rather than guessing.
        #
        # `chosen` is the diner's half of the same question — whether they have
        # already answered it, at the greeting or on an earlier cart message.
        # Without it this message re-asks the diner who just answered.
        cart = await self._carts.get_cart(restaurant_id, diner_wa_id)
        # Who to name against each line, on a shared table. ⚠️ **ONE QUERY AND
        # ONLY WHEN THE CART IS SHARED** — every delivery cart in the product
        # renders through here, and none of them should pay for a lookup about
        # a table they are not at.
        orderers = None
        if cart is not None and cart.table_sitting_id is not None:
            orderers = await sittings.labels(self._db, cart.table_sitting_id)
        summary = render.cart_summary(
            lines,
            totals,
            modes=restaurant.fulfilment_modes if restaurant is not None else None,
            chosen=cart is not None and cart.fulfilment_chosen,
            orderers=orderers,
        )
        if restaurant is None:
            return [summary]
        return [summary, *await add_items(self._db, restaurant, diner_wa_id)]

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

        if action == render.TAKEAWAY:
            return await self._collect(restaurant, diner_wa_id)

        if action == render.MODE and args:
            return await self._choose_mode(restaurant, diner_wa_id, args[0])

        if action == render.CLEAR:
            return await self.clear(restaurant, diner_wa_id)

        if action == render.UNDO and line_id:
            return await self._undo(restaurant, diner_wa_id, line_id)

        return None

    async def clear(self, restaurant: Restaurant, diner_wa_id: str) -> list[dict]:
        """Empty the cart in one action, and offer the way back in one more.

        ⚠️ NO CONFIRMATION, ON PURPOSE. `app/cart/pipeline.py:_clear` demands a
        yes and states the reason plainly — "the one operation with no cheap
        undo". That is a fact about the undo, not about clearing, so this path
        supplies the undo and drops the question. The arithmetic is what
        settles it: asking costs a turn to EVERY diner who meant it, to save a
        turn for the few who did not; undoing costs a turn only to the ones who
        were wrong. There is no reading of the traffic where asking wins.
        """
        cart = await self._carts.abandon_cart(restaurant.id, diner_wa_id)
        if cart is None or not cart.items:
            # Nothing was in it. "Cleared 0 items" with an Undo button is a
            # message about our internals, not about their order.
            return await self.summary(restaurant.id, diner_wa_id)
        return [
            render.cart_cleared(len(cart.items), cart.id),
            *await add_items(self._db, restaurant, diner_wa_id),
        ]

    async def _undo(
        self, restaurant: Restaurant, diner_wa_id: str, cart_id: int
    ) -> list[dict]:
        restored = await self._carts.restore_cart(
            restaurant.id, diner_wa_id, cart_id
        )
        if restored is None:
            return [
                render.nothing_to_undo(),
                *await add_items(self._db, restaurant, diner_wa_id),
            ]
        return await self.summary(restaurant.id, diner_wa_id)

    # ----------------------------------------------------------------- steps
    async def _show_line(
        self, restaurant_id: int, diner_wa_id: str, line_id: int
    ) -> list[dict]:
        lines, totals = await self._view(restaurant_id, diner_wa_id)
        found = next((l for l in lines if l.cart_item_id == line_id), None)
        if found is None:
            # Removed, or never theirs. Falling back to the summary is the
            # honest answer — it shows what the cart actually holds now.
            return await self.summary(restaurant_id, diner_wa_id)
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
                return await self.summary(restaurant.id, diner_wa_id)

            await self._carts.update_item_quantity(
                restaurant.id,
                diner_wa_id,
                line_id,
                found.quantity + (1 if action == render.INC else -1),
            )
        except CartError as exc:
            log.info("cart tap refused: %s", exc)
            return await self.summary(restaurant.id, diner_wa_id)

        # Re-show the SAME controls so + can be pressed repeatedly without
        # navigating back each time.
        return await self._show_line(restaurant.id, diner_wa_id, line_id)

    # ------------------------------------------------- refusals, said once
    #
    # Both of these are reachable twice: once from the cheap pre-check in
    # `_checkout`, and once from `OrderService` raising during `place`. Two
    # copies of a sentence is two sentences that drift.

    @staticmethod
    def _empty_cart() -> dict:
        return payloads.text("", "Your cart is empty.")

    @staticmethod
    def _below_minimum(short_paise: int) -> dict:
        return payloads.text(
            "",
            f"You're {rupees(short_paise)} short of the minimum order — "
            "add a little more and I'll send it through.",
        )

    async def _choose_mode(
        self, restaurant: Restaurant, diner_wa_id: str, value: str
    ) -> list[dict]:
        """Record how the food is handed over. PLACES NOTHING.

        Reached from the greeting's two buttons and from the switch on the cart,
        and it does the same thing either way: write the answer to the cart,
        then show whatever the diner is in the middle of. An empty cart means
        they are still choosing dishes, so the menu follows the confirmation; a
        cart with lines in it means they came from the cart, so the cart comes
        back — repriced, because the delivery line has just changed.

        ⚠️ **THE ANSWER GOES ON THE CART, WHICH IS WHY THIS CREATES ONE.**
        `calculate_totals` reads the mode off the cart and every screen the
        diner sees is rendered from that, so an answer parked anywhere else is
        an answer six surfaces would each have to remember to look up. An empty
        active cart is an ordinary object here — `summary` renders one, `clear`
        makes one, and `idle.py` closes one without a word to the diner.
        """
        mode = _mode(value)
        if mode is None or not _offers(restaurant.fulfilment_modes, mode):
            # A reply id is diner-supplied by the time it returns through the
            # webhook, and a button this kitchen never offered is not an error
            # to report — it is a tap to ignore. Show the cart, which is true
            # whatever was tapped.
            log.info(
                "ignored fulfilment mode %r for restaurant %s",
                value, restaurant.id,
            )
            return await self.summary(restaurant.id, diner_wa_id)

        cart = await self._carts.get_cart(
            restaurant.id, diner_wa_id, create=True
        )
        assert cart is not None  # create=True either returns or raises
        cart.fulfilment_mode = mode
        cart.fulfilment_chosen = True
        await self._db.commit()

        if cart.items:
            return await self.summary(restaurant.id, diner_wa_id)

        takeaway = mode is FulfilmentMode.takeaway
        return [
            render.mode_confirmed(restaurant, takeaway),
            *await order_from(self._db, restaurant, diner_wa_id),
        ]

    async def _collect(self, restaurant: Restaurant, diner_wa_id: str) -> list[dict]:
        """Place it for collection. No address, so nothing to ask.

        ⚠️ **THE MODE IS WRITTEN BEFORE `place` IS CALLED, NOT PASSED TO IT.**
        `calculate_totals` reads it off the cart, and `place` calls that to
        price the order — so a mode handed to `place` as an argument would
        arrive one step after the bill had already been worked out with the old
        one. The cart is the single place this answer lives.

        ⚠️ AND IT SKIPS `ADDRESS_STAGE` ENTIRELY. That stage exists so a typed
        line like "Flat 402, Sai Residency" is read as an address rather than
        reaching the classifier; a diner who has just said they are collecting
        is not about to type one, and leaving the stage set would swallow their
        next ordinary message.
        """
        lines, totals = await self._view(restaurant.id, diner_wa_id)
        if not lines:
            return [self._empty_cart()]
        if not totals.meets_minimum:
            return [self._below_minimum(totals.minimum_paise - totals.subtotal_paise)]

        cart = await CartService(self._db).get_cart(restaurant.id, diner_wa_id)
        if cart is not None:
            cart.fulfilment_mode = FulfilmentMode.takeaway
            # Tapping this IS the answer — but only where a question was asked.
            # See `_answered` for why that distinction is not pedantry.
            cart.fulfilment_chosen = _answered(restaurant)
            await self._db.commit()

        # `place` has been addressless-safe since it was written — every
        # address-dependent step inside it is already guarded, and two of the
        # three placement paths never had one.
        return await self.place(restaurant, diner_wa_id, None)

    async def _checkout(self, restaurant: Restaurant, diner_wa_id: str) -> list[dict]:
        """Ask where it goes. Placing happens in `place`, once we know.

        THE ADDRESS IS ASKED FOR HERE AND NOWHERE EARLIER, because everything
        before this point is a diner browsing. Asking a stranger for their home
        address to look at a menu is how you lose them.

        The cart is re-checked first, cheaply, so that a diner whose cart went
        empty in another window is told that instead of being asked where to
        send nothing. `cart_summary` only offers the checkout button above the
        minimum, so both branches are defensive rather than routine — but the
        flow submission path reaches this too, and it has no such gate.
        """
        lines, totals = await self._view(restaurant.id, diner_wa_id)
        if not lines:
            return [self._empty_cart()]
        if not totals.meets_minimum:
            return [self._below_minimum(totals.minimum_paise - totals.subtotal_paise)]

        # ⚠️ SET, NOT ASSUMED. A diner who tapped "I'll collect", changed their
        # mind and came back to "Deliver to me" still has `takeaway` on the
        # cart, and their bill would silently keep no delivery line. The cart
        # outlives the tap, so the tap has to say what it meant.
        cart = await CartService(self._db).get_cart(restaurant.id, diner_wa_id)
        answered = _answered(restaurant)
        if cart is not None and not (
            cart.fulfilment_mode is FulfilmentMode.delivery
            and cart.fulfilment_chosen is answered
        ):
            cart.fulfilment_mode = FulfilmentMode.delivery
            cart.fulfilment_chosen = answered
            await self._db.commit()

        saved = await AddressBook(self._db).saved(restaurant.id, diner_wa_id)

        # The stage is what lets a TYPED address be understood as an address.
        # Without it "Flat 402, Sai Residency" reaches the classifier, which has
        # no intent for it and will answer it as though it were a question about
        # the menu.
        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = ADDRESS_STAGE
        await self._db.commit()

        return [render.ask_for_address(saved)]

    async def place(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        address,
        *,
        delivery_paise_override: int | None = None,
    ) -> list[dict]:
        """Send the order to the kitchen, with the address it is going to.

        Separate from `_checkout` because they are separate moments now: one
        asks a question, this one acts on the answer. Every exit clears the
        address stage — a diner left waiting to be interpreted as an address
        after their order was refused would have their next message swallowed.

        THE ONLY PLACE A DELIVERY IS QUOTED, and the reason all four address
        controls converge here rather than each doing their own checkout: the
        flow submission, the saved-address tap, the typed address and the
        Google-resolved pick all get the same price for the same journey.

        `delivery_paise_override` means "already quoted, already confirmed" and
        is set on exactly one path — a diner tapping through
        `render.confirm_higher_delivery`. It suppresses the re-quote, because
        asking a courier a second time would produce a second number and bill
        something other than what was just agreed to.
        """
        from app.orders.service import (
            BelowMinimum,
            EmptyCart,
            NotAdmissible,
            OrderError,
            OrderService,
        )

        # CAN WE ACTUALLY GET THERE? Checked here because this is the single
        # choke point every order passes through — flow submission, saved-address
        # tap, typed address, Google-resolved pick — so one check covers all four
        # and none of them can be added later without it.
        #
        # Before the order exists, not after. `RejectionReason.cannot_deliver`
        # has existed since long before an address did, describing a kitchen
        # discovering this an hour into a delivery window.
        if address is not None:
            distance = too_far(restaurant, address)
            if distance is not None:
                return await self._done(
                    restaurant.id,
                    diner_wa_id,
                    [render.too_far_to_deliver(restaurant, distance)],
                )

        # WHAT WILL THIS ACTUALLY COST TO DELIVER? Asked here, once, after the
        # radius check and before anything is written.
        if delivery_paise_override is None and address is not None:
            outcome = await self._price_delivery(restaurant, diner_wa_id, address)
            if outcome.ask is not None:
                # Higher than the cart showed. The cart is intact, nothing is
                # ordered, and the address stage stays set so "somewhere else"
                # can be typed as well as tapped.
                return outcome.ask
            delivery_paise_override = outcome.fee_paise

        try:
            order = await OrderService(self._db).place_order(
                restaurant.id,
                diner_wa_id,
                address=address,
                delivery_paise_override=delivery_paise_override,
            )
        except EmptyCart:
            return await self._done(restaurant.id, diner_wa_id, [self._empty_cart()])
        except BelowMinimum as exc:
            return await self._done(
                restaurant.id,
                diner_wa_id,
                [self._below_minimum(getattr(exc, "short_paise", 0))],
            )
        except NotAdmissible as exc:
            # Relayed verbatim: the specific reason is the value of a refusal.
            return await self._done(
                restaurant.id, diner_wa_id, [payloads.text("", str(exc))]
            )
        except OrderError:
            log.exception("tap checkout failed")
            return await self._done(
                restaurant.id,
                diner_wa_id,
                [
                    payloads.text(
                        "",
                        "Something went wrong sending that to the kitchen — "
                        "nothing has been ordered. Please try again.",
                    )
                ],
            )

        if address is not None:
            await AddressBook(self._db).touch(address)

        # ⚠️ **AN UNPAID ORDER IS NOT WITH THE KITCHEN, AND MUST NOT SAY IT
        # IS.** Where diner payments are on, `place_order` produces a
        # `pending_payment` order that no console can see. Telling somebody it
        # is being cooked and then never cooking it is the worst message this
        # system could send, so the payment ask replaces the confirmation
        # rather than following it.
        #
        # ⚠️ AND THIS IS THE ONE PLACE IT IS DONE, because every checkout
        # surface — the static flow, v2, v3, fast checkout and the chat prompt
        # — converges here. A payment link wired into one of them would leave
        # the others placing orders nobody can pay for.
        from app.models.order import OrderStatus

        if order.status is OrderStatus.pending_payment:
            return await self._done(
                restaurant.id, diner_wa_id,
                await self._ask_for_payment(restaurant, order, address),
            )

        # ⚠️ **A TABLE'S ROUND IS CONFIRMED DIFFERENTLY, AND THE BRANCH IS HERE
        # BECAUSE THIS IS THE ONE CHOKE POINT (README §209).** The sentence
        # below names a total as though it were the bill and promises a cooking
        # update to somebody who can see the kitchen from their chair — both
        # wrong for a visit that is billed once, at the end.
        if order.fulfilment_mode is FulfilmentMode.dine_in:
            return await self._done(
                restaurant.id,
                diner_wa_id,
                [await self._round_placed(restaurant, order)],
            )

        return await self._done(
            restaurant.id,
            diner_wa_id,
            [
                payloads.text(
                    "",
                    f"Order *{order.code}* is with the kitchen — "
                    f"{rupees(order.total_paise)}, going to {address.line}. "
                    "I'll let you know as soon as they start cooking."
                    if address is not None
                    else f"Order *{order.code}* is with the kitchen — "
                    f"{rupees(order.total_paise)}. I'll let you know as soon "
                    "as they start cooking.",
                )
            ],
        )

    async def _round_placed(self, restaurant: Restaurant, order) -> dict:
        """The confirmation a table gets, with the button that reopens the menu.

        ⚠️ **THE RUNNING TOTAL IS ONLY CLAIMED WHEN THERE IS ONE.**
        `sittings.tab` excludes `pending_payment`, so with `dine_in_running_tab`
        off — which is production today — every round is born unpaid-and-invisible
        and the derived tab is zero. A confirmation reading "₹0 so far" after
        somebody ordered ₹462 of food is worse than one that says nothing, so the
        number is passed as None and `render.round_placed` drops the line.
        Branched on the same flag `place_order` reads, for the same reason.
        """
        from app.core.config import settings
        from app.dine_in import sittings

        label = "Your table"
        tab_paise: int | None = None
        if order.table_sitting_id is not None:
            sitting = await self._db.get(TableSitting, order.table_sitting_id)
            if sitting is not None and sitting.table is not None:
                label = sitting.table.label
            # §230: per restaurant. Loaded rather than assumed — the order
            # names its kitchen, and whether that kitchen runs a tab decides
            # whether a running total is the truth to show.
            kitchen = await self._db.get(Restaurant, order.restaurant_id)
            if kitchen is not None and kitchen.dine_in_running_tab:
                tab_paise, _ = await sittings.tab(
                    self._db, order.table_sitting_id
                )
        return render.round_placed(
            order.code,
            int(order.total_paise),
            table_label=label,
            tab_paise=tab_paise,
        )

    async def _ask_for_payment(self, restaurant, order, address) -> list[dict]:
        """The link that takes the money. Cashfree, opened from the chat.

        ⚠️ **NOT AN IN-CHAT PAYMENT, AND THAT IS META'S CONSTRAINT RATHER THAN
        A CHOICE.** WhatsApp's native `order_details` payments in India support
        BillDesk, Razorpay, PayU and Zaakpay — Cashfree is not on that list. So
        the diner taps into the in-app browser and comes back; the webhook is
        what moves the order, not their return.

        ⚠️ AND A FAILURE HERE LEAVES A PLACED, UNPAID ORDER. That is recoverable
        — the diner can be sent the link again, and the expiry sweep will
        release it if they never pay — whereas raising would lose an order that
        is already committed with its cart closed behind it.
        """
        from app.orders import payments

        try:
            checkout = await payments.checkout(self._db, order, restaurant)
        except Exception:  # noqa: BLE001 — the order exists; say so honestly
            log.exception("could not start payment for order %s", order.code)
            return [payloads.text(
                "",
                f"Order *{order.code}* is saved, but I couldn't open the "
                f"payment page just now. Say *pay* and I'll try again — "
                f"nothing has been charged.",
            )]

        where = f", going to {address.line}" if address is not None else ""
        return [payloads.text(
            "",
            f"Order *{order.code}* — {rupees(order.total_paise)}{where}.\n\n"
            f"Pay here to send it to the kitchen:\n{checkout['link']}\n\n"
            f"_The kitchen sees your order once the payment is through._",
        )]

    async def _price_delivery(
        self, restaurant: Restaurant, diner_wa_id: str, address
    ) -> "_Priced":
        """Quote this journey and decide whether it needs a word with the diner.

        THREE OUTCOMES, AND ONLY ONE INTERRUPTS ANYBODY:

            no quote            flat fee, place. The diner is never re-asked.
            quoted <= shown     use the quote, place. Silently, and cheaper.
            quoted >  shown     one confirmation, then place.

        ⚠️ THE ASYMMETRY IS THE RULE. A diner is never billed more than the
        number they last saw without saying yes to it; being billed LESS needs
        no permission and interrupting them for it would be worse service.

        It does mean that when quotes come in below `delivery_fee_paise`, the
        flat fee the cart showed was never real — but that is a pricing
        decision surfacing, not a routing one, and hiding it by charging the
        higher of the two would be the actually dishonest option.

        ⚠️ EVERY RESTAURANT TAKES THE FIRST BRANCH TODAY, AND IT IS NO LONGER A
        NO-OP. Since README §146 a self-delivering kitchen has a fee to work out
        as well — `rate × distance` rather than a quote — so it delegates to
        `_price_own_rider`, which reaches the same three outcomes through
        arithmetic. Everything below it is the courier path, kept whole and
        currently unreachable (§145).
        """
        if restaurant.self_delivery:
            # THE ROUTER IS OFF FOR THIS RESTAURANT. Their own rider carries it,
            # so there is no courier to ask — but since README §146 that does
            # not mean there is nothing to price. The kitchen charges by the
            # kilometre, and this address is the first moment the kilometres
            # exist, so the fee is worked out here and shown before it is
            # charged.
            return await self._price_own_rider(restaurant, diner_wa_id, address)

        if restaurant.flat_delivery_fee:
            # ⚠️ THE DINER PAYS THE MENU'S FEE AND THE RESTAURANT ABSORBS THE
            # REST, so there is nothing to quote for and nothing to ask about.
            # Skipping the call is not just an optimisation: quoting here would
            # produce a number that changes nothing and interrupts somebody.
            #
            # The courier is still chosen by price at BOOKING time — routing is
            # unaffected, and the cheaper courier now saves the restaurant
            # rather than the diner, which is the whole point of the subsidy.
            return _Priced()

        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant.id)
        if totals.item_count == 0 or not totals.meets_minimum:
            # `place_order` is about to refuse this anyway. Spending a billable
            # courier call to price an order that will not exist is the kind of
            # waste nobody would ever see in a log.
            return _Priced()

        quote = await quote_at_checkout(
            self._db,
            restaurant,
            diner_wa_id,
            address,
            order_value_paise=totals.total_paise,
        )
        if quote is None:
            # No courier, no coverage, every quote past the deadline, or the
            # whole subsystem unconfigured — which is today. Flat fee, and the
            # order goes through: `app/chat/places.py`'s rule for Google,
            # applied to something a diner is waiting on.
            return _Priced()

        if quote.fee_paise <= totals.delivery_paise:
            return _Priced(fee_paise=quote.fee_paise)

        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.pending_quote = {
            "fee_paise": quote.fee_paise,
            "shown_paise": totals.delivery_paise,
            "provider": quote.provider,
            "minutes": quote.minutes,
            "expires_at": (
                datetime.now(UTC) + _QUOTE_HOLD
            ).isoformat(),
            # The id when there is one, the fields when there is not. A diner
            # who unticked "save this address" has no row to point at, and an
            # id alone would lose their address between the question and the
            # answer.
            "address_id": address.id,
            "address": None if address.id else address_json(address),
        }
        # Left in place, not cleared: "somewhere else" should work typed as
        # well as tapped, and a free-text reply is only read as an address
        # while this stage is set.
        session.stage = ADDRESS_STAGE
        await self._db.commit()

        # ⚠️ RECOMPUTED, NOT ARITHMETIC AT THE RENDER LAYER.
        # `calculate_totals` is "the only place these numbers are produced", and
        # a total assembled anywhere else is a second definition of the bill.
        repriced = await self._carts.calculate_totals(
            cart, restaurant.id, delivery_paise_override=quote.fee_paise
        )
        return _Priced(
            ask=[
                render.confirm_higher_delivery(
                    totals.delivery_paise, quote.fee_paise, quote.minutes,
                    total_paise=repriced.total_paise,
                )
            ]
        )

    async def _price_own_rider(
        self, restaurant: Restaurant, diner_wa_id: str, address
    ) -> "_Priced":
        """The kitchen's own per-kilometre fee for this address (README §146).

        ⚠️ IT ASKS, AND THE ASK IS THE POINT. A diner reaching here has seen
        "₹10/km" on their cart and no rupee figure at all — there was none to
        see — so placing the order straight away would bill them a number they
        first meet in the confirmation message. The rule this codebase states
        for couriers ("a diner is never billed more than the number they last
        saw without saying yes to it") applies at its strongest when the number
        they last saw was nothing.

        ⚠️ ONCE, NOT EVERY TIME. `place` passes `delivery_paise_override` when
        the fee has ALREADY been put in front of this diner — the checkout Flow
        prices its own CONFIRM screen, and so does fast checkout — and that
        suppresses this call entirely. The extra tap exists only on the paths
        that have no screen of their own: a saved-address tap, a typed address,
        a Google-resolved pick.

        ⚠️ NOTHING IS HELD OR PINNED, unlike a courier quote. `rate × distance`
        is the same answer in an hour, so `place` re-deriving it after the tap
        cannot disagree with what was agreed to. The 15-minute expiry on the
        stored confirmation stays anyway: it is the session's own hygiene, and
        an expired one simply asks again with the identical number.
        """
        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant.id)
        if totals.item_count == 0 or not totals.meets_minimum:
            # `place_order` is about to refuse this anyway; asking somebody to
            # confirm a delivery charge for an order that will not exist is a
            # question with no answer that helps them.
            return _Priced()

        priced = await self._carts.calculate_totals(
            cart, restaurant.id, address=address
        )
        fee = priced.delivery_paise
        # ⚠️ `<=`, SO A FREE OR UNPRICEABLE DELIVERY NEVER INTERRUPTS. A kitchen
        # with no rate set, an address with no coordinates, or a door inside the
        # rounding of zero kilometres all land here — nothing is being charged
        # that was not already shown, so there is nothing to confirm.
        if fee <= totals.delivery_paise:
            return _Priced(fee_paise=fee)

        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.pending_quote = {
            "fee_paise": fee,
            "shown_paise": totals.delivery_paise,
            "provider": "own_rider",
            "minutes": 0,
            "expires_at": (datetime.now(UTC) + _QUOTE_HOLD).isoformat(),
            # Same shape `_price_delivery` writes, for the same reason: the id
            # when there is one, the fields when there is not, so a diner who
            # unticked "save this address" does not lose it between the question
            # and the answer.
            "address_id": address.id,
            "address": None if address.id else address_json(address),
        }
        # Left in place: "somewhere else" should work typed as well as tapped.
        session.stage = ADDRESS_STAGE
        await self._db.commit()

        return _Priced(
            ask=[
                render.confirm_distance_fee(
                    fee,
                    priced.delivery_km or 0,
                    priced.delivery_per_km_paise or 0,
                    total_paise=priced.total_paise,
                )
            ]
        )

    async def _done(
        self, restaurant_id: int, diner_wa_id: str, replies: list[dict]
    ) -> list[dict]:
        """Leave the address stage, whatever happened, and answer."""
        session = await _session(self._db, restaurant_id, diner_wa_id)
        if session.stage == ADDRESS_STAGE:
            session.stage = "new"
            await self._db.commit()
        return replies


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
    "edit cart", "edit my cart", "update cart", "update my cart",
    "change cart", "change my cart", "modify cart", "modify my cart",
    "edit the cart", "update the cart", "modify the cart",
    "cart dikhao", "mera cart dikhao", "cart chupinchu",
})

# ⚠️ TWO INTENTS, AND THEY WERE ONE SET. Every phrase here routed to
# `_send_address(new_address=True)`, which sets `saved = []` — so "my address",
# the one thing a diner says when they want to REUSE what they gave you last
# time, was the phrase that hid their address book and made them type it again.
#
# "Show me" and "give me a new one" are opposite requests and now answer
# differently. Both still reach the address surface; only the second suppresses
# what is saved.
_ADDRESS_SHOW = frozenset({
    "address", "my address", "delivery address", "my delivery address",
    "saved address", "saved addresses", "my addresses",
})
_ADDRESS_NEW = frozenset({
    "add address", "add my address", "add delivery address",
    "add a delivery address", "add a new address", "new address",
    "change address", "change my address", "edit address", "update address",
    "update my address", "change delivery address",
    "change my delivery address", "add my delivery address",
})
_ADDRESS_VIEW = _ADDRESS_SHOW | _ADDRESS_NEW
_CHECKOUT_VIEW = frozenset({
    "checkout", "check out", "proceed to checkout", "place order",
    "place my order", "confirm order", "confirm my order",
})
_TRACKING_VIEW = frozenset({
    "track order", "track my order", "order status", "my order status",
    "where is my order", "wheres my order", "where is my food",
    "where is my rider", "where is the rider", "track delivery",
    "track my delivery", "mera order kahan hai", "order status enti",
})

_STRIP = str.maketrans("", "", "?!.,'’\"")


#: What a diner types to erase everything the graph holds about them.
#:
#: ⚠️ PROMISED IN THE CONSENT TEXT, SO IT HAS TO WORK. `consent.py` tells them
#: "Reply FORGET ME any time to erase it", and a product that says that and then
#: routes the words to an intent classifier has made a data-protection promise
#: it does not keep.
#:
#: Matched loosely on purpose — spacing, case and a trailing full stop are how
#: people actually type it, and a command that only fires on an exact string is
#: one that fails for the person who most wants it to work.
_FORGET = frozenset({"forget me", "forgetme", "forget my data", "delete my data"})


def looks_like_forget_me(text: str | None) -> bool:
    return " ".join((text or "").lower().split()).strip(".!") in _FORGET


#: What a diner types to stop receiving promotions.
#:
#: ⚠️ DISTINCT FROM `_FORGET`, AND THE TWO MUST NEVER BE MERGED. FORGET ME
#: erases what we learned about somebody; STOP ends promotional messaging and
#: DELIBERATELY LEAVES A RECORD — `app/models/marketing_consent.py` explains
#: that a suppression list which can be erased is not a suppression list. One
#: of these is a data-protection erasure and the other is a promise to stay
#: quiet, and a diner who typed the wrong one should still get what they meant.
#:
#: ⚠️ AND "STOP" MUST WORK AS A BARE WORD, because that is what the footer of
#: every marketing template tells them to send. Matched whole, so "stop adding
#: naans" still reaches the cart pipeline where a model can read it.
_OPT_OUT = frozenset({
    "stop", "stop promotions", "stop promos", "stop messages",
    "stop marketing", "stop sending", "stop texting me",
    "unsubscribe", "unsub", "opt out", "optout", "opt me out",
    "no promotions", "no more promotions", "no more offers",
    "band karo", "message band karo", "promotions band karo",
    "aapandi", "aapeyandi",
})


def looks_like_opt_out(text: str | None) -> bool:
    """Is this a request to stop promotional messages?

    ⚠️ PROMISED IN EVERY MARKETING TEMPLATE'S FOOTER AND IN THE OPT-IN PROMPT,
    so it has to work — the same reasoning `looks_like_forget_me` carries. It is
    also what Meta assesses: a marketing programme whose opt-out does not fire
    is the kind of thing that costs a WABA, and the WABA is the product.
    """
    return " ".join((text or "").lower().split()).strip(".!") in _OPT_OUT


#: Typed ways of saying "throw the whole thing away and let me start again".
#:
#: ⚠️ NO "CANCEL MY ORDER" IN HERE, AND THAT IS DELIBERATE. `app/cart/intents
#: .py` states the rule: cancelling an ORDER and emptying a CART are different
#: acts, and conflating them "would let 'cancel my order' silently discard a
#: cart while the real order stood". `app/orders/lifecycle.py` owns the first
#: one. Every phrase below names the cart, the basket, or starting over — none
#: of them names an order that has already been placed.
#:
#: Whole-phrase, like `_CART_VIEW`: "remove all the naans" is a line edit and
#: must reach the pipeline, where a model can read the quantity.
_CART_CLEAR = frozenset({
    "clear cart", "clear my cart", "clear the cart",
    "empty cart", "empty my cart", "empty the cart",
    "reset cart", "reset my cart", "reset the cart",
    "clear basket", "clear my basket", "empty basket", "empty my basket",
    "remove everything", "remove it all", "delete everything",
    "clear everything", "clear it all",
    "start over", "start again", "start fresh", "start from scratch",
    "cart clear karo", "cart khali karo", "sab hata do", "sab nikal do",
    "cart clear cheyi", "anni teesey",
})


def looks_like_clear_request(text: str | None) -> bool:
    """Is this a request to empty the WHOLE cart?

    Conservative like its neighbours: anything unrecognised falls through to
    the pipeline, which still asks for a confirmation. A missed phrasing costs
    a turn; a false positive costs somebody's dinner.
    """
    if not text:
        return False
    return _navigation_text(text) in _CART_CLEAR


def looks_like_cart_view(text: str | None) -> bool:
    """Is this purely a request to SEE the cart?

    Conservative by construction: an unrecognised phrasing falls through to the
    router and gets the old prose answer, which is a worse reply but never a
    wrong action.
    """
    if not text:
        return False
    return _navigation_text(text) in _CART_VIEW


def _navigation_text(text: str | None) -> str:
    normalised = " ".join((text or "").lower().translate(_STRIP).split())
    normalised = re.sub(
        r"^(?:(?:can|could|would) (?:you|i) |i (?:want|need|would like) to |please |pls )+",
        "", normalised,
    )
    return re.sub(r" (?:please|pls)$", "", normalised)


def looks_like_address_view(text: str | None) -> bool:
    return _navigation_text(text) in _ADDRESS_VIEW


def wants_new_address(text: str | None) -> bool:
    """Whether they asked for a NEW address rather than to see the saved ones.

    Only this suppresses the address book. See `_ADDRESS_SHOW` above.
    """
    return _navigation_text(text) in _ADDRESS_NEW


def looks_like_checkout(text: str | None) -> bool:
    return _navigation_text(text) in _CHECKOUT_VIEW


def looks_like_tracking(text: str | None) -> bool:
    normalised = _navigation_text(text)
    return normalised in _TRACKING_VIEW or bool(re.fullmatch(
        r"(?:track(?: order)? |order status |status of (?:order )?)nd[a-z0-9]{4,14}",
        normalised,
    ))


# ----------------------------------------------------------- the cart as a Flow
#
# One screen, every quantity, one submit. Replaces the summary → Edit → line →
# stepper path for carts that fit, and falls back to it for ones that do not.

import secrets as _secrets  # noqa: E402

from app.chat import customize as customizemod  # noqa: E402
from app.chat import flow as flowmod  # noqa: E402
from app.models.messaging import DinerSession  # noqa: E402

# `DinerSession.stage` holds the flow token and the slot map between send and
# submit. The column is free-form by design, and this is exactly the kind of
# short-lived conversational state it was built for — a separate table for one
# in-flight form would be a table that has to be cleaned up.
# ⚠️ `pending_flow` IS A NAMESPACE NOW, NOT A SINGLE VALUE.
#
# It held one form at a time, and four different things wrote it: the cart
# Flow's token, the customize Flow's token, the button-picker's answers, and
# Google's address candidates. Each stamped over whatever was there, with no
# check and no log — so a diner who typed an address, got "which one is
# yours?", then tapped a dish with options lost the candidate list, and came
# back to `_picked`'s "no pending" branch to retype the whole address.
# `app/api/webhooks.py` already routed the ORDER TRACKER around this slot for
# exactly that reason; nothing else was protected.
#
# One key per kind. Writing one no longer destroys another, and the key IS the
# kind — the `"kind"` field that used to disambiguate is redundant.
CART_SLOT = "cart"
CUSTOMIZE_SLOT = "customize"
ADDRESS_SLOT = "address"
RETRY_SLOT = "address_retry"


def _slots(session) -> dict:
    """Every pending form, keyed by kind.

    ⚠️ READS THE PRE-NAMESPACE SHAPE TOO. A diner mid-form when this deploys
    holds `{"kind": …, "flow_token": …}` at the top level; without this their
    open Flow would submit into "unrecognised token" and dump them at the cart
    summary. Same courtesy `render.ADDR_RAW` is kept for.
    """
    raw = session.pending_flow or {}
    if not isinstance(raw, dict):
        return {}
    if "kind" in raw:
        legacy = CART_SLOT if raw.get("kind") == CART_KIND else CUSTOMIZE_SLOT
        return {legacy: raw}
    return dict(raw)


def _slot(session, name: str) -> dict:
    value = _slots(session).get(name)
    return value if isinstance(value, dict) else {}


def _put_slot(session, name: str, value: dict) -> None:
    session.pending_flow = {**_slots(session), name: value}


def _drop_slot(session, name: str) -> None:
    """Clear ONE form. The others are somebody else's and still open."""
    remaining = _slots(session)
    remaining.pop(name, None)
    session.pending_flow = remaining or None


def _mode(value: str) -> FulfilmentMode | None:
    """`"takeaway"` -> the enum. None for anything else.

    Never raises: the string arrives inside a reply id the diner's phone sent
    back, so an unrecognised one has to read as "not a mode" rather than as a
    500 — the same contract `render.order_cancel_code` holds.
    """
    if value == render.DELIVERY:
        return FulfilmentMode.delivery
    if value == render.TAKEAWAY_MODE:
        return FulfilmentMode.takeaway
    return None


def _offers(modes: FulfilmentModes, mode: FulfilmentMode) -> bool:
    """Whether this kitchen hands food over that way at all.

    ⚠️ CHECKED EVEN THOUGH WE MINTED THE BUTTON. A `mode:delivery` tap can
    arrive after the kitchen has switched to `takeaway_only` — from a message
    still sitting in the diner's chat, or from a retried delivery — and taking
    it would put "Place order" on a cart whose delivery nobody will do.
    """
    if modes is FulfilmentModes.both:
        return True
    if modes is FulfilmentModes.takeaway_only:
        return mode is FulfilmentMode.takeaway
    return mode is FulfilmentMode.delivery


def _answered(restaurant: Restaurant) -> bool:
    """Whether tapping a cart button counted as ANSWERING the mode question.

    ⚠️ **ONLY WHERE THERE WAS A QUESTION, AND THIS IS NOT PEDANTRY — IT DECIDES
    WHETHER A DINER IS EVER ASKED.** On a `delivery_only` kitchen the cart shows
    a single "Place order", which is a checkout and not an answer: nobody was
    offered a choice. Recording it as one set `fulfilment_chosen` on the cart,
    and the greeting reads that flag to decide whether to ask — so the day the
    kitchen turned collection on, every diner holding an open cart was silently
    excluded from the question for the life of that cart.

    Found the first time somebody switched a real restaurant to `both` and the
    buttons did not appear.

    ⚠️ THE MODE IS STILL WRITTEN EITHER WAY. That is what prices the bill, and
    it is true regardless of whether anybody was asked. Only the claim that a
    DINER chose it is gated.
    """
    return restaurant.fulfilment_modes.asks()


FLOW_STAGE = "cart_flow"


def _flow_skipped(flow: str, reason: str, restaurant_id: int) -> None:
    """Record that a flow was not sent, and why.

    ⚠️ ONE FUNCTION SO THE REASONS STAY A CLOSED SET. Four different `return
    None`s with four ad-hoc log lines is how "why is it not using flows"
    becomes unanswerable again in six months.
    """
    from app.core.observability import FLOW_SKIPS

    FLOW_SKIPS.labels(flow=flow, reason=reason).inc()
    log.info(
        "%s flow not sent for restaurant %s: %s", flow, restaurant_id, reason
    )


# The diner has been asked where to deliver and has not answered yet. Read by
# `app/api/webhooks.py` BEFORE the router, for the same reason menu taps are:
# "Flat 402, Sai Residency, Road No 5" is not a question about food, and the
# classifier has no intent that fits it. Without this stage the address reaches
# the pipeline and comes back as an apology about the menu.
ADDRESS_STAGE = "await_address"


def _expired(raw) -> bool:
    """Whether a held quote has aged out. Unparseable counts as expired.

    Fail toward re-quoting: the cost of asking a courier again is one call, and
    the cost of trusting a timestamp we cannot read is billing somebody a price
    that no longer exists.
    """
    if not raw:
        return True
    try:
        when = datetime.fromisoformat(str(raw))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when <= datetime.now(UTC)


async def _session(db: AsyncSession, restaurant_id: int, diner_wa_id: str):
    # Autoflush is disabled. Reuse an unflushed session created earlier in
    # this message rather than scheduling a second insert for the same diner.
    for pending in db.new:
        if isinstance(pending, DinerSession) and (
            pending.restaurant_id == restaurant_id and pending.diner_wa_id == diner_wa_id
        ):
            return pending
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


async def record_checkout_consent(
    db, restaurant: Restaurant, diner_wa_id: str, *, taste: bool, promos: bool
) -> None:
    """The two optional permissions a checkout screen collects. ONE PLACE.

    ⚠️ **EXTRACTED BECAUSE THERE ARE TWO CHECKOUT FLOWS AND ONLY ONE OF THEM
    EVER ASKED.** `app/chat/flow.py`'s static form collected taste and promos;
    `order_flow_v2`/`v3` — the forms diners ACTUALLY reach — shipped with
    neither, so `ConsentSource.checkout` became a source nothing could produce
    and no diner on the live flow was asked about either. Two implementations of
    one consent rule is how that happens a second time.

    ⚠️ NEVER RAISES INTO THE ORDER PATH. A consent write that failed must not
    cost somebody their dinner: the permission can be asked again on the next
    order, and the order cannot. Logged loudly, because silently losing consent
    writes looks exactly like nobody ever ticking the box.

    ⚠️ AND BOTH ARE WITHDRAWABLE BY UNTICKING, which is why this runs on EVERY
    checkout rather than only the first. A permission that could only ever be
    granted would not be consent.
    """
    from app.marketing import consent as _marketing
    from app.models.marketing_consent import ConsentSource
    from app.taste import consent as _taste

    try:
        if taste:
            await _taste.grant(db, diner_wa_id)
        else:
            await _taste.decline(db, diner_wa_id)
        await db.commit()
    except Exception:  # noqa: BLE001
        log.exception("could not record taste consent for %s", diner_wa_id)

    try:
        if promos:
            # ⚠️ `grant` REFUSES A DINER WHO HAS SAID STOP, globally and without
            # being asked to — see `marketing/consent.py`. A tick cannot undo an
            # opt-out, which is the one way this box could become a loophole.
            await _marketing.grant(
                db, restaurant.id, diner_wa_id, source=ConsentSource.checkout
            )
        else:
            existing = await _marketing.status(db, restaurant.id, diner_wa_id)
            if existing is not None and existing.may_be_marketed_to:
                await _marketing.decline(db, restaurant.id, diner_wa_id)
            elif existing is None:
                # ⚠️ AN UNTICKED BOX STILL COUNTS AS HAVING ASKED, which is what
                # stops the chat prompt nagging somebody who has already made up
                # their mind. Deliberately `mark_asked` and not `decline`: they
                # did not say no, they said nothing, and the difference matters
                # if they tick it next time.
                await _marketing.mark_asked(db, restaurant.id, diner_wa_id)
        await db.commit()
    except Exception:  # noqa: BLE001
        log.exception(
            "could not record marketing consent for %s at restaurant %s",
            diner_wa_id, restaurant.id,
        )


class CartFlow:
    """Sends the cart as a Flow, and applies what comes back."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)
        self._nav = CartNavigation(db)

    async def offer(
        self, account, restaurant: Restaurant, diner_wa_id: str,
        *, screen: str = flowmod.CART, new_address: bool = False,
    ):
        """The flow message, or None when a flow is not the right surface.

        Returning None rather than raising is deliberate: no flow configured, a
        cart too big for the slots, an empty cart — none of those are errors,
        they are reasons to use the button cart instead.

        ⚠️ BUT IT USED TO RETURN None IN SILENCE, AND THAT WAS THE REAL BUG.
        Every reason above is legitimate, and exactly one of them —
        `cart_flow_id` being null — is a provisioning failure that will never
        heal on its own. Falling back to buttons is the right BEHAVIOUR and was
        the wrong thing to do QUIETLY: the symptom is "the bot stopped using
        flows", and nothing anywhere said which of four causes it was. Each
        reason is now named in a log line and counted, so the question is
        answerable from a dashboard instead of from a debugger. See README §68.
        """
        if not getattr(account, "cart_flow_id", None):
            # ⚠️ THE ONE THAT IS A FAULT RATHER THAN A CHOICE. `activate()`
            # provisions this once, best-effort; if Meta refused that day the
            # id stays null forever, because a live account is never polled
            # again. `OnboardingReconciler` now repairs it — this line is how
            # you find out it needs repairing.
            _flow_skipped("cart", "not_provisioned", restaurant.id)
            return None
        # ⚠️ **§228: A DRAFT RENDERS FOR NOBODY, SO THE BUTTON CART IS BETTER.**
        # `ensure_order_flow` never publishes, so a newly onboarded restaurant's
        # static flow is a DRAFT — and sending one SUCCEEDS, which is the single
        # outcome this ladder cannot route around. An unrecorded status declines
        # nothing: every account predates the column.
        if known_draft(account, "cart_flow_id"):
            _flow_skipped("cart", "draft", restaurant.id)
            return None

        lines, totals = await self._nav._view(restaurant.id, diner_wa_id)  # noqa: SLF001
        if not flowmod.fits(lines):
            # Either an empty cart (nothing to show) or more lines than the
            # flow's fixed slots. Both are ordinary; counted so a tenant whose
            # diners routinely exceed `MAX_LINES` is visible rather than
            # inferred from complaints.
            _flow_skipped(
                "cart",
                "empty_cart" if not lines else "too_many_lines",
                restaurant.id,
            )
            return None

        # THE ADDRESSES TRAVEL WITH THE MESSAGE. There is no endpoint, so this
        # is the only moment the flow can learn where this diner has ordered
        # before — a saved address that is not in this payload does not exist as
        # far as the form is concerned.
        saved = await AddressBook(self._db).saved(restaurant.id, diner_wa_id)
        if new_address:
            saved = []
        # What they answered last time, so the box reflects their current
        # state rather than silently revoking. See `flow.py`'s `init-values`.
        from app.taste.consent import status as consent_status

        try:
            consented = (await consent_status(self._db, diner_wa_id))["shares"]
        except Exception:  # noqa: BLE001 — a checkout must not fail for this
            log.exception("could not read taste consent for %s", diner_wa_id)
            consented = False

        built = flowmod.screen_data(
            lines,
            totals,
            saved,
            taste_consented=bool(consented),
            restaurant_name=restaurant.name,
            # None for every delivery cart, which skips the lookup — see
            # `sittings.labels_at`.
            orderers=await sittings.labels_at(
                self._db, restaurant.id, diner_wa_id
            ),
        )
        if screen == flowmod.ADDRESS:
            # Opening ADDRESS skips CART's navigate action, so carry the actual
            # quantities instead of the placeholders used by the first screen.
            built["data"] = flowmod.address_screen_data(built["data"], lines)
        # Unguessable, and minted per send. It is the ONLY thing tying a
        # submitted form back to the cart it was rendered from, so a predictable
        # value would let one diner's submission be replayed against another's.
        token = _secrets.token_urlsafe(24)

        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = FLOW_STAGE
        # `kind` is what tells two flows apart on the way back in — one
        # `nfm_reply` handler now serves the cart flow and the customize
        # flow, and the submission itself carries no hint of which.
        _put_slot(session, CART_SLOT, {
            "flow_token": token,
            "slots": built["slots"],
        })
        await self._db.commit()

        return payloads.flow(
            "",
            flow_id=account.cart_flow_id,
            flow_token=token,
            cta="Delivery address" if screen == flowmod.ADDRESS else "Review & order",
            body=(
                f"*Your order* — {rupees(totals.total_paise)}\n\n"
                + (
                    "Where should we deliver?"
                    if screen == flowmod.ADDRESS else
                    "Tap below to set quantities, choose where to deliver, and "
                    "place your order."
                )
            ),
            # Checkout can enter ADDRESS directly with its carried data seeded.
            screen=screen,
            data=built["data"],
            # PUBLISHED, NOT DRAFT, and the difference is who receives it.
            #
            # A draft flow is delivered ONLY to a recipient whose WhatsApp
            # number belongs to a Meta account holding a role on the app. Every
            # other recipient gets an accepted API response, a message id, and
            # silence — which is exactly how 2026-08-29 was spent: the send was
            # 200, the WABA had delivered 137 of its last 137 messages, and
            # nothing appeared on the phone. Meta names the constraint from the
            # other side, refusing an unpublished flow sent without the flag:
            # "(#131009) Sending a flow in a draft state requires setting the
            # mode to 'draft'."
            #
            # The comment here previously claimed publishing was "blocked by
            # Meta integrity on this WABA". It was not. The business is
            # verified, the flow validated clean, and `POST /<FLOW_ID>/publish`
            # returned success on the first attempt.
            #
            # THE OPERATIONAL CONSEQUENCE. `ensure_order_flow` deliberately
            # creates flows as DRAFT and never publishes — publishing is a
            # decision, not a side effect. So a newly provisioned tenant has a
            # flow this cannot send until somebody publishes it, and the honest
            # failure is the one Meta gives: an error naming the draft state,
            # rather than a message that vanishes.
            draft=False,
        )


    async def submitted(
        self, restaurant: Restaurant, diner_wa_id: str, response: dict
    ) -> list[dict]:
        """A completed form. Apply the quantities, then place the order."""
        session = await _session(self._db, restaurant.id, diner_wa_id)
        stored = _slot(session, CART_SLOT)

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
        # being applied twice if WhatsApp redelivers it. ONLY the cart's slot:
        # a customize form or an address list open beside it is not ours to
        # throw away.
        session.stage = "new"
        _drop_slot(session, CART_SLOT)
        await self._db.commit()

        lines, _ = await self._nav._view(restaurant.id, diner_wa_id)  # noqa: SLF001
        if not lines:
            return [payloads.text("", "Your cart is empty now — nothing was ordered.")]

        # Submitting the form IS the confirmation; the diner tapped "Place
        # order" inside it. What happens next depends only on which of the two
        # address controls they used.
        #
        # TYPED TEXT WINS OVER THE SAVED SELECTION. Both controls are on screen
        # at once — there is no endpoint, so nothing can hide one when the other
        # is used — and the radio keeps its pre-selected value even after
        # somebody types over it. Preferring the selection would silently
        # deliver to last week's address.
        answer = flowmod.read_address(response)

        # ⚠️ CONSENT IS RECORDED BEFORE THE ORDER IS PLACED, AND ON EVERY
        # CHECKOUT. The diner just ticked or did not tick it on the screen they
        # submitted, so this IS their current answer — and an order that fails
        # for an address problem must not also lose the permission they gave.
        #
        # ⚠️ NOT ONLY ON THE FIRST ORDER. §26 asked once, after a first
        # completed order, and never again. Asking at checkout means a diner
        # who declined in March can accept in June by ticking a box they see
        # anyway — and, more importantly, one who accepted can withdraw by
        # unticking it. A permission that could only ever be granted would not
        # be consent.
        await record_checkout_consent(
            self._db, restaurant, diner_wa_id,
            taste=answer["taste"], promos=answer["promos"],
        )

        # ⚠️ SAME RULE, SECOND PERMISSION, AND IT IS WITHDRAWABLE THE SAME WAY.
        # Unticking the box is how a diner takes marketing consent back at the
        # next checkout, exactly as unticking `taste` withdraws sharing. A
        # permission that could only ever be granted would not be consent.
        #
        # ⚠️ `grant` REFUSES A DINER WHO HAS SAID STOP, globally and without
        # being asked to — see `marketing/consent.py`. So a tick cannot undo an
        # opt-out, which is the one way this box could have become a loophole.
        if answer["typed"]:
            if not looks_like_an_address(answer["typed"]):
                # Too short to be an address, and the form has already closed.
                # The chat prompt explains what a usable answer looks like.
                return await self._nav._checkout(restaurant, diner_wa_id)  # noqa: SLF001
            # THE SAME RESOLVER THE CHAT PATH USES, so an address typed into the
            # Flow gets Google's candidates and the radius check exactly as one
            # sent as a message does. The confirmation list arrives in the chat
            # because the form is closed by then.
            return await AddressNavigation(self._db).from_text(
                restaurant,
                diner_wa_id,
                answer["typed"],
                house=answer["house"] or None,
                landmark=answer["landmark"] or None,
                save=answer["save"],
            )

        if answer["saved_id"] is not None:
            # Scoped lookup: the id came from the diner's client, so it is a
            # claim until `AddressBook.get` confirms it is theirs.
            address = await AddressBook(self._db).get(
                restaurant.id, diner_wa_id, answer["saved_id"]
            )
            if address is not None:
                # Same guard as the `addr:use:` tap — a saved row with no
                # coordinates is verified before it can order.
                return await AddressNavigation(self._db).use_saved(
                    restaurant, diner_wa_id, address
                )

        # They set quantities but gave us nowhere to send it — the field was
        # empty, or the saved row they picked has since been deleted. Ask in the
        # chat. The cart is intact and nothing has been ordered.
        return await self._nav._checkout(restaurant, diner_wa_id)  # noqa: SLF001


class AddressNavigation:
    """The answer to "where should we deliver this?", tapped or typed.

    Sits beside `CartNavigation` rather than inside it because it is a different
    question — the cart is about what, this is about where — and because the
    typed half has to be reachable from the webhook's text path, which knows
    nothing about carts.
    """

    def __init__(self, db: AsyncSession, places=None) -> None:
        self._db = db
        self._book = AddressBook(db)
        self._cart = CartNavigation(db)
        self._resolver = AddressResolver(db, places)

    async def handle(
        self, restaurant: Restaurant, diner_wa_id: str, reply_id: str
    ) -> list[dict] | None:
        """An `addr:` tap. None when it is not ours."""
        action, args = render.parse(reply_id)
        if action != render.ADDR or not args:
            return None

        if args[0] == "confirm" and len(args) == 2:
            from app.chat.checkout import confirm
            return await confirm(self._db, restaurant, diner_wa_id, args[1])

        if args[0] == render.ADDR_NEW:
            session = await _session(self._db, restaurant.id, diner_wa_id)
            session.stage = ADDRESS_STAGE
            await self._db.commit()
            return [render.ask_for_address([])]

        if args[0] == render.ADDR_PICK and len(args) >= 2:
            return await self._picked(restaurant, diner_wa_id, args[1])

        if args[0] == render.ADDR_FEE_OK:
            return await self._accept_fee(restaurant, diner_wa_id)

        if args[0] == render.ADDR_FEE_NO:
            # Not a refusal of the order — of this address's price. The cart is
            # untouched and they are asked where else it could go, which is the
            # same escape `too_far_to_deliver` offers.
            session = await _session(self._db, restaurant.id, diner_wa_id)
            session.pending_quote = None
            session.stage = ADDRESS_STAGE
            await self._db.commit()
            return [render.ask_for_address([])]

        if args[0] == render.ADDR_USE and len(args) >= 2:
            try:
                address_id = int(args[1])
            except ValueError:
                return [render.ask_for_address([])]

            # SCOPED LOOKUP. The id came off a button, which means it came from
            # outside; `AddressBook.get` filters on restaurant AND diner so a
            # guessed integer cannot fetch somebody else's home.
            address = await self._book.get(restaurant.id, diner_wa_id, address_id)
            if address is None:
                saved = await self._book.saved(restaurant.id, diner_wa_id)
                return [render.ask_for_address(saved)]

            return await self.use_saved(restaurant, diner_wa_id, address)

        return None

    async def use_saved(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        address,
        *,
        delivery_paise_override: int | None = None,
    ) -> list[dict]:
        """Deliver to a saved address — geocoding it first if it never was.

        `delivery_paise_override` is a quote ALREADY SHOWN TO THIS DINER for
        THIS address — `order_flow_v2.exchange` prices the saved-address branch
        so its pay button can name a real number. Passing it on is what stops
        `place` quoting a second time and billing a third number. Every other
        caller passes nothing and quotes at placement exactly as before.

        ⚠️ README §75 SAYS A GOOGLE-VERIFIED PICK IS REQUIRED TO PLACE AN ORDER,
        AND SAVED ADDRESSES NEVER HONOURED IT. Verification was enforced only
        where an address is FIRST typed; `addr:use:<id>` and the Flow's
        `saved_id` both went straight to `place()`. `too_far` then answers
        "deliver it" when coordinates are missing — correctly, since a missing
        input must not become a refusal — so every row saved before §75 has
        been ordering to an unchecked address ever since, outside any radius.

        ⚠️ RE-VERIFIED, NOT REFUSED. Refusing would strand a diner whose only
        saved address predates the rule, with no way to use it and no
        explanation. Sending it through Google once upgrades the row in place
        and it is verified forever after — the cost is one lookup, paid by the
        few rows that need it.
        """
        if address.latitude is not None and address.longitude is not None:
            return await self._review_or_place(
                restaurant, diner_wa_id, address,
                delivery_paise_override=delivery_paise_override,
            )

        # ⚠️ AND IF THERE IS NO PLACES KEY, PLACE IT ANYWAY. An ungeocoded row
        # is the NORMAL state on a deployment with no key — README §75's "Not
        # done" says production is exactly that — and re-verifying there sends
        # every saved address into `suggest()`, gets `[]` back, and answers
        # "I couldn't find that address on the map" forever. That would turn a
        # missing dependency into a restaurant that cannot take orders, which
        # is the failure `too_far` refuses to cause from the other direction:
        # a missing input must never become a refusal.
        if not self._resolver.configured:
            log.info(
                "saved address %s has no coordinates and Places is unconfigured; "
                "placing without a radius check",
                address.id,
            )
            from app.chat.checkout import enabled
            if enabled(restaurant.id):
                return [render.address_not_verified()]
            # ⚠️ NO PIN ON THIS PATH, and there cannot be one: a quote is made
            # against coordinates and this row has none, so nothing was priced
            # for it upstream either.
            return await self._cart.place(restaurant, diner_wa_id, address)

        log.info(
            "saved address %s has no coordinates; verifying before placing",
            address.id,
        )
        return await self.from_text(
            restaurant,
            diner_wa_id,
            address.raw,
            house=address.house_number,
            landmark=address.landmark,
            save=True,
        )

    async def _accept_fee(
        self, restaurant: Restaurant, diner_wa_id: str
    ) -> list[dict]:
        """"Yes, at that price." Places at the fee that was agreed, not a new one.

        ⚠️ THE ADDRESS COMES BACK FROM THE SESSION, NOT FROM THE TAP. The
        button carries no id — there is nothing in `addr:fee_ok` a diner's
        client could alter — so the only thing this trusts is what we wrote
        ourselves one message ago, and a saved id is still re-read through
        `AddressBook.get`, which scopes by restaurant AND diner.

        A STALE QUOTE IS RE-QUOTED RATHER THAN BILLED. Couriers price against
        live supply; a fee accepted an hour later is a different fee, and
        charging the old one because it happened to be the one we asked about
        would be the quiet version of the thing this confirmation exists to
        prevent. Re-entering `place` with no override asks again, and asks the
        diner again if the answer is again higher.
        """
        session = await _session(self._db, restaurant.id, diner_wa_id)
        pending = session.pending_quote or {}
        session.pending_quote = None
        await self._db.commit()

        if not pending:
            # The confirmation was already used, or the session was reset.
            # Start the checkout over rather than placing at a fee nobody
            # agreed to.
            return await self._cart._checkout(restaurant, diner_wa_id)  # noqa: SLF001

        address = await self._pending_address(restaurant, diner_wa_id, pending)
        if address is None:
            return await self._cart._checkout(restaurant, diner_wa_id)  # noqa: SLF001

        if _expired(pending.get("expires_at")):
            log.info("held delivery quote expired; re-quoting before placing")
            return await self._cart.place(restaurant, diner_wa_id, address)

        return await self._cart.place(
            restaurant,
            diner_wa_id,
            address,
            delivery_paise_override=int(pending.get("fee_paise") or 0),
        )

    async def _pending_address(
        self, restaurant: Restaurant, diner_wa_id: str, pending: dict
    ):
        """The address a held quote was for — the row, or the transient copy."""
        address_id = pending.get("address_id")
        if address_id:
            # Re-read, scoped. It may have been deleted between the question
            # and the answer, and the stored blob is not authority over
            # ownership.
            return await self._book.get(restaurant.id, diner_wa_id, int(address_id))

        carried = pending.get("address")
        if not carried:
            return None
        # A one-off address the diner asked us not to keep. Rebuilt, never
        # added to the session — `snapshot()` reads the object's own fields and
        # needs no row behind it.
        return address_from_json(restaurant.id, diner_wa_id, carried)

    async def typed(
        self, restaurant: Restaurant, diner_wa_id: str, text: str
    ) -> list[dict]:
        """A free-text address, sent while `ADDRESS_STAGE` is set.

        A SHORT ANSWER IS NOT AN ADDRESS. "yes", "ok" and "home" all arrive here
        from diners answering conversationally, and storing one would put it in
        their picker forever. They are asked again with an example rather than
        told off, and the stage is left in place so the next message is still
        read as an address.
        """
        from app.chat.address import normalise
        saved = await self._book.saved(restaurant.id, diner_wa_id)
        query = normalise(text)
        matches = [a for a in saved if query in {
            normalise(a.raw), normalise(a.line), normalise(a.label)
        }]
        if query in {"same address", "same as last time", "deliver here"}:
            matches = saved[:1]
        # ⚠️ "HOME" RESOLVES ONLY WHEN THERE IS NOTHING ELSE IT COULD MEAN.
        #
        # `normalise(a.label)` above can never match it: nothing in this
        # application writes `label`, so it is null on every row and the arm is
        # dead. Rather than leave a word the diner will reasonably use doing
        # nothing, it resolves against the address book — but only when the book
        # holds exactly ONE address, where "home" cannot mean anything else.
        #
        # With two saved addresses it stays unresolved on purpose. A diner with
        # a home and an office who types "home" and is sent the office has been
        # given a wrong answer confidently, which is worse than being asked.
        elif query in {"home", "my home", "house", "my place"} and len(saved) == 1:
            matches = saved[:1]
        if len(matches) == 1:
            return await self.use_saved(restaurant, diner_wa_id, matches[0])
        if len(matches) > 1:
            return [render.ask_for_address(matches)]
        if not looks_like_an_address(text):
            return [render.address_not_understood()]

        # ⚠️ CARRY BACK WHAT THE LAST ATTEMPT ALREADY COLLECTED. The flat
        # number, landmark and save choice were typed into the Flow; a failed
        # Google lookup must not cost them, and re-asking for them in chat is a
        # round trip the diner did not earn. `from_text`'s own defaults —
        # `house=None, landmark=None, save=True` — are what silently discarded
        # the first two and re-enabled the third.
        retry: dict = {}
        session = await _session(self._db, restaurant.id, diner_wa_id)
        if isinstance(session.pending_flow, dict):
            retry = session.pending_flow.get("address_retry") or {}

        return await self.from_text(
            restaurant,
            diner_wa_id,
            text,
            house=retry.get("house") or None,
            landmark=retry.get("landmark") or None,
            save=bool(retry.get("save", True)),
        )

    async def from_text(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        typed: str,
        *,
        house: str | None = None,
        landmark: str | None = None,
        save: bool = True,
    ) -> list[dict]:
        """Ask a map what this means, then confirm it. No other outcome.

        ⚠️ A GOOGLE-VERIFIED PICK IS NOW REQUIRED. This used to fall back to
        the address exactly as typed when Google returned nothing — "Google is
        a dependency of a nicety, never of ordering" (README §45). That
        invariant was deliberately reversed: every NOKVO order must now carry
        a geocoded address, so an empty `suggest()` result — no key
        configured, Google down, a lane it has never heard of, all
        indistinguishable by design (see `Places.suggest`'s docstring) — sends
        the diner back to retype rather than placing an unverified order. See
        README's dated entry for this change for the full reasoning and the
        risk being accepted: a Google outage or a misconfigured key now stops
        ordering, which `ADDRESS_VERIFICATION_RETRIES` exists to surface.

        Shared by the chat path and the flow submission, so the address a diner
        types into the Flow gets the same treatment as one they send as a
        message.
        """
        token = _secrets.token_urlsafe(16)
        suggestions = await self._resolver.suggest(
            restaurant, typed, session_token=token
        )

        if not suggestions:
            reason = "unconfigured" if not self._resolver.configured else "no_match"
            ADDRESS_VERIFICATION_RETRIES.labels(reason=reason).inc()
            session = await _session(self._db, restaurant.id, diner_wa_id)
            session.stage = ADDRESS_STAGE
            # ⚠️ THE FLAT NUMBER, THE LANDMARK AND THE SAVE CHOICE SURVIVE THE
            # RETRY. This cleared `pending_flow` outright, and the retry comes
            # back through `AddressNavigation.typed`, which calls `from_text`
            # with `house=None, landmark=None, save=True`. So one failed Google
            # lookup silently threw away the flat number the diner had just
            # typed into the Flow — and, worse, turned "Save this address for
            # next time" back ON for somebody who had deliberately unticked it.
            # A convenience may fail open; a consent may not.
            _put_slot(session, RETRY_SLOT, {
                "house": house,
                "landmark": landmark,
                "save": save,
            })
            await self._db.commit()
            return [render.address_not_verified()]

        # Nothing is ordered yet and the cart is untouched. The token is carried
        # so the Details call that follows the tap closes the SAME billing
        # session this search opened — see `app/chat/places.py`.
        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = ADDRESS_STAGE
        _put_slot(session, ADDRESS_SLOT, {
            "typed": typed,
            "house": house,
            "landmark": landmark,
            "save": save,
            "session_token": token,
            "candidates": [s.place_id for s in suggestions],
        })
        await self._db.commit()
        return [render.confirm_address(typed, suggestions)]

    async def _picked(
        self, restaurant: Restaurant, diner_wa_id: str, choice: str
    ) -> list[dict]:
        """One of Google's suggestions. Anything else is a retry, not an order.

        The pending candidates are CLEARED BEFORE the order is placed, so a
        double-tap on the list cannot produce two orders — the same reason
        `CartFlow.submitted` clears its flow token first.

        ⚠️ NO "USE WHAT I TYPED" BRANCH ANY MORE. `choice == render.ADDR_RAW`
        (kept only for a list message sent before this deploy, see
        `render.ADDR_RAW`'s comment), an unrecognised index, and a Details call
        that comes back empty are now the SAME outcome: no coordinates were
        obtained, so nothing is ordered — the diner is sent back to retype,
        same as `from_text`'s empty-suggestions case.
        """
        session = await _session(self._db, restaurant.id, diner_wa_id)
        pending = _slot(session, ADDRESS_SLOT)
        if not pending:
            # Expired, replayed, or from a list we no longer remember sending.
            saved = await self._book.saved(restaurant.id, diner_wa_id)
            return [render.ask_for_address(saved)]

        # Cleared before the order is placed, so a double-tap on the list
        # cannot produce two orders — and the retry hints go with it, since
        # this attempt succeeded.
        _drop_slot(session, ADDRESS_SLOT)
        _drop_slot(session, RETRY_SLOT)
        await self._db.commit()

        typed = pending.get("typed") or ""
        house = pending.get("house") or None
        landmark = pending.get("landmark") or None
        save = bool(pending.get("save", True))
        candidates = pending.get("candidates") or []

        address = None
        if choice != render.ADDR_RAW:
            try:
                place_id = candidates[int(choice)]
            except (ValueError, IndexError):
                place_id = ""
            if place_id:
                address = await self._resolver.adopt(
                    restaurant.id,
                    diner_wa_id,
                    place_id,
                    typed=typed,
                    session_token=pending.get("session_token") or "",
                    house_number=house,
                    landmark=landmark,
                    persist=save,
                )

        if address is None:
            # Raw was tapped, the index was invalid, or Google's Details call
            # failed — none of these produce coordinates, so none of them may
            # place an order. `stage` is already ADDRESS_STAGE from `from_text`
            # and is left untouched, so the diner's next message is read as a
            # fresh address attempt.
            ADDRESS_VERIFICATION_RETRIES.labels(reason="no_match").inc()
            return [render.address_not_verified()]

        return await self._review_or_place(restaurant, diner_wa_id, address)

    async def _review_or_place(
        self, restaurant, diner_wa_id, address, *,
        delivery_paise_override: int | None = None,
    ):
        """Confirm first, or place now.

        ⚠️ **PAYING IS CONFIRMING, SO A DINER WHO IS ABOUT TO PAY IS NOT ASKED
        TWICE.** Fast checkout exists to put a total in front of somebody before
        an order is committed — which is exactly what the payment page does, and
        it does it harder: a tap is reversible inattention, a payment is not.

        Leaving both in sequence gave the diner a total, a confirm button,
        another total, and a pay button, for one order. It also read as broken:
        the form had just ended with "Pay ₹466.50" and the next message asked
        them to confirm instead of taking the money.

        ⚠️ AND NOTHING IS SKIPPED BY DOING THIS. `place` runs the same radius
        check before the order exists (`too_far`, above) and the same delivery
        pricing; `review`'s extra work is the confirmation itself.
        """
        from app.chat.checkout import enabled, review
        from app.orders import payments

        if enabled(restaurant.id) and not payments.enabled(restaurant):
            return await review(
                self._db, restaurant, diner_wa_id, address,
                delivery_paise_override=delivery_paise_override,
            )
        return await self._cart.place(
            restaurant, diner_wa_id, address,
            delivery_paise_override=delivery_paise_override,
        )


async def awaiting_address(
    db: AsyncSession, restaurant_id: int, diner_wa_id: str
) -> bool:
    """Whether the next typed message should be read as an address.

    A read, never a write — the webhook calls this on every inbound text, and a
    stage check that created a session row would create one for every stranger
    who says hello.
    """
    found = (
        await db.execute(
            select(DinerSession.stage).where(
                DinerSession.restaurant_id == restaurant_id,
                DinerSession.diner_wa_id == diner_wa_id,
            )
        )
    ).scalar_one_or_none()
    return found == ADDRESS_STAGE


# --------------------------------------------------------- customizations

#: A dish's questions are being answered by buttons rather than a Flow, one
#: group per turn. Held on `DinerSession.pending_flow` beside the answers so far.
PICKING_STAGE = "picking_options"

CUSTOMIZE_KIND = "customize"
CART_KIND = "cart"


class CustomizeFlow:
    """Asks a dish's questions, then adds it. Flow first, buttons if it cannot.

    MIRRORS `CartFlow` DELIBERATELY: a per-send single-use token and a slot map
    on `DinerSession.pending_flow`, cleared on submission so a redelivery cannot
    double-add. The two are told apart by the `kind` recorded alongside, because
    one `nfm_reply` handler now serves two flows.
    """

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._nav = MenuNavigation(db)

    async def handle(
        self, account, restaurant: Restaurant, diner_wa_id: str, reply_id: str
    ) -> list[dict] | None:
        """An `opt:` tap. None when it is not ours."""
        action, args = render.parse(reply_id)
        if action != render.OPT or not args:
            return None

        if args[0] == render.OPT_ASIS and len(args) >= 2:
            return await self._as_is(restaurant, diner_wa_id, args[1])
        if args[0] == render.OPT_GO and len(args) >= 2:
            return await self.offer(account, restaurant, diner_wa_id, args[1])
        if args[0] == render.OPT_PICK and len(args) >= 3:
            return await self._picked(restaurant, diner_wa_id, args[1], args[2])
        return None

    # ------------------------------------------------------------- the flow
    async def offer(
        self,
        account,
        restaurant: Restaurant,
        diner_wa_id: str,
        slug: str,
        inferred: dict | None = None,
        *,
        quantity: int = 1,
    ) -> list[dict]:
        """The flow message, or the button picker when a flow is not possible.

        Both outcomes are answers, not errors — the same reasoning as
        `CartFlow.offer` returning None. A restaurant with no
        `customize_flow_id`, or a dish whose questions do not fit the slots,
        gets buttons and can still order.
        """
        item = await self._nav._owned(restaurant.id, slug)  # noqa: SLF001
        if item is None:
            return await menu(self._db, restaurant)
        groups = await groups_for(self._db, item.id)
        if not groups:
            return await self._nav._add(restaurant, diner_wa_id, item)  # noqa: SLF001

        flow_id = getattr(account, "customize_flow_id", None)
        # §228: a DRAFT customize form renders for nobody, and the button picker
        # below asks the same questions. Counted, because "why is it using
        # buttons" has to stay answerable.
        if flow_id and known_draft(account, "customize_flow_id"):
            _flow_skipped("customize", "draft", restaurant.id)
            flow_id = None
        if not flow_id or not customizemod.fits(groups):
            # The button path cannot pre-tick anything — a reply button is a
            # question, not a form — so an inference is simply not offered
            # there. The diner answers each group as usual.
            return await self._start_picking(restaurant, diner_wa_id, item, groups, quantity=quantity)

        built = customizemod.screen_data(item, groups, inferred)
        token = _secrets.token_urlsafe(24)

        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = FLOW_STAGE
        _put_slot(session, CUSTOMIZE_SLOT, {
            "flow_token": token,
            "slots": built["slots"],
            "item_id": item.id,
            "quantity": quantity,
            "batch_index": _slot(session, "batch").get("awaiting_options"),
        })
        await self._db.commit()

        return [
            payloads.flow(
                "",
                flow_id=flow_id,
                flow_token=token,
                cta="Choose options",
                body=f"*{item.name}* — tap to choose what goes in it.",
                screen=customizemod.SCREEN,
                data=built["data"],
                draft=False,
            )
        ]

    async def submitted(
        self, restaurant: Restaurant, diner_wa_id: str, response: dict, stored: dict
    ) -> list[dict]:
        """A completed customization form. Price it, then add the dish."""
        item = await self._db.get(MenuItem, int(stored.get("item_id") or 0))
        if item is None or item.restaurant_id != restaurant.id:
            return await menu(self._db, restaurant)

        selection = customizemod.read_response(
            response, {k: int(v) for k, v in (stored.get("slots") or {}).items()}
        )
        if stored.get("batch_index") is not None:
            from app.cart.batch import options_answered
            replies = await options_answered(self._db, restaurant, diner_wa_id, stored, selection)
            if replies is not None:
                return replies
        return await self._nav._add(  # noqa: SLF001
            restaurant, diner_wa_id, item, selection, card_shown=True,
            quantity=int(stored.get("quantity", 1)),
        )

    # ------------------------------------------------------ the button path
    async def _as_is(
        self, restaurant: Restaurant, diner_wa_id: str, slug: str
    ) -> list[dict]:
        """"As it comes" — the restaurant's defaults, and only those.

        Reachable only from a card that offered the button, which
        `render.offer_customization` withholds when any group is required. The
        selection is still priced and still validated, so a dish whose groups
        changed since the card was sent is refused rather than mis-added.
        """
        item = await self._nav._owned(restaurant.id, slug)  # noqa: SLF001
        if item is None:
            return await menu(self._db, restaurant)
        groups = await groups_for(self._db, item.id)
        return await self._nav._add(  # noqa: SLF001
            restaurant, diner_wa_id, item, default_selection(groups),
            card_shown=True,
        )

    async def _start_picking(
        self, restaurant: Restaurant, diner_wa_id: str, item, groups: list,
        *, quantity: int = 1,
    ) -> list[dict]:
        session = await _session(self._db, restaurant.id, diner_wa_id)
        session.stage = PICKING_STAGE
        _put_slot(session, CUSTOMIZE_SLOT, {
            "item_id": item.id,
            "answers": {},
            "quantity": quantity,
            "batch_index": _slot(session, "batch").get("awaiting_options"),
        })
        await self._db.commit()
        return [render.option_picker(item, groups[0])]

    async def _picked(
        self, restaurant: Restaurant, diner_wa_id: str, group_id: str, option_id: str
    ) -> list[dict]:
        """One answer from the button path, then the next question or the add.

        Chained one group per turn, which is what `app/catalog/intake.py` has
        always done for spice — three buttons is WhatsApp's ceiling and a dish
        may ask more than one question.
        """
        session = await _session(self._db, restaurant.id, diner_wa_id)
        pending = _slot(session, CUSTOMIZE_SLOT)
        item = await self._db.get(MenuItem, int(pending.get("item_id") or 0))
        if item is None or item.restaurant_id != restaurant.id:
            return await menu(self._db, restaurant)

        answers = dict(pending.get("answers") or {})
        answers[str(group_id)] = str(option_id)

        groups = await groups_for(self._db, item.id)
        remaining = [g for g in groups if str(g.id) not in answers]
        if remaining:
            _put_slot(session, CUSTOMIZE_SLOT, {**pending, "answers": answers})
            await self._db.commit()
            return [render.option_picker(item, remaining[0])]

        # CLEARED BEFORE THE ADD, so a double-tap on the last question cannot
        # add the dish twice — the same rule `CartFlow.submitted` follows with
        # its token.
        session.stage = "new"
        _drop_slot(session, CUSTOMIZE_SLOT)
        await self._db.commit()
        if pending.get("batch_index") is not None:
            from app.cart.batch import options_answered
            replies = await options_answered(self._db, restaurant, diner_wa_id, pending, answers)
            if replies is not None:
                return replies
        return await self._nav._add(  # noqa: SLF001
            restaurant, diner_wa_id, item, answers, card_shown=True,
            quantity=int(pending.get("quantity", 1)),
        )

    async def from_outcome(
        self, account, restaurant: Restaurant, diner_wa_id: str, outcome
    ) -> list[dict]:
        """A typed order that landed on a dish with questions.

        `Effect.needs_options` means the pipeline resolved a dish and added
        NOTHING. The diner gets the same card a tap produces, with whatever
        their own words suggested already ticked — which is the whole of the
        "infer, but confirm before pricing" rule: the guess is visible and
        editable before it becomes money.
        """
        item = await self._db.get(MenuItem, outcome.needs_options_item_id)
        if item is None or item.restaurant_id != restaurant.id:
            return await menu(self._db, restaurant)

        return await self.offer(
            account, restaurant, diner_wa_id, item.slug, outcome.inferred,
            quantity=getattr(outcome, "needs_options_quantity", 1),
        )
