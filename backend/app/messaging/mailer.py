"""Sending email, over SMTP.

⚠️ THIS IS THE FIRST AND ONLY MAIL SENDER IN THE PRODUCT. Until it existed
`restaurants.support_email` was a column nothing read: a diner's complaint
reached the restaurant through the console and nowhere else, which
`app/models/restaurant.py` has named as a real gap since the column was added —
a rep who never opens the console never learns a ticket exists, and the
support-standing penalty in discovery punishes exactly that.

⚠️ THIS REPLACED AN AZURE COMMUNICATION SERVICES CLIENT (README §88), which was
written, tested and never sent a message, because no ACS resource was ever
provisioned. SMTP against an existing mailbox needs no resource, no verified
domain and no new subscription — it works today, which the other one did not.
The `Mailer` seam below is why the swap was a file rather than a refactor. The
ACS client is one `git revert` away if volume ever outgrows a mailbox.

⚠️ `smtplib` IS BLOCKING AND THIS IS AN ASYNC APPLICATION. Every send runs in a
worker thread under a hard timeout, because the one caller is inside a WhatsApp
webhook Meta is timing — see `send` below, where both halves of that matter.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol

from app.core.config import settings

log = logging.getLogger("nokvo.mailer")

#: The port that means implicit TLS. Everything else is plain-then-STARTTLS.
#:
#: ⚠️ TWO DIFFERENT THINGS ARE BOTH CALLED "TLS". 465 wraps the socket before
#: the SMTP conversation starts; 587 opens in the clear and upgrades with
#: STARTTLS. Using the wrong one does not fail cleanly — it hangs until the
#: timeout, because each side is waiting for the other to speak first.
IMPLICIT_TLS_PORT = 465


class Mailer(Protocol):
    """What a caller may ask for. Deliberately one verb."""

    async def send(
        self, *, to: str, subject: str, plain_text: str, reply_to: str | None = None
    ) -> bool:
        """True when the server accepted it. Never raises."""
        ...


class NullMailer:
    """The mailer when none is configured. Says so once per message, at INFO.

    ⚠️ NOT AN ERROR, AND NOT AN EXCEPTION. Mail is optional infrastructure, and
    every deployment without SMTP credentials must keep working exactly as it
    did before this module was written. A caller that had to branch on "is mail
    configured" would grow that branch at every call site.
    """

    async def send(
        self, *, to: str, subject: str, plain_text: str, reply_to: str | None = None
    ) -> bool:
        # ⚠️ THE ADDRESS IS NOT LOGGED. It belongs to a restaurant and the log
        # is not the place for it — `app/core/redaction.py` makes the same call
        # for a diner's. Which message went undelivered is enough to act on.
        log.info("no mail sender configured; %r not sent", subject)
        return False


@dataclass(frozen=True, slots=True)
class SmtpSettings:
    host: str
    port: int
    username: str
    password: str
    from_email: str
    from_name: str
    use_tls: bool
    timeout: float


def _clean_password(value: str) -> str:
    """An app password with the spaces taken out.

    ⚠️ GOOGLE DISPLAYS AN APP PASSWORD AS FOUR GROUPS OF FOUR — "abcd efgh ijkl
    mnop" — AND THE CREDENTIAL IS THE SIXTEEN CHARACTERS. Somebody pasting what
    is on the screen gets a 535 that reads exactly like a wrong password, and
    the next hour goes on regenerating a password that was never wrong.

    ⚠️ ALL WHITESPACE, NOT JUST THE ENDS. The spaces here are internal, which is
    the whole problem; `.strip()` would leave them. A password with meaningful
    internal spaces would be mangled by this — no SMTP provider issues one, and
    the failure it prevents is the one that actually happens.
    """
    return "".join(str(value or "").split())


def _clean_header(value: str) -> str:
    """One line, always.

    ⚠️ A NEWLINE IN A HEADER IS HEADER INJECTION. Nothing reaching this today is
    diner-supplied — the subject is built from an order code — but a mailer is a
    generic thing and the next caller will not think about it. Stripping here
    costs nothing and means they never have to.
    """
    return " ".join(str(value or "").split())


class SmtpMailer:
    """One message per connection, over SMTP."""

    def __init__(self, config: SmtpSettings) -> None:
        self._config = config

    def _build(
        self, *, to: str, subject: str, plain_text: str, reply_to: str | None
    ) -> EmailMessage:
        message = EmailMessage()
        message["Subject"] = _clean_header(subject)
        # ⚠️ THE FROM ADDRESS MUST BE THE AUTHENTICATED MAILBOX OR ONE OF ITS
        # VERIFIED ALIASES. Gmail silently rewrites anything else to the account
        # that authenticated, so a mismatch does not bounce — it arrives, from
        # the wrong sender, and nobody finds out from a log.
        message["From"] = formataddr(
            (_clean_header(self._config.from_name), self._config.from_email)
        )
        message["To"] = _clean_header(to)
        if reply_to:
            message["Reply-To"] = _clean_header(reply_to)
        message.set_content(plain_text)
        return message

    def _send_blocking(self, message: EmailMessage) -> None:
        """The actual conversation. Runs in a worker thread; raises on failure."""
        config = self._config
        context = ssl.create_default_context()

        if config.port == IMPLICIT_TLS_PORT:
            with smtplib.SMTP_SSL(
                config.host, config.port, timeout=config.timeout, context=context
            ) as server:
                server.login(config.username, config.password)
                server.send_message(message)
            return

        with smtplib.SMTP(config.host, config.port, timeout=config.timeout) as server:
            server.ehlo()
            if config.use_tls:
                server.starttls(context=context)
                # ⚠️ AGAIN AFTER STARTTLS, AND NOT OPTIONAL. The server's
                # advertised capabilities before the upgrade are not the ones
                # that apply after it, and Gmail refuses AUTH on the pre-upgrade
                # capability set.
                server.ehlo()
            server.login(config.username, config.password)
            server.send_message(message)

    async def send(
        self, *, to: str, subject: str, plain_text: str, reply_to: str | None = None
    ) -> bool:
        """Hand one message to the SMTP server. True when it accepted it.

        ⚠️ RETURNS FALSE RATHER THAN RAISING, for every failure. The only caller
        is a webhook that has already committed the thing the email is about, so
        there is nothing for an exception to undo and nobody on the other end
        who could act on it. A raised error here would turn "the restaurant did
        not get an email" into "the diner's complaint 500ed".

        ⚠️ IN A THREAD, UNDER A TIMEOUT, AND BOTH HALVES MATTER. `smtplib` is
        blocking, so calling it directly would stall the whole event loop —
        every other diner's message included — for the length of a TLS handshake
        against Gmail. `to_thread` moves it off the loop; `wait_for` bounds how
        long the caller waits. The socket carries the same timeout, so the
        abandoned thread dies on its own rather than being leaked by a cancelled
        `wait_for`, which cancels the await and not the thread.
        """
        message = self._build(
            to=to, subject=subject, plain_text=plain_text, reply_to=reply_to
        )

        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._send_blocking, message),
                timeout=self._config.timeout,
            )
        except asyncio.TimeoutError:
            log.warning(
                "mail timed out after %.1fs against %s",
                self._config.timeout,
                self._config.host,
            )
            return False
        except smtplib.SMTPAuthenticationError:
            # ⚠️ NAMED SEPARATELY BECAUSE THE FIX IS DIFFERENT AND HUMAN. Every
            # other failure is worth a retry; this one means the password was
            # revoked or the account changed, and no amount of retrying helps.
            log.error(
                "SMTP rejected the credentials for %s — the app password has "
                "probably been revoked",
                self._config.username,
            )
            return False
        except (smtplib.SMTPException, OSError) as exc:
            # ⚠️ THE EXCEPTION IS NOT LOGGED WHOLE. An SMTP error can echo the
            # envelope, which carries the recipient address.
            log.warning("mail send failed: %s", type(exc).__name__)
            return False

        log.info("mail accepted by %s", self._config.host)
        return True


def build_mailer() -> Mailer:
    """The mailer this deployment has. Never None, never raises.

    Unconfigured is a supported state and returns `NullMailer`, so a caller is
    written once against a `Mailer` and does not learn whether mail exists.
    """
    host = (settings.smtp_host or "").strip()
    username = (settings.smtp_username or "").strip()
    password = _clean_password(settings.smtp_password)
    from_email = (settings.smtp_from_email or "").strip() or username

    # ⚠️ ALL FOUR, OR NOTHING. A half-configured sender fails once per ticket at
    # send time, in a log nobody is watching, rather than once at start-up.
    if not (host and username and password and from_email):
        return NullMailer()

    return SmtpMailer(
        SmtpSettings(
            host=host,
            port=settings.smtp_port,
            username=username,
            password=password,
            from_email=from_email,
            from_name=(settings.smtp_from_name or "").strip() or "NOKVO Dine",
            use_tls=settings.smtp_use_tls,
            timeout=settings.email_timeout_seconds,
        )
    )
