"""`/api/diner/*` — the server-to-server surface the WhatsApp agent calls.

This is what makes there be exactly one cart implementation. The demo agent is
stdlib-only by deliberate decision (README: it survives until App Review
clears), so it cannot import SQLAlchemy and call `CartService` directly. Rather
than let it keep a second, divergent cart in process memory, it calls this over
HTTP with `urllib.request` and stays dependency-free.

Not authenticated as a *diner*. The caller is our own agent process, holding a
shared secret; the diner's identity is the WhatsApp id in the payload, which
Meta authenticated before the webhook fired and `webhook.py` verified by
signature. Adding a second notion of diner login here would be inventing an
authentication problem nobody has.

`POST /message` runs the whole pipeline — idempotency claim, routing,
extraction, resolution, validation, execution — and returns what happened. The
agent decides how to word it; this decides what is true.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import FulfilmentMode
from app.cart.errors import CartError
from app.cart.idempotency import IdempotencyGuard
from app.cart.intents import ORDER_LEVEL
from app.cart.pipeline import CartOutcome, CartPipeline, Effect
from app.cart.service import CartService
from app.chat.composer import ReplyComposer
from app.core.config import settings
from app.core.db import get_session
from app.models.menu import MenuCategory, MenuItem
from app.models.messaging import MessageStatus
from app.models.restaurant import Restaurant
from app.orders.lifecycle import CancelDecision, OrderLifecycle
from app.orders.popularity import (
    POPULAR_BUDGET_SECONDS,
    POPULAR_LIMIT,
    most_ordered,
)
from app.orders.service import (
    BelowMinimum,
    NotAdmissible,
    EmptyCart,
    OrderError,
    OrderService,
)
from app.router.service import IntentRouter, get_router
from app.router.taxonomy import Intent
from app.taste import consent, signals

log = logging.getLogger("nokvo.api.diner")

router = APIRouter(prefix="/api/diner", tags=["diner"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
RouterDep = Annotated[IntentRouter, Depends(get_router)]


async def require_agent_key(
    x_nokvo_diner_key: Annotated[str | None, Header()] = None,
) -> None:
    """Fail closed. An unset secret refuses everything rather than allowing it."""
    if not settings.diner_api_key:
        log.error("diner_api_key is unset; refusing /api/diner request")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Diner API is not configured."
        )
    # Constant-time: this guards cart mutation, and a timing oracle on a shared
    # secret is cheap to avoid.
    if not x_nokvo_diner_key or not secrets.compare_digest(
        x_nokvo_diner_key, settings.diner_api_key
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid agent key.")


AgentAuth = Depends(require_agent_key)


class MessageIn(BaseModel):
    # The tenant is addressed by slug because that is what `menu.json` carries
    # (`restaurant_id: "rest_demo_001"`), so the agent needs no id mapping.
    restaurant_slug: str = Field(min_length=1, max_length=64)
    diner_wa_id: str = Field(min_length=1, max_length=32)
    message: str = Field(min_length=1, max_length=4000)
    #: Whether the caller renders navigation intents itself. WhatsApp does;
    #: the diner API does not. See `TAPPABLE_INTENTS`.
    rich_surface: bool = False
    # WhatsApp's `messages[].id`. Optional so a caller without one — a console
    # test, a replay — can still drive the pipeline; when absent no dedupe is
    # possible and the caller is trusted not to retry.
    provider_message_id: str | None = Field(default=None, max_length=200)
    confirmed: bool = False
    # Which order the diner picked, when they were shown several and tapped one.
    # Narrows the candidates; it does not bypass any check — a tapped code still
    # has to be this diner's, at this restaurant, and still cancellable.
    order_code: str | None = Field(default=None, max_length=16)
    #: This message was spoken, not typed — `messaging/inbox.py` transcribed it
    #: and rewrote it into a text message before it reached here. The ONLY thing
    #: it changes is that secondary intents are read (see `CartPipeline.handle`)
    #: and that multi-item extraction is on regardless of `ORDERING_BATCH_ENABLED`.
    voice: bool = False


class LineOut(BaseModel):
    cart_item_id: int
    menu_item_id: int
    name: str
    quantity: int
    unit_price_paise: int
    line_total_paise: int
    customizations: dict[str, str] = Field(default_factory=dict)

    #: Who put this line in the cart, on a shared table (§190). `""` — the
    #: cart's own sentinel — on every personal cart.
    #:
    #: ⚠️ **CARRIED FOR THE REASON `TotalsOut` STATES BELOW: A FIELD THE
    #: RENDERER READS HAS TO EXIST ON BOTH SHAPES.** `render.cart_summary` is
    #: handed these objects by `CartNavigation` and the ORM's own `CartItem` by
    #: the checkout Flow, and the table's cart has to name each line's author in
    #: both. Without it the shared cart renders as an unattributed list — which
    #: is the one thing a table of six cannot read.
    added_by_wa_id: str = ""


class TotalsOut(BaseModel):
    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    #: ⚠️ ITS OWN FIELD, NOT ROLLED INTO THE TOTAL. `agent.py` renders this cart
    #: for the diner, and a charge that only appears as a bigger total is one
    #: they meet for the first time on the bill — which the RESTAURANT then
    #: answers a complaint about, for a fee that is not even theirs.
    service_paise: int
    total_paise: int
    #: ⚠️ CARRIED BECAUSE A RENDERER READS IT. On a menu whose prices already
    #: contain the GST, the tax is inside `subtotal_paise` rather than added to
    #: it — so a surface that lists it as another line shows a column that does
    #: not sum to the total. `app/chat/render.py` words it from this.
    tax_included: bool = False
    item_count: int
    meets_minimum: bool
    minimum_paise: int
    #: ⚠️ WHEN THIS IS SET AND `delivery_km` IS NOT, `delivery_paise` IS NOT A
    #: PRICE — IT IS A ZERO STANDING IN FOR ONE. The kitchen charges per
    #: kilometre (README §146) and a cart has no address, so the charge cannot
    #: exist yet: a renderer shows this rate and says the fee is added at the
    #: address, rather than printing "Delivery ₹0". `agent.py` and the web cart
    #: both read it.
    delivery_per_km_paise: int | None = None
    #: The distance `delivery_paise` was worked out over, when there was one.
    delivery_km: float | None = None
    #: Nobody is delivering this — the diner is collecting it.
    #:
    #: ⚠️ PART OF THE MIRROR THIS SCHEMA PROMISES BELOW, AND IT CANNOT BE
    #: DERIVED. "Not priced yet" and "free" are both readable from the two
    #: fields above; a collection and a free delivery carry identical figures,
    #: so leaving this off would make the API unable to say which one it meant
    #: — and `render.cart_summary` reads this object as readily as `CartTotals`.
    takeaway: bool = False

    #: Which of the three modes this cart is in (§190).
    #:
    #: ⚠️ **ADDED BECAUSE THE RENDERER READ IT AND THIS OBJECT DID NOT HAVE IT**,
    #: which is the failure the property below already warns about in those
    #: words. `takeaway` says "nobody is delivering this" and that became true
    #: of two modes, so the cart line that confirms the diner's choice needs to
    #: know which — telling somebody at table 7 to "collect from the restaurant"
    #: is the mistake it exists to prevent.
    #:
    #: Defaulted, so a caller constructing this by hand is unaffected.
    mode: FulfilmentMode = FulfilmentMode.delivery

    @property
    def unpriced_delivery(self) -> bool:
        """Mirrors `CartTotals.unpriced_delivery`, and MUST keep mirroring it.

        ⚠️ `app/chat/render.py:cart_summary` IS HANDED EITHER OF THESE TWO
        OBJECTS depending on who asked — `CartNavigation._view` renders through
        this schema, while the checkout Flow renders the dataclass — so a field
        the renderer reads has to exist on both. That duck-typing predates this
        property; what it cost was an `AttributeError` reaching every cart view
        the first time the renderer read something only the dataclass had.
        """
        return self.delivery_per_km_paise is not None and self.delivery_km is None


class CartOut(BaseModel):
    items: list[LineOut]
    totals: TotalsOut


class MessageOut(BaseModel):
    effect: Effect
    intent: str
    # What the router decided, surfaced so the agent can log routing alongside
    # its own behaviour without a second classification.
    model: str
    confidence: float
    duplicate: bool = False
    reply: str | None = None
    # Which model wrote `reply`, or None when it is a deterministic template.
    # Surfaced so the agent can log it and the benchmark can tell a generated
    # answer from a canned one.
    composed_by: str | None = None
    candidates: list[str] = Field(default_factory=list)
    cart: CartOut | None = None
    needs_options_item_id: int | None = None
    needs_options_quantity: int = 1
    inferred: dict[str, str] = Field(default_factory=dict)
    #: The message also confirmed the order, so the caller should show the cart
    #: after applying `effect`. Never places anything — see `CartOutcome`.
    then_checkout: bool = False


async def _restaurant(db: AsyncSession, slug: str) -> Restaurant:
    found = (
        await db.execute(select(Restaurant).where(Restaurant.slug == slug))
    ).scalar_one_or_none()
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown restaurant.")
    return found


async def _cart_out(db: AsyncSession, restaurant_id: int, diner_wa_id: str) -> CartOut:
    service = CartService(db)
    cart = await service.get_cart(restaurant_id, diner_wa_id)
    totals = await service.calculate_totals(cart, restaurant_id)

    lines: list[LineOut] = []
    if cart is not None and cart.items:
        names = {
            item.id: item.name
            for item in (
                await db.execute(
                    select(MenuItem).where(
                        MenuItem.id.in_([i.menu_item_id for i in cart.items])
                    )
                )
            )
            .scalars()
            .all()
        }
        lines = [
            LineOut(
                cart_item_id=line.id,
                menu_item_id=line.menu_item_id,
                name=names.get(line.menu_item_id, "item"),
                quantity=line.quantity,
                unit_price_paise=line.unit_price_paise,
                line_total_paise=line.line_total_paise,
                customizations=line.customizations or {},
                added_by_wa_id=line.added_by_wa_id or "",
            )
            for line in cart.items
        ]

    return CartOut(items=lines, totals=TotalsOut(**totals.__dict__))


#: ⚠️ INTENTS WHOSE ANSWER IS A THING TO TAP, AND WHOSE PROSE IS THROWN AWAY.
#:
#: `app/api/webhooks.py:_rich_reply` renders these as lists and photos and then
#: `continue`s — dropping `outcome.reply` on the floor. The composer had already
#: been paid for. Every greeting and every "show me the menu" on WhatsApp cost a
#: SECOND model call, on top of the router's, for a sentence nobody read.
#:
#: Named here rather than in `webhooks.py` because this is where the decision to
#: spend is made; `webhooks.py` imports them back so there is one list.
GREETING = "greeting"
MENU_LOOKUP = "menu_lookup"
TAPPABLE_INTENTS = frozenset({GREETING, MENU_LOOKUP})


@router.post("/message", response_model=MessageOut, dependencies=[AgentAuth])
async def handle_message(
    body: MessageIn, db: SessionDep, engine: RouterDep
) -> MessageOut:
    """Classify one diner message and apply its cart effect, exactly once."""
    restaurant = await _restaurant(db, body.restaurant_slug)

    if body.provider_message_id:
        guard = IdempotencyGuard(db)
        claimed = await guard.claim(
            body.provider_message_id, restaurant.id, body.diner_wa_id
        )
        if not claimed:
            # A retry. Report the current cart without touching it — the agent
            # may legitimately want to re-send its reply.
            return MessageOut(
                effect=Effect.no_mutation,
                intent="duplicate",
                model="none",
                confidence=1.0,
                duplicate=True,
                cart=await _cart_out(db, restaurant.id, body.diner_wa_id),
            )

    decision = await engine.route(body.message)

    outcome: CartOutcome
    try:
        # Order-level intents are dispatched BEFORE the cart pipeline, not
        # through it. "Cancel my order" and "the usual" are operations on an
        # order, and `app/cart/intents.py` has always refused to map them to a
        # cart operation — routing them through a layer whose entire job is cart
        # arithmetic is exactly the conflation that docstring warns about.
        if decision.intent in ORDER_LEVEL:
            outcome = await _handle_order_intent(
                db, decision.intent, restaurant.id, body.diner_wa_id,
                confirmed=body.confirmed, order_code=body.order_code,
            )
        else:
            outcome = await CartPipeline(db).handle(
                decision,
                body.message,
                restaurant.id,
                body.diner_wa_id,
                confirmed=body.confirmed,
                voice=body.voice,
            )
    except Exception as exc:  # noqa: BLE001
        if body.provider_message_id:
            await IdempotencyGuard(db).fail(body.provider_message_id, str(exc))
        log.exception("diner pipeline failed")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "Could not handle that message."
        ) from exc

    if body.provider_message_id:
        await IdempotencyGuard(db).complete(
            body.provider_message_id,
            MessageStatus.processed
            if outcome.effect is not Effect.rejected
            else MessageStatus.failed,
        )

    # Feed the taste graph. AFTER the pipeline, never before: this must not be
    # able to influence what happens to a cart, and it must not be able to
    # break a reply. `safe_enqueue` adds a row and returns — the extraction
    # happens later, in `PreferenceProjector`, off this request entirely.
    await _enqueue_taste_signals(db, decision, body, restaurant.id, outcome)

    # The router chose a model. Until now nothing called it: every diner-facing
    # sentence was a template, and the capability ladder was decorative on the
    # path that actually serves customers.
    #
    # Only for NO_MUTATION. A cart confirmation stays generated from the row that
    # was written — "Added 2 × Chicken Biryani" is a receipt, and a model
    # rephrasing a receipt can tell someone a thing happened that did not. A
    # clarifying question stays deterministic too, because it names the exact
    # candidates the resolver found.
    reply = outcome.message
    composed_by: str | None = None
    # ...and ONLY when the outcome has no wording of its own.
    #
    # Every NO_MUTATION path in `CartPipeline` leaves `message` unset, so a
    # question still reaches the model exactly as before. What this protects is
    # an outcome that has already been worded deterministically — a cancellation
    # that found nothing to cancel, or one refused because the kitchen has
    # started. Those were being composed over, and the model, knowing nothing
    # about the decision, invented a plausible refusal instead: a diner with no
    # order was told "I can't cancel your order, contact the restaurant", which
    # is both wrong and alarming.
    #
    # Same rule the cart layer already follows for confirmations: answers are
    # worth generating, decisions are not.
    # ⚠️ NOT WHEN THE CALLER IS GOING TO RENDER IT INSTEAD. See
    # `TAPPABLE_INTENTS` — the WhatsApp path answers these with a list and
    # discards the prose, so composing it is money and ~1.9s spent on nothing.
    # The diner API has no rich surface and still wants the sentence, which is
    # why the caller says rather than this guessing.
    wasted = body.rich_surface and decision.intent.value in TAPPABLE_INTENTS

    if outcome.effect is Effect.no_mutation and outcome.message is None and not wasted:
        answer = await ReplyComposer(db).compose(
            decision, body.message, restaurant.id, body.diner_wa_id
        )
        if answer:
            reply, composed_by = answer, decision.model

    return MessageOut(
        effect=outcome.effect,
        intent=outcome.intent.value,
        model=decision.model,
        confidence=decision.confidence,
        reply=reply,
        composed_by=composed_by,
        candidates=outcome.candidates,
        needs_options_item_id=outcome.needs_options_item_id,
        needs_options_quantity=getattr(outcome.command, "quantity", 1),
        inferred=outcome.inferred,
        then_checkout=outcome.then_checkout,
        cart=await _cart_out(db, restaurant.id, body.diner_wa_id),
    )


# Maps a `CancelDecision` onto the `Effect` vocabulary the agent and the
# benchmark already speak, so adding order operations does not add a second
# response contract for the agent to learn.
_CANCEL_EFFECTS = {
    CancelDecision.cancelled: Effect.mutated,
    CancelDecision.needs_confirmation: Effect.needs_confirmation,
    CancelDecision.ambiguous: Effect.needs_clarification,
    # Both of these are "understood, and correctly did nothing". Reporting them
    # as rejections would make the benchmark's failure rate include the two
    # cases where refusing IS the right behaviour.
    CancelDecision.too_late: Effect.no_mutation,
    CancelDecision.nothing_to_cancel: Effect.no_mutation,
}


async def _handle_order_intent(
    db: AsyncSession,
    intent: Intent,
    restaurant_id: int,
    diner_wa_id: str,
    *,
    confirmed: bool,
    order_code: str | None = None,
) -> CartOutcome:
    """Cancellation and reorder, returned in the cart layer's outcome shape.

    Reusing `CartOutcome` rather than inventing a parallel type is deliberate:
    the agent already knows how to render every `Effect`, and the whole point of
    this dispatch is that an order operation reaches the diner through the same
    machinery as a cart one.
    """
    lifecycle = OrderLifecycle(db)

    if intent is Intent.simple_cancellation_request:
        result = await lifecycle.plan_cancellation(
            restaurant_id, diner_wa_id, confirmed=confirmed, code=order_code
        )
        return CartOutcome(
            effect=_CANCEL_EFFECTS[result.decision],
            intent=intent,
            message=result.message,
            candidates=result.candidates,
        )

    if intent is Intent.order_modification:
        # Always a refusal or "you have no order". Never an edit — see
        # `plan_modification` for why cancel-and-replace was rejected.
        result = await lifecycle.plan_modification(restaurant_id, diner_wa_id)
        return CartOutcome(
            effect=_CANCEL_EFFECTS[result.decision],
            intent=intent,
            message=result.message,
        )

    # reorder_request. Resolves to cart ADDS, never to a placed order — the
    # diner confirms a cart, and placement stays the single path through
    # `OrderService.place_order()`.
    plan = await lifecycle.plan_reorder(restaurant_id, diner_wa_id)
    if plan.is_empty and not plan.unavailable:
        return CartOutcome(
            effect=Effect.no_mutation,
            intent=intent,
            message=(
                "I don't have a previous order for you here yet. Tell me what "
                "you'd like and I'll put it together."
            ),
        )

    carts = CartService(db)
    added: list[str] = []
    for line in plan.lines:
        try:
            await carts.add_item(
                restaurant_id,
                diner_wa_id,
                line.menu_item_id,
                line.quantity,
                {"spice": line.spice} if line.spice else {},
            )
            added.append(f"{line.quantity} × {line.name}")
        except CartError as exc:
            # One unaddable line must not lose the rest of the order.
            log.warning("reorder could not add %s: %s", line.name, exc)
            plan.unavailable.append(line.name)

    if not added:
        return CartOutcome(
            effect=Effect.no_mutation,
            intent=intent,
            message=(
                "Your usual isn't available right now — "
                + ", ".join(plan.unavailable)
                + " can't be ordered today. Shall I suggest something else?"
            ),
        )

    message = "Added your usual: " + ", ".join(added) + "."
    if plan.unavailable:
        # Named, never silently omitted. Quietly shipping a smaller order than
        # the diner asked for is the failure mode this guards against.
        message += (
            " I left out " + ", ".join(plan.unavailable) + " — not available today."
        )
    return CartOutcome(effect=Effect.mutated, intent=intent, message=message)


# Intents where the diner is describing their own tastes rather than ordering.
# Deliberately narrow: a message has to be ABOUT a preference, not merely to
# contain a dish name, or every order becomes a "statement" and the graph fills
# with restated orders.
_PREFERENCE_INTENTS = frozenset(
    {
        "customer_preference_based_request",
        "dietary_question",
        "personalized_recommendation",
        "complex_personalized_recommendation",
        "multi_constraint_recommendation",
    }
)


async def _enqueue_taste_signals(
    db: AsyncSession,
    decision,  # noqa: ANN001 — RoutingDecision
    body: MessageIn,
    restaurant_id: int,
    outcome: CartOutcome,
) -> None:
    """Queue whatever this message implies about the diner's tastes.

    Two kinds, and the asymmetry is the point. A cart mutation is *behaviour*
    and needs no model — the dishes already carry their taste edges. A
    preference statement is free text and needs one, so it is queued with the
    raw message and extracted later.

    IT HAS TO COMMIT ITSELF. `get_session` does not commit on exit, and the cart
    pipeline commits internally — so a row merely `add`ed here is pending when
    the request ends and is discarded with the session. That is not a
    hypothetical: it shipped, and the live webhook run produced ten passing
    checks and zero signals. `place_order` was unaffected because its signal
    rides inside the order's own transaction.

    A separate commit is right rather than unfortunate. The cart mutation has
    already been durably committed by the time this runs, so this is genuinely a
    second, later fact — and it must not be able to roll the first one back.

    Nothing here can raise. It sits between the cart pipeline and the reply, and
    a personalisation feature must never be the reason either of those fails.
    """
    queued = False
    try:
        if outcome.effect is Effect.mutated and outcome.command is not None:
            kind = outcome.command.kind
            # Only CART_ADD and CART_REMOVE. An update is ambiguous — raising a
            # quantity is a positive signal and lowering it is a negative one,
            # and the delta is not available here — and a clear is about the
            # cart rather than about any dish. Guessing either would write a
            # belief about a person from something that does not mean what it
            # looks like.
            #
            # The id comes from the RESOLUTION, not the command. `CartAdd`
            # carries a menu_item_id but `CartRemove` carries a cart_item_id,
            # and by the time this runs that cart line has been deleted — so the
            # command alone cannot say which dish it was. The resolver knows,
            # and recorded it.
            if kind in ("CART_ADD", "CART_REMOVE"):
                item_id = (
                    outcome.resolution.menu_item_id
                    if outcome.resolution is not None
                    else getattr(outcome.command, "menu_item_id", None)
                )
                if item_id:
                    queued = signals.safe_enqueue(
                        db,
                        signals.for_cart_change(
                            diner_wa_id=body.diner_wa_id,
                            restaurant_id=restaurant_id,
                            menu_item_ids=[item_id],
                            added=kind == "CART_ADD",
                        ),
                    )
        elif decision.intent.value in _PREFERENCE_INTENTS:
            queued = signals.safe_enqueue(
                db,
                signals.for_statement(
                    diner_wa_id=body.diner_wa_id,
                    restaurant_id=restaurant_id,
                    message=body.message,
                    language=decision.language,
                ),
            )

        if queued:
            await db.commit()
    except Exception:  # noqa: BLE001
        log.exception("could not enqueue taste signals; continuing")
        # Leave the session usable for `_cart_out` below, which still has to
        # render a reply for a mutation that already succeeded.
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            log.exception("could not roll back after a failed signal enqueue")


class ConsentIn(BaseModel):
    diner_wa_id: str = Field(min_length=1, max_length=32)
    # "grant" | "decline" | "forget". Three verbs rather than a boolean:
    # declining and erasing are different acts with different consequences, and
    # collapsing them would make a diner who said "no" indistinguishable from
    # one who was never asked.
    decision: str = Field(pattern="^(grant|decline|forget)$")


class ConsentOut(BaseModel):
    known: bool
    shares: bool
    may_ask: bool
    version: int | None = None
    erased: int | None = None


@router.post("/consent", response_model=ConsentOut, dependencies=[AgentAuth])
async def set_consent(body: ConsentIn, db: SessionDep) -> ConsentOut:
    """Record a diner's decision about cross-restaurant taste sharing.

    Not scoped to a restaurant, and that is deliberate: the decision is about
    the diner's relationship with the platform, not with whichever tenant they
    happened to be talking to when they made it. It is the one endpoint here
    with no `restaurant_slug`.
    """
    erased = None
    if body.decision == "grant":
        await consent.grant(db, body.diner_wa_id)
    elif body.decision == "decline":
        await consent.decline(db, body.diner_wa_id)
    else:
        erased = await consent.forget(db, body.diner_wa_id)

    return ConsentOut(**await consent.status(db, body.diner_wa_id), erased=erased)


@router.get("/consent", response_model=ConsentOut, dependencies=[AgentAuth])
async def read_consent(diner_wa_id: str, db: SessionDep) -> ConsentOut:
    """Consent state, and whether now is the moment to ask.

    `may_ask` already accounts for the "only after a first completed order"
    timing rule, so the agent does not re-implement it per surface.
    """
    state = await consent.status(db, diner_wa_id)
    if state["may_ask"]:
        state["may_ask"] = await consent.should_ask(db, diner_wa_id)
    return ConsentOut(**state)


class MenuItemOut(BaseModel):
    slug: str
    name: str
    price_paise: int
    description: str | None = None
    veg: bool = True
    spice: str | None = None
    popular: bool = False
    available: bool = True
    # The two the agent could not previously see: they live in Postgres and the
    # agent was reading a static `menu.json`, so a photo uploaded in the console
    # and a tag edited there never reached a diner.
    tags: list[str] = Field(default_factory=list)
    image_url: str | None = None
    customizable: list[str] = Field(default_factory=list)
    # Nutrition, per serving. Carried so the agent can answer "what's the
    # lightest?" from the kitchen's own figures rather than from the model's
    # impression of a dish name.
    #
    # Nullable everywhere and NULL on every seeded row, which is the case that
    # matters: a ranking built over the two dishes somebody happened to measure
    # is not "our lightest dishes", so the caller must check coverage before
    # claiming one. `float`, not `Decimal`, because the agent is stdlib-only
    # and JSON-decodes this into arithmetic.
    calories: int | None = None
    protein_g: float | None = None


class MenuCategoryOut(BaseModel):
    slug: str
    title: str
    items: list[MenuItemOut]


class MenuOut(BaseModel):
    restaurant_slug: str
    categories: list[MenuCategoryOut]


@router.get("/menu", response_model=MenuOut, dependencies=[AgentAuth])
async def read_menu(restaurant_slug: str, db: SessionDep) -> MenuOut:
    """The live menu, as the console has it.

    `agent.py` renders from `menu.json`, which is only the seed. Anything a
    restaurant changes afterwards — a price, a photo, a tag, marking a dish
    unavailable — existed in Postgres and never reached WhatsApp. This is the
    read side of that, so the conversation shows what the restaurant actually
    published.
    """
    restaurant = await _restaurant(db, restaurant_slug)
    rows = (
        await db.execute(
            select(MenuCategory)
            .where(MenuCategory.restaurant_id == restaurant.id)
            .options(selectinload(MenuCategory.items))
            .order_by(MenuCategory.sort_order)
        )
    ).scalars().all()

    return MenuOut(
        restaurant_slug=restaurant.slug,
        categories=[
            MenuCategoryOut(
                slug=c.slug,
                title=c.title,
                items=[
                    MenuItemOut(
                        slug=i.slug,
                        name=i.name,
                        price_paise=i.price_paise,
                        description=i.description,
                        veg=i.veg,
                        spice=i.spice,
                        popular=i.popular,
                        available=i.available,
                        tags=list(i.tags or []),
                        image_url=i.image_url,
                        customizable=list(i.customizable or []),
                        calories=i.calories,
                        protein_g=float(i.protein_g) if i.protein_g is not None else None,
                    )
                    for i in sorted(c.items, key=lambda x: x.sort_order)
                ],
            )
            for c in rows
        ],
    )


# ---------------------------------------------------------------- popularity
#
# The ranking itself lives in `app/orders/popularity.py`, shared with
# `ReplyComposer` — the prose above this list and the list itself must describe
# the same order, and two queries would eventually disagree while a diner was
# looking at both.


class PopularItem(BaseModel):
    """One dish, ranked — and deliberately WITHOUT its order count.

    Ranking happens in SQL; only the order of this list leaves the database.
    Order volume is the restaurant's business, and everything here is read
    aloud to whoever messaged them, so "247 times" is a number this endpoint
    should not be able to leak. A field that does not exist cannot.
    """

    slug: str
    name: str
    price_paise: int
    description: str | None = None
    veg: bool = True
    spice: str | None = None


class PopularOut(BaseModel):
    restaurant_slug: str
    # WHAT THE RANKING IS MADE OF, so the agent can choose its words from the
    # data instead of guessing. "Here's what people order most" and "our
    # kitchen's picks" are different sentences and only one of them is ever
    # true; deciding it here is what stops the old false claim reappearing
    # somewhere new.
    basis: Literal["recent", "all_time", "none"]
    items: list[PopularItem]


@router.get("/popular", response_model=PopularOut, dependencies=[AgentAuth])
async def read_popular(
    restaurant_slug: str,
    db: SessionDep,
    limit: Annotated[int, Query(ge=1, le=POPULAR_LIMIT)] = 5,
) -> PopularOut:
    """The dishes this restaurant's customers actually order most."""
    restaurant = await _restaurant(db, restaurant_slug)
    try:
        basis, items = await asyncio.wait_for(
            most_ordered(db, restaurant, limit), timeout=POPULAR_BUDGET_SECONDS
        )
    except (TimeoutError, SQLAlchemyError) as exc:
        # `none`, not an error — and `none` is honest here in a way an empty
        # list alone would not be. It tells the agent "you have no evidence of
        # popularity", which is exactly true when the query could not run, and
        # the agent then says "our kitchen's picks" rather than claiming
        # anything about customers.
        log.warning("popular lookup failed for %r: %s", restaurant_slug, exc)
        basis, items = "none", []

    return PopularOut(
        restaurant_slug=restaurant.slug,
        basis=basis,
        items=[
            PopularItem(
                slug=i.slug,
                name=i.name,
                price_paise=i.price_paise,
                description=i.description,
                veg=i.veg,
                spice=i.spice,
            )
            for i in items
        ],
    )


class AddItemIn(BaseModel):
    restaurant_slug: str = Field(min_length=1, max_length=64)
    diner_wa_id: str = Field(min_length=1, max_length=32)
    # A slug, never a numeric id. The agent builds button payloads from
    # `menu.json`, whose item ids are exactly `menu_items.slug`, so this is a
    # reference it already holds rather than one it could invent. Prices are
    # still read from the database — nothing here carries money.
    item_slug: str = Field(min_length=1, max_length=64)
    quantity: int = Field(default=1, ge=1, le=99)
    customizations: dict[str, str] = Field(default_factory=dict)

    @field_validator("customizations")
    @classmethod
    def _bounded(cls, value: dict[str, str]) -> dict[str, str]:
        """THIS SURFACE HAD NO BOUND AT ALL.

        `CartProposal` — what a model may emit — has been bounded since it was
        written, but this is the caller-facing body, and an unbounded dict
        reached `variant_key_for` and a fixed-width column directly. Same
        function, so the two cannot drift again.
        """
        from app.cart.options import bound_customizations

        return bound_customizations(value)


@router.post("/cart/items", response_model=CartOut, dependencies=[AgentAuth])
async def add_item(body: AddItemIn, db: SessionDep) -> CartOut:
    """Add from a resolved UI action — a button or list selection.

    Separate from `/message` on purpose. A tapped button is not natural
    language: the item is already unambiguous, so putting it through the router
    and the referent resolver would add a model call, latency and a chance of
    error to a path that has none of the uncertainty those layers exist for.
    """
    restaurant = await _restaurant(db, body.restaurant_slug)
    item = (
        await db.execute(
            select(MenuItem).where(
                MenuItem.restaurant_id == restaurant.id,
                MenuItem.slug == body.item_slug,
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown menu item.")

    try:
        await CartService(db).add_item(
            restaurant.id,
            body.diner_wa_id,
            item.id,
            body.quantity,
            body.customizations,
        )
    except CartError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    # A tapped button is the CLEANEST taste signal there is — the diner picked
    # this dish from a list on purpose, with no classifier or resolver in
    # between. Missing it would have left the graph nearly empty in practice:
    # on the real WhatsApp flow most adds arrive through the spice picker and
    # the category list, not as free text, so `/message` alone sees a minority
    # of them. The live webhook run is what surfaced this — it produced two
    # signals for three adds.
    if signals.safe_enqueue(
        db,
        signals.for_cart_change(
            diner_wa_id=body.diner_wa_id,
            restaurant_id=restaurant.id,
            menu_item_ids=[item.id],
            added=True,
        ),
    ):
        try:
            await db.commit()
        except Exception:  # noqa: BLE001
            # The cart add is already committed and is what the diner is waiting
            # on. Losing the signal is acceptable; failing the add is not.
            log.exception("could not commit taste signal for a button add")
            await db.rollback()

    return await _cart_out(db, restaurant.id, body.diner_wa_id)


@router.get("/cart", response_model=CartOut, dependencies=[AgentAuth])
async def read_cart(
    restaurant_slug: str, diner_wa_id: str, db: SessionDep
) -> CartOut:
    restaurant = await _restaurant(db, restaurant_slug)
    return await _cart_out(db, restaurant.id, diner_wa_id)


class OrderIn(BaseModel):
    restaurant_slug: str = Field(min_length=1, max_length=64)
    diner_wa_id: str = Field(min_length=1, max_length=32)


class OrderOut(BaseModel):
    code: str
    status: str
    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    total_paise: int
    items: list[LineOut]


@router.post("/order", response_model=OrderOut, dependencies=[AgentAuth])
async def place_order(body: OrderIn, db: SessionDep) -> OrderOut:
    """Turn the active cart into a durable order.

    Replaces `agent.py`'s in-memory `ORDERS` dict, where a confirmed order
    existed only in one process and vanished on restart. The order row, its
    lines, the cart closure and the `order.placed` outbox event are one
    transaction — see `app/models/outbox.py` for why publishing is a
    consequence of that write rather than part of it.
    """
    restaurant = await _restaurant(db, body.restaurant_slug)
    try:
        order = await OrderService(db).place_order(restaurant.id, body.diner_wa_id)
    except EmptyCart as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except BelowMinimum as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except NotAdmissible as exc:
        # 409, like the other two refusals above: the request is well-formed and
        # the cart is real, the restaurant simply cannot serve it right now. The
        # detail is a diner-facing sentence, not a code — the agent relays it
        # verbatim.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except OrderError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    return OrderOut(
        code=order.code,
        status=order.status.value,
        subtotal_paise=order.subtotal_paise,
        tax_paise=order.tax_paise,
        delivery_paise=order.delivery_paise,
        total_paise=order.total_paise,
        items=[
            LineOut(
                cart_item_id=0,  # an order line is not a cart line
                menu_item_id=i.menu_item_id or 0,
                name=i.name,
                quantity=i.qty,
                unit_price_paise=i.price_paise,
                line_total_paise=i.line_total_paise,
                customizations={"spice": i.spice} if i.spice else {},
                # An order line's author is `ordered_by_wa_id`, snapshotted at
                # placement; the cart column it came from no longer exists by
                # the time anybody reads this.
                added_by_wa_id=i.ordered_by_wa_id or "",
            )
            for i in order.items
        ],
    )


@router.post("/cart/checkout", response_model=CartOut, dependencies=[AgentAuth])
async def close_cart(
    restaurant_slug: str, diner_wa_id: str, db: SessionDep
) -> CartOut:
    """Mark the cart ordered, freeing the active slot.

    Order creation still belongs to the agent (`agent.py:place_order`) until an
    OrderService exists; this only closes the cart so the next conversation
    starts clean.
    """
    restaurant = await _restaurant(db, restaurant_slug)
    snapshot = await _cart_out(db, restaurant.id, diner_wa_id)
    await CartService(db).mark_ordered(restaurant.id, diner_wa_id)
    return snapshot
