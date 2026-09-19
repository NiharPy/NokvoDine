"""Sending through Gupshup's partner passthrough.

The same Meta payload as `meta.py` sends, over a different URL, with a
different auth header, form-encoded rather than JSON. That is the entire
difference — see the package docstring for why that is a finding rather than a
convenience.

Because the payload is Meta's own, a message type added to `payloads.py`
becomes available on this channel with no work here at all. That is the
property worth protecting when editing this file: if a `if provider ==` or a
Gupshup-specific message shape ever appears in this module, the seam has
started leaking and the cutover has started getting expensive.
"""

from __future__ import annotations

import logging

import httpx

from app.channels.base import Channel, SendError, blocked_recipient, record_send
from app.channels.gupshup_partner import encode_meta_payload
from app.core.config import settings

log = logging.getLogger("nokvo.channels.gupshup")


class GupshupChannel(Channel):
    name = "gupshup"

    def __init__(
        self,
        app_id: str,
        app_token: str,
        *,
        base_url: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._app_id = app_id
        self._token = app_token
        self._base = (base_url or settings.gupshup_partner_base_url).rstrip("/")
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._app_id and self._token)

    async def _post(self, payload: dict) -> dict:
        if not self.configured:
            raise SendError(
                "gupshup channel has no app id or app token", permanent=False
            )

        url = f"{self._base}/partner/app/{self._app_id}/v3/message"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": self._token},
                    data=encode_meta_payload(payload),
                )
        except httpx.HTTPError as exc:
            raise SendError(f"gupshup unreachable: {exc}") from exc

        if response.status_code in (200, 201, 202):
            try:
                return response.json()
            except ValueError:
                # Accepted but unparseable. The message went; we simply cannot
                # name it. Losing the id costs a delivery-report trace, and
                # raising here would cost the diner the message itself.
                log.warning("gupshup accepted a send but returned non-JSON")
                return {}

        detail = response.text[:300]
        permanent = 400 <= response.status_code < 500 and response.status_code != 429
        # 401 is an expired or rotated app token. Not permanent: the account
        # row can be refreshed and the notification retried. Parking it would
        # silently stop a restaurant's messages until someone noticed.
        if response.status_code == 401:
            permanent = False
        raise SendError(
            f"gupshup send failed HTTP {response.status_code}: {detail}",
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
        # Meta's own response shape, because this is a passthrough.
        messages = data.get("messages") or [{}]
        return messages[0].get("id", "") if isinstance(messages, list) else ""

    async def mark_read(self, message_id: str) -> None:
        from app.channels import payloads

        try:
            await self._post(payloads.mark_read(message_id))
        except SendError as exc:
            log.debug("mark_read failed for %s: %s", message_id, exc)
