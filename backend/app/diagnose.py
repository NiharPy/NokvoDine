"""Why is the bot not answering? A read-only report, runnable where the data is.

    python -m app.diagnose bot

⚠️ THIS EXISTS BECAUSE THE ANSWER LIVES SOMEWHERE THE PERSON ASKING CANNOT
REACH. Production Postgres admits a short list of IPs and SSH admits one; a
laptop on a mobile network is handed a different address every few minutes, so
"add your IP" is a race that cannot be won — it moved twice inside one incident
on 2026-09-09, mid-command. `.github/workflows/diagnose.yml` runs this on the
droplet's own runner, which is permanently trusted, so a diagnosis stops
depending on which network somebody happens to be on.

⚠️ READ-ONLY, AND THAT IS LOAD-BEARING RATHER THAN TIDY. It is reachable by
anyone who can dispatch a workflow, so it must not be able to change anything.
No commit, no write, no Graph call. If it ever needs to fix something, that
belongs in a separate command with its own approval.

⚠️ IT REPORTS THE GATES IN THE ORDER `handle_inbound` APPLIES THEM, because
that order is the answer. A message stops at the FIRST closed gate, and every
gate below it is irrelevant — a report sorted any other way invites fixing the
wrong one.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from app.core.db import SessionLocal, as_utc
from app.models import (
    AdminAuditEvent,
    ProcessedMessage,
    Restaurant,
    WhatsAppAccount,
)
from app.chat import idle
from app.models.messaging import DinerSession
from app.models.whatsapp import ACTIVE


def _usage() -> int:
    print(__doc__)
    return 2


async def _bot() -> int:
    now = datetime.now(UTC)
    problems: list[str] = []

    async with SessionLocal() as db:
        accounts = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars()
            .all()
        )
        if not accounts:
            print("no whatsapp_accounts rows — nothing is connected")
            return 1

        for a in accounts:
            r = await db.get(Restaurant, a.restaurant_id)
            print(f"restaurant {a.restaurant_id} — {r.name if r else '?'}")

            # 1. Tenant resolution. `routing.resolve_tenant` matches only ACTIVE
            #    accounts, so anything else means the message is recorded
            #    unroutable and NOTHING is sent back — indistinguishable from
            #    "the bot is broken".
            live = a.status in ACTIVE
            print(f"  1. status              {a.status.value}"
                  f"{'' if live else '   ⚠️ not ACTIVE — messages will not route'}")
            if not live:
                problems.append(
                    f"restaurant {a.restaurant_id}: connection is "
                    f"{a.status.value}, so inbound does not resolve to a tenant"
                )

            # 2. The owner's kill switch.
            print(f"  2. bot_enabled         {a.bot_enabled}"
                  f"{'' if a.bot_enabled else '   ⚠️ the console switch is OFF'}")
            if not a.bot_enabled:
                problems.append(
                    f"restaurant {a.restaurant_id}: bot_enabled is False"
                )

            # 3. Can it physically send.
            print(f"  3. can_send            {a.can_send}"
                  f"{'' if a.can_send else '   ⚠️ no usable credentials/number'}")
            if not a.can_send:
                problems.append(
                    f"restaurant {a.restaurant_id}: can_send is False"
                )

            # 4. Different switch, different symptom: the bot talks and declines.
            accepts = bool(r and r.accepts_orders)
            print(f"  4. accepts_orders      {accepts}"
                  f"{'' if accepts else '   (bot answers but refuses orders)'}")

            # 5. Per-conversation pause — the owner replying by hand. Sliding,
            #    so an active one means somebody is answering RIGHT NOW.
            paused = (
                (
                    await db.execute(
                        select(DinerSession).where(
                            DinerSession.restaurant_id == a.restaurant_id,
                            DinerSession.bot_paused_until.is_not(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            active = [s for s in paused if as_utc(s.bot_paused_until) > now]
            print(f"  5. conversations paused {len(active)} active"
                  f"{'' if not active else '   ⚠️ owner is replying by hand'}")
            for s in active[:5]:
                print(f"       {s.diner_wa_id} until {as_utc(s.bot_paused_until)}")
            if active:
                problems.append(
                    f"restaurant {a.restaurant_id}: {len(active)} conversation(s) "
                    "paused because the business was seen replying by hand"
                )

            # 6. The idle-reset clock. Read-only, and the answer to "why did my
            #    order not get forgotten" — which cost a debugging round on
            #    2026-09-10 because nothing showed the timestamp the decision is
            #    made on. See `app/chat/idle.py`.
            span = idle.window()
            print(f"  6. idle reset          "
                  f"{'off' if span is None else f'after {span}'}")
            if span is not None:
                recent = (
                    (
                        await db.execute(
                            select(DinerSession)
                            .where(DinerSession.restaurant_id == a.restaurant_id)
                            .order_by(DinerSession.updated_at.desc())
                            .limit(5)
                        )
                    )
                    .scalars()
                    .all()
                )
                for sess in recent:
                    last = await idle.last_spoke(
                        db, sess, a.restaurant_id, sess.diner_wa_id
                    )
                    if last is None:
                        state = "never heard from — will not reset"
                    elif idle.is_idle(last, now=now):
                        state = f"IDLE {now - last} — next message resets"
                    else:
                        state = f"active, {span - (now - last)} of grace left"
                    source = "stamp" if sess.last_diner_message_at else "ledger"
                    print(f"       {sess.diner_wa_id}  stage={sess.stage}  "
                          f"[{source}] {state}")
            print()

        # ---- is anything even arriving? A silent webhook is a different fault.
        print("inbound in the last 24h:")
        rows = (
            await db.execute(
                select(ProcessedMessage.status, func.count(ProcessedMessage.id))
                .where(ProcessedMessage.received_at >= now - timedelta(hours=24))
                .group_by(ProcessedMessage.status)
            )
        ).all()
        if not rows:
            print("  NONE — nothing has reached the webhook at all")
            problems.append(
                "no inbound in 24h: the problem is upstream of every gate above"
            )
        for st, count in rows:
            print(f"  {getattr(st, 'value', st):<10} {count}")

        latest = (
            (
                await db.execute(
                    select(ProcessedMessage)
                    .order_by(ProcessedMessage.id.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        print("\nlast 5 deliveries:")
        for p in latest:
            print(
                f"  {as_utc(p.received_at)}  {getattr(p.status, 'value', p.status):<10}"
                f" restaurant={p.restaurant_id}  {p.error or ''}"
            )

        # ---- who last touched the switch, and when.
        print("\nrecent switch changes:")
        events = (
            (
                await db.execute(
                    select(AdminAuditEvent)
                    .where(AdminAuditEvent.action.like("%bot_enabled%"))
                    .order_by(AdminAuditEvent.id.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        if not events:
            print("  none recorded — the switch has never been flipped through"
                  " the console")
        for e in events:
            print(f"  {as_utc(e.created_at)}  {e.actor_name}  {e.detail}")

    print("\n" + "=" * 60)
    if problems:
        print("LIKELIEST CAUSE, first closed gate first:")
        for p in problems:
            print(f"  • {p}")
        return 1
    print("Every gate is open. If the bot is still silent the fault is outside")
    print("them — check the flows/messages webhook and Meta's own delivery.")
    return 0


def _settings_report() -> int:
    """Would `deployment.check_settings` let this process start?

    ⚠️ READ-ONLY, AND IT RUNS BEFORE THE GUARD DOES. The check is fatal by
    design, so shipping it blind would risk refusing to boot the very
    deployment it is meant to protect. This reports the same verdict from
    inside the running container, so the answer is known before anything
    depends on it.
    """
    from app.core.config import settings
    from app.core.deployment import _unsafe

    print(f"environment          {settings.environment}")
    print(f"delivery providers   {settings.delivery_providers_enabled}")
    print(f"unsigned webhooks    {settings.allow_unsigned_webhooks}")
    # ⚠️ PRESENCE AND LENGTH, NEVER THE VALUE. Same rule the rest of this file
    # follows for credentials.
    print(f"secret_key           {'set' if settings.secret_key else 'UNSET'}"
          f" ({len(settings.secret_key)} chars)")
    print(f"whatsapp_app_secret  "
          f"{'set' if settings.whatsapp_app_secret else 'UNSET'}")
    print()

    problems = _unsafe(settings)
    if not settings.is_production:
        print("not production — check_settings would not run")
        return 0
    if not problems:
        print("✅ check_settings would allow this process to start")
        return 0
    print("⛔ check_settings WOULD REFUSE TO START:")
    for problem in problems:
        print(f"   - {problem}")
    return 1


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "settings":
        return _settings_report()
    if len(argv) < 2 or argv[1] != "bot":
        return _usage()
    return asyncio.run(_bot())


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
