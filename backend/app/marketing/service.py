"""Submitting a restaurant's marketing templates, and reading Meta's answer.

Three shapes, approved once per WABA, and then nothing here runs again until a
status changes. `app/marketing/templates.py` holds the catalogue and says why
the shapes are ours rather than the owner's.

⚠️ **NOTHING IN THIS MODULE RAISES INTO A CALLER THAT IS DOING SOMETHING
ELSE.** Provisioning happens alongside onboarding and beside a console page
load; a Graph error is a fact to record and show, never a reason an owner
cannot finish signing up. `identity/sender.py:_provision` takes the same
position for the login template, in the same words.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.db import as_utc
from app.marketing.templates import BY_KEY, SHAPES, Shape
from app.models.marketing_template import APPROVED, MarketingTemplate
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

log = logging.getLogger("nokvo.marketing.service")

#: How stale an APPROVED status may be before it is re-read. Five minutes: long
#: enough that opening the page twice costs one round trip, short enough that a
#: paused template surfaces while somebody is still looking at the screen.
STATUS_TTL_SECONDS = 300


async def _sender(db: AsyncSession, restaurant_id: int):
    """(waba_id, token) for this restaurant, or None if it cannot be used.

    ⚠️ META CLOUD ONLY, AND THAT IS NOT A LIMITATION TODAY. App Review cleared
    on 2026-08-26 and every number is Meta Cloud (§125); the Gupshup branch is
    dormant. A template is created through Graph against a WABA, and a tenant
    that had no WABA would need a different call entirely — so this returns
    None rather than pretending.
    """
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
    ).scalar_one_or_none()
    if account is None or account.provider is not ChannelProvider.meta_cloud:
        return None
    if account.status is not ConnectionStatus.live or not account.waba_id:
        return None
    try:
        credentials = crypto.decrypt_json(account.credentials_encrypted)
    except Exception:  # noqa: BLE001 — an unreadable credential is "no sender"
        log.exception("could not read credentials for restaurant %s", restaurant_id)
        return None
    token = credentials.get("access_token")
    return (account.waba_id, token) if token else None


async def _row(db: AsyncSession, restaurant_id: int, shape: Shape):
    row = (
        await db.execute(
            select(MarketingTemplate).where(
                MarketingTemplate.restaurant_id == restaurant_id,
                MarketingTemplate.shape_key == shape.key,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = MarketingTemplate(
            restaurant_id=restaurant_id,
            shape_key=shape.key,
            template_name=shape.template_name,
        )
        db.add(row)
    return row


async def ensure_templates(db: AsyncSession, restaurant_id: int) -> list[MarketingTemplate]:
    """Submit every shape this restaurant is missing. Returns the rows.

    ⚠️ **"SUBMITTED" IS NOT "SENDABLE", AND CONFLATING THEM IS THE WHOLE TRAP
    OF THIS FEATURE.** Meta reviews marketing templates by hand, so the normal
    outcome here is PENDING and the normal wait is hours to days. A console
    that reported success on submission would have an owner composing a
    campaign they cannot send, and a `sendable` check that trusted a row's
    existence would fail at the last step — after payment.

    Idempotent: an existing template is reported rather than recreated, because
    Graph answers a duplicate name with a 400 that reads as a broken submission
    rather than as one that already worked.
    """
    from app.onboarding.meta import MetaOnboardingProvider, OnboardingError

    sender = await _sender(db, restaurant_id)
    rows: list[MarketingTemplate] = []
    if sender is None:
        log.info(
            "restaurant %s has no Meta Cloud sender; marketing templates skipped",
            restaurant_id,
        )
        return rows

    waba_id, token = sender
    provider = MetaOnboardingProvider()
    now = datetime.now(UTC)

    for shape in SHAPES:
        row = await _row(db, restaurant_id, shape)
        if row.status == "APPROVED":
            rows.append(row)
            continue
        try:
            status, reason = await provider.ensure_marketing_template(
                waba_id, token, shape
            )
        except OnboardingError as exc:
            # Recorded, not raised. See the module docstring.
            log.warning(
                "could not submit %r on waba %s: %s", shape.template_name, waba_id, exc
            )
            rows.append(row)
            continue
        row.status = status
        row.rejection_reason = (reason or None) if reason else None
        row.submitted_at = row.submitted_at or now
        row.checked_at = now
        rows.append(row)

    await db.commit()
    return rows


async def refresh(
    db: AsyncSession, restaurant_id: int, *, force: bool = False
) -> list[MarketingTemplate]:
    """Read Meta's current word on every template we have submitted.

    ⚠️ **AN APPROVED TEMPLATE CAN STOP BEING APPROVED.** Meta pauses one whose
    recipients report it and disables one that keeps being reported, and it
    does not tell us when it happens — the first signal is a failed send, by
    which point a restaurant has paid. So the status is polled before a
    campaign is quoted rather than read once at submission and trusted.

    ⚠️ **`force` IS WHAT MAKES THAT SENTENCE TRUE AT THE MOMENT MONEY MOVES.**
    An unforced call skips APPROVED rows read in the last `STATUS_TTL_SECONDS`,
    which is right for a console page load and WRONG for `freeze` — a template
    paused inside that window would otherwise be paid for on a cached status.
    `freeze` forces; everything else does not.
    """
    from app.onboarding.meta import MetaOnboardingProvider, OnboardingError

    existing = list(
        (
            await db.execute(
                select(MarketingTemplate).where(
                    MarketingTemplate.restaurant_id == restaurant_id
                )
            )
        ).scalars()
    )
    if not existing:
        return []

    sender = await _sender(db, restaurant_id)
    if sender is None:
        return existing

    waba_id, token = sender
    provider = MetaOnboardingProvider()
    now = datetime.now(UTC)

    fresh_enough = datetime.now(UTC) - timedelta(seconds=STATUS_TTL_SECONDS)
    for row in existing:
        # ⚠️ A GRAPH CALL PER TEMPLATE PER PAGE LOAD IS REAL PRESSURE ON A
        # SHARED QUOTA. The app-level Graph budget also carries onboarding,
        # sign-in templates and flow provisioning, and the console refreshes
        # whenever somebody opens Marketing. An APPROVED template rarely changes
        # and `freeze` re-checks it at the moment that actually matters, so a
        # recently-read row is skipped. Anything NOT approved is always re-read:
        # that is the status somebody is waiting on.
        if (
            not force
            and row.status == APPROVED
            and row.checked_at is not None
            and as_utc(row.checked_at) > fresh_enough
        ):
            continue
        try:
            status, reason = await provider.template_status(
                waba_id, token, row.template_name
            )
        except OnboardingError as exc:
            log.warning("could not read %r: %s", row.template_name, exc)
            continue
        if status != row.status:
            log.info(
                "template %r for restaurant %s: %s -> %s",
                row.template_name, restaurant_id, row.status, status,
            )
        row.status = status
        if reason:
            row.rejection_reason = reason
        row.checked_at = now

    await db.commit()
    return existing


async def sendable(db: AsyncSession, restaurant_id: int) -> dict[str, Shape]:
    """The shapes this restaurant may actually send today, by key.

    ⚠️ THE GATE EVERY CAMPAIGN PASSES THROUGH, AND IT READS THE DATABASE RATHER
    THAN THE CATALOGUE. `templates.SHAPES` is what exists; this is what Meta has
    approved for this WABA, which is a different and much smaller claim.

    A row whose `shape_key` is no longer in the catalogue is skipped rather
    than raising — that is a retired shape, and a restaurant holding an
    approved template for one should simply stop being offered it.
    """
    rows = (
        await db.execute(
            select(MarketingTemplate).where(
                MarketingTemplate.restaurant_id == restaurant_id,
                MarketingTemplate.status == "APPROVED",
            )
        )
    ).scalars()
    found: dict[str, Shape] = {}
    for row in rows:
        shape = BY_KEY.get(row.shape_key)
        if shape is not None:
            found[row.shape_key] = shape
    return found
