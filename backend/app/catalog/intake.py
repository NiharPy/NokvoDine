"""A cart the diner assembled themselves, arriving as an `order` message.

    "order": {
      "catalog_id": "...",
      "product_items": [
        {"product_retailer_id": "...", "quantity": "2",
         "item_price": "320.00", "currency": "INR"}
      ],
      "text": "optional note"
    }

THIS PAYLOAD IS A CLAIM, NOT A FACT. It is composed by the diner's WhatsApp
client from whatever the catalog said when they opened it, and every field in
it is attacker-controllable in principle and stale in practice. Two rules
follow, and they are the reason this module exists rather than a five-line
branch in the webhook:

1. **`item_price` and `currency` are ignored.** Every line is re-priced from
   `menu_items.price_paise`. README §5 puts pricing in deterministic code and
   nowhere else, and a price that arrived over the network is not that. The
   claimed price IS compared and logged when it disagrees — that difference is
   the only direct measurement of catalog drift available, and it is worth
   having.

2. **`catalog_id` is checked against the restaurant's own.** The payload names
   the catalog it came from, so accepting it unchecked would let an order
   assembled against one restaurant's catalog be priced and cooked by another.

WHAT THIS DOES NOT DO: place an order. The cart is built, the diner confirms,
and `OrderService.place_order` runs the admission checks (§28) exactly as it
does for a conversational order. A catalog cart that arrives at 3am, or for a
kitchen at capacity, is refused with the same sentence and for the same reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cart.errors import CartError
from app.cart.service import CartService
from app.channels import payloads
from app.core.money import rupees
from app.cart.errors import CartError
from app.cart.options import needs_customization
from app.models.menu_option import MenuOptionGroup
from app.chat import render
from app.models.menu import MenuItem
from app.models.messaging import DinerSession
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.catalog.intake")

# `DinerSession.stage` values this flow owns. The column is free-form by design
# — "the agent owns its own flow" — so no migration is needed to add a step.
# Kept its stored value so a session mid-flight across the deploy is not
# stranded in a stage nothing recognises. The name generalised; the string
# did not.
AWAIT_OPTIONS = "await_catalog_spice"
AWAIT_CONFIRM = "await_catalog_confirm"

# Reply-button ids. Parsed back on the way in, so the separator must not appear
# in a slug; menu slugs are `[a-z0-9_]` (see `app/api/menu.py:_unique_slug`).
# Was `cat_spice` and asked only about heat. Renamed with the vocabulary it
# now carries: `cat_opt:<group id>:<option id>`, answering whatever the dish
# asks. Its own prefix rather than the chat path's `opt:` because these taps
# answer a line ALREADY in the cart — see `_apply_option`.
OPTION_PREFIX = "cat_opt"
CONFIRM_ID = "cat_confirm"
CANCEL_ID = "cat_cancel"


# A catalog cart with more lines than this is almost certainly a mistake or an
# abuse attempt rather than dinner. Refused whole rather than partially applied.
MAX_LINES = 50


@dataclass
class Outcome:
    """What to say back. Meta-shaped payloads, ready for any channel."""

    replies: list[dict] = field(default_factory=list)
    # Set when the cart was built, for logging and tests.
    added: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)


def parse_option_button(button_id: str) -> tuple[int, int] | None:
    """`cat_opt:pick:12:34` -> (12, 34). None when it is not ours.

    Built by `render.option_picker(prefix=OPTION_PREFIX)`, so the shape is the
    chat path's with a different first segment — one renderer, two prefixes.
    Ids only: what the option costs is read from the database by
    `price_options`, never from the tap.
    """
    parts = (button_id or "").split(":")
    if len(parts) != 4 or parts[0] != OPTION_PREFIX or parts[1] != render.OPT_PICK:
        return None
    try:
        return int(parts[2]), int(parts[3])
    except ValueError:
        return None


def _quantity(raw) -> int:
    """`quantity` arrives as a string, and is not necessarily a sane one."""
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return value if 0 < value <= 99 else 0


def _claimed_paise(raw) -> int | None:
    """The catalog price the client claims, in paise, for drift logging only.

    Never used for money. Parsed leniently and returns None rather than raising
    — a malformed claim must not cost the diner their order, because the number
    is not load-bearing.
    """
    try:
        rupees_part, _, paise_part = str(raw).strip().partition(".")
        return int(rupees_part) * 100 + int((paise_part + "00")[:2])
    except (TypeError, ValueError):
        return None


class CatalogOrderIntake:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)

    async def handle(
        self,
        restaurant: Restaurant,
        diner_wa_id: str,
        order: dict,
        *,
        expected_catalog_id: str | None,
    ) -> Outcome:
        items = order.get("product_items") or []

        # ---- the tenancy guard
        claimed_catalog = str(order.get("catalog_id") or "")
        if expected_catalog_id and claimed_catalog != expected_catalog_id:
            log.error(
                "refused catalog order for restaurant %s: payload names catalog "
                "%r, this restaurant's is %r",
                restaurant.slug, claimed_catalog, expected_catalog_id,
            )
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id,
                        "Sorry — that order came from a different restaurant's "
                        "menu, so I couldn't add it. Please browse our catalog "
                        "and try again.",
                    )
                ]
            )

        if not items:
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id, "That cart came through empty — nothing was added."
                    )
                ]
            )

        if len(items) > MAX_LINES:
            log.warning(
                "refused catalog order with %d lines for restaurant %s",
                len(items), restaurant.slug,
            )
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id,
                        "That's a very large order — please send it in smaller "
                        "carts so we can get it right.",
                    )
                ]
            )

        # ---- resolve every line against OUR menu
        wanted = {str(i.get("product_retailer_id") or "") for i in items}
        known = {
            item.slug: item
            for item in (
                await self._db.execute(
                    select(MenuItem).where(
                        MenuItem.restaurant_id == restaurant.id,
                        MenuItem.slug.in_(wanted),
                    )
                )
            )
            .scalars()
            .all()
        }

        added: list[tuple[MenuItem, int]] = []
        unavailable: list[str] = []
        unknown = 0

        for line in items:
            slug = str(line.get("product_retailer_id") or "")
            quantity = _quantity(line.get("quantity"))
            item = known.get(slug)

            if item is None or quantity == 0:
                unknown += 1
                log.warning(
                    "catalog order line ignored for restaurant %s: %r x%r",
                    restaurant.slug, slug, line.get("quantity"),
                )
                continue

            # DRIFT MEASUREMENT, not a price check. If these disagree the
            # catalog is stale, and this log line is the only place that shows
            # it — the diner is charged the menu price either way.
            claimed = _claimed_paise(line.get("item_price"))
            if claimed is not None and claimed != item.price_paise:
                log.warning(
                    "catalog drift: %s/%s claimed %s, menu says %s",
                    restaurant.slug, slug, claimed, item.price_paise,
                )

            if not item.available:
                unavailable.append(item.name)
                continue

            try:
                # INCOMPLETE ON PURPOSE. The payload carried the dish; its
                # questions are asked in the next turn, because a Meta catalog
                # product is one price with no variations. `place_order` is
                # where "every required question is answered" is enforced.
                await self._carts.add_item(
                    restaurant.id,
                    diner_wa_id,
                    item.id,
                    quantity,
                    require_complete=False,
                )
            except CartError as exc:
                unavailable.append(item.name)
                log.info("catalog line refused: %s", exc)
                continue
            added.append((item, quantity))

        if not added:
            return Outcome(
                replies=[payloads.text(diner_wa_id, _nothing_added(unavailable))],
                rejected=unavailable,
            )

        # ---- one turn to collect what the catalog could not carry
        #
        # A Meta catalog product is one price with no variations, so anything a
        # dish asks about has to be collected here, after intake. This asked
        # only about spice until 2026-08-29; it now asks whatever the dish
        # actually carries, through the same picker the chat path falls back to.
        preamble = _preamble(added, unavailable)
        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        pending = await next_uncustomized(self._db, restaurant.id, cart)

        if pending is not None:
            dish, group = pending
            await self._set_stage(restaurant.id, diner_wa_id, AWAIT_OPTIONS)
            return Outcome(
                replies=[
                    payloads.text(diner_wa_id, preamble),
                    render.addressed(
                        [render.option_picker(dish, group, prefix=OPTION_PREFIX)],
                        diner_wa_id,
                    )[0],
                ],
                added=[item.slug for item, _ in added],
                rejected=unavailable,
            )

        await self._set_stage(restaurant.id, diner_wa_id, AWAIT_CONFIRM)
        return Outcome(
            replies=[
                payloads.text(diner_wa_id, preamble),
                await self._confirm_prompt(restaurant, diner_wa_id),
            ],
            added=[item.slug for item, _ in added],
            rejected=unavailable,
        )

    # ------------------------------------------------------------- follow-ups
    async def _confirm_prompt(self, restaurant: Restaurant, diner_wa_id: str) -> dict:
        """Totals from `CartService`, never from the payload."""
        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant.id)

        body = (
            f"That's {totals.item_count} item"
            f"{'s' if totals.item_count != 1 else ''} — "
            f"{rupees(totals.subtotal_paise)} plus "
            f"{rupees(totals.tax_paise + totals.delivery_paise)} tax and delivery.\n\n"
            f"*Total {rupees(totals.total_paise)}*\n\nShall I send it to the kitchen?"
        )
        if not totals.meets_minimum:
            short = totals.minimum_paise - totals.subtotal_paise
            body = (
                f"That comes to {rupees(totals.subtotal_paise)}, but the minimum "
                f"order here is {rupees(totals.minimum_paise)} — "
                f"{rupees(short)} more and I can send it through."
            )
            return payloads.text(diner_wa_id, body)

        return payloads.buttons(
            diner_wa_id,
            body,
            [
                {"id": CONFIRM_ID, "title": "Place order"},
                {"id": CANCEL_ID, "title": "Keep browsing"},
            ],
        )

    async def _set_stage(self, restaurant_id: int, diner_wa_id: str, stage: str) -> None:
        session = (
            await self._db.execute(
                select(DinerSession).where(
                    DinerSession.restaurant_id == restaurant_id,
                    DinerSession.diner_wa_id == diner_wa_id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            session = DinerSession(
                restaurant_id=restaurant_id, diner_wa_id=diner_wa_id
            )
            self._db.add(session)
        session.stage = stage
        session.last_operation = "catalog_order"
        await self._db.commit()


# ------------------------------------------------------------------- wording


def _nothing_added(unavailable: list[str]) -> str:
    if unavailable:
        return (
            f"Sorry — {_join(unavailable)} "
            f"{'is' if len(unavailable) == 1 else 'are'} off the menu right now, "
            "so there was nothing left to add."
        )
    return (
        "I couldn't match anything in that cart to our menu — it may be out of "
        "date. Try opening the catalog again."
    )


def _preamble(added: list[tuple[MenuItem, int]], unavailable: list[str]) -> str:
    lines = [f"• {quantity} × {item.name}" for item, quantity in added]
    text = "Added to your order:\n" + "\n".join(lines)
    if unavailable:
        # Named specifically. "Some items were unavailable" leaves a diner
        # unable to tell what they are actually getting.
        text += (
            f"\n\n{_join(unavailable)} "
            f"{'is' if len(unavailable) == 1 else 'are'} off today, so "
            f"{'it' if len(unavailable) == 1 else 'they'} couldn't be added."
        )
    return text


def _join(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


# ------------------------------------------------------------ button follow-up
#
# The catalog flow composes these replies itself rather than going through
# `ReplyComposer`. That is deliberate and scoped: the interactive vocabulary
# still lives in `agent.py`, which is stdlib-frozen and single-tenant, and this
# flow needs buttons NOW. Composing two specific prompts here is a much smaller
# commitment than porting the agent, and it does not pre-empt that port.


async def next_uncustomized(
    db, restaurant_id: int, cart
) -> tuple[MenuItem, object] | None:
    """The next cart line still missing a required answer, and the group.

    ⚠️ THIS USED TO ASK "IS `customizations` EMPTY?" — a proxy for "have we
    asked yet" that was true only while spice was the sole customization
    and every dish with one was required to answer it. It breaks the moment
    a group is optional: a diner who was asked and declined leaves the dict
    exactly as empty as one who was never asked, so the chain would ask them
    again forever.

    `needs_customization` compares the line against the dish's REQUIRED
    groups instead, which is the question that was always meant.
    """
    if cart is None or not cart.items:
        return None

    for line in cart.items:
        item = (
            await db.execute(
                select(MenuItem).where(
                    MenuItem.restaurant_id == restaurant_id,
                    MenuItem.id == line.menu_item_id,
                )
            )
        ).scalar_one_or_none()
        if item is None:
            continue
        group = await needs_customization(
            db, item.id, line.customizations
        )
        if group is not None:
            return item, group
    return None


def is_catalog_button(button_id: str | None) -> bool:
    """Does this reply belong to the catalog flow?

    Checked before the message reaches the router, because the router is
    trained on language and these ids are not language.
    """
    if not button_id:
        return False
    return button_id in (CONFIRM_ID, CANCEL_ID) or button_id.startswith(
        f"{OPTION_PREFIX}:"
    )


class CatalogFollowUp:
    """Handles the button taps the catalog flow asks for."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)
        self._intake = CatalogOrderIntake(db)

    async def handle(
        self, restaurant: Restaurant, diner_wa_id: str, button_id: str
    ) -> Outcome:
        if button_id == CANCEL_ID:
            await self._intake._set_stage(restaurant.id, diner_wa_id, "new")  # noqa: SLF001
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id,
                        "No problem — your cart is saved. Send *order* when "
                        "you're ready.",
                    )
                ]
            )

        if button_id == CONFIRM_ID:
            return await self._place(restaurant, diner_wa_id)

        parsed = parse_option_button(button_id)
        if parsed is None:
            return Outcome()
        return await self._apply_option(restaurant, diner_wa_id, *parsed)

    # -------------------------------------------------------- customization
    async def _apply_option(
        self, restaurant: Restaurant, diner_wa_id: str, group_id: int, option_id: int
    ) -> Outcome:
        """Record one answer against a line that is already in the cart.

        THE CATALOG'S CASE IS THE OTHER WAY ROUND FROM THE CHAT'S. A tapped dish
        is asked about and then added; a catalog dish is already in the cart
        when the questions start, because the payload carried it. So this
        updates a line rather than creating one.
        """
        group = await self._db.get(MenuOptionGroup, group_id)
        if group is None or group.restaurant_id != restaurant.id:
            return Outcome()
        item = (
            await self._db.execute(
                select(MenuItem).where(
                    MenuItem.restaurant_id == restaurant.id,
                    MenuItem.id == group.menu_item_id,
                )
            )
        ).scalar_one_or_none()
        if item is None:
            return Outcome()

        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        if cart is None:
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id, "Your cart is empty now — nothing to change."
                    )
                ]
            )

        # Remove the line and re-add it WITH the answer, rather than mutating
        # `variant_key` in place. `add_item` already owns variant folding, the
        # option pricing and the concurrent-insert savepoint; reimplementing
        # that here would be a second cart implementation in all but name.
        quantity = 0
        answers: dict = {}
        for line in list(cart.items):
            if line.menu_item_id != item.id:
                continue
            if await needs_customization(self._db, item.id, line.customizations):
                quantity += line.quantity
                answers.update(line.customizations or {})
                await self._carts.remove_item(restaurant.id, diner_wa_id, line.id)

        if quantity:
            answers[str(group_id)] = str(option_id)
            try:
                # Still incomplete if the dish asks more than one question —
                # the chain below asks the next one.
                await self._carts.add_item(
                    restaurant.id,
                    diner_wa_id,
                    item.id,
                    quantity,
                    answers,
                    require_complete=False,
                )
            except CartError as exc:
                # `price_options` refused — a sold-out option, or a group whose
                # shape changed since the buttons went out. Say which.
                return Outcome(replies=[payloads.text(diner_wa_id, str(exc))])

        cart = await self._carts.get_cart(restaurant.id, diner_wa_id)
        pending = await next_uncustomized(self._db, restaurant.id, cart)
        if pending is not None:
            dish, next_group = pending
            return Outcome(
                replies=[
                    render.addressed(
                        [
                            render.option_picker(
                                dish, next_group, prefix=OPTION_PREFIX
                            )
                        ],
                        diner_wa_id,
                    )[0]
                ]
            )

        await self._intake._set_stage(restaurant.id, diner_wa_id, AWAIT_CONFIRM)  # noqa: SLF001
        return Outcome(
            replies=[await self._intake._confirm_prompt(restaurant, diner_wa_id)]  # noqa: SLF001
        )


    # ---------------------------------------------------------------- place
    async def _place(self, restaurant: Restaurant, diner_wa_id: str) -> Outcome:
        """Hand the cart to `OrderService`. Admission control runs here.

        A catalog cart gets exactly the same refusals as a conversational one —
        closed kitchen, at capacity, a dish sold out since it entered the cart.
        That is the whole reason a submitted cart becomes a cart rather than an
        order.
        """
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
            return Outcome(
                replies=[payloads.text(diner_wa_id, "Your cart is empty.")]
            )
        except BelowMinimum as exc:
            short = getattr(exc, "short_paise", 0)
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id,
                        f"You're {rupees(short)} short of the minimum order — "
                        "add a little more and I'll send it through.",
                    )
                ]
            )
        except NotAdmissible as exc:
            # The refusal carries its own diner-facing sentence, and it is
            # relayed VERBATIM. The specific reason is the entire value of a
            # refusal (README §21).
            return Outcome(replies=[payloads.text(diner_wa_id, str(exc))])
        except OrderError:
            log.exception("catalog order placement failed")
            return Outcome(
                replies=[
                    payloads.text(
                        diner_wa_id,
                        "Something went wrong sending that to the kitchen — "
                        "nothing has been ordered. Please try again.",
                    )
                ]
            )

        await self._intake._set_stage(restaurant.id, diner_wa_id, "new")  # noqa: SLF001
        return Outcome(
            replies=[
                payloads.text(
                    diner_wa_id,
                    f"Order *{order.code}* is with the kitchen — "
                    f"{rupees(order.total_paise)}. I'll let you know as soon as "
                    "they start cooking.",
                )
            ]
        )
