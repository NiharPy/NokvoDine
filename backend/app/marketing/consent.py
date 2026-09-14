"""Granting, declining and revoking permission to market to a diner.

The shape of `app/taste/consent.py`, one tenant down. That module answers "may
this person's tastes be read at a restaurant they have not visited"; this one
answers "may this restaurant send this person a promotion", which is a
different question with a different blast radius and therefore its own table.

⚠️ **THE WORDING BELOW IS THE AGREEMENT.** `taste/consent.py` says the same of
its prompt: changing what a consenting diner receives means changing this text
AND bumping `MARKETING_CONSENT_VERSION`, because a version that no longer
describes what is sent is not consent to it.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.marketing_consent import (
    MARKETING_CONSENT_VERSION,
    ConsentSource,
    MarketingConsent,
)

log = logging.getLogger("nokvo.marketing.consent")

#: Reply ids for the opt-in buttons, matching `taste:yes` / `taste:no`.
OPT_IN_YES = "promos:yes"
OPT_IN_NO = "promos:no"

#: The one-time question, asked inside the free service window.
#:
#: ⚠️ IT NAMES THE RESTAURANT, THE CONTENT AND THE EXIT. Meta requires opt-in to
#: be demonstrable and DPDP requires it to be specific and informed — a prompt
#: that said only "can we message you?" would be neither.
OPT_IN_PROMPT = (
    "Would you like {restaurant} to send you their offers and new dishes on "
    "WhatsApp?\n\n"
    "Only from {restaurant}, never more than a couple of times a week. "
    "Reply STOP any time and they stop immediately."
)
OPT_IN_ACCEPTED = (
    "Done — {restaurant} can send you their offers. Reply STOP any time to "
    "stop them."
)
OPT_IN_DECLINED = (
    "No problem — you won't get any promotions. Your orders are unaffected."
)

#: What STOP is answered with. Deliberately says what DID and did NOT happen:
#: an opt-out is not an account deletion, and a diner who thinks it was will be
#: surprised the next time they order.
OPTED_OUT = (
    "Stopped — you won't receive any more promotional messages. You can still "
    "order any time, and updates about an order you place will still reach you."
)


async def _row(db: AsyncSession, restaurant_id: int, wa_id: str) -> MarketingConsent:
    row = (
        await db.execute(
            select(MarketingConsent).where(
                MarketingConsent.restaurant_id == restaurant_id,
                MarketingConsent.wa_id == wa_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = MarketingConsent(restaurant_id=restaurant_id, wa_id=wa_id)
        db.add(row)
    return row


async def grant(
    db: AsyncSession,
    restaurant_id: int,
    wa_id: str,
    *,
    source: ConsentSource,
) -> MarketingConsent:
    """Record a yes.

    ⚠️ A DINER WHO SAID STOP CANNOT BE RE-CONSENTED BY A TICK. `opted_out_at` is
    terminal: the only way back is an explicit new opt-in, and a checkout tick
    is not that — it is a box on a form somebody is rushing through to get their
    food. Granting here would let a restaurant undo a STOP by putting the tick
    in front of the same diner again, which is the opt-out not working.

    ⚠️ AND THE CHECK IS GLOBAL, NOT PER-RESTAURANT, BECAUSE STOP IS. A diner who
    opted out has no row at a restaurant they order from for the first time
    afterwards, so a per-row check would find nothing, read it as "never asked",
    and consent them — the suppression quietly not applying to exactly the
    restaurants that had not met them yet. Enforced HERE rather than asked of
    every caller: a convention decays, a chokepoint does not.
    """
    if await opted_out_anywhere(db, wa_id):
        log.info("refusing to consent a diner who has opted out")
        return await _row(db, restaurant_id, wa_id)
    row = await _row(db, restaurant_id, wa_id)
    row.consented_at = datetime.now(UTC)
    row.declined_at = None
    row.consent_version = MARKETING_CONSENT_VERSION
    row.source = source
    await db.commit()
    log.info(
        "marketing consent granted for restaurant %s (version %d, %s)",
        restaurant_id,
        MARKETING_CONSENT_VERSION,
        source.value,
    )
    return row


async def decline(
    db: AsyncSession, restaurant_id: int, wa_id: str
) -> MarketingConsent:
    """Record a no. Askable never again, but not a STOP — see the model."""
    row = await _row(db, restaurant_id, wa_id)
    row.declined_at = datetime.now(UTC)
    row.consented_at = None
    row.consent_version = None
    await db.commit()
    log.info("marketing consent declined for restaurant %s", restaurant_id)
    return row


async def mark_asked(
    db: AsyncSession, restaurant_id: int, wa_id: str
) -> MarketingConsent:
    """The one-time question has now been put. Never put it again."""
    row = await _row(db, restaurant_id, wa_id)
    row.asked_at = datetime.now(UTC)
    await db.commit()
    return row


async def opt_out(
    db: AsyncSession, wa_id: str, *, restaurant_id: int | None = None
) -> int:
    """STOP. Revoke everywhere, and return how many restaurants it covered.

    ⚠️ **ACROSS EVERY RESTAURANT, NOT THE ONE THEY HAPPENED TO TEXT.** A diner
    typing STOP is not conducting a per-tenant negotiation; they are saying they
    want the promotions to end. Honouring it only for the conversation it
    arrived in would mean the next campaign from a different restaurant lands
    anyway and the opt-out looks broken — which, to them, it would be.

    ⚠️ **AND IT WRITES A ROW WHERE THERE WAS NONE.** Somebody can type STOP
    before a single restaurant has ever asked them, and an update touching zero
    rows would record nothing at all — leaving `opted_out_anywhere` with nothing
    to find and the opt-out lasting until the first restaurant asked. So the
    conversation this STOP arrived in always ends up holding a row, which is
    what makes the suppression durable and discoverable.
    """
    now = datetime.now(UTC)
    result = await db.execute(
        update(MarketingConsent)
        .where(
            MarketingConsent.wa_id == wa_id,
            MarketingConsent.opted_out_at.is_(None),
        )
        .values(opted_out_at=now, consented_at=None, consent_version=None)
    )
    revoked = result.rowcount or 0

    if restaurant_id is not None:
        row = await _row(db, restaurant_id, wa_id)
        if row.opted_out_at is None:
            row.opted_out_at = now
            row.consented_at = None
            row.consent_version = None
            revoked = max(revoked, 1)

    await db.commit()
    log.info("STOP honoured across %d restaurant(s)", revoked)
    return revoked


async def status(
    db: AsyncSession, restaurant_id: int, wa_id: str
) -> MarketingConsent | None:
    """The row, or None when this diner has never been asked here."""
    return (
        await db.execute(
            select(MarketingConsent).where(
                MarketingConsent.restaurant_id == restaurant_id,
                MarketingConsent.wa_id == wa_id,
            )
        )
    ).scalar_one_or_none()


async def opted_out_anywhere(db: AsyncSession, wa_id: str) -> bool:
    """Has this diner said STOP to anyone?

    ⚠️ THE CHECK THAT MAKES A PRE-EMPTIVE STOP STICK. A diner who typed STOP
    before ordering anywhere has rows at no restaurant, so a per-restaurant
    lookup finds nothing and reads it as "never asked". This is what the
    checkout tick and the in-window ask consult before recording a yes.
    """
    return (
        await db.execute(
            select(MarketingConsent.id)
            .where(
                MarketingConsent.wa_id == wa_id,
                MarketingConsent.opted_out_at.is_not(None),
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None


async def ask_payload(
    db: AsyncSession, restaurant_id: int, wa_id: str, restaurant_name: str
) -> dict | None:
    """The one-time opt-in question, or None if it must not be asked.

    ⚠️ **FOR DINERS WHO HAVE NEVER BEEN SHOWN A BOX, AND NOBODY ELSE.** The
    checkout tick marks `asked_at` even when it is left unticked, so somebody
    who looked at the box and moved on is not `may_be_asked` and never reaches
    this. What is left is exactly the bootstrap population: diners who ordered
    before the tick existed.

    ⚠️ **AND IT IS FREE, WHICH IS THE ONLY REASON IT IS ACCEPTABLE.** It goes
    out inside Meta's 24-hour service window as a service message, in a
    conversation the diner started. Asking permission to market is not itself
    marketing — but asking it via a paid template, unprompted, would be
    indistinguishable from marketing to somebody who never agreed to any.

    The caller marks it asked; this only decides and renders.
    """
    from app.channels import payloads

    row = await status(db, restaurant_id, wa_id)
    if row is not None and not row.may_be_asked:
        return None
    if row is None and await opted_out_anywhere(db, wa_id):
        # No row here, but they have said STOP somewhere. `may_be_asked` cannot
        # see that — it only reads the row in front of it.
        return None

    name = (restaurant_name or "this restaurant").strip()[:40]
    return payloads.buttons(
        "",
        OPT_IN_PROMPT.format(restaurant=name),
        [
            {"id": OPT_IN_YES, "title": "Yes, send offers"},
            {"id": OPT_IN_NO, "title": "No thanks"},
        ],
    )


def is_opt_in_reply(reply_id: str | None) -> bool:
    """Did the diner tap one of this module's two buttons?"""
    return reply_id in (OPT_IN_YES, OPT_IN_NO)
