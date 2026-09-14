"""Consent for cross-restaurant taste sharing.

The whole system is built on row-level tenant isolation (README §7,
`app/core/tenancy.py`), and this feature crosses it on purpose. What makes the
exception defensible is that it is narrow and asked for.

TWO TIERS, AND THE LINE BETWEEN THEM

*Within* one restaurant, a diner's tastes are learned and used with no extra
consent. That is plainly inside the relationship the diner already entered by
messaging that restaurant to order food, and it needs no ceremony.

*Across* restaurants is a different act, and it is gated. This module owns that
gate. `Diner.shares_across_restaurants` is the only thing `graph.profile_for()`
consults, and it is checked against the CURRENT `CONSENT_VERSION` — so widening
what gets shared invalidates every prior agreement rather than silently
inheriting it.

WHEN TO ASK

After the diner's first completed order, never on first contact. Asking a
stranger for a data permission before they have received anything converts
badly and clutters the one greeting that has to work. By the time an order has
arrived, the request is legible: they have seen what the service does.

Someone who declines is never asked again — which is why `declined_at` is a
distinct column rather than the absence of `consent_at`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.diner import CONSENT_VERSION, Diner
from app.models.order import Order
from app.models.taste import DinerTasteEdge, PreferenceSignal
from app.taste.graph import get_or_create_diner

log = logging.getLogger("nokvo.taste.consent")

# Reply ids for the interactive buttons, matching `agent.py`'s "item:..." style.
CONSENT_YES = "taste:yes"
CONSENT_NO = "taste:no"

# The exact wording the diner agrees to. Changing what is shared means changing
# this AND bumping CONSENT_VERSION — the text is the agreement, so a version
# that no longer describes the sharing is not consent to it.
CONSENT_PROMPT = (
    "One quick thing — would you like NOKVO to remember what you enjoy, so "
    "other restaurants on NOKVO can suggest dishes you'll like?\n\n"
    "We'd only share your tastes (like \"prefers mild, vegetarian\"). Never "
    "your orders, what you spent, or where you ate. Reply FORGET ME any time "
    "to erase it."
)
CONSENT_ACCEPTED = (
    "Done — we'll remember what you like. Reply FORGET ME any time to erase it."
)
CONSENT_DECLINED = (
    "No problem, we won't. Nothing about your tastes leaves this restaurant."
)
FORGOTTEN = (
    "Erased. Everything we'd learned about your tastes is gone, and we've "
    "stopped sharing across restaurants."
)


async def grant(db: AsyncSession, wa_id: str) -> Diner:
    diner = await get_or_create_diner(db, wa_id)
    diner.taste_sharing_consent_at = datetime.now(UTC)
    diner.taste_sharing_declined_at = None
    diner.consent_version = CONSENT_VERSION
    await db.commit()
    log.info("taste sharing granted (version %d)", CONSENT_VERSION)
    return diner


async def decline(db: AsyncSession, wa_id: str) -> Diner:
    diner = await get_or_create_diner(db, wa_id)
    diner.taste_sharing_declined_at = datetime.now(UTC)
    diner.taste_sharing_consent_at = None
    diner.consent_version = None
    await db.commit()
    log.info("taste sharing declined")
    return diner


async def forget(db: AsyncSession, wa_id: str) -> int:
    """Erase everything. Returns how many rows went.

    A hard delete, not a flag. DPDP erasure means the data is gone, and a
    `deleted_at` column that still holds someone's dietary history is not
    erasure. This is also why the retained signal log is deleted here and not
    merely detached: it is the richer record of the two.
    """
    diner = (
        await db.execute(select(Diner).where(Diner.wa_id == wa_id))
    ).scalar_one_or_none()

    removed = 0
    if diner is not None:
        result = await db.execute(
            delete(DinerTasteEdge).where(DinerTasteEdge.diner_id == diner.id)
        )
        removed += result.rowcount or 0
        diner.taste_sharing_consent_at = None
        diner.taste_sharing_declined_at = datetime.now(UTC)
        diner.consent_version = None
        diner.taste_embedding = None

    result = await db.execute(
        delete(PreferenceSignal).where(PreferenceSignal.diner_wa_id == wa_id)
    )
    removed += result.rowcount or 0

    # ---- and the promotions stop, which is a REVOKE rather than a delete
    #
    # ⚠️ ERASURE MUST NOT PUT SOMEBODY BACK INTO A MARKETING AUDIENCE, and
    # deleting their consent rows is exactly what would. An audience query reads
    # "no row" as "never asked"; the next campaign would then treat a diner who
    # asked to be forgotten as a fresh prospect. So `opted_out_at` is SET, and
    # what survives is a phone id and a timestamp — the least that can be kept
    # and still keep the promise. `app/models/marketing_consent.py` states the
    # rule; this is the call site that would otherwise break it.
    #
    # ⚠️ HERE RATHER THAN AT THE TWO CALL SITES. `webhooks.py` and
    # `api/diner.py` both erase, and a rule that has to be remembered twice is
    # a rule that gets remembered once.
    from app.marketing import consent as _marketing

    await _marketing.opt_out(db, wa_id)

    await db.commit()
    log.info("erased %d taste rows on request", removed)
    return removed


async def should_ask(db: AsyncSession, wa_id: str) -> bool:
    """Is now the moment to ask this diner?

    True only when they have never been asked AND have at least one completed
    order somewhere on the platform. The order check is the whole point of the
    timing decision, so it lives here rather than in the agent, where it would
    have to be re-implemented per surface.
    """
    diner = (
        await db.execute(select(Diner).where(Diner.wa_id == wa_id))
    ).scalar_one_or_none()
    if diner is not None and not diner.may_be_asked_for_consent:
        return False

    orders = (
        await db.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.diner_wa_id == wa_id, Order.is_demo.is_(False))
        )
    ).scalar_one()
    return bool(orders)


async def status(db: AsyncSession, wa_id: str) -> dict:
    """Consent state, for the agent and for support to inspect."""
    diner = (
        await db.execute(select(Diner).where(Diner.wa_id == wa_id))
    ).scalar_one_or_none()
    if diner is None:
        return {"known": False, "shares": False, "may_ask": True, "version": None}
    return {
        "known": True,
        "shares": diner.shares_across_restaurants,
        "may_ask": diner.may_be_asked_for_consent,
        "version": diner.consent_version,
    }
