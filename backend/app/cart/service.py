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

from sqlalchemy import delete, func, select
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
    NotEnoughPortions,
)
from app.cart.options import price_options
from app.delivery.pricing import journey_km, self_delivery_fee_paise
from app.dine_in import sittings
from app.models.cart import Cart, CartItem, CartStatus
from app.models.menu import MenuItem
from app.models.order import FulfilmentMode, Order, OrderStatus
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.cart")

#: What NOKVO earns on an order somebody delivers, in paise. ₹7.50.
#:
#: ⚠️ ONE DEFINITION, BECAUSE IT REACHES FOUR SURFACES — the cart Flow, the
#: button cart, the WhatsApp summary and the tax invoice. A second copy is a
#: second number to keep in step with a printed pricing sheet.
#:
#: ⚠️ **AND IT IS NAMED FOR ITS MODE RATHER THAN BEING THE FEE.** It was
#: `SERVICE_CHARGE_PAISE` while there was one fee for every order; §187 made a
#: collection cheaper, and a bare `PLATFORM_FEE_PAISE` imported by a caller
#: that happened to be pricing a takeaway would be ₹2.50 too much with nothing
#: to catch it. Every call site now has to say which order it means.
DELIVERY_PLATFORM_FEE_PAISE = 750

#: What NOKVO earns on an order the diner collects themselves, in paise. ₹5.
#:
#: ⚠️ **LOWER BECAUSE THE PLATFORM DOES LESS, NOT AS A DISCOUNT TO THE DINER.**
#: A collection order never reaches `app/delivery/`: no quote, no courier, no
#: rider tracking, no delivery leg to answer for. §169 charged it the delivery
#: fee anyway because the mode was new and one number was simpler; this is the
#: commercial term catching up with the work.
#:
#: ⚠️ **AND IT IS NOT A LEVER A RESTAURANT CAN PULL.** Both figures appear in a
#: signed pricing sheet — see `app/api/pricing.py`, which returns them and
#: accepts neither. The only thing a kitchen chooses is who pays.
TAKEAWAY_PLATFORM_FEE_PAISE = 500


#: What NOKVO earns on a table's whole sitting, in paise. ₹5.
#:
#: ⚠️ **ONCE PER SITTING, NOT PER ROUND — THE ONLY FEE IN THIS MODULE THAT IS NOT
#: PER ORDER.** A table ordering starters, mains and then dessert places three
#: orders and owes ₹5, not ₹15. `calculate_totals` makes that true by ASKING THE
#: SITTING'S ORDERS whether one has carried a fee already, rather than by
#: reading a marker somebody has to remember to clear — see the branch there.
#:
#: ⚠️ **AND IT IS ALWAYS THE RESTAURANT'S, WHATEVER `fee_borne_by_restaurant`
#: SAYS.** A diner eating in is never charged a platform fee and never shown
#: one. That is what keeps this change small: `service_paise` is 0, so
#: `includes_phrase` names no fee, the Flow's `fee_line` falls to its published
#: `EMPTY` sentinel, and no screen copy changes anywhere.
DINE_IN_PLATFORM_FEE_PAISE = 500

#: The order value a sitting has to pass before NOKVO charges its ₹5, in paise.
#:
#: ⚠️ **DINE-IN ONLY. A COLLECTION IS CHARGED ITS ₹5 FROM THE FIRST RUPEE**, and
#: that is not an oversight: a takeaway order is one order, and the fee is the
#: whole commercial arrangement for it (§187). A sitting is a VISIT, and a table
#: whose first act is a ₹30 chai has not yet had a meal — charging ₹5 on it is a
#: sixth of the bill, and the ₹5 is then unavailable on the ₹900 of food that
#: follows, because the fee is once per sitting either way.
#:
#: ⚠️ **COMPARED AGAINST THE SUBTOTAL, NOT THE TOTAL.** "Above ₹50" is a
#: sentence about food, and tax is the restaurant's figure at a rate they
#: configured — a kitchen on 18% would cross this threshold on ₹43 of food while
#: one on 5% needed ₹48, for the same plate. `meets_minimum` compares the
#: subtotal for the same reason.
#:
#: ⚠️ **AND IT IS A THRESHOLD, NOT A DEFERRAL.** A sitting whose first round is
#: under ₹50 is not charged, and the fee is still owed on the first round that
#: clears it — see `calculate_totals`, which asks whether any order on this
#: sitting has CARRIED a fee rather than whether one has been placed.
DINE_IN_FEE_FROM_PAISE = 5000


def platform_fee_for(mode: FulfilmentMode) -> int:
    """NOKVO's fee on one order of this mode, in paise.

    ⚠️ **THE ONLY PLACE THE THREE FIGURES ARE CHOSEN BETWEEN.**
    `calculate_totals` is the one caller in `app/`, which is the same rule the
    module docstring states about prices: a conditional at a second site is a
    second answer, and the day one of them is updated the bill and the payout
    disagree.

    ⚠️ **IT TAKES THE MODE, NOT A BOOLEAN, AND IT USED TO TAKE
    `*, takeaway: bool`.** §187 had two figures and a boolean expressed them;
    §190 added a third and a boolean cannot. A reader who remembers the old
    signature is remembering one that could not have said "dine-in".

    ⚠️ **WHAT THIS DOES NOT ANSWER IS WHETHER THE FEE IS DUE AT ALL.** On
    dine-in it is charged once per sitting, and only the caller holding the
    sitting can know whether that has happened — see `DINE_IN_PLATFORM_FEE_PAISE`.
    """
    if mode is FulfilmentMode.dine_in:
        return DINE_IN_PLATFORM_FEE_PAISE
    if mode is FulfilmentMode.takeaway:
        return TAKEAWAY_PLATFORM_FEE_PAISE
    return DELIVERY_PLATFORM_FEE_PAISE


@dataclass(frozen=True)
class CartTotals:
    """Every number the diner is shown. All integer paise."""

    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    #: ⚠️ **WHAT THE DINER IS CHARGED IN PLATFORM FEE — ZERO WHEN THE KITCHEN
    #: BEARS IT.** This dataclass is "every number the diner is shown", and
    #: this field keeps that promise: a restaurant with
    #: `fee_borne_by_restaurant` set charges its diners nothing here, so every
    #: renderer's `if totals.service_paise:` and the `total_paise` sum below
    #: are correct with no change at all.
    #:
    #: ⚠️ **THIS IS NOT NOKVO'S REVENUE. `platform_fee_paise` IS.** NOKVO is
    #: paid this order's fee either way; the two fields differ precisely when
    #: the kitchen is paying it. `orders.service_paise` is the revenue column
    #: and is written from `platform_fee_paise` — see `app/orders/service.py`.
    #:
    #: Carried separately from the subtotal all the way to the tax invoice,
    #: where §65 issues the document in the RESTAURANT's name under the
    #: RESTAURANT's GSTIN — folding a NOKVO charge into the taxable value would
    #: overstate their turnover and put our income inside somebody else's GST
    #: return.
    service_paise: int
    total_paise: int
    #: Whether `tax_paise` was EXTRACTED from `subtotal_paise` rather than added
    #: to it. ⚠️ A RENDERER MUST READ THIS BEFORE LISTING TAX AS A LINE: on an
    #: inclusive menu the lines do not sum to the total, because the tax is
    #: already inside the subtotal, and a receipt that adds it up on screen is
    #: one a diner will not trust again.
    tax_included: bool
    item_count: int
    meets_minimum: bool
    minimum_paise: int
    #: The kitchen's own rate, in paise per kilometre, when delivery is priced
    #: by distance (README §146). None when it is not — an unconfigured rate, or
    #: a cart that is empty and therefore not charged for delivery at all.
    delivery_per_km_paise: int | None = None
    #: The distance `delivery_paise` was computed over, or None when no address
    #: is known yet.
    #:
    #: ⚠️ A RENDERER MUST READ THIS BEFORE PRINTING A ₹0 DELIVERY LINE — see
    #: `unpriced_delivery` below. "Delivery included" and "we cannot price this
    #: until you tell us where" are different sentences, and the second one is
    #: the common case on every screen shown before an address.
    delivery_km: float | None = None

    #: Nobody is delivering this — the diner is collecting it.
    #:
    #: ⚠️ **THE THIRD MEANING OF A ₹0 DELIVERY LINE.** "Not priced yet" and
    #: "free" were already two, which is why `delivery_per_km_paise` and
    #: `delivery_km` exist at all. This is the third, and unlike the other two
    #: it cannot be derived from the money: a takeaway cart and a free-delivery
    #: cart have identical numbers. A renderer that reads `delivery_paise == 0`
    #: and infers anything is now wrong in three ways instead of one.
    takeaway: bool = False

    #: Which of the three fulfilment modes this cart is in.
    #:
    #: ⚠️ **`takeaway` ABOVE CANNOT ANSWER THIS, AND READING IT AS IF IT COULD
    #: WOULD HAVE MISLABELLED EVERY DINE-IN ORDER.** `place_order` used to write
    #: `FulfilmentMode.takeaway if totals.takeaway else delivery`, which turns a
    #: table's round into a collection — the diner is told to come and fetch
    #: food they are sitting next to. The flag means "nobody is delivering
    #: this", which is true of two modes; this says which.
    #:
    #: Defaulted so the Flow suite's `SimpleNamespace` totals keep working —
    #: §185's lesson about reaching for a method on this dataclass, applied to a
    #: field: half those tests build totals by hand and a required field breaks
    #: all of them.
    mode: FulfilmentMode = FulfilmentMode.delivery

    #: The sitting this cart belongs to, on dine-in. None otherwise.
    #:
    #: Carried so `place_order` can stamp the sitting's fee and group the round
    #: without re-reading the cart it was just handed the totals for.
    table_sitting_id: int | None = None

    #: The kitchen is paying NOKVO's fee instead of its diners. Frozen onto the
    #: order at placement; see `app/models/restaurant.py`.
    fee_borne_by_restaurant: bool = False

    #: ⚠️ **NOKVO'S REVENUE, REGARDLESS OF WHO PAYS IT** — the partner to
    #: `service_paise` above, which is the DINER's charge for the same fee. The
    #: two differ by exactly this order's fee on a kitchen that bears it.
    #:
    #: ⚠️ **AND IT DEPENDS ON THE FULFILMENT MODE, NOT ONLY ON WHETHER THE CART
    #: IS EMPTY.** ₹7.50 on a delivery, ₹5 on a collection — `platform_fee_for`
    #: holds both. A reader who remembers one number from §185 is reading a
    #: figure that has since become two.
    #:
    #: Set on any non-empty cart, including one whose diner is charged nothing.
    #: Never shown to a diner, and never added to `total_paise` — it reaches
    #: NOKVO by being deducted from the restaurant's share, which is
    #: `total − service` and so shrinks on its own.
    #:
    #: ⚠️ **DOWN HERE ONLY BECAUSE A DEFAULTED DATACLASS FIELD MUST FOLLOW THE
    #: REQUIRED ONES**, not because it is incidental. It is defaulted so test
    #: fixtures can omit it; `calculate_totals` is the single place in `app/`
    #: that builds this dataclass and it always sets it explicitly. A second
    #: construction site that forgot it would hand NOKVO ₹0 with no symptom
    #: anywhere — `tests/cart/test_platform_fee.py` pins the one hop that
    #: matters, from here onto `orders.service_paise`.
    platform_fee_paise: int = 0

    @property
    def unpriced_delivery(self) -> bool:
        """Delivery is charged by distance and the distance is not known yet.

        The whole reason both fields above exist. A screen that shows a total
        while this is true is showing an ESTIMATE — `order_flow_v2.money_lines`
        words it, and `settled()` refuses to let a Flow button promise "Pay ₹X"
        against it.
        """
        return self.delivery_per_km_paise is not None and self.delivery_km is None


def variant_key_for(customizations: dict[str, str]) -> str:
    """Canonical, order-independent string form of a line's options.

    Sorted so {"spice": "hot"} written in either key order produces one line
    rather than two. This is what `uq_cart_line` compares, so it must be a pure
    function of the customizations and nothing else.
    """
    if not customizations:
        return ""
    return ";".join(f"{k}={customizations[k]}" for k in sorted(customizations))


def _check_portions(item: MenuItem, quantity: int) -> None:
    """Refuse a cart line the kitchen has fewer portions than, if it counts them.

    ⚠️ **NULL IS UNTRACKED AND PASSES.** Every dish that existed before portions
    did is NULL, so this is a no-op for them — the guard is the first line
    rather than a branch for exactly that reason.

    A dish at 0 is already `available=False` and was refused one line up by the
    caller, so the sentence here only ever has to cover "some, but not that
    many".
    """
    remaining = item.portions_remaining
    if remaining is None or quantity <= remaining:
        return
    portions = "portion" if remaining == 1 else "portions"
    raise NotEnoughPortions(
        f"Only {remaining} {portions} of {item.name} left, so I can't add "
        f"{quantity}."
    )


class CartService:
    """Owns cart state for one database session.

    Construct per request/message, not per process: it holds a session, and a
    shared session across concurrent WhatsApp deliveries would interleave
    transactions.
    """

    def __init__(self, db: AsyncSession, *, autocommit: bool = True) -> None:
        self._db = db
        self._autocommit = autocommit

    async def _finish(self) -> None:
        if self._autocommit:
            await self._db.commit()
        else:
            await self._db.flush()

    # ------------------------------------------------------------- read paths
    async def seated_at(self, restaurant_id: int, diner_wa_id: str) -> int | None:
        """The open sitting this diner is part of, or None.

        ⚠️ **THE WHOLE OF DINE-IN'S CART SHARING HANGS OFF THIS ONE QUESTION**,
        and it is answered here rather than passed in. Every cart mutation in
        `app/` already routes through `get_cart`, so resolving the seat inside
        it makes `add_item`, `remove_item`, `clear_cart`, `mark_ordered` and
        `place_order` table-aware without a single call site changing. An
        optional `sitting=` parameter would have been the alternative, and it
        would mean forty-odd call sites each deciding for themselves whether a
        diner is seated — forty chances to forget, each one silently writing to
        the wrong cart.

        ⚠️ **LOOKED UP FRESH EVERY TIME, NEVER CACHED ON THE SERVICE.** A
        sitting can be closed by staff mid-conversation, and the next message
        must not keep adding to a cart nobody can check out. The service is
        constructed per request anyway (see the class docstring), so the only
        thing a cache would buy is a stale answer.

        ⚠️ **THE QUERY ITSELF LIVES IN `app/dine_in/sittings.py`, NOT HERE.**
        This class asks the question on every cart operation, but the question
        is about dine-in rather than about carts — and the same answer is needed
        by every surface that renders a cart line, so a copy here would be a
        second answer the day the closed-sitting predicate changes.

        Imported at module level, which was checked rather than assumed: this
        comment first claimed a cycle through the order and notification layers
        as the reason for a local import, and there is none — `sittings` reaches
        `app/orders/notify.py`, which takes `payments` lazily and never arrives
        back here. A deferred import that is not deferring anything is a reader
        wondering what it is for.
        """
        return await sittings.seated_at(self._db, restaurant_id, diner_wa_id)

    async def get_cart(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        *,
        create: bool = False,
        for_update: bool = False,
    ) -> Cart | None:
        """The diner's active cart — or their TABLE's, when they are seated.

        ⚠️ **"THE DINER'S CART" GREW A SECOND MEANING IN §190 AND THE CONTRACT
        DID NOT CHANGE.** A seated diner's cart is the one their whole table is
        building: `seated_at` above decides, and the row is keyed on
        `table_sitting_id` with `diner_wa_id` left as the `''` sentinel. A diner
        who is not seated gets exactly what they always got.

        `for_update` takes a ROW LOCK, and exactly one caller wants it:
        `OrderService.place_order`. Closing the cart in the same transaction as
        the order stops a SECOND order being placed afterwards, but on its own
        it is still check-then-act — two concurrent placements both read an
        active cart, both write an order, and both set `ordered`, which
        violates no constraint because `uq_active_cart_per_diner` is partial
        and neither row is active any more. The lock is what makes the read and
        the transition one step. Every other caller is a read and must not
        queue behind a checkout.
        """
        sitting_id = await self.seated_at(restaurant_id, diner_wa_id)
        # ⚠️ A SEATED DINER'S OWN CART IS NOT CONSULTED, and that is deliberate:
        # somebody who left half a delivery order open this morning and is now
        # sitting at table 7 must not have it dragged into the table's bill. The
        # personal cart is untouched and waiting when they next order delivery.
        owner = (
            [Cart.table_sitting_id == sitting_id]
            if sitting_id is not None
            else [Cart.diner_wa_id == diner_wa_id, Cart.table_sitting_id.is_(None)]
        )
        statement = (
            select(Cart)
            # Explicit eager load rather than relying on the relationship's
            # lazy="selectin". After a rollback the identity-mapped Cart is
            # expired, and the implicit post-load then runs outside the awaited
            # greenlet and raises MissingGreenlet. Naming it in the statement
            # makes the load part of this await.
            .options(selectinload(Cart.items))
            .where(
                Cart.restaurant_id == restaurant_id,
                Cart.status == CartStatus.active,
                *owner,
            )
        )
        if for_update:
            # ⚠️ `of=Cart`, so the lock is on the cart row and not on the lines
            # `selectinload` fetches separately. SQLite ignores this entirely,
            # which is why the race is pinned in `test_postgres_constraints`.
            statement = statement.with_for_update(of=Cart)
        cart = (await self._db.execute(statement)).scalar_one_or_none()

        if cart is not None or not create:
            return cart

        cart = Cart(
            restaurant_id=restaurant_id,
            # The sentinel, not the diner: a table's cart belongs to the table.
            # See `Cart.diner_wa_id` for why `''` rather than NULL.
            diner_wa_id="" if sitting_id is not None else diner_wa_id,
            table_sitting_id=sitting_id,
            # A scan has already answered the question the greeting would ask.
            fulfilment_mode=(
                FulfilmentMode.dine_in if sitting_id is not None
                else FulfilmentMode.delivery
            ),
            fulfilment_chosen=sitting_id is not None,
        )
        savepoint = await self._db.begin_nested()
        self._db.add(cart)
        try:
            await savepoint.commit()
        except IntegrityError:
            # Lost the race against a concurrent delivery. The other one's cart
            # is as good as ours, so take it — this is why the partial unique
            # index exists rather than a check-then-insert.
            await savepoint.rollback()
            return await self.get_cart(restaurant_id, diner_wa_id)
        await self._finish()
        await self._db.refresh(cart)
        return cart

    async def calculate_totals(
        self,
        cart: Cart | None,
        restaurant_id: int,
        *,
        delivery_paise_override: int | None = None,
        address=None,
    ) -> CartTotals:
        """Authoritative totals. The only place these numbers are produced.

        `delivery_paise_override` IS NOT AN EXCEPTION TO §5. The rule is that no
        method here accepts a *price* argument, so a caller — model, agent or
        API client — cannot invent what a dish costs. This is a delivery fee, it
        comes from a courier's quote that `app/delivery/pricing.py` fetched and
        nothing in the conversation could influence, and one caller passes it:
        the checkout that holds that quote. Every other caller passes nothing
        and gets `restaurant.delivery_fee_paise` exactly as before.

        ⚠️ IT IS A PARAMETER RATHER THAN STATE ON THE CART, and that was the
        first design. A quote is a third party's non-deterministic number with a
        TTL, keyed on (address, time); a cart is keyed on (restaurant, diner).
        Storing one on the other means the cart summary, `place_order` and the
        diner API each return a different total depending on when the quote last
        ran — and a diner who changed address keeps a stale fee. Passed in, it
        exists only for the one call that has a reason to know it.

        `address` IS WHERE THE FOOD IS GOING, and it is a parameter for the same
        reason — but it is NOT a second override. Since README §146 the kitchen's
        own delivery fee is a RATE PER KILOMETRE, so the charge depends on the
        journey, and this is the one place it is worked out: the caller hands
        over the address it already has, `app/delivery/pricing.py` measures it
        and multiplies, and no caller ever passes a rupee figure of its own.

        ⚠️ OMITTING IT IS NOT AN ERROR AND IS THE COMMON CASE. Every cart view
        happens before an address exists. The delivery line is then 0 and
        `CartTotals.unpriced_delivery` is true, which is what the renderers word
        as "₹10/km, once you tell me where" rather than as free delivery.
        """
        restaurant = await self._db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise CartNotFound(f"restaurant {restaurant_id} does not exist")

        items = list(cart.items) if cart is not None else []
        # ⚠️ READ OFF THE CART, NOT PASSED IN. The mode is answered before
        # checkout and stored, so every one of the six surfaces that reaches
        # these totals gets the same answer without any of them having to
        # remember to forward it — the same reason `delivery_paise_override`'s
        # docstring gives for keeping a quote OUT of the cart, applied in the
        # opposite direction: a quote is a third party's number with a TTL, and
        # this is the diner's own decision, which belongs on their cart.
        mode = cart.fulfilment_mode if cart is not None else FulfilmentMode.delivery
        # ⚠️ **"NOBODY IS DELIVERING THIS" IS NOW TRUE OF TWO MODES**, and this
        # flag means exactly that rather than naming one of them. Every renderer
        # that reads it to suppress a delivery line is correct for dine-in with
        # no change at all; `CartTotals.mode` is what the ones that need to say
        # WHICH read instead.
        takeaway = mode is not FulfilmentMode.delivery
        # `line_total_paise`, not `unit_price_paise * quantity`. The two stopped
        # being the same thing when options gained a price: the property adds
        # `options_paise`, and computing the subtotal any other way would charge
        # for add-ons in the cart view and forget them on the bill.
        subtotal = sum(i.line_total_paise for i in items)

        # Decimal, not float: this multiplies money. Rounded once over the
        # subtotal — matching agent.py — rather than per line, which would
        # accumulate a different total.
        rate = Decimal(str(restaurant.tax_rate or 0))
        inclusive = bool(getattr(restaurant, "prices_include_gst", False))
        if inclusive:
            # ⚠️ **EXTRACTED, NOT ZEROED.** The menu price already contains the
            # tax, so the taxable value is `subtotal ÷ (1 + rate)` and the tax
            # is the remainder. Setting it to zero would be the obvious
            # implementation and a filing error:
            # `app/invoicing/service.py` builds a real tax invoice from
            # `orders.tax_paise`, splits it CGST/SGST and prints it under the
            # restaurant's own GSTIN.
            #
            # ⚠️ AND THE SUBTRACTION, NOT `subtotal × rate ÷ (1 + rate)`
            # DIRECTLY. Both are algebraically the same; only this one
            # guarantees `taxable + tax == subtotal` to the paisa, and an
            # invoice whose parts do not sum to its own line total is one a
            # tax officer asks about.
            taxable = (Decimal(subtotal) / (Decimal(1) + rate)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
            tax = subtotal - int(taxable)
        else:
            tax = int(
                (Decimal(subtotal) * rate).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        # ⚠️ NULL UNLESS THE PER-KM PATH SETS THEM, INCLUDING ON AN EMPTY CART.
        # `unpriced_delivery` means "a charge is coming once we know where" —
        # on an empty cart nothing is coming, so a rate here would put "₹10/km"
        # under a cart with nothing in it.
        delivery_per_km: int | None = None
        delivery_km: float | None = None

        # An empty cart is never charged for delivery, quote or no quote —
        # there is nothing to carry, and the override must not resurrect a fee
        # the flat path would not have charged either.
        if not items:
            delivery = 0
        elif takeaway:
            # ⚠️ **BEFORE `self_delivery`, AND THE ORDER IS THE WHOLE POINT.**
            # Both branches below are wrong for a collection and neither could
            # be talked out of it from the outside: the per-km arm IGNORES
            # `delivery_paise_override` on purpose (see directly below), so a
            # caller cannot zero the fee by passing one, and the final `else`
            # bills a flat `delivery_fee_paise` with nothing to check it
            # against. The only way to charge nothing is to answer first.
            #
            # ⚠️ **AND `delivery_per_km` STAYS `None`, WHICH IS THE REAL WORK
            # HERE.** `unpriced_delivery` is `delivery_per_km_paise is not None
            # and delivery_km is None` — true of a takeaway cart at any kitchen
            # with a rate configured, which is every kitchen. Left set, every
            # renderer prints "Delivery ₹10/km — added once you share your
            # address" on an order nobody is delivering, and `settled()`
            # downgrades the pay button to "Place order" on a total that is
            # exact. Clearing the rate is what makes all of that fall out
            # correctly, at the source, rather than teaching six renderers a
            # new case. Same reasoning as the empty cart directly above.
            delivery = 0
        elif restaurant.self_delivery:
            # ⚠️ THE RESTAURANT'S OWN RIDER, SO THE OVERRIDE IS IGNORED ON
            # PURPOSE. An override only ever carries a COURIER's quote, and
            # there is no courier on this path — honouring one here would bill
            # a diner an aggregator's price for a delivery the kitchen is doing
            # itself. Checked before the override rather than after, so the
            # ordering states the precedence rather than relying on no caller
            # ever passing one.
            #
            # ⚠️ AND IGNORING IT COSTS NOTHING NOW THAT THIS IS ARITHMETIC. A
            # courier's quote had to be honoured because asking again produced a
            # different number; `rate × distance` does not. The confirmation a
            # diner tapped and the bill this computes are the same journey and
            # therefore the same figure, so `place` re-deriving it cannot
            # disagree with what they agreed to. What the override still does on
            # this path is upstream: it tells `navigation._price_delivery` the
            # fee has already been shown, so nobody is asked twice.
            #
            # NULL rate and no address both mean 0 — see
            # `pricing.self_delivery_fee_paise`. Charging a diner an invented
            # number is worse than charging nothing; the fields below are how a
            # screen tells the two apart.
            per_km = restaurant.self_delivery_per_km_paise
            delivery_km = journey_km(restaurant, address)
            delivery = self_delivery_fee_paise(restaurant, delivery_km)
            delivery_per_km = int(per_km) if per_km else None
        elif delivery_paise_override is not None:
            delivery = max(0, int(delivery_paise_override))
        else:
            delivery = int(restaurant.delivery_fee_paise or 0)
        # ⚠️ FLAT, PER ORDER, AND NOT SCALED BY ANYTHING. A percentage would
        # make this a commission — a different commercial relationship and a
        # different conversation with a restaurant. Two figures since §187, one
        # per fulfilment mode, and `platform_fee_for` is the only place they are
        # chosen between.
        #
        # ⚠️ **AND THE MODE COMES FROM `takeaway` ABOVE, WHICH WAS READ OFF THE
        # CART.** The fee now depends on the same answer the delivery line does,
        # so a surface that forwarded a mode of its own could quote ₹5 on an
        # order being delivered. Nothing forwards it; this function reads it.
        #
        # Not charged on an empty cart, for delivery's reason directly above:
        # there is no order to charge for.
        # ⚠️ TWO NUMBERS, BECAUSE THE FEE AND THE CHARGE FOR IT ARE NOW
        # DIFFERENT QUESTIONS. `platform_fee` is what NOKVO earns; `service` is
        # what the diner is billed, which is nothing when the kitchen has
        # chosen to cover it. Both are zero on an empty cart for delivery's
        # reason above: there is no order to charge for.
        platform_fee = 0 if not items else platform_fee_for(mode)
        borne = bool(restaurant.fee_borne_by_restaurant)

        if mode is FulfilmentMode.dine_in:
            # ⚠️ **ONCE PER SITTING, AND DERIVED RATHER THAN MARKED.** A table's
            # second round owes NOKVO nothing: the fee was taken on the first.
            # The obvious shape is a column on the sitting that `place_order`
            # stamps — and it was written and then removed, because such a
            # marker has to be CLEARED by every path that undoes the round it
            # was charged on: a staff cancellation, the sweeper's unpaid expiry,
            # and a refund. Three writers, each of which could forget, and a
            # table eats free when one does.
            #
            # Asking the orders instead cannot drift from them. A cancelled
            # round stops counting the moment it is cancelled, with no code
            # anywhere to remember that it should.
            if cart is not None and cart.table_sitting_id is not None:
                charged = await self._db.scalar(
                    select(func.count())
                    .select_from(Order)
                    .where(
                        Order.table_sitting_id == cart.table_sitting_id,
                        Order.status != OrderStatus.cancelled,
                        Order.service_paise > 0,
                    )
                )
                if charged:
                    platform_fee = 0
            # ⚠️ **AND A SMALL ROUND CARRIES NOTHING AT ALL** — see
            # `DINE_IN_FEE_FROM_PAISE`. Checked AFTER the once-per-sitting
            # question rather than before it, so a table whose ₹900 mains
            # already paid the fee is not asked again just because the dessert
            # round is small. Both branches only ever zero the fee, so their
            # order cannot produce a double charge — but it can produce a double
            # MISS, and this is the one that would read as correct.
            if subtotal <= DINE_IN_FEE_FROM_PAISE:
                platform_fee = 0
            # ⚠️ **AND THE DINER IS NEVER CHARGED IT, WHATEVER THE KITCHEN'S
            # SWITCH SAYS.** §185 gave a restaurant the choice of bearing the
            # fee on delivery and collection; on dine-in there is no choice,
            # which is a commercial term and not a bug. `borne` is forced here
            # rather than at the call sites that read it, so the order freezes
            # the truth and every screen stays silent about a fee nobody paid.
            borne = True

        service = 0 if borne else platform_fee

        minimum = int(restaurant.min_order_paise or 0)
        if mode is FulfilmentMode.dine_in:
            # ⚠️ **NO MINIMUM ON A SITTING, AND THIS WAS FOUND BY A TEST RATHER
            # THAN BY DESIGN.** `min_order_paise` asks whether an order is worth
            # fulfilling: a ₹120 delivery costs more in rider than it earns.
            # Dine-in has no dispatch to justify — the kitchen is already
            # serving this table — and rounds are small by nature: a table that
            # has just spent ₹440 on mains was being refused a ₹120 dessert
            # round, which is a refusal no waiter would ever make.
            #
            # Zeroed here rather than branched around in `place_order`, so that
            # `meets_minimum` is true and every renderer that would otherwise
            # print "₹200 minimum" stays silent without being taught the mode.
            #
            # Collections keep their minimum: the kitchen still cooks a separate
            # order for somebody who is not there, which is what §169 priced.
            minimum = 0

        return CartTotals(
            subtotal_paise=subtotal,
            tax_paise=tax,
            delivery_paise=delivery,
            service_paise=service,
            platform_fee_paise=platform_fee,
            # ⚠️ THE TAX IS ADDED ONLY WHEN IT WAS NOT ALREADY IN THE PRICE.
            # On an inclusive menu `subtotal` carries it, so adding `tax` here
            # would charge it twice — the one bug in this whole change that a
            # diner would notice and nobody would be able to explain.
            total_paise=subtotal + (0 if inclusive else tax) + delivery + service,
            tax_included=inclusive,
            item_count=sum(i.quantity for i in items),
            meets_minimum=subtotal >= minimum,
            minimum_paise=minimum,
            delivery_per_km_paise=delivery_per_km,
            delivery_km=delivery_km,
            takeaway=takeaway,
            mode=mode,
            table_sitting_id=cart.table_sitting_id if cart is not None else None,
            fee_borne_by_restaurant=borne,
        )

    # ------------------------------------------------------------ write paths
    async def add_item(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        menu_item_id: int,
        quantity: int = 1,
        customizations: dict[str, str] | None = None,
        *,
        require_complete: bool = True,
    ) -> CartItem:
        """Add a line, or increase the matching line's quantity.

        Matching means same item AND same customizations AND same diner, which
        is what `variant_key` plus `added_by_wa_id` encodes — "paneer tikka
        mild" does not absorb into "paneer tikka hot", and at a shared table
        Alice's biryani does not absorb into Bob's.

        ⚠️ **THAT LAST CLAUSE IS NOT COSMETIC.** Widening `uq_cart_line` alone
        would not have been enough: the lookup below is what actually finds the
        line to increment, and without the diner in its WHERE it would find the
        OTHER diner's line and merge into it — crediting Bob's dish to Alice,
        charging it once, and sending one plate to a table expecting two.
        """
        self._check_quantity(quantity)
        customizations = customizations or {}
        item = await self._owned_menu_item(restaurant_id, menu_item_id)
        if not item.available:
            raise MenuItemUnavailable(f"{item.name} is not available right now")
        # The new-line case. The merge case re-checks below against the total
        # the line would reach, which is a different number.
        _check_portions(item, quantity)

        # PRICED HERE, FROM THE DATABASE, BEFORE ANYTHING IS WRITTEN. The caller
        # handed us option IDS; `price_options` reads `menu_options` to find out
        # what they cost, refuses any that do not belong to this dish, and
        # refuses a group left outside its own min/max. Same rule as
        # `unit_price_paise` one line down — the database is authoritative and
        # no caller may supply an amount.
        priced = await price_options(
            self._db,
            menu_item_id,
            customizations,
            require_complete=require_complete,
        )

        cart = await self.get_cart(restaurant_id, diner_wa_id, create=True)
        assert cart is not None  # create=True either returns or raises
        key = variant_key_for(customizations)

        # On a personal cart this is the cart's one diner; on a table's cart it
        # is whoever is adding. Either way it is the fourth column of
        # `uq_cart_line`, so the merge must be scoped by it.
        added_by = diner_wa_id if cart.table_sitting_id is not None else ""
        existing = (
            await self._db.execute(
                select(CartItem).where(
                    CartItem.cart_id == cart.id,
                    CartItem.menu_item_id == menu_item_id,
                    CartItem.variant_key == key,
                    CartItem.added_by_wa_id == added_by,
                ).with_for_update()
            )
        ).scalar_one_or_none()

        if existing is not None:
            self._check_quantity(existing.quantity + quantity)
            # ⚠️ AGAINST THE TOTAL THE LINE WOULD REACH, not against the
            # increment. "Add one more" to a line already holding 3 asks the
            # kitchen for 4, and checking the 1 would wave through a line that
            # cannot be served — the one case where adding one at a time would
            # pass a test that adding four at once fails.
            _check_portions(item, existing.quantity + quantity)
            existing.quantity += quantity
            # Re-snapshot: the diner is being shown a new total right now, so it
            # should reflect today's menu price rather than the price at first add.
            # The options are re-priced for the same reason — an add-on whose
            # price changed this morning should charge this morning's price.
            existing.unit_price_paise = item.price_paise
            existing.options_paise = priced.options_paise
            existing.options = priced.snapshot
            await self._finish()
            await self._db.refresh(existing)
            await self._refresh_cart(cart.id)
            return existing

        line = CartItem(
            cart_id=cart.id,
            menu_item_id=menu_item_id,
            quantity=quantity,
            unit_price_paise=item.price_paise,  # database is authoritative
            options_paise=priced.options_paise,  # so is this
            options=priced.snapshot,
            variant_key=key,
            customizations=customizations,
            added_by_wa_id=added_by,
        )
        # SAVEPOINT for the same reason as `IdempotencyGuard.claim`: losing this
        # race is expected, and a session-wide rollback would expire every object
        # the caller holds, turning a benign retry into a MissingGreenlet on the
        # next attribute access.
        savepoint = await self._db.begin_nested()
        self._db.add(line)
        try:
            await savepoint.commit()
        except IntegrityError:
            # A concurrent delivery inserted the same line first. Fold into it
            # instead of failing the diner's request.
            await savepoint.rollback()
            return await self.add_item(
                restaurant_id,
                diner_wa_id,
                menu_item_id,
                quantity,
                customizations,
                require_complete=require_complete,
            )
        await self._finish()
        await self._db.refresh(line)
        await self._refresh_cart(cart.id)
        return line

    async def add_items_atomic(self, restaurant_id: int, diner_wa_id: str, commands) -> None:
        """One validated batch, including variant merges, or no changes."""
        service = CartService(self._db, autocommit=False)
        async with self._db.begin_nested():
            for command in commands:
                await service.add_item(
                    restaurant_id, diner_wa_id, command.menu_item_id,
                    command.quantity, command.customizations,
                )
        await self._finish()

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

    async def abandon_cart(self, restaurant_id: int, diner_wa_id: str) -> Cart | None:
        """Close the active cart without deleting a thing. The undo primitive.

        Status, not deletion, is what makes putting it back a one-field write:
        the lines, their prices, their variants and their options are all
        exactly where they were. `uq_active_cart_per_diner` is partial, so a
        closed cart stops blocking the next one — see `mark_ordered`.
        """
        cart = await self.get_cart(restaurant_id, diner_wa_id)
        if cart is None:
            return None
        cart.status = CartStatus.abandoned
        await self._finish()
        return cart

    async def restore_cart(
        self, restaurant_id: int, diner_wa_id: str, cart_id: int
    ) -> int | None:
        """Put an abandoned cart back. `None` when that is no longer possible.

        ⚠️ OWNERSHIP IS RECHECKED, NOT TRUSTED. `cart_id` arrives from a button
        id that has been sitting in a diner's chat history, so it is an
        argument like any other: a cart belonging to another diner or another
        restaurant must not be restorable by holding its number.

        Refuses once a NEW cart has real lines in it. Two active carts cannot
        exist — the partial unique index sees to that — and silently merging
        somebody's fresh order into a resurrected one is a worse outcome than
        telling them the old one is gone.
        """
        cart = await self._db.get(Cart, cart_id)
        if (
            cart is None
            or cart.restaurant_id != restaurant_id
            or cart.diner_wa_id != diner_wa_id
            or cart.status is not CartStatus.abandoned
        ):
            return None

        current = await self.get_cart(restaurant_id, diner_wa_id)
        if current is not None:
            if current.items:
                return None
            # An empty active cart is a placeholder some read path created. It
            # holds nothing, and it is the only thing standing between the
            # diner and their order.
            await self._db.delete(current)
            await self._db.flush()

        cart.status = CartStatus.active
        await self._finish()
        await self._refresh_cart(cart.id)
        return len(cart.items)

    async def mark_abandoned(
        self, restaurant_id: int, diner_wa_id: str
    ) -> list[tuple[int, str]]:
        """Close a cart the diner walked away from, freeing the active slot.

        Returns `(quantity, dish name)` for each line dropped, so the diner can
        be TOLD what was forgotten. A cart that silently empties itself between
        two messages is indistinguishable from a bug, and the diner is the one
        person who cannot check.

        Not a delete, for `mark_ordered`'s reason and one more: an abandoned
        cart with its lines intact is the only record of what somebody nearly
        bought, which is the first thing worth knowing about a drop-off.
        """
        cart = await self.get_cart(restaurant_id, diner_wa_id)
        if cart is None:
            return []
        lines = list(cart.items)
        dropped: list[tuple[int, str]] = []
        if lines:
            # One query rather than `await db.get` per line. The names are
            # needed only for a sentence, so a dish deleted mid-cart drops out
            # of the description instead of raising — the cart is closing
            # either way.
            names = dict(
                (
                    await self._db.execute(
                        select(MenuItem.id, MenuItem.name).where(
                            MenuItem.id.in_([line.menu_item_id for line in lines])
                        )
                    )
                ).all()
            )
            dropped = [
                (line.quantity, names[line.menu_item_id])
                for line in lines
                if line.menu_item_id in names
            ]
        cart.status = CartStatus.abandoned
        await self._finish()
        return dropped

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
            or cart.status is not CartStatus.active
        ):
            # A different tenant, or a closed cart.
            raise CartItemNotFound(f"cart item {cart_item_id} not found")

        if cart.table_sitting_id is not None:
            # ⚠️ **ON A SHARED CART, OWNERSHIP IS A SEAT — AND GETTING THIS
            # WRONG MEANT NOBODY AT A TABLE COULD CHANGE ANYTHING.** A table's
            # cart carries the `''` sentinel in `diner_wa_id`, so the check
            # below compared `'' != '919…'` and raised `CartItemNotFound` for
            # every removal and every quantity change by every diner — including
            # the one who added the line. §190 shipped with that: its tests only
            # ever ADDED to a shared cart and placed it, so nothing exercised
            # the two paths that go through here, and the symptom was a silent
            # refusal rather than an error anybody would see.
            #
            # ⚠️ **AND ANY DINER AT THE SITTING MAY CHANGE ANY LINE**, which is
            # a decision and not a shortcut: people sharing one bill at one
            # table are not strangers, and a form whose quantity dropdowns only
            # worked on your own dishes would silently ignore half of what
            # somebody set. `app/cart/resolver.py` makes the matching decision
            # about what "it" means, and narrows to the asker's own lines FIRST
            # so this permission never has to be guessed at from a pronoun.
            if await self.seated_at(restaurant_id, diner_wa_id) != (
                cart.table_sitting_id
            ):
                raise CartItemNotFound(f"cart item {cart_item_id} not found")
        elif cart.diner_wa_id != diner_wa_id:
            # A personal cart belonging to somebody else.
            raise CartItemNotFound(f"cart item {cart_item_id} not found")
        return line
