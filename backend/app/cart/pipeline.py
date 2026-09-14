"""The one path from a diner's message to a cart mutation.

    message -> IntentRouter -> operation -> extraction -> resolution
            -> validation -> CartService -> outcome

Everything upstream of `CartService` only ever *proposes*. The model contributes
an intent label and, through extraction, the diner's own words. It never
supplies a menu id, never supplies a price, and never reaches the database.

Two properties are enforced here rather than trusted:

**A non-mutating intent cannot mutate.** `operation_for` returns None for every
intent outside the mapping table, and that branch returns before any service
call exists. A price question cannot change a cart by any path through this
module.

**An unresolved reference cannot mutate.** The executor is only reachable with a
`Resolution` whose outcome is `resolved`; ambiguity and not-found return a
question instead. This is the rule the v5 benchmark showed mattering most —
"make it one" against two biryanis has no right answer, and answering anyway
tells the diner something false happened to their order.

Destructive operations get one extra gate on top: `CART_CLEAR` always requires
explicit confirmation, because unlike a wrong add it cannot be undone by the
diner noticing and correcting it.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cart.commands import (
    CartAdd,
    CartClear,
    CartCommand,
    CartOperation,
    CartRemove,
    CartUpdate,
    mutates,
)
from app.cart.errors import CartError
from app.cart.infer import infer_options
from app.cart.options import groups_for
from app.cart.extract import extract_item_reference, propose
from app.cart.intents import UNIMPLEMENTED, operation_for
from app.cart.reconcile import may_apply, reconcile
from app.cart.resolver import Outcome, ReferentResolver, Resolution
from app.cart.service import CartService, CartTotals
from app.models.messaging import DinerSession
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Intent

log = logging.getLogger("nokvo.cart.pipeline")


class Effect(str, enum.Enum):
    """What actually happened. The benchmark scores against this."""

    mutated = "MUTATED"
    # Understood, but deliberately not executed. The safe outcomes.
    needs_clarification = "NEEDS_CLARIFICATION"
    needs_confirmation = "NEEDS_CONFIRMATION"
    # Nothing to do: a question, a greeting, anything non-transactional.
    no_mutation = "NO_MUTATION"
    # Resolved a dish that asks questions. NOTHING WAS ADDED — the diner is
    # shown the card and the cart is untouched, which is the same rule the tap
    # path has always followed: "a customizable dish is SHOWN and asked about;
    # it is not added until … so a diner who abandons the question does not end
    # up with a line they never confirmed."
    needs_options = "NEEDS_OPTIONS"
    not_supported = "NOT_SUPPORTED"
    rejected = "REJECTED"


@dataclass
class CartOutcome:
    effect: Effect
    intent: Intent
    command: CartCommand | None = None
    resolution: Resolution | None = None
    # A sentence the response layer can send verbatim, or build on.
    message: str | None = None
    candidates: list[str] = field(default_factory=list)
    totals: CartTotals | None = None
    error: str | None = None
    # Set when cart state overrode the router's intent. Kept on the outcome so a
    # correction shows up in logs and can be counted by the benchmark, rather
    # than the router quietly appearing more accurate than it is.
    corrected_from: Intent | None = None
    #: Set with `Effect.needs_options`: the dish to ask about, and the options
    #: its wording suggests. The suggestion is PRE-TICKED, never applied — see
    #: `app/cart/infer.py`.
    needs_options_item_id: int | None = None
    inferred: dict[str, str] = field(default_factory=dict)
    #: A confirmation was heard ALONGSIDE whatever else this message did, so the
    #: caller should show the cart once it has applied the outcome above.
    #:
    #: ⚠️ ONLY EVER A REQUEST TO SHOW THE CART, NEVER TO PLACE AN ORDER. It
    #: resolves to `CartNavigation.summary`, whose "Place order" button is what
    #: actually opens the flow — so a misheard confirmation costs a diner one
    #: look at their own cart. Voice is the reason it exists: speech puts a
    #: whole order and its confirmation in one utterance, and
    #: `simple_confirmation` is the weakest intent in the taxonomy.
    then_checkout: bool = False

    @property
    def mutated(self) -> bool:
        return self.effect is Effect.mutated


#: Intents that mean "I am done, take the order". `simple_confirmation` is the
#: bare agreement the classifier already knows; the order-level ones are here
#: because a diner who says "place the order" at the end of a voice note has
#: confirmed whether or not the router called it an agreement.
CONFIRMING = frozenset({Intent.simple_confirmation})


def confirms(decision: RoutingDecision) -> bool:
    """Did this message confirm the order, as its primary OR a secondary intent?

    ⚠️ `decision.intents` IS READ AS CONTRACT HERE. `app/router/schemas.py`
    files it under diagnostics, which was true while nothing acted on it. One
    caller does now, and only for voice — see `CartPipeline.handle`.
    """
    return decision.intent in CONFIRMING or any(
        found in CONFIRMING for found in decision.intents
    )


class CartPipeline:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._service = CartService(db)
        self._resolver = ReferentResolver(db)

    async def handle(
        self,
        decision: RoutingDecision,
        message: str,
        restaurant_id: int,
        diner_wa_id: str,
        *,
        confirmed: bool = False,
        voice: bool = False,
    ) -> CartOutcome:
        """Apply one classified message, then note any confirmation riding along.

        ⚠️ **THE SECONDARY INTENTS ARE READ HERE AND ONLY FOR VOICE.** Everything
        below this method still applies exactly ONE operation, which is the
        invariant this module exists to hold — a typed message is unchanged by
        this wrapper, because a person typing sends one thought at a time.

        Speech does not work that way. "two butter naans, a paneer tikka, and
        that's it, place the order" is a multi-item order AND a confirmation in
        one breath, and `decision.intents` already carries the second one — it
        was classified all along and thrown away as diagnostics. This reads it
        and asks the caller to show the cart afterwards. It does not place
        anything, and it cannot: see `CartOutcome.then_checkout`.
        """
        outcome = await self._handle(
            decision, message, restaurant_id, diner_wa_id,
            confirmed=confirmed, voice=voice,
        )
        if voice and not outcome.then_checkout:
            outcome.then_checkout = confirms(decision)
        return outcome

    async def _handle(
        self,
        decision: RoutingDecision,
        message: str,
        restaurant_id: int,
        diner_wa_id: str,
        *,
        confirmed: bool = False,
        voice: bool = False,
    ) -> CartOutcome:
        """Apply one classified message. Returns what happened and why."""
        intent = decision.intent

        from app.cart import batch
        if batch.enabled(restaurant_id, voice=voice):
            if intent is Intent.multi_item_order:
                return await batch.handle(self._db, decision, message, restaurant_id, diner_wa_id)
            if intent in (Intent.simple_cart_add, Intent.unknown):
                resumed = await batch.clarify(self._db, restaurant_id, diner_wa_id, message)
                if resumed is not None:
                    return resumed
            if intent is Intent.simple_cart_add:
                return await batch.handle(self._db, decision, message, restaurant_id, diner_wa_id)

        operation = operation_for(intent)
        cart = None
        corrected_from: Intent | None = None

        # Cart state can settle what the classifier could not see. `may_apply`
        # is a pure regex pre-check, so a message with none of the markers keeps
        # its old fast path and does no database work at all.
        if may_apply(message, intent, operation):
            cart = await self._service.get_cart(restaurant_id, diner_wa_id)
            reference = extract_item_reference(message)
            revised = reconcile(
                intent,
                operation,
                message,
                reference,
                await self._resolver.cart_line_names(cart),
                [i.name for i in await self._resolver.menu_items(restaurant_id)],
            )
            if revised is not operation:
                log.info(
                    "reconciled %s: %s -> %s (%r)",
                    intent.value,
                    operation.value if operation else "none",
                    revised.value if revised else "none",
                    message[:60],
                )
                corrected_from, operation = intent, revised

        if operation is None:
            if intent in UNIMPLEMENTED:
                return CartOutcome(
                    Effect.not_supported,
                    intent,
                    message="I can't do that one yet.",
                )
            # Questions, greetings, recommendations. No cart code runs.
            return CartOutcome(Effect.no_mutation, intent)

        proposal = propose(message, operation)

        if proposal.operation is CartOperation.clear:
            return await self._clear(intent, restaurant_id, diner_wa_id, confirmed)

        if proposal.operation is CartOperation.update and proposal.quantity is None:
            # "make it" with no number. Understood, unperformable.
            return CartOutcome(
                Effect.needs_clarification,
                intent,
                message="How many would you like?",
                corrected_from=corrected_from,
            )

        if cart is None:
            cart = await self._service.get_cart(restaurant_id, diner_wa_id)
        resolution = await self._resolver.resolve(
            proposal, restaurant_id, diner_wa_id, cart
        )

        if not resolution.ok:
            return self._refuse(intent, resolution, corrected_from)

        command = self._command_for(proposal, resolution)
        if command is None:  # unreachable via `operation_for`, kept explicit
            return CartOutcome(Effect.no_mutation, intent, resolution=resolution)

        return await self._execute(
            intent, command, resolution, restaurant_id, diner_wa_id, corrected_from
        )

    # -------------------------------------------------------------- internals
    def _refuse(
        self,
        intent: Intent,
        resolution: Resolution,
        corrected_from: Intent | None = None,
    ) -> CartOutcome:
        """Every non-resolved outcome, turned into a question. Never a mutation."""
        if resolution.outcome is Outcome.ambiguous:
            options = " or ".join(resolution.candidates)
            return CartOutcome(
                Effect.needs_clarification,
                intent,
                resolution=resolution,
                candidates=resolution.candidates,
                message=f"Which would you like — {options}?",
                corrected_from=corrected_from,
            )
        if resolution.outcome is Outcome.empty_cart:
            return CartOutcome(
                Effect.needs_clarification,
                intent,
                resolution=resolution,
                message="Your cart is empty — shall I show you the menu?",
                corrected_from=corrected_from,
            )
        return CartOutcome(
            Effect.needs_clarification,
            intent,
            resolution=resolution,
            message="I couldn't tell which item you meant — which one?",
            corrected_from=corrected_from,
        )

    @staticmethod
    def _quantity_for(proposal, resolution: Resolution, default: int | None) -> int | None:
        """The count, with dish-name digits discounted.

        "chicken 65 chahiye" has a number in it that is part of the dish, not a
        quantity — extraction cannot tell, because it does not know the menu.
        Here the item is resolved, so a number that appears in its name is
        clearly not a count and the message is treated as not stating one.
        """
        quantity = proposal.quantity
        if quantity is None or not resolution.item_name:
            return quantity or default
        if str(quantity) in resolution.item_name.split():
            return default
        return quantity

    @staticmethod
    def _command_for(proposal, resolution: Resolution) -> CartCommand | None:
        if proposal.operation is CartOperation.add:
            return CartAdd(
                menu_item_id=resolution.menu_item_id,
                quantity=CartPipeline._quantity_for(proposal, resolution, 1) or 1,
                customizations=proposal.customizations,
                # Still the diner's words. `_execute` turns them into option
                # ids once it can see the dish, and only to pre-tick.
                modifier_text=proposal.modifier_text,
            )
        if proposal.operation is CartOperation.update:
            return CartUpdate(
                cart_item_id=resolution.cart_item_id, quantity=proposal.quantity
            )
        if proposal.operation is CartOperation.remove:
            return CartRemove(cart_item_id=resolution.cart_item_id)
        return None

    async def _clear(
        self, intent: Intent, restaurant_id: int, diner_wa_id: str, confirmed: bool
    ) -> CartOutcome:
        if not confirmed:
            # The one operation with no cheap undo. Always ask, even when the
            # reference is perfectly unambiguous.
            return CartOutcome(
                Effect.needs_confirmation,
                intent,
                command=CartClear(),
                message="Clear your whole cart? Reply yes to confirm.",
            )
        removed = await self._service.clear_cart(restaurant_id, diner_wa_id)
        cart = await self._service.get_cart(restaurant_id, diner_wa_id)
        return CartOutcome(
            Effect.mutated,
            intent,
            command=CartClear(),
            message=f"Cleared {removed} item(s) from your cart.",
            totals=await self._service.calculate_totals(cart, restaurant_id),
        )

    async def _execute(
        self,
        intent: Intent,
        command: CartCommand,
        resolution: Resolution,
        restaurant_id: int,
        diner_wa_id: str,
        corrected_from: Intent | None = None,
    ) -> CartOutcome:
        try:
            if isinstance(command, CartAdd):
                # ASK BEFORE ADDING, exactly as a tap does. Until this existed a
                # typed "add a burrito" walked straight past the dish's
                # questions — and once a group was required, `price_options`
                # refused it outright, so the diner got an error instead of the
                # choice they were entitled to.
                groups = await groups_for(self._db, command.menu_item_id)
                if groups:
                    return CartOutcome(
                        Effect.needs_options,
                        intent,
                        command=command,
                        resolution=resolution,
                        corrected_from=corrected_from,
                        needs_options_item_id=command.menu_item_id,
                        inferred=infer_options(groups, command.modifier_text),
                    )

                await self._service.add_item(
                    restaurant_id,
                    diner_wa_id,
                    command.menu_item_id,
                    command.quantity,
                    command.customizations,
                )
                text = f"Added {command.quantity} × {resolution.item_name}."
            elif isinstance(command, CartUpdate):
                await self._service.update_item_quantity(
                    restaurant_id, diner_wa_id, command.cart_item_id, command.quantity
                )
                text = f"{resolution.item_name} is now {command.quantity}."
            elif isinstance(command, CartRemove):
                name = await self._service.remove_item(
                    restaurant_id, diner_wa_id, command.cart_item_id
                )
                text = f"Removed {name}."
            else:  # pragma: no cover — guarded by _command_for
                return CartOutcome(Effect.no_mutation, intent, command=command)
        except CartError as exc:
            # A domain refusal is a full rollback, so nothing changed.
            log.info("cart command refused: %s", exc)
            return CartOutcome(
                Effect.rejected,
                intent,
                command=command,
                resolution=resolution,
                error=str(exc),
                message=str(exc),
                corrected_from=corrected_from,
            )

        await self._remember(restaurant_id, diner_wa_id, resolution, command)
        cart = await self._service.get_cart(restaurant_id, diner_wa_id)
        return CartOutcome(
            Effect.mutated,
            intent,
            command=command,
            resolution=resolution,
            message=text,
            totals=await self._service.calculate_totals(cart, restaurant_id),
            corrected_from=corrected_from,
        )

    async def _remember(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        resolution: Resolution,
        command: CartCommand,
    ) -> None:
        """Update conversation memory so the NEXT "it" resolves.

        Written only after a successful mutation: remembering an item the diner
        was refused would make the following pronoun resolve to something that
        never happened.
        """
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

        session.last_referenced_menu_item_id = resolution.menu_item_id
        if isinstance(command, CartAdd):
            session.last_added_menu_item_id = resolution.menu_item_id
        elif isinstance(command, CartRemove):
            # The item is gone; pointing "it" at it would resolve to nothing.
            if session.last_added_menu_item_id == resolution.menu_item_id:
                session.last_added_menu_item_id = None
            session.last_referenced_menu_item_id = None
        session.last_operation = command.kind
        await self._db.commit()


def command_mutates(command: CartCommand | None) -> bool:
    return command is not None and mutates(command)
