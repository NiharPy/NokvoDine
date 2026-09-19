"""What a WhatsApp provider has to be able to do.

Deliberately small. The interface is `send` and `mark_read`, both taking a
payload that `payloads.py` already built — a provider does not get to decide
what a message looks like, only how it reaches Meta. Anything richer would
invite provider-specific message construction, which is exactly the coupling
this package exists to prevent.
"""

from __future__ import annotations

import abc
import contextlib
import re

from app.core.observability import WHATSAPP_SENDS


class SendError(RuntimeError):
    """The message did not go. Retryable unless `permanent`.

    The split matters to `Notifier`, which parks permanent failures and retries
    the rest: 4xx other than 429 will not succeed on a retry with the same
    payload — an expired token, a number that cannot receive, a policy refusal
    — so retrying them forever buries a genuine outage under noise.
    """

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


_CODE = re.compile(r'"code"\s*:\s*(\d+)')


def error_code(exc: Exception) -> int | None:
    """Meta's numeric error code, dug out of the message.

    `SendError` carries `permanent` but not the code, and the code is the part
    that distinguishes "this number can never send" from "this recipient is
    unreachable". Parsing the message is unlovely; changing `MetaChannel`'s
    exception shape to thread a code through every caller is worse.

    ⚠️ LIVES HERE, NEXT TO THE EXCEPTION IT PARSES, rather than in
    `app/identity/sender.py` where it was written. Two callers need it now —
    the sign-in chain, which picks the next number on a dead-sender code, and
    `record_send` below, which labels the metric with it — and `sender.py`
    already imports this module, so the other direction would be a cycle.
    """
    found = _CODE.search(str(exc))
    return int(found.group(1)) if found else None


@contextlib.contextmanager
def record_send(provider: str):
    """Count one outbound send attempt, by outcome and Meta error code.

    ⚠️ AT THE CHANNEL, FOR THE REASON `blocked_recipient` GIVES ABOVE: outbound
    WhatsApp is reached from the notifier, the rider notifier, the wallet
    warner, the webhook reply path, sign-in codes, the campaign sender and the
    platform bot. A counter incremented at those call sites is a counter that
    is missing from the eighth one somebody adds next month.

    ⚠️ THE ERROR CODE IS A LABEL BECAUSE 131037 AND 131030 ARE DIFFERENT
    PROBLEMS. "This number has no approved display name" and "this recipient is
    not on the allow-list" both look like silence from the outside, and months
    of sign-in codes were lost to the first before anyone noticed. The label is
    what lets a dashboard tell them apart. Meta's codes are a small bounded
    set, so it is safe as a label; `"none"` covers a transport failure, which
    has no code at all.

    Wraps only the HTTP attempt — never the development allow-list guard, which
    returns before this and is not a send.
    """
    try:
        yield
    except SendError as exc:
        WHATSAPP_SENDS.labels(
            provider=provider,
            outcome="error",
            error_code=str(error_code(exc) or "none"),
        ).inc()
        raise
    WHATSAPP_SENDS.labels(
        provider=provider, outcome="ok", error_code="none"
    ).inc()


def blocked_recipient(payload: dict) -> str | None:
    """The number a NON-PRODUCTION process must not message, or None to send.

    ⚠️ ONE GUARD, AT THE CHANNEL, BECAUSE A CALL-SITE RULE WOULD BE FORGOTTEN.
    Outbound WhatsApp is reached from the notifier, the rider notifier, the
    wallet warner, the webhook reply path, sign-in codes and the platform bot —
    six places today and more later. Every one of them holds real tenant
    credentials in development, because credentials come from the database and a
    developer restoring a dump gets the real ones. So the check lives where
    every path already converges: the moment before the HTTP call.

    ⚠️ PRODUCTION IS NOT CONSULTED AT ALL. `is_production` short-circuits before
    the allow-list is read, so an empty `DEV_ALLOWED_RECIPIENTS` can never mean
    "message nobody" on the deployment that must message everybody.

    Returns the recipient when it should be blocked, so the caller can log it.
    """
    from app.core.config import settings

    if settings.is_production:
        return None

    to = str(payload.get("to") or "")
    if not to:
        return None

    allowed = {
        "".join(ch for ch in entry if ch.isdigit())
        for entry in settings.dev_allowed_recipients
    }
    return None if "".join(ch for ch in to if ch.isdigit()) in allowed else to


class Channel(abc.ABC):
    """One tenant's outbound path to WhatsApp."""

    #: Which provider this is, for logging and for the console.
    name: str = "channel"

    @property
    @abc.abstractmethod
    def configured(self) -> bool:
        """Whether this channel has everything it needs to send.

        An unconfigured channel refuses cleanly rather than raising into a
        caller's loop — the same shape as `LogPublisher` and the diner API key.
        Notifications keep queueing in Postgres until credentials exist.
        """

    @abc.abstractmethod
    async def send(self, payload: dict) -> str:
        """Send a Meta-shaped payload. Returns the provider's message id.

        The id is stored on the notification row so an outbound message can be
        traced to a delivery report later — the same reason inbound deliveries
        are keyed by `wamid`.
        """

    @abc.abstractmethod
    async def mark_read(self, message_id: str) -> None:
        """Best-effort read receipt. Never raises into the reply path."""


class NullChannel(Channel):
    """A tenant with no usable connection.

    Returned by the registry rather than `None`, so callers do not each have to
    remember a null check on a path that sends messages to customers. Every
    send raises a non-permanent `SendError`, which means a queued notification
    waits for the connection to come up instead of being marked failed and
    thrown away.
    """

    name = "null"

    def __init__(self, reason: str) -> None:
        self._reason = reason

    @property
    def configured(self) -> bool:
        return False

    async def send(self, payload: dict) -> str:
        # Counted like any other failure: a tenant with no usable connection is
        # invisible otherwise — nothing raises past the notifier, which parks
        # the row and retries forever. `provider="null"` on the dashboard is a
        # connection that was never made, not a send that failed.
        with record_send(self.name):
            raise SendError(self._reason, permanent=False)

    async def mark_read(self, message_id: str) -> None:
        return None
