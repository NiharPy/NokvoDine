"""Direct to Meta's Cloud API.

The destination, not the interim. Unusable for real diners until App Review
clears — the Cloud API only delivers to test recipients and people holding a
role on app 1380264684311808 (README §23) — but built now and behind the same
interface, so that cutting a tenant over is a column change rather than new
code written under time pressure.

This is `app/messaging/whatsapp.py:WhatsAppSender` widened from `send_text` to
any payload. The credential and phone number are per-tenant here rather than
per-process, which is the only substantive difference.
"""

from __future__ import annotations

import logging

import httpx

from app.channels.base import Channel, SendError, blocked_recipient, record_send

log = logging.getLogger("nokvo.channels.meta")

GRAPH_VERSION = "v23.0"


class MetaChannel(Channel):
    name = "meta_cloud"

    def __init__(
        self,
        token: str,
        phone_number_id: str,
        *,
        timeout: float = 10.0,
        graph_version: str = GRAPH_VERSION,
    ) -> None:
        self._token = token
        self._phone_id = phone_number_id
        self._timeout = timeout
        self._version = graph_version

    @property
    def configured(self) -> bool:
        return bool(self._token and self._phone_id)

    async def _post(self, payload: dict) -> dict:
        if not self.configured:
            raise SendError(
                "meta channel has no token or phone_number_id", permanent=False
            )

        url = f"https://graph.facebook.com/{self._version}/{self._phone_id}/messages"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self._token}"},
                    json=payload,
                )
        except httpx.HTTPError as exc:
            # Transport failure — never permanent. The message has not been
            # refused, it has not been delivered to anyone who could refuse it.
            raise SendError(f"meta cloud api unreachable: {exc}") from exc

        if response.status_code == 200:
            return response.json()

        detail = response.text[:300]
        permanent = 400 <= response.status_code < 500 and response.status_code != 429
        # 401 is a revoked, expired or rotated access token. Not permanent: the
        # tenant can re-consent and the notification retried. Parking it would
        # silently discard every queued message in the window between a
        # customer revoking access and granting it again.
        #
        # `GupshupChannel` has carried this carve-out since it was written and
        # this channel never did — harmless while Gupshup carried the traffic,
        # and a live bug the moment Meta is the only provider.
        if response.status_code == 401:
            permanent = False
        raise SendError(
            f"meta send failed HTTP {response.status_code}: {detail}",
            permanent=permanent,
        )

    async def send(self, payload: dict) -> str:
        # ⚠️ A NON-PRODUCTION PROCESS MAY ONLY MESSAGE ITS ALLOW-LIST. Tenant
        # credentials come from the DATABASE, so a developer working against a
        # restored dump holds the real ones and can reach real diners. Logged in
        # full rather than dropped quietly: the point is to test the message,
        # and reading it in the log is how that still works.
        held = blocked_recipient(payload)
        if held is not None:
            log.warning(
                "development: not sending to %s — not in DEV_ALLOWED_RECIPIENTS."
                " payload=%s",
                held, payload,
            )
            return ""
        with record_send(self.name):
            data = await self._post(payload)
        return (data.get("messages") or [{}])[0].get("id", "")

    async def mark_read(self, message_id: str) -> None:
        from app.channels import payloads

        try:
            await self._post(payloads.mark_read(message_id))
        except SendError as exc:
            # A read receipt is a courtesy. Failing to send one must never cost
            # the diner their actual reply.
            log.debug("mark_read failed for %s: %s", message_id, exc)
