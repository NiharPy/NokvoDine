"""Inbound WhatsApp deliveries, from either provider.

TWO ROUTES, ONE HANDLER. Gupshup's v3 subscription delivers Meta's native
envelope, so past the authentication check there is nothing provider-specific
left to do — `app/channels/routing.py` walks both with the same code. That is
the property that makes a tenant's cutover invisible to everything above this
module.

AUTHENTICATION DIFFERS, AND IT IS THE ONE PLACE IT MUST

  * Meta signs every payload with `X-Hub-Signature-256`. Verified here, FAILING
    CLOSED, ported from `webhook.py` — which learned that lesson the hard way:
    the check used to return True whenever the secret was unset, and the secret
    *was* unset, on an endpoint already subscribed in Meta and exposed through
    a public tunnel. An unset secret is not "checking is off", it is "this
    endpoint is open".

  * Gupshup does not sign callbacks at all. There is no HMAC to verify, so the
    route is authenticated by a high-entropy token in the URL path compared in
    constant time, AND by the payload's `phone_number_id` resolving to a known
    active tenant. Both must hold. An unset token refuses everything.

ACK FIRST, PROCESS AFTER. Meta and Gupshup both retry anything that is not a
fast 200, and a slow handler earns duplicate deliveries or a disabled endpoint.
The work runs in a background task with its OWN database session — FastAPI
finalises `yield` dependencies before background tasks run, so reusing the
request's session here would be a use-after-close.

THIS ROUTE DOES NOT REPLACE `webhook.py`. That process still serves the test
WABA and is the code path a Meta reviewer may re-test; README §6 keeps it until
App Review clears and the cutover happens. This is the multi-tenant path that
real restaurants reach through Gupshup.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.diner import MessageIn, handle_message
from app.catalog.intake import (
    CatalogFollowUp,
    CatalogOrderIntake,
    is_catalog_button,
)
from app.channels import payloads, registry, routing
from app.identity.whatsapp import WhatsAppLogin
from app.messaging import gate, usage
from app.onboarding.service import OnboardingService
from app.chat import idle, navigation, render
from app.marketing import consent as _marketing_consent
from app.models.marketing_consent import ConsentSource as _ConsentSource
from app import platform_bot
from app.channels.base import SendError
from app.cart.idempotency import IdempotencyGuard
from app.cart.extract import looks_like_cart_operation
from app.cart.options import groups_for
from app.cart.pipeline import Effect
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.observability import MESSAGES_GATED
from app.models.messaging import BotSentMessage, MessageStatus
from app.models.restaurant import Restaurant
from app.models.menu import MenuItem
from app.cart.service import CartService
from app.dine_in import codes, sittings
from app.models.order import IN_FLIGHT, Order, status_label
from app.models.table import RestaurantTable
from app.models.whatsapp import ChannelProvider, WhatsAppAccount
from app.router.service import get_router

log = logging.getLogger("nokvo.api.webhooks")

router = APIRouter(prefix="/api/webhooks/whatsapp", tags=["webhooks"])

# What a diner is told when the pipeline could not run. Deliberately not "try
# again" phrasing that implies their message was understood — it was not
# processed at all, and their cart is untouched. Same sentence as `webhook.py`
# uses, for the same reason.
PIPELINE_DOWN_REPLY = (
    "Sorry — I couldn't reach the kitchen system just then. "
    "Nothing has changed in your cart. Please send that again in a moment."
)

# What a diner is told when they sent something this bot cannot read.
#
# ⚠️ THIS EXISTS BECAUSE THE ALTERNATIVE WAS SILENCE, AND SILENCE IS THE WORST
# ANSWER THIS PRODUCT CAN GIVE. `message_text` reads three shapes — text,
# button, interactive — and every other type came back None and was dropped
# with no reply at all. That is invisible to the gate diagnostics, invisible to
# the owner, and indistinguishable to the diner from a business ignoring them.
# Found on 2026-09-19: one diner sent something mid-order that was not text and
# was never answered again, while every other diner on the same number was
# served normally, because nothing about their state had changed and so every
# retry took the identical silent path.
UNREADABLE_REPLY = (
    "Sorry — I can only read typed messages, so I missed that one. "
    "Could you type it instead?"
)

# The same thing, for a diner who sent their location while being asked where
# to deliver. Worth its own sentence because it is the ONE case where the diner
# did something entirely reasonable — arguably more useful than what we asked
# for — and a generic "I can only read typed messages" would read as the bot
# being obtuse rather than limited.
PINNED_ADDRESS_REPLY = (
    "Thanks for the pin! I can't take a delivery address from a location yet — "
    "please type it out, including the flat or house number."
)

#: Inbound types that are NOT somebody asking for something, and must stay
#: silent.
#:
#: ⚠️ A REPLY TO A REACTION IS A BOT THAT CANNOT BE THUMBS-UPPED WITHOUT
#: ARGUING BACK. `reaction` is an emoji placed on a message we already
#: answered; `system` is WhatsApp telling us about a number change; neither is
#: a question. The default for everything NOT in this set is to answer, so a
#: type Meta adds later fails towards saying something rather than towards the
#: silence this whole change exists to remove.
_NO_REPLY_TYPES = frozenset({"reaction", "system", "request_welcome", "ephemeral"})


# ---------------------------------------------------------------- extraction


def reply_id(message: dict) -> str | None:
    """The payload id behind an interactive reply, if there is one.

    `message_text` returns the diner-visible TITLE, which is what the router
    should see. This returns the machine id, which is what the catalog flow's
    own buttons are keyed by — two different questions about the same message.
    """
    if message.get("type") != "interactive":
        return None
    interactive = message.get("interactive") or {}
    reply = interactive.get(interactive.get("type") or "", {}) or {}
    return reply.get("id") or None


def message_text(message: dict) -> str | None:
    """The words to route, from whichever message shape carried them.

    Mirrors `webhook.py:describe_and_route`. An interactive reply is
    represented by its TITLE rather than its payload id, because the id is the
    demo agent's private vocabulary (`spice_medium`) and the router is trained
    on language. A title is what the diner actually saw themselves choose.
    """
    kind = message.get("type")

    if kind == "text":
        return (message.get("text") or {}).get("body") or None
    if kind == "button":
        return (message.get("button") or {}).get("text") or None
    if kind == "interactive":
        interactive = message.get("interactive") or {}
        reply = interactive.get(interactive.get("type") or "", {}) or {}
        return reply.get("title") or reply.get("id") or None
    # Unsupported types — image, audio, location, order — are not routed. They
    # are not errors, and they must not be turned into an empty message that
    # the classifier then has to have an opinion about.
    return None


def flow_submission(message: dict) -> dict | None:
    """The answers from a completed Flow, or None.

    `response_json` is a JSON STRING inside the payload, not an object. A
    malformed one is treated as "not a submission" rather than raised: the ack
    has already gone out, so there is no retry, and dropping to the normal path
    at least answers the diner.
    """
    if message.get("type") != "interactive":
        return None
    interactive = message.get("interactive") or {}
    if interactive.get("type") != "nfm_reply":
        return None
    raw = (interactive.get("nfm_reply") or {}).get("response_json")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("flow reply had unparseable response_json")
        return None
    return parsed if isinstance(parsed, dict) else None


async def _send_cart(db, channel, restaurant, diner_wa_id: str) -> None:
    """Send the cart, falling back to buttons if the flow will not go.

    ⚠️ A FLOW CAN FAIL AT SEND TIME, NOT ONLY AT BUILD TIME. Meta returns
    `(#139000) Blocked by Integrity` when a WABA is not cleared to use Flows —
    and it returns it on the SEND, after we have already decided the flow is
    the right surface. Without this the diner taps "Review order" and gets
    silence, which is the one outcome worse than an old-fashioned cart.

    So the fallback lives at the point of sending rather than the point of
    choosing. Nothing upstream can predict this.
    """
    replies = await _cart_view(db, restaurant, diner_wa_id)
    addressed = render.addressed(replies, diner_wa_id)

    is_flow = (
        len(addressed) == 1
        and addressed[0].get("type") == "interactive"
        and addressed[0]["interactive"].get("type") == "flow"
    )

    try:
        for reply in addressed:
            await channel.send(reply)
        return
    except SendError as exc:
        if not is_flow:
            log.error("could not send the cart: %s", exc)
            return
        log.warning("flow send refused (%s); falling back to the button cart", exc)

    session = await navigation._session(db, restaurant.id, diner_wa_id)
    session.stage = "new"
    navigation._drop_slot(session, navigation.CART_SLOT)  # noqa: SLF001
    await db.commit()
    buttons = await navigation.CartNavigation(db).summary(restaurant.id, diner_wa_id)
    await _send_all(channel, render.addressed(buttons, diner_wa_id))


async def _send_address(
    db, channel, restaurant, diner_wa_id: str, *, new_address: bool = False,
) -> None:
    from app.chat import flow as flowmod
    from app.chat.checkout import resume, start

    # ⚠️ AN IN-FLIGHT CONFIRMATION OUTRANKS EVERYTHING, including a flow. The
    # diner has a live token and a held courier quote; handing them a fresh
    # form would strand both.
    resumed = await resume(db, restaurant, diner_wa_id)
    if resumed is not None:
        await _send_all(channel, render.addressed(resumed, diner_wa_id))
        return

    nav = navigation.CartNavigation(db)
    lines, totals = await nav._view(restaurant.id, diner_wa_id)

    # ⚠️ COMPUTED ONLY WHERE IT IS USED. This ran unconditionally, and
    # `_checkout` is not a read: it loads the address book, sets
    # `stage = ADDRESS_STAGE` and COMMITS. On the path that actually sends the
    # Flow the result was thrown away and `CartFlow.offer` overwrote the stage
    # a moment later — two commits and a discarded prompt on every checkout.
    if not lines or not totals.meets_minimum:
        refusal = await nav._checkout(restaurant, diner_wa_id)  # noqa: SLF001
        await _send_all(channel, render.addressed(refusal, diner_wa_id))
        return
    account = (
        await db.execute(select(WhatsAppAccount).where(
            WhatsAppAccount.restaurant_id == restaurant.id,
        ))
    ).scalar_one_or_none()

    # ⚠️ v2 FIRST, THE PUBLISHED STATIC FLOW BELOW IT. v2 verifies the address
    # inside the form and needs our endpoint to do it; the static one renders
    # even when this application is down. Checkout must not inherit our uptime,
    # so the newer surface is tried and the older one is kept — README §103.
    if account is not None:
        # ⚠️ v3 FIRST: it is the only surface that answers the whole order in
        # one form. Everything below it is a rung of the same ladder, and each
        # rung works without the one above — v3 → v2 → static flow → buttons.
        from app.chat import order_flow_v3

        try:
            v3_offer = await order_flow_v3.offer(db, account, restaurant, diner_wa_id)
            if v3_offer is not None:
                await channel.send(render.addressed([v3_offer], diner_wa_id)[0])
                return
        except Exception:  # noqa: BLE001 — fall to the surface below
            log.exception("could not send checkout v3; falling back")

    if account is not None:
        from app.chat import order_flow_v2

        try:
            v2_offer = await order_flow_v2.offer(db, account, restaurant, diner_wa_id)
            if v2_offer is not None:
                await channel.send(render.addressed([v2_offer], diner_wa_id)[0])
                return
        except Exception:  # noqa: BLE001 — fall to the surface below
            log.exception("could not send checkout v2; falling back")

    # ⚠️ THE CONSOLIDATED FLOWS OUTRANK FAST CHECKOUT; THE STATIC ONE DOES NOT.
    #
    # This is the whole ordering question, and it used to be answered wrongly
    # in both directions. Fast checkout ran FIRST, so for the commonest diner
    # there is — one saved, geocoded address — it returned a button
    # confirmation before any flow was considered. That is why "place order"
    # stopped opening anything: §F's own success condition was to skip the form.
    #
    # Moving it below EVERY flow is the opposite mistake. v3 and v2 know the
    # saved address and show it; the static flow cannot, so it would ask a
    # returning diner to type an address they have already given us — trading
    # §F's measured five actions for a form that asks more questions, not fewer.
    #
    # So: a flow that can carry the address wins, and otherwise the fastest
    # confirmation wins. Both halves of the argument survive.
    ready = await start(db, restaurant, diner_wa_id, new_address=new_address)
    if ready is not None:
        await _send_all(channel, render.addressed(ready, diner_wa_id))
        return

    if account is not None:
        try:
            offered = await navigation.CartFlow(db).offer(
                account, restaurant, diner_wa_id,
                # ⚠️ `CART`, NOT `ADDRESS`, AND META DECIDES THAT — NOT US.
                # The published static flow carries `routing_model: null`, so
                # Meta infers the entry from the FIRST screen in the array and
                # refuses any other:
                #
                #   (#131009) Specified screen ADDRESS is not allowed as first
                #   screen of this flow. Allowed screen name is: CART.
                #
                # So this rung has never opened either. The diner sets
                # quantities and walks to ADDRESS inside the form, which is one
                # extra screen on a FALLBACK and vastly better than the chat
                # prompt this was silently degrading to.
                screen=flowmod.CART, new_address=new_address,
            )
            if offered is not None:
                await channel.send(render.addressed([offered], diner_wa_id)[0])
                return
        except Exception:  # noqa: BLE001 — the address prompt remains usable
            log.exception("could not send address flow; falling back to chat")

    session = await navigation._session(db, restaurant.id, diner_wa_id)
    session.stage = navigation.ADDRESS_STAGE
    # ⚠️ THE CART SLOT, NOT THE ADDRESS ONE. `_send_address` offers the CART
    # Flow opened at its ADDRESS screen, so the token that just became
    # undeliverable is the cart's. Dropping the address slot here would leave
    # a live token for a form the diner never received.
    navigation._drop_slot(session, navigation.CART_SLOT)  # noqa: SLF001
    await db.commit()
    # The Flow could not be delivered, so the chat prompt is built now — this
    # is the one path that needs it.
    fallback = (
        [render.ask_for_address([])]
        if new_address
        else await nav._checkout(restaurant, diner_wa_id)  # noqa: SLF001
    )
    await _send_all(channel, render.addressed(fallback, diner_wa_id))


def profile_name(contacts: list[dict], wa_id: str) -> str | None:
    """The sender's WhatsApp profile name, if Meta sent one.

    ⚠️ **MATCHED ON `wa_id`, NOT TAKEN FROM `contacts[0]`.** The array is a list
    of participants and the payload shape does not promise an order; reading the
    first entry works until the day it does not, and the symptom would be one
    diner's dish labelled with another's name on a shared ticket.
    """
    for contact in contacts or []:
        if str(contact.get("wa_id") or "") == wa_id:
            name = ((contact.get("profile") or {}).get("name") or "").strip()
            return name or None
    return None


async def _seat_from_scan(
    db, restaurant, diner_wa_id: str, text: str, display_name: str | None
):
    """Seat this diner if their message carries one of our table codes.

    Returns the table, or None if the message is not a scan — in which case the
    caller falls through to every ordinary path, which is the whole point. A
    diner who types something resembling a code at a restaurant that does not do
    dine-in gets the greeting, not an error.

    ⚠️ **EVERY REFUSAL IS A FALL-THROUGH, NEVER A MESSAGE.** An unknown code, a
    table taken out of service, a restaurant with dine-in off: all of them
    return None and let the conversation proceed normally.
    `test_an_unknown_mode_is_ignored_rather_than_raising` set that standard for
    a diner-supplied identifier, and a code is one — it arrives in free text the
    diner was free to edit.
    """
    if not restaurant.dine_in_enabled:
        return None
    code = codes.find(text or "")
    if code is None:
        return None

    table = await db.scalar(
        select(RestaurantTable).where(
            RestaurantTable.restaurant_id == restaurant.id,
            RestaurantTable.code == code,
            RestaurantTable.active.is_(True),
        )
    )
    if table is None:
        return None

    await sittings.open_at(db, table, diner_wa_id, display_name=display_name)
    # ⚠️ **THE CART IS MINTED HERE, NOT LEFT TO THE FIRST "ADD".** `greeting`
    # asks the delivery-or-collection question when nothing has answered it, and
    # the answer lives on the cart — so without a cart the diner would be asked
    # how they want food handed over while sitting in the dining room. Creating
    # it is what records that the table already answered (§183).
    await CartService(db).get_cart(restaurant.id, diner_wa_id, create=True)
    return table


async def _send_tracking(db, channel, restaurant, diner_wa_id: str, text: str) -> None:
    from app.chat import tracking_flow

    owned = select(Order).where(
        Order.restaurant_id == restaurant.id, Order.diner_wa_id == diner_wa_id,
    )
    codes = re.findall(r"\bND[A-Z0-9]{4,14}\b", text.upper())
    if codes:
        query = owned.where(Order.code.in_(codes))
    else:
        query = owned.where(Order.status.in_(IN_FLIGHT))
    orders = list((await db.execute(
        query.order_by(Order.created_at.desc(), Order.id.desc()).limit(10)
    )).scalars())
    if not orders and not codes:
        orders = list((await db.execute(
            owned.order_by(Order.created_at.desc(), Order.id.desc()).limit(1)
        )).scalars())
    if not orders:
        await _reply(channel, diner_wa_id, (
            "I couldn't find that order for you at this restaurant."
            if codes else "You don't have an order at this restaurant yet."
        ))
        return
    if len(orders) > 1:
        await _send_all(channel, [payloads.list_(
            diner_wa_id, header="Your orders", body="Which order would you like to track?",
            button="Choose order", sections=[{
                "title": "Your orders", "rows": [
                    {"id": f"track:{o.code}", "title": o.code,
                     "description": status_label(o)} for o in orders
                ],
            }],
        )])
        return
    order = orders[0]
    body = f"Order {order.code}: {status_label(order)}."
    previous_hash = order.tracking_token_hash
    try:
        offered = await tracking_flow.offer(
            db, restaurant.id, diner_wa_id, order.code, body,
        )
        if offered is not None:
            await channel.send(offered)
            await db.commit()
            return
    except Exception:  # noqa: BLE001 — a tracker failure still gets a status
        log.exception("could not send tracking flow; falling back to status")
        order.tracking_token_hash = previous_hash
        await db.commit()
    await _reply(channel, diner_wa_id, body)


async def _flow_submission(db, restaurant, diner_wa_id: str, submission: dict):
    """Route one `nfm_reply` to the flow that sent it.

    TWO FLOWS, ONE WEBHOOK. The submission carries a `flow_token` and nothing
    that says which form it came from, so the `kind` recorded beside the token
    when the flow was SENT is the only way to tell — and checking the token
    against what we stored is what makes a replayed or forged submission land
    nowhere.
    """
    # ⚠️ THE TRACKER IS CHECKED FIRST, AND NOT VIA THE SESSION AT ALL.
    # `pending_flow` is a single slot, overwritten by the next cart — and the
    # tracker outlives many carts, because it is sent when the kitchen accepts
    # and may be answered an hour later. Its `flow_token` IS the order's
    # tracking token, so the submission identifies its own order by the same
    # hash lookup the tracking page uses, with no session state to go stale.
    # `app/chat/tracking_flow.py` argues it at length.
    feedback = await _tracking_feedback(db, restaurant, submission)
    if feedback is not None:
        return feedback

    session = await navigation._session(db, restaurant.id, diner_wa_id)  # noqa: SLF001
    # ⚠️ THE SLOT NAME IS THE KIND NOW. Each form has its own key on
    # `pending_flow`, so a customize token and a cart token coexist instead of
    # one overwriting the other — see the namespace comment in `navigation.py`.
    # ⚠️ CHECKED BEFORE THE OTHERS, because its token is the one identifier a
    # callback carries and it is recorded on a column for exactly that reason.
    if session.flow_v2_token and submission.get("flow_token") == session.flow_v2_token:
        from app.chat import order_flow_v2, table_flow

        # ⚠️ **ONE TOKEN COLUMN, AND THE SLOT IS WHAT SAYS WHICH FORM SENT IT
        # (§191).** The dine-in form reuses `flow_v2_token` for the reason v3
        # does — a diner is never inside two checkout forms at once — so without
        # this a table's submission would be handed to v2's handler, which would
        # find no `terms` tick, log a confused warning and answer with the cart
        # instead of placing the round. `app/api/flows.py` dispatches the same
        # way for the same reason.
        handler = (
            table_flow
            if navigation._slot(session, table_flow.SLOT)  # noqa: SLF001
            else order_flow_v2
        )
        return await handler.submitted(
            db, restaurant, diner_wa_id, submission, session
        )

    stored = navigation._slot(session, navigation.CUSTOMIZE_SLOT)  # noqa: SLF001

    from app.chat import menu_picker
    menu_stored = navigation._slot(session, menu_picker.SLOT)
    if menu_stored and submission.get("flow_token") == menu_stored.get("flow_token"):
        navigation._drop_slot(session, menu_picker.SLOT)
        await db.commit()
        return await menu_picker.submitted(db, restaurant, diner_wa_id, submission, menu_stored)

    if stored and submission.get("flow_token") == stored.get("flow_token"):
        # Single-use, cleared before the dish is added so a redelivery cannot
        # add it twice. Only the customize slot — an address list open beside
        # it survives.
        session.stage = "new"
        navigation._drop_slot(session, navigation.CUSTOMIZE_SLOT)  # noqa: SLF001
        await db.commit()
        return await navigation.CustomizeFlow(db).submitted(
            restaurant, diner_wa_id, submission, stored
        )

    return await navigation.CartFlow(db).submitted(
        restaurant, diner_wa_id, submission
    )


async def _tracking_feedback(db, restaurant, submission: dict):
    """A rating from the order tracker, or None if this is not one.

    Returns replies for the caller to send, exactly as the other flow handlers
    do. `None` means "not mine" and lets the cart flows have it.
    """
    from app.self_delivery import tracking

    token = submission.get("flow_token") or ""
    try:
        order = await tracking.resolve(db, token)
    except tracking.TrackingNotFound:
        return None

    if order.restaurant_id != restaurant.id:
        # A token that resolves to another tenant's order is not a routing
        # question, it is a forged submission. Refused silently — the same
        # posture the courier callback takes.
        log.warning("tracking submission for an order on another restaurant")
        return None

    # ⚠️ ONE FLOW, TWO SUBMISSIONS, AND THE KEY IS WHAT TELLS THEM APART.
    # REVIEW completes with `rating`; SUPPORT completes with `issue`. Both
    # carry the same `flow_token` — the order's tracking token — so the order is
    # already resolved by the time we get here and the only remaining question
    # is which screen the diner finished on.
    issue = str(submission.get("issue") or "").strip()
    if issue:
        return await _open_support_ticket(db, restaurant, order, issue)

    try:
        rating = int(str(submission.get("rating", "")).strip())
    except ValueError:
        rating = 0
    if not 1 <= rating <= 5:
        log.info("tracking submission with no usable rating for %s", order.code)
        return []

    if not tracking.can_review(order):
        # ⚠️ THE SAME RULE THE HTTP ROUTE ENFORCES, AND IT HAS TO BE HERE TOO.
        # The flow is sent on acceptance, so a diner CAN open it and rate the
        # meal before it arrives — and a rating collected mid-cook is a rating
        # of the wait, which the restaurant cannot tell apart afterwards.
        return [
            payloads.text(
                order.diner_wa_id,
                f"Thanks! We'll ask again once order {order.code} has arrived.",
            )
        ]

    comment = str(submission.get("comment") or "").strip() or None
    await tracking.leave_feedback(db, order, rating=rating, comment=comment)
    log.info("feedback %d/5 recorded for order %s", rating, order.code)

    return [
        payloads.text(
            order.diner_wa_id,
            f"Thanks for the feedback on order {order.code} — it goes straight "
            f"to {restaurant.name}.",
        )
    ]


async def _open_support_ticket(db, restaurant, order, issue: str):
    """A diner reporting a problem, from the tracker's support screen.

    ⚠️ NOT GATED ON THE ORDER BEING COMPLETE, which the rating is. An order
    that never turned up is exactly the one worth complaining about, and a
    support box that only opened after delivery would be shut for the whole
    period it is most needed.
    """
    from app.support import service as support

    try:
        ticket = await support.open_ticket(db, order, body=issue)
    except support.WindowClosed:
        # ⚠️ THEY MUST BE TOLD. The Flow is static and baked at send time, so
        # it cannot hide the support screen once the window shuts — a diner can
        # still open it, type a paragraph and press send. Swallowing that
        # silently is the worst available outcome: they believe the restaurant
        # is ignoring them.
        log.info("support submission after the window closed on %s", order.code)
        return [
            payloads.text(
                order.diner_wa_id,
                f"Sorry — it's too late to raise this on order {order.code} "
                f"here. Message {restaurant.name} directly and they'll help.",
            )
        ]

    if ticket is None:
        # An empty submission. Not an error to put on somebody's phone.
        return []

    await db.commit()
    log.info(
        "support ticket %s raised on order %s at restaurant %s",
        ticket.id, order.code, restaurant.id,
    )

    # ⚠️ AFTER THE COMMIT, AND IT CANNOT FAIL THIS HANDLER. The ticket exists
    # and the diner is about to be told so; the email is the restaurant's
    # notification and nothing about the diner's outcome depends on it.
    # `ticket_raised` swallows everything and the mailer has a short timeout,
    # because this runs inside a webhook Meta is timing.
    from app.support import notify as support_notify

    await support_notify.ticket_raised(restaurant, ticket, order.code)

    # ⚠️ NO PROMISE ABOUT TIMING. The restaurant sees this in the console and,
    # until a mail sender exists, nowhere else — so "shortly" would be a
    # commitment the product cannot keep. What IS true is that it arrived and
    # that somebody will read it.
    return [
        payloads.text(
            order.diner_wa_id,
            f"Thanks — that's gone to {restaurant.name} about order "
            f"{order.code}. They'll come back to you here.",
        )
    ]


async def _send_customization(
    db, channel, restaurant, diner_wa_id: str, replies: list[dict], item
) -> None:
    """Send the customization replies, falling back to buttons on a refusal.

    ⚠️ A FLOW CAN FAIL AT SEND TIME, NOT ONLY AT BUILD TIME — the lesson
    `_send_cart` already records. Meta answers `(#139000) Blocked by Integrity`
    for a WABA not cleared to use Flows, and it does so on the SEND, after the
    surface was chosen. Without this the diner taps "Choose options" and gets
    silence, which is worse than an old-fashioned picker.
    """
    addressed = render.addressed(replies, diner_wa_id)
    is_flow = bool(addressed) and (
        addressed[0].get("interactive", {}).get("type") == "flow"
    )

    try:
        for reply in addressed:
            await channel.send(reply)
    except SendError as exc:
        if not is_flow:
            raise
        log.warning("customization flow refused at send: %s", exc)
        if item is None:
            return
        groups = await groups_for(db, item.id)
        if not groups:
            return
        session = await navigation._session(db, restaurant.id, diner_wa_id)
        pending = navigation._slot(session, navigation.CUSTOMIZE_SLOT)
        fallback = await navigation.CustomizeFlow(db)._start_picking(  # noqa: SLF001
            restaurant, diner_wa_id, item, groups, quantity=int(pending.get("quantity", 1))
        )
        await _send_all(channel, render.addressed(fallback, diner_wa_id))


async def _send_navigation(db, channel, restaurant, diner, replies):
    if not replies or replies[0].get("interactive", {}).get("type") != "flow":
        await _send_all(channel, render.addressed(replies, diner))
        return
    session = await navigation._session(db, restaurant.id, diner)
    token = replies[0]["interactive"]["action"]["parameters"]["flow_token"]
    custom = navigation._slot(session, navigation.CUSTOMIZE_SLOT)
    if custom.get("flow_token") == token:
        item = await db.get(MenuItem, custom["item_id"])
        await _send_customization(db, channel, restaurant, diner, replies, item)
        return
    try:
        for reply in render.addressed(replies, diner):
            await channel.send(reply)
    except SendError:
        from app.chat.menu_picker import SLOT
        navigation._drop_slot(session, SLOT)
        await db.commit()
        await _send_all(channel, render.addressed(await navigation.menu(db, restaurant), diner))


async def _cart_view(db, restaurant, diner_wa_id: str) -> list[dict]:
    """The cart, as a Flow when one fits and as buttons when it does not.

    The fallback is not defensive clutter: a cart with more lines than the flow
    has slots, a tenant with no flow configured, and an older WhatsApp client
    are all real, and each of them still has to be able to order.
    """
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none()

    if account is not None:
        try:
            offered = await navigation.CartFlow(db).offer(
                account, restaurant, diner_wa_id
            )
            if offered is not None:
                return [offered]
        except Exception:  # noqa: BLE001 — never lose the cart to a flow error
            log.exception("could not offer the cart flow; falling back to buttons")

    return await navigation.CartNavigation(db).summary(restaurant.id, diner_wa_id)


# ------------------------------------------------------------------ handling


async def _record_unroutable(
    db: AsyncSession, provider_message_id: str, phone_number_id: str | None
) -> None:
    """Claim an undeliverable message so its retries stop.

    `processed_messages.restaurant_id` is nullable precisely for this: "a
    delivery can be rejected before the tenant is known — an unknown
    phone_number_id still needs recording so retries stay deduped". Dropping it
    silently means the provider redelivers forever and nothing shows why.
    """
    if not provider_message_id:
        return
    guard = IdempotencyGuard(db)
    if await guard.claim(provider_message_id, None, None):
        await guard.complete(provider_message_id, MessageStatus.ignored)
        await db.commit()
    log.warning(
        "dropped %s: no active tenant for phone_number_id %s",
        provider_message_id, phone_number_id,
    )


async def handle_account_updates(payload: dict) -> None:
    """Meta telling us something happened TO an account, not through it.

    Two events matter, and both belong to Coexistence. When a restaurant
    changes phone, reinstalls the WhatsApp Business app or re-registers its
    number, Meta automatically detaches the Cloud API companion and reattaches
    it once registration finishes — usually within minutes.

        ACCOUNT_OFFBOARDED   sends will fail until further notice
        ACCOUNT_RECONNECTED  they will not

    WITHOUT THIS, THE GAP IS INVISIBLE AND LOOKS LIKE A BUG. Meta documents
    that Cloud API sends fail throughout, so a restaurant whose owner merely
    bought a new phone would produce a burst of send errors with no state
    anywhere explaining them, and every diner message in that window would go
    unanswered for no legible reason.

    The account is identified by WABA — these envelopes carry no phone number,
    so `routing.resolve_tenant` cannot answer them.

    Never raises. Meta has its acknowledgement and there is no retry coming.
    """
    async with SessionLocal() as db:
        service = OnboardingService(db)

        for entry in payload.get("entry") or []:
            waba_id = str(entry.get("id") or "")
            for change in entry.get("changes") or []:
                if change.get("field") != "account_update":
                    continue
                event = (change.get("value") or {}).get("event") or ""
                if event not in ("ACCOUNT_OFFBOARDED", "ACCOUNT_RECONNECTED"):
                    # `account_update` also carries review results, capability
                    # changes and the PARTNER_ADDED that fires on signup. None
                    # of those are ours to act on here.
                    continue
                if not waba_id:
                    continue

                try:
                    account = await service.by_waba(waba_id)
                    if account is None:
                        log.warning(
                            "%s for WABA %s, which is not ours", event, waba_id
                        )
                        continue
                    if event == "ACCOUNT_OFFBOARDED":
                        await service.offboarded(account, actor="meta:webhook")
                    else:
                        await service.reconnected(account, actor="meta:webhook")
                except Exception:  # noqa: BLE001 - one event must not lose the rest
                    log.exception("failed to apply %s for WABA %s", event, waba_id)


async def handle_flow_events(payload: dict) -> None:
    """Meta's alerts about our own Flows. Runs after the 200.

    ⚠️ THIS FIELD WAS NOT SUBSCRIBED FOR MONTHS, AND ITS ABSENCE IS WHY EVERY
    TRACKER WAS BROKEN IN SILENCE. `flows` is where Meta reports
    `public-key-missing` and `public-key-signature-verification` — the exact
    failure README §98 describes, announced by the platform the whole time to
    an app that had not asked to hear it.

    ⚠️ THE WHOLE `value` IS LOGGED VERBATIM, NOT JUST THE FIELDS NAMED BELOW.
    Meta's published reference does not document this payload, so the field
    names here come from a third-party client library — evidence, not proof.
    `app/channels/routing.py:ECHO_KEY` records what happens when a handler
    reaches for a key that is not there: it finds nothing, says nothing, and
    reads as "no events" rather than "wrong shape". Dumping the payload means a
    guess that is wrong costs a scruffy log line instead of another silent
    month.

    Never raises. Meta has its acknowledgement already.
    """
    from app.core.observability import FLOW_ALERTS

    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            if change.get("field") != "flows":
                continue
            value = change.get("value") or {}
            if not isinstance(value, dict):
                log.warning("flows webhook carried a non-object value: %r", value)
                continue

            event = str(value.get("event") or "UNKNOWN")
            FLOW_ALERTS.labels(event=event).inc()

            # A status change is news; everything else on this field is a
            # problem being reported, so it is louder.
            if event == "FLOW_STATUS_CHANGE":
                log.info(
                    "flow %s: %s -> %s (%s)",
                    value.get("flow_id"),
                    value.get("old_status"),
                    value.get("new_status"),
                    value.get("message"),
                )
            else:
                log.error(
                    "flow alert %s on %s: %s | full payload: %s",
                    event, value.get("flow_id"), value.get("message"), value,
                )


async def handle_statuses(payload: dict) -> None:
    """Delivery statuses for messages WE sent. Runs after the 200 has gone out.

    `routing.iter_statuses` was written when the envelope walkers were and had
    NO CALLER until 2026-08-27, which is how a WABA with no currency configured
    came to accept every login code with a 200 and drop all of them while the
    database showed a green tick. Meta reported `failed` with the reason on this
    webhook the whole time; nothing read it.

    THE STATUS IS THE ONLY HONEST EVIDENCE. A 200 from Graph means "queued".
    Whether a message reached a handset is a question only the provider can
    answer, and this is where it answers.

    Never raises. Meta has its acknowledgement already, so there is no retry —
    an exception here would just lose the information a second way.
    """
    async with SessionLocal() as db:
        login = WhatsAppLogin(db)
        for phone_number_id, status in routing.iter_statuses(payload):
            message_id = status.get("id") or ""
            state = status.get("status") or ""
            if not message_id:
                continue

            # ⚠️ BEFORE THE LOGIN-CODE BRANCH BELOW, WHICH `continue`s. Sign-in
            # codes are the `authentication` category — the most expensive of
            # the four — so recording after that branch would leave exactly the
            # messages worth counting out of the count. See
            # `app/messaging/usage.py`.
            try:
                await usage.record(db, phone_number_id, status)
            except Exception:  # noqa: BLE001 - a tally must not cost a status
                log.exception("failed to record usage for %s", message_id)

            # Meta's own words, kept verbatim. They are addressed to whoever
            # has to fix it — "your WhatsApp Business account currency is not
            # configured" is an instruction, and any paraphrase loses the link
            # and the specificity.
            reason = None
            for err in status.get("errors") or []:
                detail = (err.get("error_data") or {}).get("details")
                reason = detail or err.get("title") or err.get("message")
                if reason:
                    reason = f"{err.get('code')}: {reason}"
                    break

            try:
                if await login.record_status(message_id, state, reason):
                    continue
            except Exception:  # noqa: BLE001 - one status must not lose the rest
                log.exception("failed to record status for %s", message_id)

            # Not a login code. Logged at warning only when it failed, because
            # a failed outbound message to a diner is worth knowing about and
            # a successful one is noise.
            if state == "failed":
                log.warning(
                    "outbound message %s failed: %s", message_id, reason or "unknown"
                )


async def handle_echoes(payload: dict) -> None:
    """Meta telling us the BUSINESS sent a message. Runs after the 200.

    Two origins share this shape: `smb_message_echoes` is Coexistence — the
    owner typing in the WhatsApp Business app on a number NOKVO also sends
    from — and `message_echoes` is a Cloud API business sending through
    another surface. Either way, it is the one signal that the owner (or
    something acting as the owner) is answering a diner directly, and that is
    exactly when the bot needs to step back — see `app/messaging/gate.py`.

    ⚠️ AN ECHO OF OUR OWN SEND MUST NEVER PAUSE THE BOT ON ITSELF. Every id
    the platform sends is ledgered by `gate.RecordingChannel` and by
    `Notifier.drain_once`; an echo whose id is in that ledger is skipped here,
    not paused on. Without this check, the bot would silence itself for ten
    minutes after every single reply it sends.

    Reads nothing and opens no session when the envelope carries no echo —
    the normal case for almost every delivery, since this task runs on EVERY
    Meta webhook. Same laziness `handle_statuses` and `handle_account_updates`
    already have for their own fields.

    Never raises. Meta has its acknowledgement already, so there is no retry —
    an exception here would just lose the information a second way, the same
    rule those two state above.
    """
    echoes = list(routing.iter_echoes(payload))
    if not echoes:
        return

    async with SessionLocal() as db:
        for phone_number_id, echo in echoes:
            echo_id = echo.get("id") or ""
            diner_wa_id = echo.get("to") or ""

            if echo_id and (
                await db.execute(
                    select(BotSentMessage).where(
                        BotSentMessage.provider_message_id == echo_id
                    )
                )
            ).scalar_one_or_none():
                # Our own send, echoed back. Not the owner.
                continue

            restaurant_id = await routing.resolve_tenant(db, phone_number_id)
            if restaurant_id is None or not diner_wa_id:
                continue

            await gate.pause(db, restaurant_id, diner_wa_id)
            await db.commit()
            log.info(
                "owner reply seen for restaurant %s — bot paused for %s",
                restaurant_id, gate.PAUSE,
            )


async def handle_inbound(payload: dict, provider: ChannelProvider) -> None:
    """Process one webhook envelope. Runs AFTER the 200 has gone out.

    Must never raise. The provider already has its acknowledgement, so there is
    no retry coming — an exception escaping here is a diner who asked for food
    and got silence, which README §23 records as the failure worth being loud
    about.
    """
    engine = get_router()

    async with SessionLocal() as db:
        # Diners already told, this envelope, that we could not read what they
        # sent. See the album note at the point it is checked.
        unreadable_told: set[str] = set()

        # ⚠️ `contacts` STOPPED BEING DISCARDED AT §190. It carries the sender's
        # WhatsApp profile name, which is the only name this product has for a
        # diner — `diners` has no name column — and a shared table is the first
        # surface that needs one: "Biryani ×1" on a six-person ticket tells a
        # waiter nothing about which chair it goes to.
        for phone_number_id, contacts, message in routing.iter_messages(payload):
            provider_message_id = message.get("id") or ""
            diner_wa_id = message.get("from") or ""

            restaurant_id = await routing.resolve_tenant(db, phone_number_id)
            if restaurant_id is None:
                # ---- NOKVO's own number: the central discovery bot
                #
                # ⚠️ REACHED ONLY BY A NUMBER THAT BELONGS TO NO TENANT AND
                # MATCHES THE CONFIGURED PLATFORM ID. Both conditions, in that
                # order, so a misconfigured `PLATFORM_PHONE_NUMBER_ID` can at
                # worst do nothing — it can never divert a restaurant's orders
                # to a bot that has no menu and no cart.
                #
                # The platform bot reads the sender's `wa_id` and writes
                # nothing; see `app/platform_bot/handler.py` and README §65.
                if (
                    phone_number_id
                    and phone_number_id == settings.platform_phone_number_id
                ):
                    channel = registry.platform_channel()
                    if channel is not None:
                        if provider_message_id:
                            await channel.mark_read(provider_message_id)
                        # ⚠️ THE WHOLE MESSAGE, NOT JUST ITS REPLY ID. The
                        # platform bot recommends kitchens now, so it needs
                        # the words that were typed and the pin that was
                        # shared — neither of which survives `reply_id`, and
                        # a location does not survive `message_text` either.
                        await platform_bot.handle(
                            channel, diner_wa_id, message
                        )
                        continue
                    log.warning(
                        "message on the platform number but no platform "
                        "credentials are configured"
                    )
                await _record_unroutable(db, provider_message_id, phone_number_id)
                continue

            restaurant = (
                await db.execute(
                    select(Restaurant).where(Restaurant.id == restaurant_id)
                )
            ).scalar_one_or_none()
            if restaurant is None:
                await _record_unroutable(db, provider_message_id, phone_number_id)
                continue

            # ---- the bot has been asked to stay out of this
            #
            # Two independent reasons, checked together because both mean the
            # same thing to everything below: nothing here composes a reply.
            # The console switch (`WhatsAppAccount.bot_enabled`) is
            # restaurant-wide; a conversation pause (`DinerSession
            # .bot_paused_until`) is automatic, set by `handle_echoes` below
            # when the owner is seen typing to THIS diner. See
            # `app/messaging/gate.py`.
            #
            # ABOVE `registry.provider_for` AND EVERY BRANCH BELOW IT,
            # DELIBERATELY: nothing between here and the end of the loop may
            # run first, or a paused conversation could still get a catalog
            # order applied, a Flow answered, or a reply composed by the LLM
            # — the entire point is that NONE of that happens.
            # ⚠️ EVALUATED SEPARATELY RATHER THAN IN ONE `or`, SO THE METRIC
            # CAN SAY WHICH GATE CLOSED. The short-circuit is preserved
            # exactly — `paused()` is still not queried when the switch is
            # already off — but "the owner switched the bot off" and "the
            # owner is typing to this one diner right now" are different
            # incidents with different fixes, and a single counter that
            # conflated them would answer neither.
            gated: str | None = None
            if not await gate.bot_enabled(db, restaurant_id):
                gated = "bot_disabled"
            elif await gate.paused(db, restaurant_id, diner_wa_id):
                gated = "conversation_paused"

            if gated:
                # ⚠️ THE ONLY SIGNAL THIS PATH EMITS, AND IT EXISTS BECAUSE
                # THIS WENT UNNOTICED TWICE. Staying quiet is correct
                # behaviour; being INVISIBLE while doing it is what cost §150
                # three days and §152 another four. See `MESSAGES_GATED`.
                MESSAGES_GATED.labels(reason=gated).inc()
                # Still CLAIMED, not just dropped. `Notifier._within_window`
                # reads `processed_messages` as WhatsApp's 24h customer-service
                # window; skipping the claim would both make this diner look
                # unreachable to it and leave the provider redelivering
                # forever. Same shape as `_record_unroutable` above.
                #
                # No `mark_read`: silence means silence, and on a Coexistence
                # number the owner's own app ticks the message when they read
                # it — a second tick from us would be the platform
                # narrating over them.
                if provider_message_id and await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.ignored
                    )
                    await db.commit()
                continue

            channel = gate.RecordingChannel(
                await registry.provider_for(db, restaurant_id),
                # The module-global name, not a direct import, so a caller
                # that has swapped `webhooks.SessionLocal` for a test database
                # (every `handle_inbound` test does) reaches the same one here.
                session_factory=SessionLocal,
            )

            # Read receipt first and best-effort — it never raises, and it is
            # what stops a diner staring at an unticked message while the
            # classifier runs.
            if provider_message_id:
                await channel.mark_read(provider_message_id)

            # ---- the diner walked away and came back
            #
            # BEFORE EVERY BRANCH BELOW, because all of them read conversation
            # state that may be days old. `await_address` is the one that bites:
            # it makes the next message an address no matter what it says or
            # when it arrives. See `app/chat/idle.py`.
            #
            # Under the gate, not above it: while the bot is switched off or the
            # owner is answering by hand, the clock is not the diner's to run and
            # nothing here should be forgetting their cart.
            session = await navigation._session(db, restaurant_id, diner_wa_id)
            forgotten = await idle.reset_if_idle(
                db, session, restaurant_id, diner_wa_id, message
            )
            # Stamped for every message that gets THIS far, which is not every
            # message: the gate above returns first when the bot is off or the
            # owner is answering by hand, so a diner ignored all night leaves no
            # stamp at all. That gap is real and is covered in `idle.last_spoke`
            # by `processed_messages`, which the gate claims into before it
            # drops anything. Do not "fix" it by moving this above the gate —
            # the reset must not run for a conversation the bot does not own.
            session.last_diner_message_at = datetime.now(UTC)
            await db.commit()
            if forgotten:
                # Sent before the message is processed, so the diner reads why
                # their cart is empty first and the reply to what they actually
                # said second.
                await _reply(channel, diner_wa_id, forgotten)

            # ---- a cart the diner assembled in the catalog
            #
            # Claimed FIRST, so a redelivered `order` cannot double-add. The
            # normal path claims inside `handle_message`; this one has to do it
            # itself because it never gets there.
            if message.get("type") == "order":
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    log.info("duplicate catalog order %s ignored", provider_message_id)
                    continue
                await _catalog_order(db, channel, restaurant, diner_wa_id, message)
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a completed Flow: the whole cart, submitted at once
            #
            # `nfm_reply` carries the form's answers as a JSON string. It is
            # the surface that escapes the three-button ceiling, so the cart
            # arrives complete rather than one tap at a time.
            submission = flow_submission(message)
            if submission is not None:
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                try:
                    replies = await _flow_submission(
                        db, restaurant, diner_wa_id, submission
                    )
                    await _send_navigation(db, channel, restaurant, diner_wa_id, replies)
                except Exception:  # noqa: BLE001 — the ack has gone
                    log.exception("flow submission failed")
                    await _reply(channel, diner_wa_id, PIPELINE_DOWN_REPLY)
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a menu tap: a category, a dish, a spice level
            #
            # Before the router, and for the same reason the catalog buttons
            # are: `cat:breads` is an id this application minted, not language,
            # and asking a classifier to interpret it would be both wasteful
            # and unreliable.
            tapped = reply_id(message)

            # ---- the answer to the one-time promotions question
            #
            # ⚠️ BEFORE THE ROUTER, like every other id this application minted.
            # `promos:yes` is not language, and asking a classifier to interpret
            # it would be both wasteful and unreliable — the rule the menu taps
            # below already follow.
            if _marketing_consent.is_opt_in_reply(tapped):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                if tapped == _marketing_consent.OPT_IN_YES:
                    await _marketing_consent.grant(
                        db,
                        restaurant_id,
                        diner_wa_id,
                        source=_ConsentSource.asked,
                    )
                    reply = _marketing_consent.OPT_IN_ACCEPTED.format(
                        restaurant=restaurant.name
                    )
                else:
                    await _marketing_consent.decline(db, restaurant_id, diner_wa_id)
                    reply = _marketing_consent.OPT_IN_DECLINED
                await _send_all(
                    channel,
                    render.addressed([payloads.text("", reply)], diner_wa_id),
                )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            if tapped and tapped.startswith("track:"):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                code = tapped.split(":", 1)[1]
                if re.fullmatch(r"ND[A-Z0-9]{4,14}", code):
                    await _send_tracking(db, channel, restaurant, diner_wa_id, code)
                if provider_message_id:
                    await IdempotencyGuard(db).complete(provider_message_id)
                continue
            if render.is_menu_action(tapped):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                nav = navigation.MenuNavigation(db)
                item = None
                if tapped.startswith(f"{render.ITEM}:"):
                    item = await nav._owned(restaurant.id, tapped.split(":", 1)[1])
                from app.cart.options import groups_for
                if item is not None and item.available and await groups_for(db, item.id):
                    account = (await db.execute(select(WhatsAppAccount).where(
                        WhatsAppAccount.restaurant_id == restaurant.id
                    ))).scalar_one_or_none()
                    replies = await navigation.CustomizeFlow(db).offer(
                        account, restaurant, diner_wa_id, item.slug
                    )
                    await _send_customization(db, channel, restaurant, diner_wa_id, replies, item)
                    replies = None
                else:
                    replies = await nav.handle(restaurant, diner_wa_id, tapped)
                if replies is not None:
                    await _send_navigation(db, channel, restaurant, diner_wa_id, replies)
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- "Cancel order", from the button on a payment confirmation
            #
            # ⚠️ IT ASKS RATHER THAN CANCELS. `confirmed=False` returns
            # `needs_confirmation`, exactly as typing "cancel my order" does —
            # the button is a shortcut to the question, not past it. A thumb
            # that lands on the wrong row of a busy chat costs a sentence.
            #
            # The code travels in the id, so this can only ever mean the order
            # the button was printed on. `plan_cancellation` still re-checks
            # the window, and `OrderService.cancel` re-checks it again under a
            # row lock — the kitchen may have accepted since this was sent.
            cancel_code = render.order_cancel_code(tapped)
            if cancel_code:
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                # The domain owner directly, rather than the API layer's
                # private `_handle_order_intent`: that function exists to fold
                # this into the cart's `CartOutcome` shape for the agent, and
                # there is no cart here — just a button with an order code on
                # it.
                from app.orders.lifecycle import OrderLifecycle

                outcome = await OrderLifecycle(db).plan_cancellation(
                    restaurant_id, diner_wa_id,
                    confirmed=False, code=cancel_code,
                )
                await channel.send(payloads.text(diner_wa_id, outcome.message))
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a cart tap: view, edit, +/-, remove, checkout
            if render.is_cart_action(tapped):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                # ⚠️ "VIEW CART" AND "EDIT CART" NO LONGER OPEN A FLOW.
                #
                # They used to: `_send_cart` offers the cart Flow and the whole
                # order view was a form. The rule now is that PLACE ORDER is the
                # only control that opens one — a diner tapping to look at their
                # own cart, or to change a quantity, should not be handed a form
                # to fill in and submit. `CartNavigation.handle` answers both
                # with ordinary buttons and lists, which is also what makes the
                # add-items list able to travel with them.
                # ⚠️ `CHECKOUT` ONLY, AND `TAKEAWAY` DELIBERATELY FALLS
                # THROUGH TO `handle`. `_send_address` exists to pick a
                # checkout Flow, and every one of those Flows asks for an
                # address — which is the one question a collection has no
                # answer to. Routing takeaway here would hand somebody
                # standing at the counter a form demanding their street.
                if tapped == render.CHECKOUT:
                    await _send_address(db, channel, restaurant, diner_wa_id)
                    replies = None
                else:
                    replies = await navigation.CartNavigation(db).handle(
                        restaurant, diner_wa_id, tapped
                    )
                if replies is not None:
                    await _send_all(channel, render.addressed(replies, diner_wa_id))
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- choosing what goes in a dish
            #
            # Before the router, like every other application-minted id.
            # `opt:go:peri_peri_burrito` is not language.
            if render.is_option_action(tapped):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                account = (
                    await db.execute(
                        select(WhatsAppAccount).where(
                            WhatsAppAccount.restaurant_id == restaurant.id
                        )
                    )
                ).scalar_one_or_none()
                replies = await navigation.CustomizeFlow(db).handle(
                    account, restaurant, diner_wa_id, tapped
                )
                if replies is not None:
                    await _send_customization(
                        db,
                        channel,
                        restaurant,
                        diner_wa_id,
                        replies,
                        await navigation.MenuNavigation(db)._owned(  # noqa: SLF001
                            restaurant.id, tapped.split(":")[-1]
                        ),
                    )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- an answer to "where should we deliver this?"
            #
            # Before the router for the same reason every other tap is: `addr:
            # use:41` is an id this application minted. Placing the order is on
            # the far side of this branch — see `AddressNavigation.handle`.
            if render.is_address_action(tapped):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                if tapped == f"{render.ADDR}:{render.ADDR_NEW}":
                    await _send_address(
                        db, channel, restaurant, diner_wa_id, new_address=True,
                    )
                    replies = None
                else:
                    replies = await navigation.AddressNavigation(db).handle(
                        restaurant, diner_wa_id, tapped
                    )
                if replies is not None:
                    await _send_all(channel, render.addressed(replies, diner_wa_id))
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a button the catalog flow itself asked for
            #
            # Intercepted BEFORE the router, because the router is trained on
            # language and `cat_spice:chicken_biryani:medium` is not language.
            button = reply_id(message)
            if is_catalog_button(button):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                await _catalog_button(db, channel, restaurant, diner_wa_id, button)
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a table's QR, scanned
            #
            # Before every language path, because `TBLK7M2P` is not language —
            # the same argument the catalog button above makes for itself. A
            # diner who scanned a sticker has said which table they are at, and
            # that has to be recorded before anything decides what their cart
            # is: `CartService.get_cart` resolves a seated diner to the TABLE's
            # cart, so seating has to happen first or the first dish lands in a
            # personal one.
            #
            # ⚠️ **AND THE ANSWER IS THE DINE-IN FORM, NOT THE CHAT PATH
            # (§191).** §190 sent the ordinary greeting here and argued for it:
            # the checkout form prices a cart, and somebody who has just sat
            # down has nothing in theirs. That reasoning was right about the
            # CHECKOUT form and wrong about dine-in, which has a form of its
            # own — `table_flow` opens on a MENU screen, so there is nothing to
            # price yet and the whole order is taken inside it.
            #
            # The greeting remains the fallback, and every reason for falling
            # back to it is logged by `table_flow.offer`.
            scanned = await _seat_from_scan(
                db,
                restaurant,
                diner_wa_id,
                message_text(message) or "",
                profile_name(contacts, diner_wa_id),
            )
            if scanned is not None:
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                from app.chat import table_flow

                # Loaded here rather than relied on: `account` is bound inside
                # earlier branches of this loop, not for every message.
                seated_account = (
                    await db.execute(
                        select(WhatsAppAccount).where(
                            WhatsAppAccount.restaurant_id == restaurant.id
                        )
                    )
                ).scalar_one_or_none()

                form = None
                try:
                    if seated_account is not None:
                        form = await table_flow.offer(
                            db, seated_account, restaurant, diner_wa_id,
                            scanned.label,
                        )
                except Exception:  # noqa: BLE001 — fall to the chat path
                    log.exception("could not send the table flow; falling back")
                replies = (
                    [
                        payloads.text(
                            "",
                            f"You're at *{scanned.label}*. Here's the menu — "
                            f"everyone at your table orders into one bill.",
                        ),
                        form,
                    ]
                    if form is not None
                    else [
                        payloads.text(
                            "",
                            f"You're at *{scanned.label}* — I'll send this "
                            f"round straight to the kitchen when you're ready.",
                        ),
                        *await navigation.greeting(db, restaurant, diner_wa_id),
                    ]
                )
                await _send_all(channel, render.addressed(replies, diner_wa_id))
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- "what's in my cart", typed rather than tapped
            #
            # Before the router, because the taxonomy has no cart-view intent:
            # these phrasings classify as `unknown` and the composer answers
            # them in prose. Matched whole, never by substring — "add 2 naan to
            # my cart" must still reach the pipeline.
            typed = message_text(message)

            if (
                navigation.looks_like_cart_view(typed)
                or navigation.looks_like_clear_request(typed)
                or navigation.looks_like_address_view(typed)
                or navigation.looks_like_checkout(typed)
                or navigation.looks_like_tracking(typed)
            ):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                if navigation.looks_like_tracking(typed):
                    await _send_tracking(db, channel, restaurant, diner_wa_id, typed)
                elif navigation.looks_like_clear_request(typed):
                    # BEFORE the cart view, which shares no phrase with this
                    # but would be the wrong answer if one were ever added.
                    # One action and no model call: "clear my cart" used to
                    # cost a classification, a confirmation question, and a
                    # second message saying yes.
                    await _send_all(channel, render.addressed(
                        await navigation.CartNavigation(db).clear(
                            restaurant, diner_wa_id
                        ),
                        diner_wa_id,
                    ))
                elif navigation.looks_like_cart_view(typed):
                    # Buttons and a list, not the cart Flow — see the tap path.
                    await _send_all(channel, render.addressed(
                        await navigation.CartNavigation(db).summary(
                            restaurant.id, diner_wa_id
                        ),
                        diner_wa_id,
                    ))
                else:
                    await _send_address(
                        db, channel, restaurant, diner_wa_id,
                        # Only an explicit "new address" hides the saved ones.
                        new_address=navigation.wants_new_address(typed),
                    )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(provider_message_id)
                continue

            # ⚠️ ABOVE THE ADDRESS GATE, FOR THE REASON THE FORGET ME CHECK
            # BELOW LEARNED THE HARD WAY. Every marketing template's footer and
            # the opt-in prompt itself say "Reply STOP any time" — a promise
            # that cannot depend on the diner not being mid-checkout. "stop" is
            # four characters, far under `MIN_ADDRESS`, so below the gate it
            # would come back as "that doesn't look like an address" while the
            # promotions carried on. §99 records the identical bug for FORGET
            # ME; putting this anywhere else would be repeating it knowingly.
            #
            # ⚠️ AND IT IS NOT AN ERASURE. STOP revokes marketing consent and
            # LEAVES THE ROW — `app/models/marketing_consent.py` sets out why a
            # suppression record that can be deleted suppresses nothing.
            if navigation.looks_like_opt_out(typed):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                from app.marketing import consent as _marketing

                revoked = await _marketing.opt_out(
                    db, diner_wa_id, restaurant_id=restaurant_id
                )
                log.info("STOP honoured across %d restaurant(s)", revoked)
                await _send_all(
                    channel,
                    render.addressed(
                        [payloads.text("", _marketing.OPTED_OUT)], diner_wa_id
                    ),
                )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ⚠️ ABOVE THE ADDRESS GATE, AND IT USED TO SIT BELOW IT.
            # `consent.py` promises "Reply FORGET ME any time to erase it", and
            # a promise like that cannot depend on a classifier having a good
            # day — nor on the diner not being mid-checkout. While
            # `stage == await_address` the gate below consumed every typed
            # message: "forget me" is nine characters, under `MIN_ADDRESS`, so
            # it came back as "that doesn't look like an address", and
            # "forget my data" was sent to Google Places. The comment here
            # already said it was "checked first". It was not.
            if navigation.looks_like_forget_me(typed):
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                from app.taste import consent as _consent

                erased = await _consent.forget(db, diner_wa_id)
                log.info("FORGET ME erased %d rows for a diner", erased)
                await _send_all(
                    channel,
                    render.addressed(
                        [
                            payloads.text(
                                "",
                                "Done — everything we remembered about what you "
                                "like is deleted, and you won't receive any "
                                "promotions. Your orders are unaffected.",
                            )
                        ],
                        diner_wa_id,
                    ),
                )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue

            # ---- a typed delivery address
            #
            # BEFORE `looks_like_cart_view` AND BEFORE THE ROUTER. An address is
            # not language the classifier has an intent for — "Flat 402, Sai
            # Residency, Road No 5" scores as `unknown` and comes back as prose
            # about the menu. The stage is only set while a diner has actually
            # been asked, so this cannot swallow an ordinary message.
            # ⚠️ CAPTURED ONCE, AND READ AGAIN AFTER THE PIPELINE. A diner who
            # adds a dish while being asked for their address must come back to
            # the address, not be dropped at the cart — see the `mutated` branch.
            awaiting_address = bool(typed) and await navigation.awaiting_address(
                db, restaurant_id, diner_wa_id
            )

            # ⚠️ AND A CART OPERATION IS NOT AN ADDRESS. `AddressNavigation.typed`
            # accepts anything over ten characters, so "also add two naans" was
            # sent to Google Places, matched nothing, and came back as "I
            # couldn't find that address on the map" — the food silently
            # dropped. `looks_like_cart_operation` keys on a VERB, which an
            # address does not have. A false positive here costs a clarifying
            # question; a false negative costs the diner their order.
            food_reference = False
            if awaiting_address and not looks_like_cart_operation(typed):
                from app.cart.commands import CartOperation
                from app.cart.extract import propose
                from app.cart.resolver import ReferentResolver
                proposal = propose(typed, CartOperation.add)
                resolution = await ReferentResolver(db).resolve(
                    proposal, restaurant_id, diner_wa_id, None
                )
                food_reference = resolution.ok
            if awaiting_address and not looks_like_cart_operation(typed) and not food_reference:
                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue
                replies = await navigation.AddressNavigation(db).typed(
                    restaurant, diner_wa_id, typed
                )
                await _send_all(channel, render.addressed(replies, diner_wa_id))
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.processed
                    )
                    await db.commit()
                continue


            text = typed
            if not text:
                kind = message.get("type") or "unknown"
                log.info(
                    "unreadable message type %r for restaurant %s",
                    kind, restaurant_id,
                )
                if kind in _NO_REPLY_TYPES:
                    continue

                # ⚠️ ONE SENTENCE PER DINER PER ENVELOPE, NOT PER MESSAGE. A
                # photo album arrives as several `image` messages inside ONE
                # webhook envelope, and answering each would send four
                # identical apologies for what the diner experienced as a
                # single action. The idempotency guard cannot collapse them —
                # they are genuinely different messages with different ids.
                if diner_wa_id in unreadable_told:
                    continue
                unreadable_told.add(diner_wa_id)

                if provider_message_id and not await IdempotencyGuard(db).claim(
                    provider_message_id, restaurant_id, diner_wa_id
                ):
                    continue

                # ⚠️ THE ADDRESS STAGE GETS ITS OWN SENTENCE. A diner asked
                # "where should we deliver this?" who answers with a pin has
                # given a better answer than the one requested, and telling
                # them the bot only reads typed messages — without naming what
                # they actually did — reads as not having noticed.
                body = UNREADABLE_REPLY
                if kind == "location" and await navigation.awaiting_address(
                    db, restaurant_id, diner_wa_id
                ):
                    body = PINNED_ADDRESS_REPLY

                await _send_all(
                    channel,
                    render.addressed([payloads.text("", body)], diner_wa_id),
                )
                if provider_message_id:
                    await IdempotencyGuard(db).complete(
                        provider_message_id, MessageStatus.ignored
                    )
                    await db.commit()
                continue

            try:
                # THE EXISTING PIPELINE, called in-process. Idempotency claim,
                # routing, extraction, resolution, validation, execution — all
                # of it, unchanged. Reusing the endpoint function rather than
                # reimplementing it is what keeps one cart implementation.
                outcome = await handle_message(
                    MessageIn(
                        restaurant_slug=restaurant.slug,
                        diner_wa_id=diner_wa_id,
                        message=text[:4000],
                        provider_message_id=provider_message_id or None,
                        # This path renders navigation intents as lists and
                        # drops the prose — so do not pay for it.
                        rich_surface=True,
                        # Set by `messaging/inbox.py` when it rewrote a
                        # transcribed voice note into this text message. It was
                        # being set and read by nothing until now.
                        voice=message.get("_source") == "voice",
                    ),
                    db,
                    engine,
                )
            except HTTPException as exc:
                log.error("pipeline refused %s: %s", provider_message_id, exc.detail)
                await _reply(channel, diner_wa_id, PIPELINE_DOWN_REPLY)
                continue
            except Exception:  # noqa: BLE001 — nothing may escape this loop
                log.exception("pipeline failed for %s", provider_message_id)
                await _reply(channel, diner_wa_id, PIPELINE_DOWN_REPLY)
                continue

            if outcome.duplicate:
                # A redelivery. The cart was not touched; replying again would
                # double the conversation for no new information.
                log.info("duplicate delivery %s ignored", provider_message_id)
                continue

            if getattr(outcome, "intent", "") == "order_status":
                await _send_tracking(db, channel, restaurant, diner_wa_id, text)
                continue
            # ---- spoken "...and that's it, place the order"
            #
            # ⚠️ THE CART, NOT THE ORDER, AND THAT IS THE WHOLE SAFETY ARGUMENT.
            # `summary` is the only way the cart is shown, and its "Place order"
            # button is what opens the flow — so a confirmation heard inside a
            # transcript still costs the diner one deliberate tap. A misheard one
            # costs them a look at their own cart, which is why this can afford
            # to act on the taxonomy's least reliable intent at all.
            #
            # ⚠️ NOT WHILE AWAITING AN ADDRESS. Reopening the cart mid-checkout
            # overwrites `stage` and `pending_flow` and makes the diner start the
            # address again — the same trap the `awaiting_address` branch below
            # exists to avoid.
            if getattr(outcome, "then_checkout", False) and not awaiting_address:
                await _send_all(channel, render.addressed(
                    await navigation.CartNavigation(db).summary(
                        restaurant.id, diner_wa_id
                    ),
                    diner_wa_id,
                ))
                continue

            if (
                getattr(outcome, "effect", None) is Effect.mutated
                and getattr(outcome, "intent", "") != "simple_cancellation_request"
            ):
                if awaiting_address:
                    # ⚠️ BACK TO THE ADDRESS, NOT TO THE CART. They were mid
                    # checkout; reopening the cart flow would overwrite `stage`
                    # and `pending_flow` and make them start the address again
                    # because they added a naan. Reopening ADDRESS shows the new
                    # total and keeps their saved addresses one tap away.
                    await _send_address(db, channel, restaurant, diner_wa_id)
                else:
                    from app.chat.checkout import resume
                    replies = await resume(db, restaurant, diner_wa_id)
                    if replies is None:
                        replies = await navigation.addition_summary(db, restaurant, diner_wa_id)
                    await _send_all(channel, render.addressed(replies, diner_wa_id))
                continue

            # ---- render, rather than narrate
            #
            # `ReplyComposer` writes good sentences for QUESTIONS. "Show me the
            # menu" is not a question — the answer is a thing to tap, and a
            # wall of text is what this path produced before (README §36).
            rich = await _rich_reply(db, restaurant, diner_wa_id, outcome)
            if rich:
                if outcome.effect is Effect.needs_options:
                    # May be a flow, and a flow can be refused at SEND time —
                    # `(#139000) Blocked by Integrity`, after the surface was
                    # chosen. Routed through the fallback so the diner gets
                    # buttons rather than silence.
                    await _send_customization(
                        db,
                        channel,
                        restaurant,
                        diner_wa_id,
                        rich,
                        await db.get(MenuItem, outcome.needs_options_item_id),
                    )
                else:
                    await _send_navigation(db, channel, restaurant, diner_wa_id, rich)
                continue

            if outcome.reply:
                await _reply(channel, diner_wa_id, outcome.reply)


# Re-exported from `app/api/diner.py`, which is where the decision to spend a
# composer call is made. One list, two readers.
from app.api.diner import GREETING, MENU_LOOKUP  # noqa: E402


async def _rich_reply(db, restaurant, diner_wa_id: str, outcome) -> list[dict] | None:
    """Lists and photos for navigation intents, None to fall back to text.

    Deliberately narrow. Widening this to cover recommendations or cart
    confirmations means deciding what a list of "dishes you might like" looks
    like, and that is a design question rather than a port.
    """
    intent = getattr(outcome, "intent", "")
    try:
        # A typed order for a dish that asks questions. NOTHING WAS ADDED — the
        # pipeline stopped at `Effect.needs_options` — so this is the same card
        # a tap produces, with whatever the diner's own words suggested already
        # ticked. Checked first, because it is a resolved dish rather than a
        # navigation intent and the branches below would render a cart that has
        # not changed.
        if getattr(outcome, "effect", None) is Effect.needs_options:
            account = (
                await db.execute(
                    select(WhatsAppAccount).where(
                        WhatsAppAccount.restaurant_id == restaurant.id
                    )
                )
            ).scalar_one_or_none()
            return await navigation.CustomizeFlow(db).from_outcome(
                account, restaurant, diner_wa_id, outcome
            )

        # ⚠️ THE WHOLE GREETING IS COMPOSED IN ONE PLACE, and the add-items
        # Flow no longer replaces it. It used to be tried first and returned
        # alone, so a restaurant in the batch pilot greeted nobody — and since
        # §170 the greeting is also the message that asks how the food is handed
        # over, which that Flow would have displaced. `navigation.greeting`
        # keeps the welcome and lets the Flow stand in for the category list.
        if intent == GREETING:
            return await navigation.greeting(db, restaurant, diner_wa_id)
        if intent == MENU_LOOKUP:
            from app.chat.menu_picker import offer
            offered = await offer(db, restaurant, diner_wa_id)
            if offered is not None:
                return offered
            return await navigation.menu(db, restaurant)

    except Exception:  # noqa: BLE001 — a rendering failure must not eat the reply
        log.exception("could not render %s; falling back to text", intent)
    return None


async def _catalog_order(db, channel, restaurant, diner_wa_id: str, message: dict):
    """A submitted catalog cart. Never raises into the delivery loop."""
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one_or_none()

    try:
        outcome = await CatalogOrderIntake(db).handle(
            restaurant,
            diner_wa_id,
            message.get("order") or {},
            expected_catalog_id=account.catalog_id if account else None,
        )
    except Exception:  # noqa: BLE001 — the ack has gone; nothing may escape
        log.exception("catalog intake failed for restaurant %s", restaurant.slug)
        await _reply(channel, diner_wa_id, PIPELINE_DOWN_REPLY)
        return

    await _send_all(channel, outcome.replies)


async def _catalog_button(db, channel, restaurant, diner_wa_id: str, button: str):
    try:
        outcome = await CatalogFollowUp(db).handle(restaurant, diner_wa_id, button)
    except Exception:  # noqa: BLE001
        log.exception("catalog follow-up failed for restaurant %s", restaurant.slug)
        await _reply(channel, diner_wa_id, PIPELINE_DOWN_REPLY)
        return

    await _send_all(channel, outcome.replies)


async def _send_all(channel, replies: list[dict]) -> None:
    """Send in order, and let one failure stop the rest.

    Ordering matters here — "added to your order" then the spice question reads
    as a conversation, and the question alone reads as a non-sequitur. If the
    first will not go, the second should not either.
    """
    for reply in replies:
        try:
            await channel.send(reply)
        except SendError as exc:
            log.error("could not send reply: %s", exc)
            return


async def _reply(channel, to: str, body: str) -> None:
    """Send, and never let a send failure escape into the loop."""
    if not to:
        return
    try:
        await channel.send(payloads.text(to, body))
    except SendError as exc:
        log.error("could not reply to %s: %s", to, exc)


# ------------------------------------------------------------- Meta's routes


def verify_meta_signature(raw_body: bytes, header: str | None) -> bool:
    """Validate `X-Hub-Signature-256`. FAILS CLOSED.

    Ported from `webhook.py:verify_signature`, including the escape hatch and
    the reasoning behind it. `allow_unsigned_webhooks` is a deliberate
    local-development affordance and must never be set anywhere Meta or Gupshup
    can reach.
    """
    if not settings.whatsapp_app_secret:
        return settings.allow_unsigned_webhooks
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(
        settings.whatsapp_app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


@router.get("/meta", response_class=PlainTextResponse)
async def meta_verify(request: Request) -> PlainTextResponse:
    """Meta's `hub.challenge` handshake."""
    params = request.query_params
    expected = settings.whatsapp_verify_token
    if (
        params.get("hub.mode") == "subscribe"
        and expected
        and secrets.compare_digest(params.get("hub.verify_token", ""), expected)
    ):
        return PlainTextResponse(params.get("hub.challenge", ""))
    log.warning("meta webhook verification failed")
    return PlainTextResponse("verification failed", status_code=403)


@router.post("/meta")
async def meta_inbound(
    request: Request,
    background: BackgroundTasks,
    x_hub_signature_256: str | None = Header(default=None),
) -> PlainTextResponse:
    raw = await request.body()
    if not verify_meta_signature(raw, x_hub_signature_256):
        log.warning("rejected meta webhook: bad signature")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    payload = _parse(raw)
    await _queue_or_background(payload, ChannelProvider.meta_cloud, background)
    # Separate tasks: each envelope carries one KIND of thing, and a failure in
    # one must not cost the others. Each walks the payload and finds nothing
    # when it is not theirs, which is the normal case for three of the four.
    background.add_task(handle_statuses, payload)
    background.add_task(handle_account_updates, payload)
    # The field that reports a broken Flow encryption key — README §98.
    background.add_task(handle_flow_events, payload)
    # Meta-only: `message_echoes` / `smb_message_echoes` are not a Gupshup
    # concept, so `gupshup_inbound` below does not add this task.
    background.add_task(handle_echoes, payload)
    return PlainTextResponse("EVENT_RECEIVED")


# ---------------------------------------------------------- Gupshup's route


@router.post("/gupshup/{path_token}")
async def gupshup_inbound(
    path_token: str, request: Request, background: BackgroundTasks
) -> PlainTextResponse:
    """Gupshup's v3 (Meta-format) callback target.

    The token in the path is the whole of the transport-level authentication,
    because Gupshup signs nothing. Compared in constant time; an unset
    configured token refuses every request rather than matching an empty one.
    """
    if not settings.gupshup_callback_token:
        log.error("gupshup_callback_token is unset; refusing inbound webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "inbound webhook is not configured"
        )
    if not secrets.compare_digest(path_token, settings.gupshup_callback_token):
        log.warning("rejected gupshup webhook: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")

    payload = _parse(await request.body())
    await _queue_or_background(payload, ChannelProvider.gupshup, background)
    # ⚠️ ADDED WITH THE MESSAGE-TYPE TRACKER, AND ITS ABSENCE WAS A REAL HOLE.
    # Gupshup's v3 subscription delivers Meta's native envelope — that is this
    # module's opening claim and the reason `iter_statuses` needs no second
    # implementation — but only the Meta route ever ran the handler. So on the
    # provider that `ChannelProvider` DEFAULTS to, nothing read a delivery
    # status at all: a sign-in code that failed on a restaurant's own number
    # looked identical to one that arrived, which is precisely the 2026-08-27
    # incident `handle_statuses` was written for, still live on the other path.
    background.add_task(handle_statuses, payload)
    background.add_task(handle_flow_events, payload)
    return PlainTextResponse("EVENT_RECEIVED")


async def _queue_or_background(payload, provider, background):
    if settings.inbound_queue_enabled:
        from app.messaging.inbox import enqueue
        try:
            async with SessionLocal() as db:
                await enqueue(db, payload, provider)
        except Exception as exc:
            log.exception("inbound persistence failed; requesting provider retry")
            raise HTTPException(503, "Could not persist inbound message") from exc
    else:
        background.add_task(handle_inbound, payload, provider)


def _parse(raw: bytes) -> dict:
    """Never raise on a malformed body — the ack has to go out regardless."""
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        log.warning("malformed webhook payload: %s", exc)
        return {}
    return parsed if isinstance(parsed, dict) else {}
