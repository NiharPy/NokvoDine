"""Create this environment's Razorpay plans, once, and record their ids.

    python -m app.billing.sync_plans          create or attach, then report
    python -m app.billing.sync_plans --check  report only, change nothing

⚠️ THIS EXISTS BECAUSE A RAZORPAY PLAN ID IS ENVIRONMENT STATE, NOT A CONSTANT.
Test Mode and Live Mode issue DIFFERENT ids for the same plan, so a hardcoded
`plan_Lskd8392jf` is correct in exactly one environment and silently wrong in
the other — and the first evidence of "wrong" is a failed charge against a real
restaurant, not a failing test.

So the definitions live in `app/models/plan.py`, where they can be read and
argued with, and the ids live in the `plans` TABLE. §69 already gives
`nokvo_dev` and `nokvo_prod` separate databases, so the test id and the live id
are never in the same place and no mapping has to be maintained by hand.

⚠️ IT IS IDEMPOTENT, AND IT MATCHES ON `notes.nokvo_plan_code` RATHER THAN ON
THE NAME. Running it twice must not create ten plans, and a display name is
editable in Razorpay's dashboard by anybody with access — matching on one means
somebody tidying a label detaches a live plan from the code that bills against
it.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from app.billing import subscriptions as api
from app.core.db import SessionLocal
from app.models import PlanRow
from app.models.plan import PLANS
from app.wallet.razorpay import RazorpayError, configured


async def sync(*, check_only: bool = False) -> int:
    if not configured():
        print(
            "refused: RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are unset, so "
            "there is no account to create plans in.",
            file=sys.stderr,
        )
        return 1

    async with SessionLocal() as db:
        rows = {
            r.code: r
            for r in (await db.execute(select(PlanRow))).scalars().all()
        }

        print(f"{'code':<16} {'term':<6} {'monthly':<10} razorpay")
        problems = 0

        for plan in PLANS:
            row = rows.get(plan.code)
            existing = None

            # ⚠️ A STORED ID IS VERIFIED, NOT TRUSTED. An id copied from another
            # environment looks perfectly valid in the column and fails at the
            # first charge; asking Razorpay whether it exists is one call and
            # turns that into a startup-time error.
            if row is not None and row.razorpay_plan_id:
                try:
                    existing = await api.get_plan(row.razorpay_plan_id)
                except RazorpayError:
                    print(
                        f"{plan.code:<16} {plan.months:<6} "
                        f"₹{plan.monthly_paise // 100:<9,} "
                        f"STORED ID NOT FOUND IN THIS ACCOUNT "
                        f"({row.razorpay_plan_id}) — wrong environment?"
                    )
                    problems += 1
                    continue

            if existing is None:
                existing = await api.find_plan(plan.code)

            if existing is None:
                if check_only:
                    print(
                        f"{plan.code:<16} {plan.months:<6} "
                        f"₹{plan.monthly_paise // 100:<9,} MISSING"
                    )
                    problems += 1
                    continue
                existing = await api.create_plan(
                    code=plan.code,
                    label=plan.label,
                    amount_paise=plan.monthly_paise,
                )

            amount = ((existing.get("item") or {}).get("amount")) or None

            # ⚠️ WHAT RAZORPAY WILL ACTUALLY CHARGE, COMPARED. A plan created
            # once and edited later in the dashboard would otherwise bill an
            # amount nobody in this repository agreed to, and nothing would say
            # so until a restaurant noticed their bill.
            if amount is not None and amount != plan.monthly_paise:
                print(
                    f"{plan.code:<16} {plan.months:<6} "
                    f"₹{plan.monthly_paise // 100:<9,} "
                    f"⚠️  RAZORPAY SAYS ₹{amount // 100:,} — they disagree"
                )
                problems += 1

            if not check_only:
                if row is None:
                    row = PlanRow(code=plan.code)
                    db.add(row)
                row.razorpay_plan_id = existing.get("id")
                row.razorpay_amount_paise = amount
                row.synced_at = datetime.now(UTC)

            print(
                f"{plan.code:<16} {plan.months:<6} "
                f"₹{plan.monthly_paise // 100:<9,} {existing.get('id')}"
            )

        if not check_only:
            await db.commit()

    if problems:
        print()
        print(f"⚠️  {problems} plan(s) need attention before billing anybody.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(
        asyncio.run(sync(check_only="--check" in sys.argv[1:]))
    )
