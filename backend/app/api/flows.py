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
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat import flow_crypto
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
    import secrets as _secrets

    if not settings.delivery_callback_token:
        log.error("delivery_callback_token unset; refusing flow endpoint")
        return Response(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    if not _secrets.compare_digest(path_token, settings.delivery_callback_token):
        log.warning("rejected flow request: bad path token")
        return Response(status_code=status.HTTP_403_FORBIDDEN)

    if not flow_crypto.configured():
        # ⚠️ 500 RATHER THAN A CHEERFUL PING RESPONSE. A health check that
        # passes on a deployment which cannot decrypt anything tells Meta the
        # endpoint is live and lets a flow be published against it.
        log.error("FLOW_PRIVATE_KEY unset; the flow endpoint cannot answer")
        return Response(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return Response(status_code=status.HTTP_400_BAD_REQUEST)

    try:
        decrypted = flow_crypto.decrypt(body if isinstance(body, dict) else {})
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

    payload = await tracking_flow.exchange(db, decrypted)
    return _sealed(payload, decrypted)
