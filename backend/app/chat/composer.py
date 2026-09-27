"""Writes what the diner actually reads — grounded in Postgres, phrased by the model.

Until now the WhatsApp replies were entirely templates. The router classified
the message with gpt-5.4-nano, the cart pipeline executed it, and then
`agent.py` returned a hardcoded string: a fixed welcome, a fixed FAQ answer, a
deterministic menu filter. The `Dispatcher` — the capability ladder that picks
mistral-small, deepseek-flash or nano by complexity — was imported by exactly
one module, the *console* chat endpoint. On the path that serves real diners we
routed to a model and then never called it.

This closes that. For every non-mutating intent the router hands us a model, and
this composes the answer with it.

THE GROUNDING RULE, which is the whole reason this is safe:

    The model phrases. The database decides every fact.

Prices, totals, availability, hours — all of it arrives in a facts block built
from Postgres immediately before the call, and the prompt forbids inventing
anything outside it. That is the same principle the cart layer enforces
structurally (no command type has a price field); here it is enforced by
grounding plus a narrow prompt, because natural language cannot be type-checked.

Cart CONFIRMATIONS deliberately stay templated. "Added 2 × Chicken Biryani" is
generated from the row that was actually written, and a model rephrasing it
introduces a chance — however small — of telling a diner something happened that
did not. Answers are worth generating; receipts are not.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cart.service import CartService
from app.chat import language
from app.chat.dispatcher import DispatchError, Dispatcher
from app.models.menu import MenuCategory, MenuItem
from app.models.order import Order, OrderStatus, status_label
from app.models.restaurant import Restaurant
from app.orders.popularity import POPULAR_LIMIT, most_ordered
from app.core.config import settings
from app.core.money import rupees
from app.router.schemas import RoutingDecision
from app.taste.graph import profile_for
from app.taste.render import PROFILE_RULES, render_profile

log = logging.getLogger("nokvo.chat.composer")

SYSTEM_PROMPT = """You are the ordering assistant for an Indian restaurant on
WhatsApp. You are talking to a diner.

ANSWER ONLY FROM THE FACTS BELOW. They come from the restaurant's live database.
If something is not in the facts, say you will check rather than guessing. Never
invent a price, a dish, an ingredient, a timing or an offer. A wrong number here
is a real customer dispute.

Write like a person on WhatsApp:
- Short. Two or three sentences. This is a chat, not a page.
- LANGUAGE IS NOT OPTIONAL. Reply in exactly the language and script named in
  the LANGUAGE line below. Do not drift into another Indian language because
  the restaurant is Indian — an English question gets an English answer. Never
  announce which language you are using.
- Prices as ₹340, never 34000 paise and never decimals.
- WhatsApp is NOT markdown. Bold is *single asterisks*; **double asterisks**
  render as literal characters on the diner's phone. Prefer plain prose with no
  formatting at all. No headings, no numbered lists, at most four short lines,
  no emoji spam.

You cannot change the cart. If the diner is asking you to add, remove or change
something, do not claim you did it — the ordering system handles that
separately. Just answer what they asked."""


# Attached to the system prompt ONLY when a MOST ORDERED block is present, the
# same way `PROFILE_RULES` is. Appended unconditionally it would change the
# prompt for every restaurant with no order history, and those must keep
# exactly today's behaviour rather than a near-identical version of it.
POPULARITY_RULES = """

ABOUT "MOST ORDERED", IF IT APPEARS IN THE FACTS:
- It is the ONLY basis for saying a dish is best, most popular, most ordered,
  a top pick, or a bestseller. Answer such questions from that list, in that
  order, and name no dish that is not on it.
- The `popular` tag in the menu is the KITCHEN'S OWN LABEL, not evidence of
  what sells. Never present it as what customers order.
- Never quote how many times anything was ordered. You are not given the
  numbers, and inventing one is inventing a fact about the business."""

# Attached ONLY when the DELIVERY FEE fact is a rate per kilometre — the
# conditional pattern `POPULARITY_RULES` establishes, for the same reason: a
# restaurant on a flat fee must keep exactly today's prompt.
#
# ⚠️ IT TELLS THE MODEL TO REFUSE ARITHMETIC IT CANNOT DO, which is the whole
# point. "₹10 per km" invites "so what will mine cost?", and the model has no
# distance — the diner's address is not in the facts and never will be
# (`app/chat/api.py` states the same rule from the other side). The number is
# worked out by `app/delivery/pricing.py` the moment an address exists, and
# every screen that shows it reads it from `CartTotals`; a model estimating it
# in the meantime is inventing a price, which the rules above already forbid.
DELIVERY_RULES = """

ABOUT THE DELIVERY FEE:
- It is charged PER KILOMETRE, and the DELIVERY FEE line in the facts gives the
  rate. Always answer with the rate and say it depends on how far away they
  are. Never state the rate alone as though it were the whole delivery charge.
- Do not work out what a particular delivery will cost, and do not estimate a
  distance. Say the exact charge is added as soon as they share their address.
- If the cart shows a delivery line that is not yet added, the TOTAL there does
  not include delivery. Never present it as the final amount."""

# The same question, when there is no evidence. Also conditional, because a
# restaurant with a ranking must not be told there isn't one.
NO_POPULARITY_RULES = """

If the diner asks what is best, most popular or most ordered: this restaurant
has no order history to answer from, so offer the kitchen's own picks and say
so plainly. Never claim to know what customers order most."""


# The router already detected this and it was going unused. Nano in particular
# drifts to Telugu for an English question when left to infer it from the text,
# which is the kind of thing that reads as a broken product rather than a
# translation quirk.
_LANGUAGES = language.LANGUAGES


_MARKDOWN_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_MARKDOWN_BULLET = re.compile(r"^[ \t]*[-*][ \t]+", re.MULTILINE)


def _violates_script(text: str, lang: str) -> bool:
    return language.violates_script(text, lang)


# Shared with the order notifier and discovery — see app/core/money.py.
_rupees = rupees


# How many past orders the model is shown. Three: enough for "my last order" and
# "the one before that" to resolve, few enough that a diner's whole history is
# not sitting in every prompt.
_RECENT_ORDERS = 3


def _ago(when: datetime) -> str:
    """Human relative time, because a diner asks "how long" not "since when".

    Coarse on purpose. A model handed `2026-08-18T14:22:03Z` will do arithmetic
    on it and sometimes get it wrong; handed "18 minutes ago" it has nothing to
    compute. Same principle as pre-formatting rupees rather than passing paise.
    """
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = (datetime.now(UTC) - when).total_seconds()
    if seconds < 90:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minutes ago"
    hours = int(minutes // 60)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = int(hours // 24)
    return "yesterday" if days == 1 else f"{days} days ago"


def _delivery_fee_fact(restaurant) -> str:
    """What delivery costs here, in words the model can answer a question with.

    ⚠️ IT USED TO READ `delivery_fee_paise` AND THAT WAS ALREADY THE WRONG
    COLUMN. That is the advertised flat fee a COURIER path bills, and no
    restaurant has been on that path since README §145 — so a diner asking "how
    much is delivery?" was told a number that no bill on this platform would
    ever charge. Since README §146 the answer is a rate, and the model is given
    the rate plus the rule for applying it rather than a figure it would have to
    invent a distance for.

    ⚠️ THE MODEL IS NEVER ASKED TO DO THE MULTIPLICATION FOR A REAL ORDER. The
    cart block further down carries the computed line straight from
    `CartTotals`, which `app/delivery/pricing.py` produced — the same rule the
    prices follow. This line answers the general question ("what do you charge
    for delivery?"); the arithmetic on somebody's actual order is not the
    model's to do.
    """
    rate = getattr(restaurant, "self_delivery_per_km_paise", None)
    if not restaurant.self_delivery:
        return _rupees(restaurant.delivery_fee_paise or 0)
    if rate is None:
        # NULL is "never configured" and nothing is charged for it — see
        # `Restaurant.self_delivery_per_km_paise`. Saying "₹0" would read as a
        # deliberate free-delivery offer, which is a different fact.
        return "not set (no delivery charge)"
    if rate == 0:
        return "free"
    radius = getattr(restaurant, "delivery_radius_km", None)
    limit = f", up to {radius:g} km away" if radius else ""
    return (
        f"{_rupees(rate)} per km from the restaurant to the diner's address"
        f"{limit} (the exact charge is worked out once they share an address)"
    )


class ReplyComposer:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)
        self._dispatcher = Dispatcher()

    async def _facts(self, restaurant_id: int, diner_wa_id: str) -> str:
        """Everything the model is allowed to know, straight from the database."""
        restaurant = await self._db.get(Restaurant, restaurant_id)
        if restaurant is None:
            return ""

        rows = (
            (
                await self._db.execute(
                    select(MenuItem, MenuCategory.title)
                    .join(MenuCategory, MenuItem.category_id == MenuCategory.id)
                    .where(MenuItem.restaurant_id == restaurant_id)
                    .order_by(MenuCategory.sort_order, MenuItem.sort_order)
                )
            )
            .all()
        )

        lines = [
            f"RESTAURANT: {restaurant.name}"
            + (f" ({restaurant.cuisine})" if restaurant.cuisine else ""),
            f"HOURS: {restaurant.hours or 'not published'}",
            f"DELIVERY AREA: {restaurant.delivery_area or 'not published'}",
            f"DELIVERY FEE: {_delivery_fee_fact(restaurant)}"
            f"   MINIMUM ORDER: {_rupees(restaurant.min_order_paise or 0)}"
            f"   GST: {float(restaurant.tax_rate or 0) * 100:g}%",
            f"TYPICAL PREP TIME: {restaurant.prep_time_minutes} minutes",
            "",
            "MENU (this is the complete menu; nothing else exists):",
        ]

        current = None
        for item, category in rows:
            if category != current:
                lines.append(f"  {category}:")
                current = category
            tags = []
            if not item.available:
                tags.append("UNAVAILABLE TODAY")
            tags.append("veg" if item.veg else "non-veg")
            if item.spice:
                tags.append(f"spice: {item.spice}")
            if item.popular:
                tags.append("popular")
            detail = f" — {item.description}" if item.description else ""
            lines.append(
                f"    {item.name} {_rupees(item.price_paise)} "
                f"[{', '.join(tags)}]{detail}"
            )
            # The restaurant's own descriptive tags — spicy, tangy, crispy,
            # hyderabadi. They are how a diner asks for food ("something tangy")
            # and were sitting in the database unused.
            if item.tags:
                lines.append(f"      tags: {', '.join(item.tags)}")
            if item.ingredients:
                lines.append(f"      ingredients: {', '.join(item.ingredients)}")
            # Nutrition, when the kitchen has measured it. The agent can rank a
            # list by these, and prose above a list it cannot see is how the
            # model ended up contradicting one — so whatever the list ranks on,
            # the model is shown too.
            nutrition = []
            if item.calories is not None:
                nutrition.append(f"{item.calories} kcal")
            if item.protein_g is not None:
                nutrition.append(f"{item.protein_g:g}g protein")
            if nutrition:
                lines.append(f"      per serving: {', '.join(nutrition)}")

        # WHAT PEOPLE ACTUALLY ORDER, so the prose above the agent's tappable
        # list describes that list instead of inventing a different ranking.
        #
        # Live evidence of the defect this closes: asked "what are your top 5
        # best?", the model answered "Paneer Butter Masala, Butter Chicken,
        # Chicken Biryani, Chicken 65, Paneer Tikka" — read off the `popular`
        # tags above — while the list underneath showed the three dishes that
        # had actually been ordered. Both were on the diner's screen at once.
        #
        # Names only, in order. No counts: how much a restaurant sells is its
        # own business, and a model handed a number will eventually quote it.
        basis, ranked = await most_ordered(self._db, restaurant, POPULAR_LIMIT)
        if ranked:
            window = (
                "last 30 days" if basis == "recent" else "all time"
            )
            lines.append("")
            lines.append(
                f"MOST ORDERED (real order counts, {window} — ranked, "
                "most first):"
            )
            for rank, item in enumerate(ranked, start=1):
                lines.append(f"  {rank}. {item.name}")

        cart = await self._carts.get_cart(restaurant_id, diner_wa_id)
        totals = await self._carts.calculate_totals(cart, restaurant_id)
        lines.append("")
        if cart is not None and cart.items:
            names = {
                m.id: m.name
                for m in (
                    await self._db.execute(
                        select(MenuItem).where(
                            MenuItem.id.in_([i.menu_item_id for i in cart.items])
                        )
                    )
                )
                .scalars()
                .all()
            }
            lines.append("DINER'S CURRENT CART:")
            for line in cart.items:
                lines.append(
                    f"    {names.get(line.menu_item_id, 'item')} x{line.quantity}"
                    f" = {_rupees(line.line_total_paise)}"
                )
            # ⚠️ "NOT PRICED YET" IS NOT "₹0". This cart has no address behind
            # it, so a per-km kitchen has no delivery figure — handing the model
            # a zero is handing it a free-delivery claim to repeat, and the
            # TOTAL beside it does not include a charge that is still coming.
            # ⚠️ AND TAKEAWAY IS NEITHER. This string is fed to a MODEL, so an
            # absent delivery line is an invitation to invent one — while
            # "delivery ₹0" is a free-delivery claim it will happily repeat to
            # somebody who is driving over to collect their own dinner.
            delivery = (
                "collection — no delivery"
                if totals.takeaway
                else (
                    f"delivery {_rupees(totals.delivery_per_km_paise)}/km "
                    "(not yet added — no address)"
                    if totals.unpriced_delivery
                    else f"delivery {_rupees(totals.delivery_paise)}"
                )
            )
            lines.append(
                f"    subtotal {_rupees(totals.subtotal_paise)}, "
                f"GST {_rupees(totals.tax_paise)}, "
                f"{delivery}, "
                f"TOTAL {_rupees(totals.total_paise)}"
                + (" so far" if totals.unpriced_delivery else "")
            )
            if not totals.meets_minimum:
                short = totals.minimum_paise - totals.subtotal_paise
                lines.append(f"    NOT YET AT THE MINIMUM — {_rupees(short)} short")
        else:
            lines.append("DINER'S CURRENT CART: empty")

        orders = await self._orders_block(restaurant_id, diner_wa_id, restaurant)
        if orders:
            lines.extend(("", orders))

        profile = await self._profile_block(restaurant_id, diner_wa_id)
        if profile:
            lines.extend(("", profile))

        return "\n".join(lines)

    async def _orders_block(
        self, restaurant_id: int, diner_wa_id: str, restaurant: Restaurant
    ) -> str:
        """The diner's recent orders here, or "" if they have none.

        `order_status` is a SIMPLE-tier intent — one of the commonest things a
        diner asks — and until this existed the composer had no order facts at
        all. "Where's my order ND072622" could only produce "I'll check", because
        the model genuinely had nothing to answer from. This closes that.

        SCOPED TO THIS RESTAURANT, deliberately. The taste profile crosses
        tenants because it carries only derived attributes; an order is exactly
        the tenant-owned transactional detail README §26 keeps out of the shared
        layer — a code, an amount, a timestamp. Nothing here crosses.
        """
        rows = (
            (
                await self._db.execute(
                    select(Order)
                    .where(
                        Order.restaurant_id == restaurant_id,
                        Order.diner_wa_id == diner_wa_id,
                    )
                    .order_by(Order.created_at.desc())
                    .limit(_RECENT_ORDERS)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return ""

        lines = ["DINER'S RECENT ORDERS AT THIS RESTAURANT (newest first):"]
        for order in rows:
            lines.append(
                f"    {order.code} — {status_label(order)}"
                f" — placed {_ago(order.created_at)}"
                f" — {_rupees(order.total_paise)}"
            )
        # The kitchen's own estimate, so "how much longer?" is answerable from a
        # fact rather than invented. Only while something is actually in flight.
        if any(
            o.status in (OrderStatus.new, OrderStatus.preparing) for o in rows
        ):
            lines.append(
                f"    (this kitchen usually takes about "
                f"{restaurant.prep_time_minutes} minutes from order to ready)"
            )
        lines.append(
            "    Quote the order code when you talk about one. You cannot change "
            "or cancel an order yourself — the ordering system handles that."
        )
        return "\n".join(lines)

    async def _profile_block(self, restaurant_id: int, diner_wa_id: str) -> str:
        """The diner's cross-restaurant tastes, or "" — which is the common case.

        Three ways this returns "", and all of them are the same outcome for the
        diner: the feature is switched off, nothing is known about them, or the
        lookup was slow. In every one the facts block is byte-identical to what
        it was before this feature existed, which is what makes the fallback a
        property of the code rather than a promise about it.

        The timeout matters more than it looks. This runs inside a diner's
        WhatsApp turn, behind a classifier call that already costs ~1.9s p50,
        and a personalisation nicety must never be the reason a reply is late.
        Two indexed queries should take single-digit milliseconds; if they do
        not, something is wrong and the right answer is to send the normal reply.
        """
        if not settings.taste_graph_enabled:
            return ""
        try:
            # Cancelling a database query can invalidate its connection. Keep
            # this optional lookup out of the caller's transaction so a timeout
            # cannot break the cart read that follows, or roll back its work.
            async with AsyncSession(bind=self._db.bind, expire_on_commit=False) as lookup:
                profile = await asyncio.wait_for(
                    profile_for(
                        lookup, diner_wa_id=diner_wa_id, restaurant_id=restaurant_id
                    ),
                    timeout=settings.taste_profile_timeout_ms / 1000.0,
                )
        except TimeoutError:
            log.warning("taste profile lookup timed out; answering without it")
            return ""
        except Exception:  # noqa: BLE001 — never break a reply for a nicety
            log.exception("taste profile lookup failed")
            return ""
        return render_profile(profile)

    async def compose(
        self,
        decision: RoutingDecision,
        message: str,
        restaurant_id: int,
        diner_wa_id: str,
    ) -> str | None:
        """Answer a non-transactional message. None means fall back to a template.

        Returning None rather than raising is deliberate: a model outage should
        degrade the wording, never the service. The caller keeps its static
        reply for that case.
        """
        facts = await self._facts(restaurant_id, diner_wa_id)
        if not facts:
            return None

        # The profile rules ride along ONLY when a profile is actually present.
        # Appending them unconditionally would change the prompt for every diner
        # who has no profile, and the requirement is that those diners get
        # exactly today's behaviour — not a near-identical version of it.
        system = SYSTEM_PROMPT
        if "DINER PROFILE" in facts:
            system += PROFILE_RULES
        system += (
            POPULARITY_RULES if "MOST ORDERED" in facts else NO_POPULARITY_RULES
        )
        # Keyed off the fact itself rather than off the restaurant row, exactly
        # as the two blocks above are: the rules describe how to read the FACTS,
        # so what is in the facts is what decides whether they are sent.
        if "per km" in facts:
            system += DELIVERY_RULES

        messages = [
            {"role": "system", "content": system},
            {"role": "system", "content": f"FACTS\n{facts}"},
            # The intent is passed as a hint, not an instruction. The router is
            # ~90% accurate end to end, so a wrong label must not force a wrong
            # answer to a plainly-worded question.
            {
                "role": "system",
                "content": (
                    f"LANGUAGE: reply in "
                    f"{_LANGUAGES.get(decision.language, _LANGUAGES['und'])}.\n"
                    f"The classifier labelled this message "
                    f"'{decision.intent.value}' (confidence "
                    f"{decision.confidence:.2f}). Treat that as a hint; answer "
                    f"what the diner actually asked."
                ),
            },
            {"role": "user", "content": message},
        ]

        try:
            text, attempts = await self._dispatcher.complete(decision, messages)
        except DispatchError as exc:
            log.warning("composer could not reach a model: %s", exc)
            return None
        except Exception:  # noqa: BLE001 — never break ordering for a phrasing
            log.exception("composer failed")
            return None

        if not text:
            return None

        if _violates_script(text, decision.language):
            # One retry, not a loop. A diner waiting on WhatsApp is better served
            # by a reply in the wrong script than by a third round-trip, so this
            # is bounded and the original answer is kept if the retry also fails.
            log.info("script violation for %s, retrying once", decision.language)
            retry = messages + [
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        "Rewrite that using ONLY the Latin alphabet (a-z). "
                        "No Devanagari, no Telugu script. Same meaning, same "
                        "prices, same length."
                    ),
                },
            ]
            try:
                second, _ = await self._dispatcher.complete(decision, retry)
                if second and not _violates_script(second, decision.language):
                    text = second
                else:
                    log.warning("retry still violated script for %s", decision.language)
            except Exception:  # noqa: BLE001
                log.exception("script retry failed; sending the original")
        if attempts and attempts[-1].model != decision.model:
            log.info(
                "composed by %s after falling back from %s",
                attempts[-1].model, decision.model,
            )
        # Belt and braces on formatting. The prompt asks for WhatsApp syntax and
        # models still emit markdown, and `**bold**` reaches the diner as literal
        # asterisks — a visible defect in every message it appears in. Cheap to
        # normalise deterministically rather than hope.
        text = _MARKDOWN_BOLD.sub(r"*\1*", text)
        text = _MARKDOWN_BULLET.sub("• ", text)
        # WhatsApp hard-limits a text body at 4096; stay well inside it.
        return text[:1500]
