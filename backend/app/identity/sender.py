"""Which WhatsApp number a sign-in code is sent FROM.

WHY THIS IS A CHOICE AND NOT A SETTING. The original design named one sender —
NOKVO's own number — and gave two good reasons: an owner whose WhatsApp
connection has broken cannot receive a code sent from that same broken
connection, and a template is a WABA-scoped asset, so one sender is one
template instead of one per restaurant. Both reasons still hold and the
platform number is still preferred here.

What the design did not survive is that NOKVO has no number. What
`PLATFORM_PHONE_NUMBER_ID` actually pointed at on 2026-08-28 was a Meta TEST
number, +1 555-484-4639, whose `name_status` is `PENDING_REVIEW` and — being a
test number — stays there. Every sign-in code ever issued by this system was
refused by Meta with 131037 before it reached anybody:

    id 4  failed_at 19:25:57  (#131037) WhatsApp provided number needs
                              display name approval before message can be sent
    id 3  failed_at 15:37:53  (#131037) ...

Rows 1 and 2 show `delivered_at` set and are not evidence of the opposite; they
predate the accepted/delivered split and were written from an HTTP 200.

So sign-in had a single point of failure that had already failed, and would
keep failing silently until a real number cleared review — a Meta-side process
measured in weeks. Meanwhile every onboarded restaurant has a live, verified
number of its own sitting in `whatsapp_accounts`. This module spends it.

THE ORDER IS THE ARGUMENT:

    1. NOKVO's platform number, when configured AND able to send
    2. the restaurant's own connected number

and "able to send" is decided by TRYING, not by predicting. A sender that
refuses with a permanent, sender-level error is dropped and the next one is
tried within the same request. That is the same principle as README §2's
subscription read-back and the currency incident: evidence beats assumption,
and the only real evidence about whether a number can send is a send.

WHAT THE OWNER SEES. A code from the restaurant's own business number is a
stranger thing to receive than one from NOKVO Dine, and that cost is real. It
is smaller than the cost of a login nobody can complete.

HOW IT WAS ACTUALLY UNSTUCK, on 2026-08-29, and why the fallback did not do it.
Every sender in the chain was dead at once: the platform number by 131037, and
the only restaurant it could have fallen back to by (#100) — Meta had withdrawn
the grant on that WABA, so its stored token could no longer read its own phone
number. A chain of two dead numbers is still dead, and no amount of ordering
fixes that.

What fixed it was a THIRD number that had been sitting in the estate the whole
time: +1 555-197-4355, `name_status: APPROVED`, already carrying an approved
`nokvo_login_code`, reachable by the same platform token. `PLATFORM_PHONE_
NUMBER_ID` was simply pointed at the wrong one of two test numbers. The lesson
this module should carry is therefore not about fallbacks: it is that the
chain's job is to survive a dead sender, and the ONLY way a dead sender gets
noticed is `name_status`. `app/core/config.py` records the check.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import payloads
from app.channels.meta import MetaChannel, SendError
from app.core.config import settings
from app.core.crypto import decrypt_json
from app.models.whatsapp import ACTIVE, ChannelProvider, WhatsAppAccount

log = logging.getLogger("nokvo.identity.sender")

#: Meta error codes that condemn the SENDER rather than the attempt. Each one
#: will refuse identically for every recipient and every retry, so the right
#: response is to try a different number, not to give up on the person.
#:
#:   131037  the number has no approved display name
#:   133010  the number was never registered for Cloud API sending
#:   132000  the template does not exist on this WABA in this language
#:   132001  the template exists but is not approved
#:   190     the stored access token is expired or revoked
#:   200     the token has no permission over this number
#:   100     Graph's catch-all, which is what a revoked WABA grant returns
DEAD_SENDER_CODES = frozenset({131037, 133010, 132000, 132001, 190, 200, 100})

#: Templates 132000/132001 are recoverable, uniquely: the template can be
#: created on the spot and the send retried once. The rest are not.
MISSING_TEMPLATE_CODES = frozenset({132000, 132001})

_CODE = re.compile(r'"code"\s*:\s*(\d+)')


def error_code(exc: Exception) -> int | None:
    """Meta's numeric error code, dug out of the message.

    `SendError` carries `permanent` but not the code, and the code is the part
    that distinguishes "this number can never send" from "this recipient is
    unreachable". Parsing the message is unlovely; changing `MetaChannel`'s
    exception shape to thread a code through every caller, for one caller, is
    worse.
    """
    found = _CODE.search(str(exc))
    return int(found.group(1)) if found else None


@dataclass(frozen=True, slots=True)
class Sender:
    """One number that might be able to deliver a sign-in code."""

    token: str
    phone_number_id: str
    origin: str  # "platform" | "restaurant", for the log and the audit trail
    waba_id: str | None = None

    @property
    def can_provision_template(self) -> bool:
        """Only a restaurant's own WABA is ours to create a template on.

        The platform number's template is created once, by a human, and its
        absence is a deployment mistake worth surfacing rather than papering
        over.
        """
        return self.origin == "restaurant" and bool(self.waba_id)


class NoSender(RuntimeError):
    """No number on this deployment can deliver a code. Never reaches a caller."""


async def senders_for(db: AsyncSession, restaurant_id: int) -> list[Sender]:
    """Every number worth trying, in preference order.

    The restaurant's account must be ACTIVE. An offboarded or reconnecting
    account holds credentials that Meta has already withdrawn, and trying it
    would spend a Graph round trip to be told so.
    """
    chain: list[Sender] = []

    if settings.platform_phone_number_id and settings.platform_access_token:
        chain.append(
            Sender(
                token=settings.platform_access_token,
                phone_number_id=settings.platform_phone_number_id,
                origin="platform",
            )
        )

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id,
                WhatsAppAccount.provider == ChannelProvider.meta_cloud,
            )
        )
    ).scalars().first()

    if account is not None and account.status in ACTIVE and account.phone_number_id:
        token = ""
        try:
            token = (decrypt_json(account.credentials_encrypted) or {}).get(
                "access_token", ""
            )
        except Exception as exc:  # noqa: BLE001 — a bad key must not block login
            # Wrong or rotated `WHATSAPP_CREDENTIALS_KEY`. Logged rather than
            # raised: the platform sender above may still work, and a sign-in
            # that fails because of an unrelated key rotation is exactly the
            # kind of coupling this chain exists to break.
            log.warning(
                "restaurant %s credentials could not be decrypted: %s",
                restaurant_id, exc,
            )
        if token:
            chain.append(
                Sender(
                    token=token,
                    phone_number_id=account.phone_number_id,
                    origin="restaurant",
                    waba_id=account.waba_id,
                )
            )

    return chain


async def _attempt(sender: Sender, to: str, code: str, template: str, language: str) -> str:
    channel = MetaChannel(sender.token, sender.phone_number_id)
    return await channel.send(
        payloads.authentication_template(to, template, code, language)
    )


async def deliver(
    db: AsyncSession, restaurant_id: int, to: str, code: str
) -> tuple[str, str]:
    """Send the code from the first number that can. Returns (message_id, origin).

    Raises `NoSender` when every sender refused — which the caller records on
    the `login_codes` row and does NOT turn into a distinguishable HTTP
    response, because "delivery failed" and "no such number" must look
    identical from outside.

    THE LAST ERROR IS THE ONE THAT SURVIVES, and it is the last sender's rather
    than the first's. That is deliberate: the chain ends on the sender closest
    to the restaurant, so the message a human eventually reads is about the
    number they actually own.
    """
    template = settings.whatsapp_login_template
    language = settings.whatsapp_login_template_language or "en_US"
    if not template:
        raise NoSender("WHATSAPP_LOGIN_TEMPLATE is unset")

    chain = await senders_for(db, restaurant_id)
    if not chain:
        raise NoSender(
            "no WhatsApp number can send: NOKVO has no platform number "
            "configured and this restaurant has no live connection"
        )

    last: Exception | None = None
    for sender in chain:
        for provisioned in (False, True):
            try:
                message_id = await _attempt(sender, to, code, template, language)
            except SendError as exc:
                last = exc
                code_no = error_code(exc)

                if (
                    code_no in MISSING_TEMPLATE_CODES
                    and sender.can_provision_template
                    and not provisioned
                ):
                    # The one recoverable sender failure: this WABA has never
                    # been asked to carry NOKVO's login template. Create it and
                    # take the second pass of this loop.
                    if await _provision(sender, template, language):
                        continue
                    break

                if code_no in DEAD_SENDER_CODES or not exc.permanent:
                    # Dead sender, or a transport failure that the next sender
                    # might not share. Either way: next number.
                    log.warning(
                        "sign-in sender %s (%s) refused: %s",
                        sender.phone_number_id, sender.origin, exc,
                    )
                    break

                # A refusal about this RECIPIENT, not this sender — an invalid
                # number, a blocked user. Another sender would be refused the
                # same way, so stop rather than spraying the chain at it.
                raise NoSender(str(exc)) from exc
            else:
                log.info(
                    "sign-in code sent from %s (%s) for restaurant %s",
                    sender.phone_number_id, sender.origin, restaurant_id,
                )
                return message_id, sender.origin

    raise NoSender(str(last) if last else "no sender accepted the message")


async def _provision(sender: Sender, template: str, language: str) -> bool:
    """Create the login template on this restaurant's WABA. Never raises.

    Returns whether the template is now usable. A template that comes back
    PENDING is not — authentication templates are normally approved on
    creation, and one that is not has hit review for a reason we should see in
    the log rather than paper over with a retry that will fail again.
    """
    from app.onboarding.meta import MetaOnboardingProvider, OnboardingError

    assert sender.waba_id is not None  # can_provision_template checked it

    try:
        status = await MetaOnboardingProvider().ensure_login_template(
            sender.waba_id, sender.token, template, language
        )
    except OnboardingError as exc:
        log.warning(
            "could not create login template on waba %s: %s", sender.waba_id, exc
        )
        return False

    if status != "APPROVED":
        log.warning(
            "login template on waba %s is %s, not APPROVED — cannot send yet",
            sender.waba_id, status,
        )
        return False
    return True
