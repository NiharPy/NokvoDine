"""Read and repair a tenant's WhatsApp Flow provisioning, from a terminal.

⚠️ THIS EXISTS BECAUSE THE ANSWER WAS ONLY EVER IN A PLACE NOBODY COULD REACH.

README §68 made "why is the bot not using flows" answerable — but only from
`nokvo_flow_skips_total` on a Prometheus that `deploy/Caddyfile` deliberately
does not route, or from container logs on a droplet whose firewall admits SSH
from one address. When it recurred, the diagnosis needed a person at a laptop
that happened to be on the allow-list, and the loop that would fix it runs
**hourly**, so each guess cost an hour to test.

`status` prints the state the repair decides on. `repair` runs the same
`OnboardingService.repair_flows` the reconciler runs, immediately, with logging
turned up so **Meta's own refusal text reaches the terminal** — the thing that
was previously swallowed by `log.exception` into a file nobody could read.

⚠️ RUN IT FROM `backend/`, NOT THE REPO ROOT. Both halves live there — the
virtualenv is `backend/.venv` and the `app` package is `backend/app` — and
`with-db.sh` ends in `exec "$@"`, so it runs wherever it was called from. From
the root it fails twice over: no such python, and no such module.

    cd backend
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows status
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows repair
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows repair 1

⚠️ `repair` IS THE SAME CALL THE RECONCILER MAKES, not a second implementation.
Idempotent by construction — each `_provision_*` returns immediately when its id
is set — so running it by hand can only fill a gap, never repoint a flow that
live diners are mid-conversation with.

⚠️ IT DOES NOT HONOUR `polled_at`. The hourly backoff exists so a WABA that
cannot hold flows does not become a rate limit against Meta; a person typing
this command once is not that, and waiting an hour to test a fix is the problem
this file exists to remove.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from sqlalchemy import select

from app.core.crypto import decrypt_json
from app.core.db import SessionLocal
from app.models import WhatsAppAccount


def _usage() -> int:
    print(__doc__)
    return 2


def _token_state(account: WhatsAppAccount) -> str:
    """Whether a Meta-usable token can be read off this row.

    ⚠️ REPORTS PRESENCE, NEVER THE VALUE. A token printed to a terminal is a
    token in a scrollback buffer and a shell history — `scripts/with-db.sh`
    goes to some length to keep the database password out of both, and this
    would undo that for a credential of the same weight.
    """
    if not account.credentials_encrypted:
        return "none stored"
    try:
        creds = decrypt_json(account.credentials_encrypted)
    except Exception:  # noqa: BLE001
        return "UNREADABLE"
    return "present" if creds.get("access_token") else "MISSING access_token"


async def _status() -> int:
    async with SessionLocal() as db:
        rows = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars()
            .all()
        )
        if not rows:
            print("no whatsapp_accounts rows")
            return 0

        for a in rows:
            print(f"restaurant {a.restaurant_id}  ({a.provider.value}, {a.status.value})")
            # One label width for all five, so a real flow id and a NULL line
            # up — a column that shifts per row is one nobody scans.
            for label, value in (
                ("waba_id", a.waba_id),
                ("access_token", _token_state(a)),
                ("cart_flow_id", a.cart_flow_id),
                ("customize_flow_id", a.customize_flow_id),
                ("tracking_flow_id", a.tracking_flow_id),
            ):
                print(f"  {label:<18}{value or 'NULL'}")
            # The tracker is the only flow with a data-exchange endpoint, so it
            # can be null while the other two are fine — a different fault with
            # the same symptom. See README §68.
            from app.onboarding.service import _tracking_endpoint

            if not a.tracking_flow_id and _tracking_endpoint() is None:
                print(
                    "  ⚠️ tracking flow cannot provision: PUBLIC_BASE_URL or "
                    "DELIVERY_CALLBACK_TOKEN is unset"
                )
            print()
    return 0


async def _repair(restaurant_id: int | None) -> int:
    # ⚠️ LOGGING TO THE TERMINAL IS THE POINT OF THIS COMMAND. `repair_flows`
    # reports every failure through `log.exception` and raises nothing, so
    # without this the command would print "repaired: none" and discard the one
    # sentence that says why.
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    from app.onboarding.service import OnboardingService

    async with SessionLocal() as db:
        query = select(WhatsAppAccount).order_by(WhatsAppAccount.id)
        if restaurant_id is not None:
            query = query.where(WhatsAppAccount.restaurant_id == restaurant_id)
        rows = (await db.execute(query)).scalars().all()

        if not rows:
            print("no matching whatsapp_accounts row")
            return 1

        service = OnboardingService(db)
        failed = False
        for account in rows:
            fixed = await service.repair_flows(account)
            await db.commit()
            missing = [
                name
                for name, attr in (
                    ("cart", "cart_flow_id"),
                    ("customize", "customize_flow_id"),
                    ("tracking", "tracking_flow_id"),
                )
                if not getattr(account, attr, None)
            ]
            print(
                f"restaurant {account.restaurant_id}: "
                f"repaired {fixed or 'nothing'}; still missing {missing or 'nothing'}"
            )
            if missing:
                failed = True

        # ⚠️ NON-ZERO WHEN A FLOW IS STILL MISSING, so this is usable in a check
        # rather than only by eye. "Ran without crashing" is not the question
        # being asked.
        return 1 if failed else 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return _usage()
    command = argv[1]
    if command == "status":
        return asyncio.run(_status())
    if command == "repair":
        target = None
        if len(argv) > 2:
            try:
                target = int(argv[2])
            except ValueError:
                print(f"not a restaurant id: {argv[2]!r}")
                return 2
        return asyncio.run(_repair(target))
    return _usage()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
