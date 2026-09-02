"""Checking, at boot, that this deployment's plan ids belong to this account.

⚠️ THE FAILURE THIS CATCHES IS A TEST PLAN ID IN PRODUCTION. Razorpay issues
different ids for the same plan in Test and Live mode, so an id copied between
environments looks perfectly valid in the `plans` column and fails at the FIRST
CHARGE against a real restaurant. A boot-time check turns "somebody's bill is
wrong" into a line in the log on the day of the deploy.

⚠️ AND IT DOES NOT BLOCK THE BOOT, WHICH IS DELIBERATE AND IS THE OPPOSITE OF
WHAT `app/core/deployment.py` DOES. That check refuses to start because pointing
a dev process at the production database is a danger the process itself creates.
This one depends on somebody else's API being reachable — so blocking on it
would mean a Razorpay outage takes down ordering, WhatsApp, delivery and the
console, none of which have anything to do with billing. A wrong plan id breaks
one monthly charge that is already recoverable; an unbootable application breaks
every kitchen on the platform.

The deliberate gate is `python -m app.billing.sync_plans --check`, which exits
non-zero and belongs in a deploy step, where failing IS the point.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import subscriptions as api
from app.models import PlanRow
from app.models.plan import PLANS
from app.wallet.razorpay import RazorpayError, configured

log = logging.getLogger("nokvo.billing")


async def verify(db: AsyncSession) -> None:
    """Log loudly about anything that would misbill. Never raises."""
    if not configured():
        # Not a problem in itself — a deployment that does not bill anybody is
        # a supported state, and saying so once at boot beats silence.
        log.info("billing: Razorpay is not configured; subscriptions are inert")
        return

    try:
        rows = {
            r.code: r for r in (await db.execute(select(PlanRow))).scalars().all()
        }
    except Exception:  # noqa: BLE001 — see the module docstring
        log.exception("billing: could not read the plans table")
        return

    missing = [p.code for p in PLANS if not (rows.get(p.code) and rows[p.code].razorpay_plan_id)]
    if missing:
        log.error(
            "BILLING NOT READY: %s have no Razorpay plan id in this "
            "environment, so no subscription can be created for them. Run "
            "`python -m app.billing.sync_plans`.",
            ", ".join(missing),
        )

    for plan in PLANS:
        row = rows.get(plan.code)
        if row is None or not row.razorpay_plan_id:
            continue
        try:
            remote = await api.get_plan(row.razorpay_plan_id)
        except RazorpayError as exc:
            log.error(
                "BILLING MISCONFIGURED: plan %s stores Razorpay id %s, which "
                "this account does not have (%s). This is what a Test-mode id "
                "in Live mode looks like. Run "
                "`python -m app.billing.sync_plans --check`.",
                plan.code, row.razorpay_plan_id, exc,
            )
            continue
        except Exception:  # noqa: BLE001 — a network blip must not be fatal
            log.warning(
                "billing: could not verify plan %s right now", plan.code
            )
            continue

        amount = (remote.get("item") or {}).get("amount")
        if amount is not None and amount != plan.monthly_paise:
            log.error(
                "BILLING AMOUNT DISAGREES: plan %s is ₹%s here and ₹%s at "
                "Razorpay. Somebody edited it in the dashboard; restaurants "
                "are being charged the second number.",
                plan.code, plan.monthly_paise // 100, amount // 100,
            )
