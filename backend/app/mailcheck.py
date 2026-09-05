"""Prove the mail sender works, wherever this is running.

    python -m app.mailcheck someone@example.com

⚠️ THIS EXISTS BECAUSE THE ONLY REAL TEST OF SMTP IS SENDING SOMETHING. The
suite substitutes `smtplib.SMTP` and asserts the call order, which catches the
mistakes that are ours — the missing second `ehlo`, the wrong TLS mode for the
port, a header with a newline in it. It cannot catch the ones that are the
account's: a revoked app password, a mailbox that no longer exists, a sending
limit already spent, an IP the provider does not like today. Those only answer
to a real connection, from the host that will be making it.

Same reasoning as `app/storage_check.py`, and the same discipline: it prints
findings, never a credential.

⚠️ IT SENDS A REAL EMAIL. That is the point, and it is why the recipient is a
required argument with no default — a check that silently mailed somebody would
be a worse tool than no check.
"""

from __future__ import annotations

import asyncio
import sys

from dataclasses import replace

from app.core.config import settings
from app.messaging.mailer import NullMailer, SmtpMailer, build_mailer

SUBJECT = "NOKVO Dine — mail check"

#: What this check waits, regardless of `EMAIL_TIMEOUT_SECONDS`.
#:
#: ⚠️ A DIAGNOSTIC MUST NOT INHERIT A TIMEOUT TUNED FOR A WEBHOOK. The four
#: seconds production uses exist because the sending path runs inside a
#: WhatsApp webhook Meta is timing — it is a deliberate cap on how long a
#: DINER waits, not a claim about how long Gmail takes. Measured from a laptop
#: on a domestic connection, the TCP connect alone is 1.3s; add a TLS
#: handshake, two EHLOs, an AUTH round trip and a DATA transfer and four
#: seconds is comfortably exceeded by a configuration that is entirely correct.
#:
#: A check that reports "timeout" for working credentials is a check that lies,
#: and the hour after it goes on regenerating a password that was never wrong.
CHECK_TIMEOUT_SECONDS = 30.0

BODY = (
    "This is a test message from `python -m app.mailcheck`.\n\n"
    "If you are reading it, the SMTP credentials on this host work: the "
    "server accepted the connection, the app password authenticated, and the "
    "message was handed over for delivery.\n\n"
    "Nothing was sent to a diner or a restaurant.\n\n"
    "— NOKVO Dine"
)


async def main() -> int:
    if len(sys.argv) != 2:
        print("usage: python -m app.mailcheck <recipient@example.com>")
        return 2

    recipient = sys.argv[1]
    mailer = build_mailer()

    if isinstance(mailer, NullMailer):
        print("NOT CONFIGURED — no mail would be sent by this host.")
        print("  SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD are all required.")
        print(f"  host={settings.smtp_host!r} username={settings.smtp_username!r} "
              f"password={'set' if settings.smtp_password else 'empty'}")
        return 1

    assert isinstance(mailer, SmtpMailer)
    config = replace(
        mailer._config,  # noqa: SLF001 - a diagnostic, deliberately nosy
        timeout=CHECK_TIMEOUT_SECONDS,
    )
    mailer = SmtpMailer(config)
    mode = "implicit TLS" if config.port == 465 else (
        "STARTTLS" if config.use_tls else "cleartext"
    )
    print(f"host     {config.host}:{config.port}  ({mode})")
    print(f"login    {config.username}")
    print(f"from     {config.from_name} <{config.from_email}>")
    print(f"to       {recipient}")
    print(
        f"timeout  {config.timeout}s for this check "
        f"(production sends use {settings.email_timeout_seconds}s)"
    )
    if config.from_email.lower() != config.username.lower():
        # ⚠️ NOT AN ERROR HERE, AND WORTH SAYING. Gmail rewrites a From that is
        # not the authenticated mailbox or a verified alias — silently, so the
        # message arrives from the wrong sender and nothing local says so.
        print("  ⚠️ from-address differs from the login; check it is a verified alias")
    print("sending…")

    sent = await mailer.send(to=recipient, subject=SUBJECT, plain_text=BODY)

    if sent:
        print("ACCEPTED — the server took the message. Check the inbox.")
        return 0

    print("REFUSED — nothing was sent. The log line above says which failure it was:")
    print("  authentication  the app password is wrong, revoked, or has spaces in it")
    print(f"  timeout         no answer in {CHECK_TIMEOUT_SECONDS}s — wrong port or TLS mode")
    print("  OSError         the host cannot reach the server at all (egress?)")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
