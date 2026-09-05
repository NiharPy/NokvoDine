"""SMTP sending: the message, the handshake, and the silence.

⚠️ `smtplib` HAS NO EQUIVALENT OF `httpx.MockTransport`, so unlike every other
integration in this suite the client cannot be run against a controlled wire.
What is substituted here is the `smtplib.SMTP` class itself, and the fake
records the CALL ORDER — `ehlo`, `starttls`, `ehlo`, `login`, `send_message` —
because that order is the part that actually breaks: Gmail refuses AUTH on the
capability set advertised before the upgrade, and a missing second `ehlo` fails
only against a real server.
"""

from __future__ import annotations

import asyncio
import smtplib

import pytest

from app.messaging import mailer as mailer_module
from app.messaging.mailer import NullMailer, SmtpMailer, SmtpSettings, build_mailer


def _config(**over) -> SmtpSettings:
    fields = {
        "host": "smtp.example.com",
        "port": 587,
        "username": "sender@example.com",
        "password": "an-app-password",
        "from_email": "sender@example.com",
        "from_name": "NOKVO Dine",
        "use_tls": True,
        "timeout": 4.0,
    }
    fields.update(over)
    return SmtpSettings(**fields)


class FakeSMTP:
    """Records what a real server would have been asked to do."""

    instances: list["FakeSMTP"] = []
    raises: Exception | None = None
    delay: float = 0.0

    def __init__(self, host, port, timeout=None, context=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.calls: list[str] = []
        self.messages: list = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("quit")
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, username, password):
        self.calls.append("login")
        self.username = username
        self.password = password
        if FakeSMTP.raises is not None:
            raise FakeSMTP.raises

    def send_message(self, message):
        import time

        if FakeSMTP.delay:
            time.sleep(FakeSMTP.delay)
        self.calls.append("send_message")
        self.messages.append(message)


@pytest.fixture(autouse=True)
def smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.raises = None
    FakeSMTP.delay = 0.0
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer_module.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


# ------------------------------------------------------------- the message


async def test_a_message_is_sent_with_a_named_sender():
    sent = await SmtpMailer(_config()).send(
        to="kitchen@example.com",
        subject="A diner reported a problem with order ND123456",
        plain_text="What they said: it was cold.",
    )

    assert sent is True
    message = FakeSMTP.instances[0].messages[0]
    assert message["From"] == "NOKVO Dine <sender@example.com>"
    assert message["To"] == "kitchen@example.com"
    assert message["Subject"] == "A diner reported a problem with order ND123456"
    assert "it was cold" in message.get_content()


async def test_a_newline_in_a_header_cannot_add_one():
    """⚠️ HEADER INJECTION. Nothing reaching this today is diner-supplied, but a
    mailer is a generic thing and the next caller will not think about it."""
    await SmtpMailer(_config()).send(
        to="kitchen@example.com",
        subject="Order ND1\nBcc: someone@else.com",
        plain_text="body",
    )

    message = FakeSMTP.instances[0].messages[0]
    assert message["Bcc"] is None
    assert "\n" not in message["Subject"]


async def test_a_reply_to_is_set_only_when_given():
    await SmtpMailer(_config()).send(to="a@b.com", subject="s", plain_text="p")
    assert FakeSMTP.instances[0].messages[0]["Reply-To"] is None

    await SmtpMailer(_config()).send(
        to="a@b.com", subject="s", plain_text="p", reply_to="reply@example.com"
    )
    assert FakeSMTP.instances[1].messages[0]["Reply-To"] == "reply@example.com"


# ----------------------------------------------------------- the handshake


async def test_starttls_happens_before_login_and_ehlo_happens_twice():
    """⚠️ THE SECOND `ehlo` IS NOT REDUNDANT. The capabilities advertised before
    the upgrade are not the ones that apply after it, and Gmail refuses AUTH on
    the pre-upgrade set — a failure that only appears against a real server."""
    await SmtpMailer(_config(port=587, use_tls=True)).send(
        to="a@b.com", subject="s", plain_text="p"
    )

    assert FakeSMTP.instances[0].calls == [
        "ehlo",
        "starttls",
        "ehlo",
        "login",
        "send_message",
        "quit",
    ]


async def test_port_465_wraps_the_socket_instead_of_upgrading_it():
    """⚠️ BOTH ARE CALLED "TLS" AND THE WRONG ONE HANGS rather than failing —
    each side waits for the other to speak first."""
    await SmtpMailer(_config(port=465)).send(to="a@b.com", subject="s", plain_text="p")

    assert "starttls" not in FakeSMTP.instances[0].calls
    assert FakeSMTP.instances[0].calls == ["login", "send_message", "quit"]


async def test_tls_can_be_turned_off_for_a_local_relay():
    await SmtpMailer(_config(use_tls=False)).send(
        to="a@b.com", subject="s", plain_text="p"
    )

    assert "starttls" not in FakeSMTP.instances[0].calls


async def test_the_socket_carries_the_timeout():
    """⚠️ SO THE ABANDONED THREAD DIES ON ITS OWN. `wait_for` cancels the await,
    never the thread — without a socket timeout a hung server leaks a worker."""
    await SmtpMailer(_config(timeout=2.5)).send(
        to="a@b.com", subject="s", plain_text="p"
    )

    assert FakeSMTP.instances[0].timeout == 2.5


# -------------------------------------------------------------- the failures


async def test_bad_credentials_are_reported_not_raised():
    """The only caller is a webhook that has already committed the ticket."""
    FakeSMTP.raises = smtplib.SMTPAuthenticationError(535, b"bad password")

    assert await SmtpMailer(_config()).send(
        to="a@b.com", subject="s", plain_text="p"
    ) is False


async def test_a_server_error_is_reported_not_raised():
    FakeSMTP.raises = smtplib.SMTPRecipientsRefused({"a@b.com": (550, b"no such user")})

    assert await SmtpMailer(_config()).send(
        to="a@b.com", subject="s", plain_text="p"
    ) is False


async def test_an_unreachable_server_is_reported_not_raised():
    FakeSMTP.raises = OSError("connection refused")

    assert await SmtpMailer(_config()).send(
        to="a@b.com", subject="s", plain_text="p"
    ) is False


async def test_a_slow_server_gives_up_rather_than_hanging_the_webhook():
    FakeSMTP.delay = 1.0

    assert await SmtpMailer(_config(timeout=0.15)).send(
        to="a@b.com", subject="s", plain_text="p"
    ) is False


async def test_a_blocking_send_does_not_stall_the_event_loop():
    """⚠️ THE REASON `to_thread` IS THERE AT ALL. `smtplib` blocks, and a direct
    call would stall every other diner's message for the length of a TLS
    handshake. This asserts the loop kept running while the send was in flight."""
    FakeSMTP.delay = 0.4
    ticks = 0

    async def counting() -> None:
        nonlocal ticks
        for _ in range(20):
            await asyncio.sleep(0.02)
            ticks += 1

    await asyncio.gather(
        SmtpMailer(_config(timeout=5.0)).send(to="a@b.com", subject="s", plain_text="p"),
        counting(),
    )

    assert ticks == 20


# ------------------------------------------------------------- configuration


@pytest.mark.parametrize(
    "missing",
    ["smtp_host", "smtp_username", "smtp_password"],
)
def test_a_half_configured_sender_is_no_sender(monkeypatch, missing: str):
    """⚠️ ALL OF THEM, OR NOTHING. A half-configured sender fails once per
    ticket at send time, in a log nobody is watching, rather than once here."""
    from app.core.config import settings

    for key, value in {
        "smtp_host": "smtp.example.com",
        "smtp_username": "sender@example.com",
        "smtp_password": "pw",
    }.items():
        monkeypatch.setattr(settings, key, "" if key == missing else value)

    assert isinstance(build_mailer(), NullMailer)


def test_a_configured_deployment_gets_the_smtp_mailer(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_username", "sender@example.com")
    monkeypatch.setattr(settings, "smtp_password", "pw")

    assert isinstance(build_mailer(), SmtpMailer)


def test_the_from_address_falls_back_to_the_authenticated_mailbox(monkeypatch):
    """⚠️ THE ONLY VALUE GUARANTEED TO BE CORRECT. Gmail rewrites a From that is
    not the account or a verified alias — silently, so it arrives from the wrong
    sender and nothing local says so."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_username", "sender@example.com")
    monkeypatch.setattr(settings, "smtp_password", "pw")
    monkeypatch.setattr(settings, "smtp_from_email", "")

    assert build_mailer()._config.from_email == "sender@example.com"


async def test_the_null_mailer_reports_failure_without_raising():
    assert await NullMailer().send(to="a@b.com", subject="s", plain_text="p") is False


def test_an_app_password_pasted_with_its_spaces_still_works(monkeypatch):
    """⚠️ GOOGLE SHOWS IT AS FOUR GROUPS OF FOUR, and the credential is the
    sixteen characters. Pasting what is on the screen gives a 535 that reads
    exactly like a wrong password, and the next hour goes on regenerating one
    that was never wrong."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "smtp_host", "smtp.gmail.com")
    monkeypatch.setattr(settings, "smtp_username", "dine@example.com")
    monkeypatch.setattr(settings, "smtp_password", "abcd efgh ijkl mnop")

    assert build_mailer()._config.password == "abcdefghijklmnop"
