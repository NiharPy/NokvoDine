"""The data-exchange endpoint, and the four things a Flow may ask for.

⚠️ THIS IS THE ONE FLOW THAT IS NOT STATIC, AND THE REASON IS SPECIFIC. §44
declined this whole stack for the cart and the customize flow, correctly: their
data is fresh the moment the message is sent, so an endpoint would buy nothing
and cost a keypair, a rotation procedure and a health check to own.

An order moves for forty minutes after the tracker goes out. A static tracker
shows what was true when the kitchen accepted, which is why there used to be
four separate messages — cooking, ready, on its way, delivered — carrying the
state the surface could not. Making it live is what allowed those to stop.

WHAT META SENDS, AND WHAT EACH ANSWER HAS TO BE

    ping            a health check, every few minutes, forever.
                    -> {"data": {"status": "active"}}
    INIT            the diner opened it. Answer with the CURRENT state.
    data_exchange   they submitted a screen, or asked to refresh.
    BACK            they went back. Same shape as INIT for that screen.

⚠️ AND `data.error_message` CAN ARRIVE ON ANY OF THEM. That is the client
telling us it failed to render what we last sent, and the only correct answer
is `{"data": {"acknowledged": true}}`. Treating it as a normal action means
replying with a screen it has already refused, which loops.

⚠️ NO SESSION, AND NO AUTHENTICATION BEYOND THE TOKEN. `flow_token` is the
order's own tracking token — the same hashed credential `/t/<token>` opens — so
the order resolves by one indexed lookup and a forged token resolves to nothing.
There is deliberately no path here that trusts a screen's `data` about WHICH
order it is talking about.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat import flow_crypto
from app.chat import navigation
from app.core.config import settings
from app.core.db import get_session

log = logging.getLogger("nokvo.api.flows")

router = APIRouter(prefix="/api/webhooks/flows", tags=["webhooks"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Meta's signal for "decryption failed, refresh the public key and retry".
#: A plain 4xx makes the client give up; this makes it re-fetch.
HTTP_KEY_STALE = 421


def _sealed(payload: dict, request: flow_crypto.Request) -> Response:
    """Meta expects a RAW base64 string with `text/plain`.

    ⚠️ NOT JSON. A JSON-encoded string is quoted, which is a different body, and
    the client rejects it with an error that names nothing useful.
    """
    return Response(
        content=flow_crypto.encrypt(payload, request),
        media_type="text/plain",
    )


@router.post("/{path_token}")
async def flow_endpoint(
    path_token: str, request: Request, db: SessionDep
) -> Response:
    """One call from an open Flow on somebody's phone."""
    from sqlalchemy import select

    from app.core import crypto
    from app.models import WhatsAppAccount

    # ⚠️ THE PATH TOKEN IS THE TENANT, AND IT IS THE ONLY THING THAT CAN BE.
    # Meta's request body is `{encrypted_flow_data, encrypted_aes_key,
    # initial_vector}` and nothing else — no phone number, no WABA, and
    # `flow_token` only after decryption, which is what we cannot do until a key
    # has been chosen. It used to compare against one platform-wide
    # `delivery_callback_token` shared by every restaurant, which is why a
    # per-tenant key was impossible and every tracker used a key that was never
    # registered on the sending number.
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.flow_endpoint_token == path_token
            )
        )
    ).scalar_one_or_none()
    if account is None:
        # Indistinguishable from a wrong token on purpose: this endpoint is
        # reachable by anyone, and telling a stranger which tokens exist is the
        # only thing a 404 would add.
        log.warning("rejected flow request: unknown path token")
        return Response(status_code=status.HTTP_403_FORBIDDEN)

    try:
        private_pem = crypto.decrypt_json(
            account.credentials_encrypted
        ).get("flow_private_key") or ""
    except Exception:  # noqa: BLE001
        private_pem = ""

    if not private_pem:
        # ⚠️ 500 RATHER THAN A CHEERFUL PING RESPONSE. A health check that
        # passes for a tenant whose number holds no key tells Meta the endpoint
        # is live and lets a flow be published against it — which is exactly
        # how three DRAFT flows came to be provisioned against an endpoint that
        # could never have answered one.
        log.error(
            "restaurant %s has no flow private key; the endpoint cannot answer",
            account.restaurant_id,
        )
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return Response(status_code=status.HTTP_400_BAD_REQUEST)

    try:
        decrypted = flow_crypto.decrypt(
            body if isinstance(body, dict) else {}, private_pem
        )
    except flow_crypto.FlowCryptoError as exc:
        # 421 is Meta's own "your public key is stale" signal: the client
        # re-fetches the key and retries, which is exactly the recovery a
        # half-finished rotation needs. Any other code makes it give up.
        log.warning("flow request could not be decrypted: %s", exc)
        return Response(status_code=HTTP_KEY_STALE)

    # ⚠️ THE CLIENT TELLING US IT COULD NOT RENDER WHAT WE SENT. Answering with
    # a screen it has already refused loops; acknowledging ends it.
    if decrypted.data.get("error_message"):
        log.error(
            "flow client reported an error on %s: %s",
            decrypted.screen, decrypted.data.get("error_message"),
        )
        return _sealed({"data": {"acknowledged": True}}, decrypted)

    if decrypted.action == "ping":
        return _sealed({"data": {"status": "active"}}, decrypted)

    from app.chat import tracking_flow

    # ⚠️ THE TOKEN MUST BELONG TO THE TENANT WHOSE ENDPOINT IT ARRIVED ON.
    # `flow_token` resolves to an order by hash lookup and carries its own
    # `restaurant_id`; without this check a token minted for one restaurant
    # replays against another's endpoint and reads that order back. Every other
    # inbound path in this codebase resolves a tenant and refuses to cross it —
    # see `app/channels/routing.py` and `app/core/tenancy.py`.
    order = None
    if decrypted.flow_token:
        from app.self_delivery import tracking

        try:
            order = await tracking.resolve(db, decrypted.flow_token)
        except Exception:  # noqa: BLE001 — an unresolvable token is handled below
            order = None
        if order is not None and order.restaurant_id != account.restaurant_id:
            log.error(
                "flow token for restaurant %s arrived on restaurant %s's endpoint",
                order.restaurant_id, account.restaurant_id,
            )
            return Response(status_code=status.HTTP_403_FORBIDDEN)

    # ⚠️ TWO ENDPOINT-BACKED FLOWS NOW, AND THE REQUEST NAMES NEITHER.
    #
    # This dispatched unconditionally to the tracker, which was right while the
    # tracker was "THE ONE FLOW IN THIS PRODUCT WITH A `data_api_version`".
    # Checkout v2 is the second. The decrypted body carries `flow_token` and
    # nothing else identifying, so the token is what tells them apart — and the
    # tracker's token is an ORDER's tracking token while v2's is minted per
    # send and parked on the session.
    #
    # Checked in this order because the tracker's lookup is a hash comparison
    # against an order and cannot be confused with a session slot, whereas the
    # reverse could be.
    from app.chat import order_flow_v2, order_flow_v3, table_flow
    from app.models.messaging import DinerSession

    # ⚠️ SCOPED BY RESTAURANT AS WELL AS TOKEN. The token arrives from outside;
    # matching on it alone would let one tenant's endpoint answer for a session
    # minted by another, which is the boundary the check above exists to hold.
    checkout_session = None
    if decrypted.flow_token:
        checkout_session = (
            await db.execute(
                select(DinerSession).where(
                    DinerSession.restaurant_id == account.restaurant_id,
                    DinerSession.flow_v2_token == decrypted.flow_token,
                )
            )
        ).scalar_one_or_none()

    if checkout_session is not None:
        # ⚠️ FILLING IN A FORM IS THE DINER SPEAKING, AND IT USED TO COUNT AS
        # SILENCE. Opening a Flow and moving between its screens sends nothing
        # to the messages webhook — every one of those taps arrives HERE
        # instead — so `last_diner_message_at` sat unchanged for as long as
        # somebody took over the form. Fifteen minutes of that and
        # `idle.reset_if_idle` fires on their next message and drops the cart
        # they were in the middle of ordering. Seen doing exactly that on
        # 2026-09-12:
        #
        #   11:35:41  flow exchange: INIT -> CART
        #   11:35:48  flow exchange: CART -> ADDRESS
        #   11:36:01  forgot an idle order for restaurant 1: 1 lines dropped
        #
        # `idle.still_working` already covers the SUBMISSION — a completed form
        # arriving as an `nfm_reply` — and this is the other half of the same
        # rule: the diner was inside our UI the whole time, so the silence was
        # ours to expect.
        from datetime import UTC, datetime

        checkout_session.last_diner_message_at = datetime.now(UTC)

        # ⚠️ ONE TOKEN COLUMN, TWO FORMS. v3 reuses `flow_v2_token` because a
        # diner is never inside two checkout forms at once, so the slot — not
        # the token — is what says which one is open. v3's own OPTIONS and CART
        # screens are its business; its ADDRESS screen delegates back to v2.
        from app.chat.navigation import _slot

        # ⚠️ THE TABLE FORM IS ASKED FIRST (§191), because a seated diner is in
        # it — and because it is the only one of the three whose FIRST screen is
        # an exchange. v2 and v3 price a cart somebody already built in chat;
        # this one is where the cart gets built.
        handler = (
            table_flow
            if _slot(checkout_session, table_flow.SLOT)
            else order_flow_v3
            if _slot(checkout_session, order_flow_v3.SLOT)
            else order_flow_v2
        )
        payload = await _exchanged(
            handler.exchange(db, account, checkout_session, decrypted),
            decrypted, account.restaurant_id, handler.__name__,
        )
        return _sealed(payload, decrypted)

    if order is not None:
        payload = await _exchanged(
            tracking_flow.exchange(db, decrypted),
            decrypted, account.restaurant_id, "tracking_flow",
        )
        return _sealed(payload, decrypted)

    # ⚠️ A TOKEN THAT IS NEITHER A LIVE CHECKOUT NOR AN ORDER, AND THIS USED TO
    # FALL THROUGH TO THE TRACKER. That fall-through answered `{"screen":
    # "TRACK"}` — the tracker's "we can't find that order any more" screen —
    # to a request that in practice came from a CHECKOUT message, whose flow
    # has no TRACK screen. Meta refuses a screen the flow does not declare, so
    # the diner sees "Something went wrong" and NOTHING WAS LOGGED: the
    # handler raised nothing, so §119's `flow exchange failed` never fired and
    # the endpoint looked perfectly healthy.
    #
    # ⚠️ AND THIS IS THE ORDINARY STATE OF EVERY CHECKOUT MESSAGE BUT THE
    # NEWEST. `flow_v2_token` is one column: `offer` overwrites it on every
    # send, `submitted` clears it before placing, and `idle._forget` clears it
    # on a reset. So a chat with three "Place order" buttons has two dead ones,
    # and tapping either lands here.
    #
    # Answering the tracker's screen anyway was a guess dressed as a recovery.
    # There is no screen we can honestly name — we do not know which flow the
    # message belongs to, and with no session and no order we cannot even say
    # which diner is holding it — so this says so, loudly, and lets the
    # exchange fail as an exchange.
    log.error(
        "flow token matched no live checkout session and no order on "
        "restaurant %s (action=%s screen=%s): the diner tapped a checkout "
        "message whose token has been rotated, submitted or idled out, or a "
        "tracker link whose order is gone. Nothing here can render a screen "
        "for it — send a fresh message.",
        account.restaurant_id, decrypted.action, decrypted.screen,
    )
    return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)


async def _exchanged(awaitable, request, restaurant_id: int, who: str) -> dict:
    """Run one exchange, and make its failure findable.

    ⚠️ AN EXCEPTION HERE USED TO BE AN UNLOGGED 500. FastAPI answers 500, the
    Flow client renders "Something went wrong" with no detail, and the only
    record was a bare ASGI traceback that named neither the flow, the screen
    nor the tenant. The diner sees a dead end and we see nothing worth
    grepping — which is how §118's send bug survived for weeks in its own way.

    The 500 is KEPT. Meta treats a failed exchange as a failed exchange and
    there is no screen we could honestly render instead: whatever the next
    screen was meant to say, we just failed to work it out.
    """
    try:
        answer = await awaitable
    except Exception:
        log.exception(
            "flow exchange failed: handler=%s action=%s screen=%s restaurant=%s",
            who, request.action, request.screen, restaurant_id,
        )
        raise
    # ⚠️ THE SUCCESSFUL PATH WAS SILENT, AND THAT IS HOW A WRONG ANSWER HID.
    # Every log line in this module fires on a failure, so a request that was
    # answered — correctly or with a screen the open flow does not contain —
    # left no trace at all. §120 spent a day on a healthy-looking endpoint for
    # exactly this reason. One line, naming what we were asked and what we
    # said, is the difference between reading the answer and inferring it.
    log.info(
        "flow exchange: handler=%s action=%s screen=%s -> %s restaurant=%s",
        who, request.action, request.screen,
        (answer or {}).get("screen") or "(no screen)", restaurant_id,
    )
    return answer
