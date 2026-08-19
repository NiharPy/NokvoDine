"""Sending a WhatsApp message from the backend.

`whatsapp_api.py` at the repo root already does this in the stdlib, and is not
reused: that constraint belongs to `agent.py` and `webhook.py`, which README §5
keeps dependency-free so nothing can fail to install mid-demo. The backend
already depends on httpx, and shelling out to another process to send a text
would be worse in every respect than the client below.

UNSET CREDENTIALS MEAN A CLEAN REFUSAL, NOT A CRASH. The same shape as
`LogPublisher` and the diner API key: a missing token disables sending and says
so once, rather than raising into the dispatcher loop on every tick. Orders keep
flowing; notifications queue in Postgres until a token exists.
"""

from __future__ import annotations

import logging
import os

import httpx

log = logging.getLogger("nokvo.messaging.whatsapp")

GRAPH_VERSION = "v21.0"

# WhatsApp hard-limits a text body at 4096 characters. Everything here is a
# short receipt, but truncating locally beats a 400 from Meta.
MAX_BODY = 4000


class SendError(RuntimeError):
    """The message did not go. Retryable unless `permanent`."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


class WhatsAppSender:
    def __init__(
        self,
        token: str | None = None,
        phone_number_id: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._token = token if token is not None else os.environ.get("WHATSAPP_TOKEN", "")
        self._phone_id = (
            phone_number_id
            if phone_number_id is not None
            else os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
        )
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._token and self._phone_id)

    async def send_text(self, to: str, body: str) -> str:
        """Send, and return WhatsApp's message id.

        The id is stored on the notification row so an outbound message can be
        traced to a delivery report later — the same reason inbound deliveries
        are keyed by `wamid`.
        """
        if not self.configured:
            raise SendError(
                "WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID are unset", permanent=False
            )

        url = f"https://graph.facebook.com/{GRAPH_VERSION}/{self._phone_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": body[:MAX_BODY]},
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {self._token}"},
                json=payload,
            )

        if response.status_code == 200:
            data = response.json()
            return (data.get("messages") or [{}])[0].get("id", "")

        detail = response.text[:300]
        # 4xx other than 429 will not succeed on a retry with the same payload —
        # an expired token, a number that cannot receive, a policy refusal. They
        # are parked rather than retried forever, so a genuine outage stays
        # visible instead of being buried under permanent failures.
        permanent = 400 <= response.status_code < 500 and response.status_code != 429
        raise SendError(
            f"WhatsApp send failed HTTP {response.status_code}: {detail}",
            permanent=permanent,
        )
