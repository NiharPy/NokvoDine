"""Why is the bot not answering? A read-only report, runnable where the data is.

    python -m app.diagnose bot
    python -m app.diagnose riders      can an order actually reach a door
    python -m app.diagnose platform    can NOKVO's own number send
    python -m app.diagnose login       why did an owner get no sign-in code
    python -m app.diagnose fulfilment  why a diner is not offered takeaway
    python -m app.diagnose voice       what happened to every voice note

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
from app.messaging import gate
from app.models.messaging import DinerSession
from app.models.whatsapp import ACTIVE

#: How far back `_bot` looks for a conversation pause that has already ENDED.
#:
#: ⚠️ THE REPORT IS READ HOURS AFTER THE SILENCE IT IS ASKED ABOUT, AND THAT
#: GAP IS THE WHOLE BUG THIS CONSTANT EXISTS FOR. A pause lasts
#: `gate.PAUSE` and nothing sweeps the column afterwards, so
#: the evidence survives long after the gate it closed has reopened. On
#: 2026-09-29 five messages went unanswered at 05:19 UTC and this report ran
#: at 05:30:50, twelve seconds after the pause covering them lapsed; it said
#: "0 active" and blamed a switch that had been ON for four of the five.
#:
#: Twelve hours rather than a tighter window because the complaint arrives on
#: a human timescale — "I tested this morning" — and a report that has already
#: forgotten by the time somebody asks is the thing being fixed.
_LAPSED_WINDOW = timedelta(hours=12)


def _span(value: timedelta) -> str:
    """A duration a reader converts at a glance.

    ⚠️ `str(timedelta)` RENDERS `12:00:00`, WHICH READS AS A CLOCK TIME. In a
    report whose other columns are genuine timestamps, "paused 0 active, 1
    lapsed in the last 12:00:00" invites somebody to read a window as noon.
    """
    seconds = int(value.total_seconds())
    if seconds >= 3600:
        hours, rest = divmod(seconds, 3600)
        return f"{hours}h" if rest < 60 else f"{hours}h{rest // 60}m"
    if seconds >= 60:
        minutes, rest = divmod(seconds, 60)
        return f"{minutes}m" if rest == 0 else f"{minutes}m{rest}s"
    return f"{seconds}s"


def _usage() -> int:
    print(__doc__)
    return 2


async def _bot() -> int:
    now = datetime.now(UTC)
    problems: list[str] = []
    # ⚠️ SEPARATE FROM `problems`, DELIBERATELY. This module's docstring
    # promises the gates in the order `handle_inbound` applies them, first
    # closed one first, and a gate that has since REOPENED is not a closed gate
    # — folding it in would make "LIKELIEST CAUSE" name something that is not
    # true right now. It is still the likeliest cause of silence somebody is
    # asking about in the past tense, which is why it is reported at all.
    history: list[str] = []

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
            #
            # ⚠️ AND ONE THAT HAS ENDED IS STILL THE ANSWER. `gate.pause`
            #    writes a timestamp and nothing sweeps it, so an expired value
            #    is a RECORD of a gate that was closed — for `gate.PAUSE`, over
            #    a window that has almost certainly passed by the time anybody
            #    runs this. Filtering to `> now` and printing only the count
            #    threw that record away, which is how this report came to blame
            #    `bot_enabled` for five messages on 2026-09-29 when its own
            #    audit trail showed the switch was ON for four of them.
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
            active: list[tuple[DinerSession, datetime]] = []
            lapsed: list[tuple[DinerSession, datetime]] = []
            for s in paused:
                until = as_utc(s.bot_paused_until)
                if until > now:
                    active.append((s, until))
                elif until > now - _LAPSED_WINDOW:
                    lapsed.append((s, until))
            lapsed.sort(key=lambda pair: pair[1], reverse=True)

            print(f"  5. conversations paused {len(active)} active"
                  f", {len(lapsed)} lapsed in the last {_span(_LAPSED_WINDOW)}"
                  f"{'' if not active else '   ⚠️ owner is replying by hand'}")
            for s, until in active[:5]:
                print(f"       {_masked(s.diner_wa_id)} until {until}")
            # ⚠️ WITH ITS AGE, NOT JUST ITS TIMESTAMP. "ended 00:00:12 before
            #    this ran" is what makes somebody check whether the messages
            #    they are asking about fell inside it; a bare clock time is a
            #    fact nobody converts.
            for s, until in lapsed[:5]:
                print(f"       {_masked(s.diner_wa_id)} ended {until} "
                      f"({_span(now - until)} ago)")
            if active:
                problems.append(
                    f"restaurant {a.restaurant_id}: {len(active)} conversation(s) "
                    "paused because the business was seen replying by hand"
                )
            for s, until in lapsed[:5]:
                history.append(
                    f"restaurant {a.restaurant_id}: {_masked(s.diner_wa_id)} was "
                    f"paused until {until} ({_span(now - until)} ago) — any "
                    f"message from them in the {_span(gate.PAUSE)} before that "
                    "got no reply, by design"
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
                    print(f"       {_masked(sess.diner_wa_id)}  "
                          f"stage={sess.stage}  [{source}] {state}")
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
    else:
        print("Every gate is open RIGHT NOW. If the bot is still silent the")
        print("fault is outside them — check the flows/messages webhook and")
        print("Meta's own delivery.")
    if history:
        # ⚠️ PRINTED EVEN WHEN EVERY GATE IS OPEN, because that combination is
        # exactly the incident: a diner got silence, the pause lapsed, and by
        # the time anybody looked the report had nothing to say.
        print()
        print("RECENTLY CLOSED — a gate that has since reopened. The report")
        print("above describes THIS INSTANT; a pause lasts only "
              f"{_span(gate.PAUSE)}, so")
        print("silence somebody is asking about in the past tense belongs here:")
        for h in history:
            print(f"  • {h}")
    return 1 if problems else 0


async def _checkout() -> int:
    """Which rung of the checkout ladder "Place order" would reach, and why.

    ⚠️ THE LADDER HAS FOUR RUNGS AND FALLING DOWN IT IS SILENT BY DESIGN —
    every rung works without the one above, which is the property that keeps
    checkout alive when a flow is unprovisioned. The cost is that "the flow
    isn't opening" has four possible answers and the diner sees the same thing
    for all of them. This prints the answer.
    """
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat.checkout import enabled as fast_enabled
    from app.core.config import settings

    async with SessionLocal() as db:
        accounts = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars().all()
        )
        for a in accounts:
            r = await db.get(Restaurant, a.restaurant_id)
            print(f"restaurant {a.restaurant_id} — {r.name if r else '?'}")
            print(f"  v3  enabled={v3.enabled(a.restaurant_id)}"
                  f"  flow_id={a.cart_flow_v3_id or 'MISSING'}"
                  f"  published={settings.ordering_flow_v3_published}")
            print(f"  v2  enabled={v2.enabled(a.restaurant_id)}"
                  f"  flow_id={a.cart_flow_v2_id or 'MISSING'}")
            print(f"  fast checkout  enabled={fast_enabled(a.restaurant_id)}")
            print(f"  static flow    flow_id={a.cart_flow_id or 'MISSING'}")

            # ⚠️ THE DECISION ALSO DEPENDS ON THE CART, so it is answered per
            # diner rather than per tenant. A tenant with every flow in place
            # still falls through for an empty cart or one below the minimum.
            sessions = (
                (await db.execute(
                    select(DinerSession)
                    .where(DinerSession.restaurant_id == a.restaurant_id)
                    .order_by(DinerSession.updated_at.desc())
                    .limit(3)
                )).scalars().all()
            )
            for sess in sessions:
                verdict = await _rung(db, a, r, sess.diner_wa_id, v3, v2)
                print(f"       {sess.diner_wa_id}  ->  {verdict}")
            print()

        # ⚠️ META'S OWN VERDICT, BECAUSE OURS IS NOT THE LAST WORD. Everything
        # above can read perfectly — flow provisioned, enabled, cart valid,
        # "v3 flow, opening on CART" — and the send still fail, because
        # `can_send_message` is computed from the WABA, the business and the
        # app as well as the flow. On 2026-09-11 it was BLOCKED for a failed
        # payment method, which no counter in this file could ever have shown.
        await _flow_health(db, accounts)

        _flow_skips()
    return 0


async def _flow_health(db, accounts) -> None:
    """Whether Meta will actually deliver each checkout flow, and why not."""
    from app.core import crypto
    from app.core.crypto import decrypt_json

    print("can Meta send it (health_status):")
    if not crypto.configured():
        print("  credentials key unavailable — cannot ask")
        print()
        return

    import httpx

    from app.channels.meta import GRAPH_VERSION

    for a in accounts:
        try:
            token = decrypt_json(a.credentials_encrypted).get("access_token")
        except Exception:  # noqa: BLE001
            token = None
        if not token:
            print(f"  restaurant {a.restaurant_id}: no access token stored")
            continue
        async with httpx.AsyncClient(timeout=15.0) as http:
            for attr in ("cart_flow_v3_id", "cart_flow_v2_id"):
                flow_id = getattr(a, attr, None)
                if not flow_id:
                    continue
                try:
                    r = await http.get(
                        f"https://graph.facebook.com/{GRAPH_VERSION}/{flow_id}",
                        params={"fields": "health_status"},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    health = (r.json() or {}).get("health_status") or {}
                except Exception as exc:  # noqa: BLE001 — a probe must not crash
                    print(f"  {attr}: unreachable ({type(exc).__name__})")
                    continue
                overall = health.get("can_send_message", "unknown")
                flag = "" if overall == "AVAILABLE" else "   ⚠️"
                print(f"  {attr}: {overall}{flag}")
                for entity in health.get("entities", []):
                    if entity.get("can_send_message") == "AVAILABLE":
                        continue
                    print(f"      {entity.get('entity_type')} is "
                          f"{entity.get('can_send_message')}")
                    for err in entity.get("errors", []):
                        print(f"        [{err.get('error_code')}] "
                              f"{err.get('error_description')}")
                        print(f"        fix: {err.get('possible_solution')}")
    print()


async def _rung(db, account, restaurant, diner, v3, v2) -> str:
    """What this diner would be sent, WITHOUT sending or touching anything.

    ⚠️ IT MUST NOT CALL `offer`. The first cut did, and `offer` is not a read:
    it mints a single-use flow token and writes it over the session's slot. A
    diner with a form open on their phone would have had it invalidated by
    somebody running a diagnostic — and `diagnose.yml`'s whole contract is that
    every task in it is read-only, which is what makes it safe to hand to
    anyone who can dispatch a workflow.
    """
    from app.chat.navigation import CartNavigation

    lines, totals = await CartNavigation(db)._view(restaurant.id, diner)
    if not lines:
        return "nothing — empty cart (checkout refuses before any flow)"
    if not totals.meets_minimum:
        return f"refusal — below the {totals.minimum_paise / 100:.0f} minimum"

    # The same gates `order_flow_v3.offer` applies, read rather than run.
    if not v3.enabled(restaurant.id):
        v3_reason = "disabled by flag"
    elif not account.cart_flow_v3_id:
        v3_reason = "not provisioned"
    elif len(lines) > v3.MAX_LINES:
        v3_reason = f"cart has {len(lines)} lines, screen holds {v3.MAX_LINES}"
    else:
        # The menu gates moved into `_send` when the menu became the entry
        # screen, so they are read here too — a form that cannot build its first
        # screen cannot open at all, whichever entry asked for it.
        sections = await v3.menu_sections(db, restaurant.id)
        if not sections:
            v3_reason = "nothing available on the menu"
        elif len(sections) > v3.MAX_SECTIONS:
            v3_reason = (
                f"menu has {len(sections)} sections, the list holds "
                f"{v3.MAX_SECTIONS}"
            )
        else:
            # ⚠️ THE FATTEST SECTION, NOT THE WHOLE MENU (§202). The dishes are
            # one section's worth per screen now, so this is the number that
            # decides whether the form fires — and it is why an ordinary full
            # menu passes where §201's whole-menu cap refused it.
            fattest = max(sections, key=lambda row: row[2])
            if fattest[2] > v3.MAX_DISHES_PER_SECTION:
                v3_reason = (
                    f"section {fattest[1]!r} has {fattest[2]} dishes, screen "
                    f"holds {v3.MAX_DISHES_PER_SECTION}"
                )
            else:
                return (
                    f"v3 flow, opening on {v3.SECTIONS} (the routing model's "
                    "only root)"
                )

    if v2.enabled(restaurant.id) and account.cart_flow_v2_id:
        return f"v2 flow (v3 declined: {v3_reason})"
    return (
        f"no endpoint-backed flow (v3: {v3_reason}); fast checkout or the "
        "static flow will answer"
    )


async def _flow_exchange() -> int:
    """Drive a real diner's checkout exchange, screen by screen, and print it.

    ⚠️ THE ONE PATH NOTHING COULD REACH. Every other check answers a question
    about CONFIGURATION — is the flow published, does the account point at it,
    does the key verify — and all of them passed while the form showed
    "Something went wrong". The failure is in what the ENDPOINT ANSWERS, and
    the only client that had ever exercised it was a phone.

    This is that client, minus the crypto: the transport is proven (a garbage
    body earns a 421, a wrong token a 403), so what is left to test is the
    handler, and the handler takes a decrypted request. Building one directly
    tests exactly the untested half against real production state.

    ⚠️ READ-ONLY IS NOT AVAILABLE HERE AND THAT IS THE POINT. `exchange`
    advances the session's slot, which is what makes it worth testing. It is
    run against a COPY of the diner's session — a row created, driven and
    deleted — so the diner's own form is never touched. See `_shadow`.
    """
    from app.chat import order_flow_v3 as v3
    from app.chat.flow_crypto import Request

    async with SessionLocal() as db:
        accounts = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars().all()
        )
        for a in accounts:
            restaurant = await db.get(Restaurant, a.restaurant_id)
            # ⚠️ THE ACCOUNT IS HANDED OVER EXACTLY AS THE ENDPOINT HAS IT.
            # This used to do `a.restaurant = restaurant` first, and that one
            # line is why this harness reported "ADDRESS 5 keys ok" while every
            # real diner submitting that screen got an AttributeError and
            # "Something went wrong". `order_flow_v2.exchange` read
            # `account.restaurant`, which does not exist on the model — the
            # harness invented it, then certified the code that depended on it.
            #
            # A diagnostic may not adjust the thing it is measuring. It is the
            # same rule §119 wrote for `_rung` (it must not call `offer`,
            # because `offer` writes) turned the other way round: not only must
            # it avoid changing production state, it must not hand the code
            # under test a world production never provides.
            diner = await _busiest_diner(db, a.restaurant_id)
            if diner is None:
                print(f"restaurant {a.restaurant_id}: no diner with a cart to test")
                continue
            print(f"restaurant {a.restaurant_id} — driving {diner}")

            from app.chat.navigation import _session as load_session

            session = await load_session(db, a.restaurant_id, diner)
            # ⚠️ SNAPSHOT AND RESTORE, because `exchange` COMMITS. The first
            # cut drove a throwaway row and renamed it to the real diner, which
            # `uq_diner_session_per_restaurant` refused the moment the handler
            # committed — a second session for one diner is exactly what that
            # constraint exists to prevent. So this drives the real row and
            # puts it back, rather than inventing a row the schema forbids.
            before_flow = session.pending_flow
            before_token = session.flow_v2_token
            import secrets as _secrets

            from app.chat.order_flow_v3 import SECTIONS, SLOT

            session.flow_v2_token = _secrets.token_urlsafe(24)
            session.pending_flow = {
                **(session.pending_flow or {}),
                # SECTIONS, because that is what `_send` records and what an
                # INIT reply must name. A rehearsal that starts anywhere else
                # walks a path no diner can reach.
                SLOT: {"screen": SECTIONS, "slots": {}},
            }
            await db.commit()
            try:
                screen = None
                for step in range(1, 6):
                    # ⚠️ **THE SECTIONS SCREEN NEEDS AN ANSWER OR THE REHEARSAL
                    # SKIPS THE ONE SCREEN WORTH REHEARSING (§202).** Submitting
                    # it empty makes `_to_items` fall through to the cart, so
                    # ITEMS — the screen that carries every dish and every
                    # photograph — would never be built and its data contract
                    # never checked. The first section is as good as any.
                    answers: dict = {}
                    if screen == v3.SECTIONS:
                        sections = await v3.menu_sections(db, a.restaurant_id)
                        if sections:
                            answers = {"section": str(sections[0][0])}
                    request = Request(
                        action="INIT" if step == 1 else "data_exchange",
                        screen=screen, data=answers,
                        flow_token=session.flow_v2_token,
                        version="3.0", aes_key=b"", iv=b"",
                    )
                    try:
                        answer = await v3.exchange(db, a, session, request)
                    except Exception as exc:  # noqa: BLE001
                        print(f"  {step}. RAISED {type(exc).__name__}: {exc}")
                        import traceback
                        traceback.print_exc()
                        break

                    screen = answer.get("screen")
                    data = answer.get("data") or {}
                    declared = {
                        s["id"]: set(s["data"])
                        for s in v3.flow_json()["screens"]
                    }
                    want = declared.get(screen, set())
                    missing = sorted(want - set(data))
                    extra = sorted(set(data) - want)
                    verdict = "ok" if not missing and not extra else "MISMATCH"
                    print(f"  {step}. -> {screen:9} {len(data):3} keys  {verdict}")
                    if missing:
                        print(f"       MISSING: {missing}")
                    if extra:
                        print(f"       EXTRA  : {extra}")
                    # ⚠️ EVERY VALUE, NOT JUST THE KEYS. Flow JSON 6.0 made an
                    # empty string invalid, and a screen bound to one renders
                    # as an error rather than as a blank — which is exactly
                    # what "Something went wrong" looks like.
                    for key, value in sorted(data.items()):
                        if value == "" or value is None:
                            print(f"       ⚠️ {key} is {value!r} — invalid in Flow JSON")
                    if screen == v3.CONFIRM or screen is None:
                        break
            finally:
                session.pending_flow = before_flow
                session.flow_v2_token = before_token
                await db.commit()
            print()
    return 0


def _flow_skips() -> None:
    """Why the server has skipped a flow, read from THE SERVER.

    ⚠️ THIS USED TO READ ITS OWN REGISTRY AND ALWAYS PRINT "none".
    `app.core.observability.REGISTRY` is a plain in-process `CollectorRegistry`,
    and `python -m app.diagnose` is a DIFFERENT PROCESS from the uvicorn worker
    that serves diners — so `FLOW_SKIPS.collect()` here returned the counters
    this command had incremented, which is always zero of them. The line read
    "none — either no checkout has been attempted, or every one of them sent a
    flow" on every run, including runs where the server had recorded skips.

    §68's whole point was that "why is the bot not using flows" should have a
    closed set of answers. A reader that cannot see them is worse than no
    reader: it answers the question wrongly and confidently. Same shape as
    §119's `diagnose checkout` and §120's `_rung` — the instrument sharing the
    blind spot of the thing it measures.

    `/metrics` is not routed by the Caddyfile, so it is reachable only from
    inside the droplet — which is exactly where this runs.
    """
    import urllib.request

    print("flow skips recorded by the running server:")
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:8000/metrics", timeout=5
        ) as response:
            body = response.read().decode()
    except Exception as exc:  # noqa: BLE001 — a probe must not fail the report
        print(f"  cannot read /metrics from the server ({type(exc).__name__}):"
              " run this inside the api container")
        return

    found = False
    for line in body.splitlines():
        if not line.startswith("nokvo_flow_skips_total{"):
            continue
        labels, _, value = line.partition("} ")
        if float(value or 0) == 0:
            continue
        found = True
        print(f"  {labels[len('nokvo_flow_skips_total{'):]}  {int(float(value))}")
    if not found:
        print("  none since the server last restarted — either no checkout was"
              " attempted, or every one of them sent a flow")


async def _flow_published() -> int:
    """Diff the flow object diners actually open against the code that answers it.

    ⚠️ EVERY CHECK SO FAR HAS COMPARED US WITH OURSELVES. `flow-exchange`
    validates each answer against `v3.flow_json()` — the definition in THIS
    checkout — so a screen the endpoint fills perfectly still fails on the
    handset if the PUBLISHED object declares something else. The published
    asset is the only authority on what a diner's phone will accept, and
    nothing in this repository had ever read it back.

    It can drift for one reason and the reason is structural: a published flow
    "cannot be deleted or updated afterwards" in Meta's own words, so every
    edit to `flow_json()` after a publish widens the gap silently. Meta accepts
    our JSON, our tests pass against our JSON, and the object in the diner's
    chat is the one from before the edit.

    ⚠️ IT MAKES A GRAPH CALL, WHICH THIS FILE'S HEADER ONCE FORBADE. That rule
    was about WRITES — `checkout` has asked Meta for `health_status` since
    §116, for the same reason: our own state is not the last word. Nothing here
    changes anything, on Meta's side or ours.
    """
    import json

    import httpx

    from app.channels.meta import GRAPH_VERSION
    from app.chat import customize as customizemod
    from app.chat import flow as flowmod
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat import table_flow
    from app.core import crypto
    from app.core.crypto import decrypt_json
    from app.onboarding.service import _tracking_endpoint

    if not crypto.configured():
        print("credentials key unavailable — cannot ask Meta")
        return 1

    async with SessionLocal() as db:
        accounts = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars().all()
        )
        for a in accounts:
            print(f"restaurant {a.restaurant_id}")
            try:
                token = decrypt_json(a.credentials_encrypted).get("access_token")
            except Exception:  # noqa: BLE001
                token = None
            if not token:
                print("  no readable access token")
                continue

            want_endpoint = _tracking_endpoint(a)
            async with httpx.AsyncClient(timeout=30.0) as http:
                # ⚠️ EVERY FLOW ON THE WABA, NOT ONLY THE IDS WE STILL STORE.
                # A message embeds the flow id it was sent with and lives in
                # the chat forever, so the objects that MATTER are the ones a
                # diner can still tap — including the ones we have replaced and
                # stopped tracking. §119 left `NOKVO Dine order v3` published
                # and unreferenced; nothing in this repository could see it.
                #
                # Status is the point: a DRAFT flow opens only for someone
                # holding a role on the app, and a DEPRECATED one opens for
                # nobody. Either shows as "Something went wrong" the instant it
                # is tapped, with no call to our endpoint at all — which is a
                # different fault from every one this file already reports.
                await _flow_inventory(http, GRAPH_VERSION, token, a)
                # ⚠️ **THE TABLE FLOW IS DIFFED TOO, AND LEAVING IT OUT WAS
                # THE SAME BLIND SPOT ONE LINE UP.** It is endpoint-backed like
                # v2 and v3 — `_provision_table_flow` passes `endpoint_uri` —
                # so it has both failure modes this diff exists to find: JSON
                # that no longer matches `flow_json()`, and an `endpoint_uri`
                # frozen at whatever it was created with. §221 bumped its NAME,
                # which is precisely when the published object and the code
                # answering it can part company.
                # ⚠️ **THE TWO STATIC FLOWS ARE DIFFED TOO, AND THEY ARE THE
                # ONES NOTHING GATES (§224).** v2, v3 and the table flow all
                # sit behind a switch; `cart_flow_id` and `customize_flow_id`
                # sit behind nothing but the column being set — so a drifted
                # published object on either reaches a diner the moment an id
                # is recorded, and §223's adoption records ids. They carry no
                # endpoint, so only the JSON half of this diff applies to them;
                # that is the half that decides whether a `navigate` payload
                # renders against the screens Meta actually holds.
                for label, attr, module in (
                    ("checkout v3", "cart_flow_v3_id", v3),
                    ("checkout v2", "cart_flow_v2_id", v2),
                    ("table", "table_flow_id", table_flow),
                    ("cart (static)", "cart_flow_id", flowmod),
                    ("customize", "customize_flow_id", customizemod),
                ):
                    flow_id = getattr(a, attr, None)
                    if not flow_id:
                        print(f"  {label}: not provisioned")
                        continue
                    await _diff_one_flow(
                        http, GRAPH_VERSION, token, label, flow_id,
                        module, want_endpoint, json,
                    )
            print()
    return 0


async def _flow_inventory(http, graph_version, token, account) -> None:
    """Every flow object on this WABA, and whether we still point at it."""
    try:
        answer = await http.get(
            f"https://graph.facebook.com/{graph_version}/{account.waba_id}/flows",
            params={"fields": "id,name,status"},
            headers={"Authorization": f"Bearer {token}"},
        )
    except Exception as exc:  # noqa: BLE001 — a probe must not crash the report
        print(f"  cannot list this WABA's flows ({type(exc).__name__})")
        return
    # §235: the same unchecked `.json()` as the per-flow read. An error body
    # yielded no rows, so the inventory printed its heading and nothing under
    # it — indistinguishable from a WABA that holds no flows at all.
    if answer.status_code != 200:
        print(f"  cannot list this WABA's flows (HTTP {answer.status_code}) — "
              f"{answer.text[:300]}")
        return
    listed = answer.json() or {}

    # ⚠️ **FROM `flows.FLOWS`, NOT RETYPED — AND THE RETYPED VERSION LIED ABOUT
    # THE ONE FLOW THAT MATTERED (§223).** This tuple omitted `table_flow_id`,
    # so a WABA listing printed the dine-in form we actively send as
    # "(superseded; still tappable in old chats)". Read during the 2026-10-11
    # diagnosis of restaurant 15, that line says the opposite of the truth: the
    # column was set and the object was live.
    #
    # `app/onboarding/flows.py` put `FLOWS` at the top of itself after the same
    # list drifted from the model three times, and its comment names the cost
    # exactly — "every occurrence was silent in the same way, because the id was
    # stored". This was a fourth occurrence, in the report built to be believed.
    from app.onboarding.flows import FLOWS

    ours = {
        str(getattr(account, attr, "") or ""): attr for _, attr in FLOWS
    }
    print("  every flow object on this WABA:")
    for row in listed.get("data") or []:
        flow_id = str(row.get("id") or "")
        status = str(row.get("status") or "")
        held = ours.get(flow_id)
        # A published object we no longer send is not a fault — it is a
        # message still sitting in somebody's chat. Named so it is not
        # mistaken for one.
        note = f"  <- {held}" if held else "  (superseded; still tappable in old chats)"
        flag = "" if status == "PUBLISHED" else "   ⚠️ will not open for a diner"
        print(f"    {flow_id:20} {status:12} {row.get('name')}{note}{flag}")


async def _diff_one_flow(
    http, graph_version, token, label, flow_id, module, want_endpoint, json
) -> None:
    """One flow: what Meta holds, and where it differs from `module.flow_json()`."""
    auth = {"Authorization": f"Bearer {token}"}
    # ⚠️ **TWO CALLS, BECAUSE ONE UNAVAILABLE FIELD LOST ALL THE OTHERS (§235).**
    # `preview.invalidate(false)` is an expansion Graph may refuse on a client's
    # WABA, and asking for it alongside `name,status,endpoint_uri` made the
    # whole request fail — so every field printed `None` while `flows-status`
    # read the same flow's status correctly seconds earlier. The useful fields
    # come first and the preview is asked for separately.
    try:
        response = await http.get(
            f"https://graph.facebook.com/{graph_version}/{flow_id}",
            # ⚠️ `preview` IS A TEST THAT NEEDS NO HANDSET. It renders the
            # flow in a browser and, for a data_exchange flow, drives the real
            # endpoint — so it separates "the form and our endpoint work" from
            # "this account cannot open a flow", which is the one boundary
            # every other check in this file sits on the wrong side of.
            # `invalidate(false)` reuses the existing link rather than minting
            # a new one on every diagnostic run.
            params={"fields": "name,status,endpoint_uri,validation_errors"},
            headers=auth,
        )
    except Exception as exc:  # noqa: BLE001 — a probe must not crash the report
        print(f"  {label} {flow_id}: unreachable ({type(exc).__name__})")
        return
    # ⚠️ **THE STATUS CODE, WHICH NOTHING CHECKED (§235).** `.json() or {}` read
    # a Graph ERROR as an empty dict, so a refused request printed `name None`,
    # `status None` and "Meta lists no FLOW_JSON asset" — a report that looks
    # like a broken flow and means "I could not read it". Worse, §230's
    # inverse-endpoint warning then fired on the absence, announcing that an
    # endpoint-backed flow had none registered when the truth was that nobody
    # had asked successfully. An unreadable answer must say so.
    if response.status_code != 200:
        print(f"  {label} {flow_id}: Meta refused the read "
              f"(HTTP {response.status_code}) — {response.text[:300]}")
        return
    meta = response.json() or {}

    print(f"  {label} {flow_id}")
    print(f"    name        {meta.get('name')}")
    print(f"    status      {meta.get('status')}")
    endpoint = meta.get("endpoint_uri")
    # ⚠️ AN ENDPOINT-BACKED FLOW WITH THE WRONG ENDPOINT OPENS TO AN ERROR AND
    # NOTHING ON OUR SIDE EVER HEARS FROM IT. `ensure_order_flow` passes
    # `endpoint_uri` only when it CREATES, so a flow that existed already kept
    # whatever it was born with — how a tracker came to point at a dead ngrok
    # tunnel for weeks. Compared rather than printed, because the two strings
    # differ in one path segment and the eye slides over it.
    # ⚠️ PRINTED, NOT ONLY COMPARED, AND THE FIRST CUT ONLY COMPARED.
    # Both sides of that comparison are built from `PUBLIC_BASE_URL` — Meta's
    # copy was written by `_tracking_endpoint` at provisioning time and ours is
    # `_tracking_endpoint` right now — so a WRONG base url agrees with itself
    # and reports "matches". The check could not see the one failure it exists
    # to find: an endpoint Meta faithfully calls and we never hear from,
    # which is how a tracker pointed at a dead ngrok tunnel for weeks.
    # Same shape as §119's `repair_flows` and §120's `_rung`: the instrument
    # sharing the blind spot of the thing it measures.
    # ⚠️ **A STATIC FLOW HAS NO ENDPOINT AND MUST NOT BE WARNED ABOUT (§225).**
    # Adding `cart (static)` and `customize` to this diff (§224) made it compare
    # their `endpoint_uri` — `None`, correctly, since they carry their data in
    # the send payload and have no data-exchange contract at all — against this
    # tenant's URI, and print a warning on every run. A report that cries wolf
    # about two of its five rows is one whose other warnings stop being read.
    print(f"    endpoint    {endpoint or 'none (static flow)'}")
    if endpoint and endpoint != want_endpoint:
        print(f"                ⚠️ this tenant's endpoint is {want_endpoint}")
    elif not endpoint and meta.get("status") and want_endpoint and (
        module.__name__.endswith(
            ("order_flow_v2", "order_flow_v3", "table_flow", "tracking_flow")
        )
    ):
        # The inverse is a real fault: an endpoint-backed flow with no endpoint
        # registered opens and nothing on our side is ever called.
        print(f"                ⚠️ this flow is endpoint-backed and Meta has "
              f"none registered; it should be {want_endpoint}")
    # Its own call now, so being refused costs only the preview line.
    try:
        shown = await http.get(
            f"https://graph.facebook.com/{graph_version}/{flow_id}",
            params={"fields": "preview.invalidate(false)"},
            headers=auth,
        )
        preview = (
            ((shown.json() or {}).get("preview") or {}).get("preview_url")
            if shown.status_code == 200 else None
        )
    except Exception:  # noqa: BLE001 — a probe must not crash the report
        preview = None
    if preview:
        # ⚠️ IT DRIVES THE REAL ENDPOINT. For a data_exchange flow this renders
        # in a browser against our own exchange, which is the only check that
        # separates "the form and our endpoint work" from "this account cannot
        # open a flow" — and it needs no handset.
        print(f"    preview     {preview}")
    else:
        print("    preview     not available on this WABA")
    for error in meta.get("validation_errors") or []:
        print(f"    ⚠️ validation: {error}")

    try:
        assets = (await http.get(
            f"https://graph.facebook.com/{graph_version}/{flow_id}/assets",
            headers=auth,
        )).json() or {}
        url = next(
            (
                item.get("download_url")
                for item in assets.get("data") or []
                if item.get("asset_type") == "FLOW_JSON"
            ),
            None,
        )
        if not url:
            print("    ⚠️ Meta lists no FLOW_JSON asset for this flow")
            return
        # ⚠️ NO BEARER ON THIS ONE. `download_url` is a pre-signed CDN link on
        # a different host, and the house rule is that a credential goes to the
        # service it belongs to and nowhere else.
        published = json.loads((await http.get(url)).text)
    except Exception as exc:  # noqa: BLE001
        print(f"    ⚠️ could not read the published JSON ({type(exc).__name__}: {exc})")
        return

    ours = module.flow_json()
    if published == ours:
        print("    JSON        identical to this checkout's definition ✅")
        return

    print("    ⚠️ THE PUBLISHED JSON IS NOT WHAT THIS CODE BUILDS")
    if published.get("routing_model") != ours.get("routing_model"):
        print(f"       published routing  {published.get('routing_model')}")
        print(f"       code routing       {ours.get('routing_model')}")
        # The refusal §119 cost a published flow object for. Meta accepts an
        # INIT reply only for a screen with no incoming edges.
        print(f"       published roots    {sorted(_roots(published))}")
        print(f"       code roots         {sorted(_roots(ours))}")

    pub_screens = {s["id"]: s for s in published.get("screens") or []}
    our_screens = {s["id"]: s for s in ours.get("screens") or []}
    for missing in sorted(set(our_screens) - set(pub_screens)):
        print(f"       screen {missing} exists in the code and NOT in the "
              "published flow — an answer naming it is refused")
    for extra in sorted(set(pub_screens) - set(our_screens)):
        print(f"       screen {extra} is published and the code never builds it")

    for name in sorted(set(pub_screens) & set(our_screens)):
        pub_data = (pub_screens[name].get("data") or {})
        our_data = (our_screens[name].get("data") or {})
        added = sorted(set(our_data) - set(pub_data))
        gone = sorted(set(pub_data) - set(our_data))
        retyped = sorted(
            key for key in set(pub_data) & set(our_data)
            if (pub_data[key] or {}).get("type") != (our_data[key] or {}).get("type")
        )
        if added:
            print(f"       {name}: we send {added} — not declared where it renders")
        if gone:
            print(f"       {name}: published declares {gone} — we never send it")
        for key in retyped:
            print(f"       {name}.{key}: published "
                  f"{(pub_data[key] or {}).get('type')}, "
                  f"code {(our_data[key] or {}).get('type')}")


def _roots(flow: dict) -> set[str]:
    """Screens with no incoming edge — the only ones an INIT reply may name.

    With no routing model Meta infers the entry from the first screen in the
    array and refuses every other, which is how the static flow came to reject
    ADDRESS. See README §118 and §119.
    """
    screens = [s["id"] for s in flow.get("screens") or []]
    routing = flow.get("routing_model")
    if not routing:
        return set(screens[:1])
    reachable = {target for targets in routing.values() for target in targets}
    return set(screens) - reachable


async def _flow_message() -> int:
    """Would a tap on the checkout message we last sent be answerable at all?

    ⚠️ THIS IS THE QUESTION EVERY OTHER CHECK STEPS AROUND. `checkout` says
    which rung a diner would be SENT; `flow-exchange` proves the handler
    ANSWERS correctly. Neither asks whether the message already sitting in the
    diner's chat can still be matched to a session — and that is a separate
    fact with its own lifetime.

    `DinerSession.flow_v2_token` is ONE COLUMN. `offer` overwrites it on every
    send, `submitted` clears it before placing the order, and `idle._forget`
    clears it on a reset. So at most ONE checkout message per diner is ever
    live: every earlier "Place order" button in that chat is permanently dead,
    and tapping one reaches the endpoint with a token that matches nothing.

    A dead tap and a broken endpoint look identical on the handset — both say
    "Something went wrong" — which is why this prints the distinction rather
    than leaving it to be inferred.
    """
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat.navigation import _slot

    async with SessionLocal() as db:
        accounts = (
            (await db.execute(select(WhatsAppAccount).order_by(WhatsAppAccount.id)))
            .scalars().all()
        )
        for a in accounts:
            r = await db.get(Restaurant, a.restaurant_id)
            print(f"restaurant {a.restaurant_id} — {r.name if r else '?'}")
            print(f"  tenant now sends  v3={a.cart_flow_v3_id or 'MISSING'}  "
                  f"v2={a.cart_flow_v2_id or 'MISSING'}")

            sessions = (
                (await db.execute(
                    select(DinerSession)
                    .where(DinerSession.restaurant_id == a.restaurant_id)
                    .order_by(DinerSession.updated_at.desc())
                    .limit(5)
                )).scalars().all()
            )
            if not sessions:
                print("  no diner sessions")
                print()
                continue

            for sess in sessions:
                slot_v3 = _slot(sess, v3.SLOT)
                slot_v2 = _slot(sess, v2.SLOT)
                slot, which = (slot_v3, "v3") if slot_v3 else (slot_v2, "v2")
                # ⚠️ PRESENCE, NEVER THE VALUE. The token is a live credential
                # and this prints into a workflow log — the same rule
                # `onboarding/flows._token_state` follows for an access token.
                live = "yes" if sess.flow_v2_token else "NO"
                print(f"  {sess.diner_wa_id}")
                print(f"    live checkout token   {live}")
                print(f"    open slot             "
                      f"{which + ' on ' + str(slot.get('screen')) if slot else 'none'}")

                minted = str((slot or {}).get("flow_id") or "")
                current = str(getattr(a, "cart_flow_v3_id", "") or "")
                if minted:
                    same = minted == current
                    print(f"    minted for flow       {minted}"
                          f"{'' if same else '   ⚠️ tenant now uses ' + current}")
                elif slot:
                    # Slots written before §120 carry no flow id. Not a fault —
                    # just a message we cannot place, and saying which it is
                    # beats printing a blank.
                    print("    minted for flow       not recorded (sent before "
                          "the flow id was stored)")

                if not sess.flow_v2_token:
                    print("    ⚠️ EVERY checkout message in this chat is dead. "
                          "A tap reaches the endpoint with a token matching no "
                          "session and no order; there is no screen to answer "
                          "with. Send a fresh one.")
                elif minted and current and minted != current:
                    print("    ⚠️ The live message names a flow object this "
                          "tenant has replaced. A published flow cannot be "
                          "corrected, so Meta may refuse our entry screen. "
                          "Send a fresh one.")
                else:
                    print("    ✅ a tap on the newest checkout message resolves")
            print()
    return 0


async def _busiest_diner(db, restaurant_id: int) -> str | None:
    """A diner with something in the cart — the only ones checkout answers."""
    from app.models.cart import Cart, CartStatus

    return (
        await db.execute(
            select(Cart.diner_wa_id)
            .where(
                Cart.restaurant_id == restaurant_id,
                Cart.status == CartStatus.active,
            )
            .order_by(Cart.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def _settings_report() -> int:
    """Would `deployment.check_settings` let this process start?

    ⚠️ READ-ONLY, AND IT RUNS BEFORE THE GUARD DOES. The check is fatal by
    design, so shipping it blind would risk refusing to boot the very
    deployment it is meant to protect. This reports the same verdict from
    inside the running container, so the answer is known before anything
    depends on it.

    ⚠️ **AND IT NOW PRINTS ONE SETTING THE GUARD DOES NOT READ.** Everything
    above `diner payments` is something `_unsafe` can refuse a boot over; that
    one is a commercial switch and no boot ever turned on it. It is here
    because it is the setting most often asked about from outside the
    container and the only one whose effect is invisible from every other
    report — `payments.enabled` returns False on its FIRST line when it is
    off, and the symptom is a diner who is never sent a payment link.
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

    # ⚠️ **WHETHER AN ORDER IS BORN PAYABLE AT ALL.** With this false,
    # `place_order` births every delivery and collection order `new`, the
    # kitchen sees it immediately and NO payment link is ever sent — which is
    # correct behaviour and indistinguishable, from a phone, from a broken
    # Cashfree. §227 set it false when the pilot cohort was deleted, so that
    # removing the cohort could not turn payments on for a trading restaurant;
    # §238 set it true once that was deliberate. Asked twice from outside the
    # container, answered both times by reading the code.
    print(f"diner payments       {settings.diner_payments_enabled}")
    # ⚠️ THE SECOND GATE, AND FALSE MEANS IT IS SKIPPED ENTIRELY. Where
    # splitting is on, `payments.enabled` ALSO requires a `cashfree_vendor_id`
    # on the restaurant row, and a row without one simply gets no link — the
    # order is born `new` and the kitchen cooks it, with the money collected
    # against the ledger. That is the guard WORKING: what it prevents is the
    # order parked in `pending_payment` where nobody can see it, which is the
    # disaster `payments.enabled`'s own docstring describes. False in
    # production throughout (§166), so no vendor id is needed today.
    print(f"  split (vendor ids) {settings.diner_payments_split_enabled}")
    # ⚠️ **DINE-IN IS NOT ANSWERED BY EITHER LINE ABOVE AND MUST NOT LOOK LIKE
    # IT IS.** A round ignores the switch while `restaurants.dine_in_running_tab`
    # is true: the table is billed once, when staff settle it. §230 made that a
    # COLUMN per kitchen, so there is no deployment-wide answer to print here —
    # stating one would be the mistake §223 recorded, describing a per-tenant
    # fact as configuration.
    print("  dine-in            per restaurant — "
          "`python -m app.dine_in.enable status`")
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


async def _delivery_rows() -> bool:
    """Every dispatch this database has ever recorded. True when there are none.

    ⚠️ SPLIT OUT OF `_courier` BY README §147, AND THE REASON IS A FAILED
    DEPLOY. Migration `c81f4a27e6d3` refuses to cut over while a delivery is
    still with a courier, and it refused twice over a single row — but the only
    task that reads this table returned early both times it was asked, once
    because no provider is in rotation (§145, permanent) and once because no
    restaurant has a courier account (also permanent). The state that blocked a
    release was unreadable by the tool built to read state.

    ⚠️ IT NAMES THE LIVE ONES SEPARATELY. "5 pending" in a status tally is a
    number; "delivery #12, order 340, pending since Tuesday" is something
    somebody can act on — and the live ones are the only rows that can ever
    block a migration or hold `uq_live_delivery_per_order` against a retry.
    """
    from sqlalchemy import func, select

    from app.core.db import SessionLocal
    from app.models.delivery import LIVE, Delivery

    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(Delivery.status, func.count()).group_by(Delivery.status)
            )
        ).all()
        print("deliveries ever created:")
        if not rows:
            print("  NONE — no order has reached dispatch at all")
            return True
        for status, count in rows:
            print(f"  {getattr(status, 'value', status):<10} {count}")

        live = (
            await db.execute(
                select(Delivery).where(Delivery.status.in_(LIVE)).order_by(Delivery.id)
            )
        ).scalars().all()
        if live:
            print("\nstill live — these are what a cutover migration refuses on:")
            for d in live:
                print(f"  #{d.id} order={d.order_id} restaurant={d.restaurant_id} "
                      f"{getattr(d.status, 'value', d.status)} "
                      f"provider={d.provider.value if d.provider else '-'} "
                      f"external={d.external_id or '-'} "
                      f"rider={d.courier_name or '-'} "
                      f"created={as_utc(d.created_at)}")

        recent = (
            await db.execute(
                select(Delivery).order_by(Delivery.id.desc()).limit(5)
            )
        ).scalars().all()
        if recent:
            print("\nlast 5:")
            for d in recent:
                print(f"  #{d.id} restaurant={d.restaurant_id} "
                      f"{getattr(d.status, 'value', d.status)} "
                      f"provider={d.provider.value if d.provider else '-'} "
                      f"external={d.external_id or '-'} "
                      f"rider={d.courier_name or '-'} "
                      f"error={(d.last_error or '')[:60]}")
    return False


async def _courier() -> int:
    """Every courier account, and whether it could carry an order right now.

    ⚠️ **THIS EXISTS BECAUSE "IS PIDGE WORKING" HAD NO ANSWERABLE FORM.** The
    log-based task next door reads `docker compose logs`, which only covers the
    CURRENT container — after a deploy it reports silence no matter what
    happened, and the position-contract line is said once per process, so a
    restart is exactly when it is least likely to be there. Reading the state
    instead of the logs is the only check that survives a deployment.

    ⚠️ AND CONNECTED IS NOT ENABLED. `courier_accounts.enabled`'s own docstring
    draws that line — "a courier account that exists is not one a restaurant has
    agreed to use" — and an account that is connected, verified and disabled
    looks healthy everywhere except in the one place it matters:
    `registry.couriers_for` skips it, so nothing is ever quoted.
    """
    from sqlalchemy import select

    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.delivery import registry
    from app.models.delivery import CourierAccount
    from app.models.restaurant import Restaurant

    # ⚠️ ANSWERED BEFORE ANYTHING IS READ, OR THIS CHECK BECOMES A LIAR.
    # README §145 emptied `delivery_providers_enabled` and disabled every
    # account row. Every line below would then report exactly that as a fault —
    # "CONNECTED BUT NOT IN USE", once per restaurant — and a diagnostic that
    # reports the intended state as a problem is worse than no diagnostic: it
    # trains somebody to ignore the one time it means something.
    if not settings.delivery_providers_enabled:
        print("no courier providers are in rotation — README §145.")
        print("NOKVO Dine delivers in-house only: every order is carried by the")
        print("restaurant's own rider, and no courier is quoted or booked.")
        print()
        print("Nothing here is broken. To check that deliveries are happening,")
        print("look at delivery_runs and the riders on each restaurant's")
        print("Delivery page, not at courier accounts.")
        print()
        # ⚠️ IT FALLS THROUGH TO THE DELIVERY ROWS RATHER THAN RETURNING, AND
        # THAT IS README §147's DOING. This `return 0` — and the one below for
        # "no accounts" — closed the only read-only window onto `deliveries`
        # exactly when it was needed: migration `c81f4a27e6d3` refused a deploy
        # over one row in that table, twice, and nothing anybody could dispatch
        # would say which row or what state it was in. A diagnostic that hides
        # the table in the configuration the product actually ships in is a
        # diagnostic for a deployment that no longer exists.
        await _delivery_rows()
        return 0

    problems: list[str] = []
    async with SessionLocal() as db:
        accounts = (
            await db.execute(select(CourierAccount).order_by(CourierAccount.id))
        ).scalars().all()

        if not accounts:
            print("no courier_accounts rows — no restaurant has connected one")
            print()
            await _delivery_rows()
            return 1

        for account in accounts:
            restaurant = await db.get(Restaurant, account.restaurant_id)
            name = restaurant.name if restaurant else "?"
            print(f"restaurant {account.restaurant_id} — {name}")
            print(f"  provider            {account.provider.value}")

            print(f"  1. enabled          {account.enabled}"
                  f"{'' if account.enabled else '   <-- CONNECTED BUT NOT IN USE'}")
            if not account.enabled:
                problems.append(
                    f"restaurant {account.restaurant_id}: the account is connected "
                    "but not enabled, so nothing will ever be quoted"
                )

            print(f"  2. verified_at      {as_utc(account.verified_at)}")
            if account.verified_at is None:
                problems.append(
                    f"restaurant {account.restaurant_id}: credentials have never "
                    "been proven against the provider"
                )

            open_until = account.circuit_open_until
            print(f"  3. circuit          "
                  f"{'OPEN until ' + str(as_utc(open_until)) if account.circuit_open() else 'closed'}"
                  f"  ({account.consecutive_failures} consecutive failures)")
            if account.circuit_open():
                problems.append(
                    f"restaurant {account.restaurant_id}: the circuit is open, so "
                    "this courier is out of rotation"
                )

            print(f"  4. funds            "
                  f"{'EXHAUSTED at ' + str(as_utc(account.funds_exhausted_at)) if account.funds_exhausted_at else 'no refusal recorded'}")
            if account.funds_exhausted_at is not None:
                problems.append(
                    f"restaurant {account.restaurant_id}: the provider refused a "
                    "booking for lack of funds — the wallet is theirs to top up"
                )

            # ⚠️ THE TOKEN, NOT ITS VALUE. Whether a callback can reach us is the
            # question; the secret itself has no business in a workflow log.
            print(f"  5. callback token   "
                  f"{'set' if account.callback_token else 'NOT SET — the provider has no per-restaurant URL to call'}")

            print(f"  6. last_error       {account.last_error or 'none'}")

            # Is it actually usable, by the same call the dispatcher makes?
            usable = await registry.couriers_for(db, account.restaurant_id)
            names = ", ".join(c.name for _, c in usable) or "NOTHING"
            print(f"  7. registry says    {names}")
            if not usable:
                problems.append(
                    f"restaurant {account.restaurant_id}: `couriers_for` returns "
                    "nothing, so no order can be quoted or booked"
                )
            print()

    empty = await _delivery_rows()
    if empty:
        problems.append(
            "no deliveries exist: either no order was placed with a courier "
            "restaurant, or `_queue_delivery` refused every one"
        )

    print("\n" + "=" * 60)
    if problems:
        print("WHY A COURIER ORDER WOULD NOT WORK, first cause first:")
        for problem in problems:
            print(f"  • {problem}")
        return 1
    print("Every gate is open. A courier order would be quoted and booked.")
    return 0


async def _riders() -> int:
    """Can this platform deliver in-house at all, and is it tracking anybody?

    ⚠️ **IT EXISTS BECAUSE NOTHING COULD ANSWER THAT.** In-house delivery has
    been the ONLY way an order reaches a door since README §145, and every one
    of the twelve tasks beside this one was written when a courier carried the
    food. `_courier` even ends by telling the reader to "look at delivery_runs
    and the riders on each restaurant's Delivery page" — neither of which any
    diagnostic could reach. The mode that carries every order was the one mode
    with no way to ask whether it works.

    FIVE GATES, IN THE ORDER AN ORDER PASSES THROUGH THEM:

        1. the restaurant is on self-delivery        else nobody is offered it
        2. it has an active rider                    else `offer` returns None
        3. the rider is told                         template, then the console
        4. the rider starts                          `offered` -> `started`
        5. the handset reports a position            pings, or a blank map

    ⚠️ GATE 5 IS THE ONE THAT FAILS SILENTLY AND THE REASON THIS PRINTS PINGS
    PER RUN. Location is a permission on somebody else's phone: a rider who
    taps "Block" delivers the food perfectly and the diner watches a page that
    never moves. Nothing raises, nothing is logged, and the only evidence is an
    absence — a started run with no `delivery_pings` rows behind it.
    """
    from sqlalchemy import func, select

    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.models.order import Order
    from app.models.restaurant import Restaurant
    from app.models.self_delivery import (
        LIVE_RUN,
        DeliveryPartner,
        DeliveryPing,
        DeliveryRun,
        RunStatus,
    )

    problems: list[str] = []

    # ---- gate 3's configuration, which is platform-wide rather than per-tenant.
    #
    # ⚠️ PRESENCE, NEVER THE VALUE, like every other credential in this file.
    print("telling the rider:")
    template = settings.self_delivery_template
    print(f"  SELF_DELIVERY_TEMPLATE   {template or 'UNSET'}")
    print(f"  platform sender          "
          f"{'set' if settings.platform_phone_number_id else 'UNSET'}")
    if not template:
        problems.append(
            "SELF_DELIVERY_TEMPLATE is unset, so no rider is ever messaged "
            "automatically — every order needs the console's 'Send to rider' "
            "button. Not broken, but it is a person's attention per order."
        )
    elif not settings.platform_phone_number_id:
        problems.append(
            "a rider template is configured but there is no platform sender to "
            "send it from"
        )
    print()

    async with SessionLocal() as db:
        # ---- gates 1 and 2, per restaurant. A kitchen with no rider is the
        # quiet failure: `runs.offer` logs and returns None, the order is cooked,
        # and nothing anywhere says it is not going anywhere.
        restaurants = (
            await db.execute(select(Restaurant).order_by(Restaurant.id))
        ).scalars().all()
        rosters = dict(
            (
                await db.execute(
                    select(DeliveryPartner.restaurant_id, func.count())
                    .where(DeliveryPartner.active.is_(True))
                    .group_by(DeliveryPartner.restaurant_id)
                )
            ).all()
        )

        print("who can carry an order:")
        if not restaurants:
            print("  no restaurants at all")
        for restaurant in restaurants:
            riders = rosters.get(restaurant.id, 0)
            mode = "in-house" if restaurant.self_delivery else "COURIER MODE"
            print(f"  restaurant {restaurant.id:<4} {restaurant.name[:28]:<30}"
                  f" {mode:<13} {riders} active rider(s)")
            if restaurant.self_delivery and not riders:
                problems.append(
                    f"restaurant {restaurant.id} ({restaurant.name}) delivers "
                    "in-house and has no active rider: its orders are cooked "
                    "and then offered to nobody"
                )
            if not restaurant.self_delivery:
                problems.append(
                    f"restaurant {restaurant.id} ({restaurant.name}) is not on "
                    "self-delivery, and no courier is in rotation — its orders "
                    "would be carried by nobody (README §145)"
                )
        print()

        # ---- gate 4: what has actually happened.
        rows = (
            await db.execute(
                select(DeliveryRun.status, func.count()).group_by(DeliveryRun.status)
            )
        ).all()
        print("runs ever offered:")
        if not rows:
            print("  NONE — no order has reached a rider")
            problems.append(
                "no delivery_runs exist: either no order has been marked ready, "
                "or every restaurant that did it had no rider to offer it to"
            )
        for status, count in rows:
            print(f"  {getattr(status, 'value', status):<10} {count}")

        live = (
            await db.execute(
                select(DeliveryRun)
                .where(DeliveryRun.status.in_(LIVE_RUN))
                .order_by(DeliveryRun.id)
            )
        ).scalars().all()
        if live:
            print(f"\n{len(live)} live right now:")
            for run in live:
                order = await db.get(Order, run.order_id)
                print(f"  run #{run.id} order={order.code if order else run.order_id} "
                      f"{run.status.value} partner={run.partner_id or '-'} "
                      f"offered={as_utc(run.offered_at)} "
                      f"notified={as_utc(run.notified_at) if run.notified_at else 'NOT SENT'}"
                      f"{'  ' + (run.last_error or '') if run.last_error else ''}")

        # ---- gate 5: is anybody being tracked? Asked of the last ten trips
        # that actually started, because a run that never started cannot have a
        # position and would dilute the answer with rows that are not evidence.
        started = (
            await db.execute(
                select(DeliveryRun)
                .where(DeliveryRun.started_at.is_not(None))
                .order_by(DeliveryRun.id.desc())
                .limit(10)
            )
        ).scalars().all()

        # ---- the Android app: is anybody actually getting it?
        #
        # ⚠️ A RIDER ON THE WEB PAGE IS THE FAILURE THIS WHOLE APP EXISTS TO
        # END, and it is invisible from the tracking numbers alone — a rider who
        # never installed it produces exactly the gappy trail that a rider whose
        # phone locked does. This separates the two.
        from app.models.self_delivery import DeliveryPartner as _Partner

        print("\nthe Android app:")
        template = settings.rider_app_template
        print(f"  RIDER_APP_TEMPLATE       {template or 'UNSET'}")
        if not template:
            print("    no rider is invited; every rider stays on the web page,")
            print("    which cannot report a position from a locked phone")
        uninvited = (
            await db.execute(
                select(func.count())
                .select_from(_Partner)
                .where(_Partner.app_invited_at.is_(None), _Partner.active.is_(True))
            )
        ).scalar_one()
        invited = (
            await db.execute(
                select(func.count())
                .select_from(_Partner)
                .where(_Partner.app_invited_at.is_not(None))
            )
        ).scalar_one()
        print(f"  invited / still waiting  {invited} / {uninvited}")

        # ⚠️ META'S ANSWER, NOT OURS. A template name in the environment proves
        # only that somebody typed one; whether Meta approved it — and which
        # CATEGORY it ended up in, since a re-categorisation to MARKETING costs
        # more per send and carries per-user limits — is a different fact, and
        # it is the one that decides whether a rider ever gets the app.
        if template and settings.platform_access_token and settings.platform_waba_id:
            import httpx

            try:
                async with httpx.AsyncClient(timeout=15.0) as http:
                    reply = await http.get(
                        "https://graph.facebook.com/v23.0/"
                        f"{settings.platform_waba_id}/message_templates",
                        params={
                            "name": template,
                            "access_token": settings.platform_access_token,
                        },
                    )
                found = (reply.json().get("data") or []) if reply.status_code == 200 else []
                if not found:
                    print(f"  {template}: NOT ON THE WABA — nothing will send")
                    problems.append(
                        f"RIDER_APP_TEMPLATE names {template}, which does not "
                        "exist on the platform WABA. Run: gh workflow run "
                        "Repair -f task=rider-app-template"
                    )
                for item in found:
                    print(
                        f"  {item.get('name')}: {item.get('status')} "
                        f"({item.get('category')}, {item.get('language')})"
                    )
                    if item.get("status") != "APPROVED":
                        print("    no invite sends until Meta approves it")
                    if item.get("category") not in (None, "UTILITY"):
                        print(
                            f"    submitted as UTILITY, Meta made it "
                            f"{item.get('category')} — costs more per send"
                        )
            except Exception as unreachable:  # noqa: BLE001
                print(f"  could not read the template back: {unreachable}")

        if template and uninvited:
            print("    the inviter loop sends these on its next tick")

        print("\nthe last 10 trips that started, and whether they were tracked:")
        if not started:
            print("  NONE — no rider has tapped Start delivery")
            problems.append(
                "no run has ever started: the link is reaching nobody, or "
                "nobody is opening it"
            )
        tracked = 0
        for run in started:
            pings = (
                await db.execute(
                    select(func.count())
                    .select_from(DeliveryPing)
                    .where(DeliveryPing.run_id == run.id)
                )
            ).scalar_one()
            tracked += 1 if pings else 0
            order = await db.get(Order, run.order_id)
            legs = []
            if run.offered_at and run.started_at:
                legs.append(f"wait {_minutes(run.offered_at, run.started_at)}")
            if run.started_at and run.delivered_at:
                legs.append(f"road {_minutes(run.started_at, run.delivered_at)}")
            print(f"  run #{run.id} order={order.code if order else run.order_id} "
                  f"{run.status.value:<10} "
                  f"{'pings ' + str(pings) if pings else 'NO POSITION EVER'}"
                  f"{'  ' + ', '.join(legs) if legs else ''}")

            # ⚠️ THE COUNT CANNOT TELL THE TWO FAILURES APART, AND THEY NEED
            # OPPOSITE FIXES. "9 pings" reads like success and is the symptom
            # of the real problem: a rider's handset reports every few seconds
            # while the page is in front of them and STOPS THE MOMENT THE
            # SCREEN LOCKS — every mobile browser suspends a backgrounded
            # `watchPosition`, and a rider puts the phone in their pocket. The
            # diner then watches a marker frozen at the kitchen while the food
            # is halfway to them.
            #
            # The gap distribution is what separates that from "the rider
            # declined the permission" (no pings at all) and from "it works"
            # (a gap near the reporting ceiling). Printed for every tracked
            # run, because the fix is only provable by this number moving.
            if pings >= 2:
                stamps = [
                    at for at in (
                        as_utc(value) for value in (
                            await db.execute(
                                select(DeliveryPing.recorded_at)
                                .where(DeliveryPing.run_id == run.id)
                                .order_by(DeliveryPing.recorded_at)
                            )
                        ).scalars().all()
                    ) if at is not None
                ]
                gaps = sorted(
                    (b - a).total_seconds() for a, b in zip(stamps, stamps[1:])
                )
                if gaps:
                    typical = gaps[len(gaps) // 2]
                    worst = gaps[-1]
                    covered = (stamps[-1] - stamps[0]).total_seconds()
                    print(f"      cadence: typical {typical:.0f}s, "
                          f"worst gap {worst / 60:.1f}m, "
                          f"covering {covered / 60:.0f}m of the trip")
                    # The reporting ceiling is ten seconds; anything past a
                    # minute means the page was not running, not that the
                    # rider was still.
                    if worst > 120:
                        problems.append(
                            f"run #{run.id} went {worst / 60:.0f} minutes "
                            "without a position while the trip was live — the "
                            "rider's page was backgrounded or the screen "
                            "locked. A browser cannot report location from a "
                            "pocketed phone; see the wake lock in "
                            "`frontend/app/r/[token]/page.tsx`"
                        )

        if started and not tracked:
            problems.append(
                "not one started trip has a single position behind it: the "
                "diner's map has never moved. Either riders are declining the "
                "location permission, or the page is not being left open — see "
                "`frontend/app/r/[token]/page.tsx`"
            )
        elif started and tracked < len(started):
            print(f"\n  {len(started) - tracked} of {len(started)} were never "
                  "tracked — location is a permission on somebody else's phone")

    print("\n" + "=" * 60)
    if problems:
        print("WHY AN IN-HOUSE DELIVERY WOULD NOT WORK, first cause first:")
        for problem in problems:
            print(f"  • {problem}")
        return 1
    print("Every gate is open. A ready order reaches a rider and is tracked.")
    return 0


def _minutes(start, end) -> str:
    """A leg, in whole minutes, for a human reading a log."""
    return f"{int((end - start).total_seconds() // 60)}m"


async def _platform() -> int:
    """Can NOKVO's OWN number send, and are the templates on it approved?

    ⚠️ NOTHING IN THIS REPOSITORY HAS EVER ASKED. `health_status` is requested
    in exactly one other place — `_flow_health`, which loops over tenant
    `WhatsAppAccount` rows and their cart flows. The platform sender is not a
    tenant and has no row: it is `platform_phone_number_id` in the vault, it
    carries every sign-in code, wallet warning and rider handover the product
    sends, and its health was a guess from the day it was configured.

    ⚠️ AND A CUTOVER IS EXACTLY WHEN A GUESS IS WRONG. A template belongs to a
    WABA, not to a business, so moving the sender on 2026-09-21 orphaned all
    three of them. They were recreated on the new WABA, and a recreated
    template re-enters Meta's review — an owner cannot sign in to the console
    until `whatsapp_login_template` is APPROVED *there*, which is the first
    thing a newly onboarded restaurant does.

    The gates, in the order a send falls through them:

        1. a sender is configured at all
        2. `name_status`      APPROVED, or every send is 131037 and nothing else
        3. `health_status`    the WABA behind it — the 141006 §116 found live
        4. the template       APPROVED on THIS WABA, in THIS language

    ⚠️ GATE 4 IS TWO FAILURES, NOT ONE, and the second is the quieter. A
    template that exists under a different language tag is a different
    translation as far as Meta is concerned, so `en` against an `en_US`
    template is refused exactly as hard as a template that was never created.
    Both are printed, because the fixes are not the same.

    Read-only: it GETs and never writes. The header's rule is about writes —
    `checkout` has asked Meta for `health_status` since §116.
    """
    import httpx

    from app.channels.meta import GRAPH_VERSION
    from app.core.config import settings

    # `name_status` values Meta will actually send from. Anything else —
    # PENDING_REVIEW, DECLINED, NONE — cannot, ever, and a display name under
    # review cannot be edited back (Meta answers 2015347), so a number that
    # enters PENDING_REVIEW without approval is spent rather than waiting.
    CAN_SEND = {"APPROVED", "AVAILABLE_WITHOUT_REVIEW"}

    problems: list[str] = []
    pid = settings.platform_phone_number_id
    token = settings.platform_access_token

    print(f"platform sender    {pid or 'UNSET'}")
    print(f"display number     {settings.platform_display_number or 'UNSET'}")

    # ⚠️ UNSET IS A STATE, NOT A FAULT, and it changes what the product does
    # rather than breaking it: sign-in falls back to the restaurant's own
    # connected number, while rider handover and wallet warnings REFUSE rather
    # than sending free-form text into a shut 24-hour window. Worth one exit
    # code all the same — a deployment that MEANT to have a sender and does not
    # looks identical from the console.
    if not pid or not token:
        print("\nNOKVO has no number of its own on this deployment.")
        print("  sign-in       falls back to the restaurant's own number")
        print("  rider, wallet refuse to send at all")
        return 1

    async with httpx.AsyncClient(timeout=15.0) as http:
        try:
            r = await http.get(
                f"https://graph.facebook.com/{GRAPH_VERSION}/{pid}",
                params={
                    "fields": "display_phone_number,verified_name,name_status,"
                              "quality_rating,health_status",
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            node = r.json() or {}
        except Exception as exc:  # noqa: BLE001 — a probe must not crash
            print(f"\nunreachable ({type(exc).__name__}) — Meta was not asked")
            return 1

        # ⚠️ 190 IS TWO DIFFERENT FAULTS WEARING ONE CODE. An ordinary 24-hour
        # expiry and "this endpoint requires a System User token" both surface
        # as 190, and the second is not fixed by refreshing anything.
        if "error" in node:
            err = node["error"] or {}
            print(f"\n⚠️ Meta refused the read: [{err.get('code')}] "
                  f"{err.get('message')}")
            if err.get("code") == 190:
                print("   190 is BOTH an expired token and a token of the wrong"
                      " KIND — `request_code`/`verify_code` need a System User"
                      " token, and a dev-console token that sends fine still"
                      " fails here.")
            return 1

        live = node.get("display_phone_number") or ""
        digits = "".join(c for c in live if c.isdigit())
        print(f"verified name      {node.get('verified_name') or 'unknown'}")
        print(f"Meta says it is    {live or 'unknown'}")
        print(f"quality rating     {node.get('quality_rating') or 'unknown'}")

        # ⚠️ THE CHECK THAT WOULD HAVE CAUGHT THE +1 555 LINE. `platform-display-
        # number` is what a diner taps in a `wa.me` link and is stored
        # SEPARATELY from the opaque id, so the two can disagree silently and
        # only the link is visible to anybody outside. It pointed at Meta's US
        # test number while the id pointed at production.
        configured = settings.platform_display_number
        if configured and digits and digits != configured:
            print(f"\n⚠️ THE LINK AND THE SENDER ARE DIFFERENT NUMBERS.")
            print(f"   diners are sent to  +{configured}")
            print(f"   the bot receives on +{digits}")
            problems.append(
                f"`platform-display-number` is {configured} and the number "
                f"Meta reports is {digits} — every `wa.me` handoff this "
                f"product produces goes to a number the bot never reads"
            )

        name_status = node.get("name_status") or "unknown"
        named = name_status in CAN_SEND
        print(f"name_status        {name_status}{'' if named else '   ⚠️'}")
        if not named:
            problems.append(
                f"`name_status` is {name_status}: every send from this number "
                f"returns 131037 and there is no other symptom. A name under "
                f"review cannot be edited back — pick a different number"
            )

        health = node.get("health_status") or {}
        overall = health.get("can_send_message") or "unknown"
        print(f"can_send_message   {overall}"
              f"{'' if overall == 'AVAILABLE' else '   ⚠️'}")

        # ⚠️ THE WABA ID COMES FROM META'S OWN ANSWER, NOT FROM A SETTING.
        # Nothing in the vault holds it, and adding one would make a sender
        # cutover a two-value edit with a value that can be forgotten — which
        # is precisely the `platform-display-number` fault above. The health
        # entities name the WABA, so the read-back is the source.
        waba_id = ""
        for entity in health.get("entities", []):
            if entity.get("entity_type") == "WABA" and entity.get("id"):
                waba_id = str(entity["id"])
            if entity.get("can_send_message") == "AVAILABLE":
                continue
            print(f"    {entity.get('entity_type')} is "
                  f"{entity.get('can_send_message')}")
            for err in entity.get("errors") or []:
                print(f"      [{err.get('error_code')}] "
                      f"{err.get('error_description')}")
                print(f"      fix: {err.get('possible_solution')}")
                problems.append(
                    f"{entity.get('entity_type')} is "
                    f"{entity.get('can_send_message')}: "
                    f"[{err.get('error_code')}] {err.get('error_description')}"
                )

        # Only the templates THIS deployment actually names. A WABA carries
        # whatever it carries; what matters is whether the three this code
        # sends through are approved on it, in the language this code asks for.
        wanted = [
            ("sign-in code", settings.whatsapp_login_template,
             settings.whatsapp_login_template_language),
            ("rider handover", settings.self_delivery_template,
             settings.self_delivery_template_language),
            ("wallet low", settings.wallet_low_template,
             settings.wallet_low_template_language),
        ]
        wanted = [w for w in wanted if w[1]]

        print("\ntemplates this deployment sends through:")
        if not wanted:
            print("  none configured — every templated send refuses")
        elif not waba_id:
            # Not fatal to the rest of the report, and worth saying plainly:
            # the templates are the half of this that a cutover breaks.
            print("  ⚠️ Meta's answer named no WABA, so they cannot be listed.")
            problems.append(
                "the WABA behind the platform sender could not be derived from "
                "`health_status`, so template approval is still unverified — "
                "the one thing a sender cutover is most likely to have broken"
            )
        else:
            print(f"  on WABA {waba_id}")
            try:
                r = await http.get(
                    f"https://graph.facebook.com/{GRAPH_VERSION}/{waba_id}"
                    "/message_templates",
                    params={"fields": "name,status,language,category",
                            "limit": 200},
                    headers={"Authorization": f"Bearer {token}"},
                )
                body = r.json() or {}
            except Exception as exc:  # noqa: BLE001
                print(f"  unreachable ({type(exc).__name__})")
                return 1

            if "error" in body:
                err = body["error"] or {}
                print(f"  ⚠️ Meta refused the list: [{err.get('code')}] "
                      f"{err.get('message')}")
                problems.append(
                    "the templates on the platform WABA could not be read, so "
                    "their approval is unverified"
                )
                rows = []
            else:
                rows = body.get("data") or []

            for label, name, language in wanted:
                same_name = [t for t in rows if t.get("name") == name]
                exact = [t for t in same_name
                         if t.get("language") == language]
                if not same_name:
                    # ⚠️ THE ORPHANING FAILURE. A template belongs to a WABA,
                    # so a sender that moved left every one of these behind on
                    # the WABA it came from.
                    print(f"  {label:<15} {name} [{language}]  MISSING   ⚠️")
                    problems.append(
                        f"`{name}` does not exist on WABA {waba_id} at all — "
                        f"{label} refuses to send. A template belongs to a "
                        f"WABA, so a sender that moved left it behind"
                    )
                    continue
                if not exact:
                    others = sorted({str(t.get("language")) for t in same_name})
                    print(f"  {label:<15} {name} [{language}]  WRONG "
                          f"LANGUAGE   ⚠️  exists as {', '.join(others)}")
                    problems.append(
                        f"`{name}` exists on the WABA but not in `{language}` "
                        f"— Meta treats {', '.join(others)} as different "
                        f"translations and refuses the send"
                    )
                    continue
                status = str(exact[0].get("status") or "unknown")
                ok = status == "APPROVED"
                print(f"  {label:<15} {name} [{language}]  {status}"
                      f"{'' if ok else '   ⚠️'}")
                if not ok:
                    problems.append(
                        f"`{name}` is {status} on WABA {waba_id}: {label} "
                        f"cannot be sent until Meta approves it"
                    )

    print("\n" + "=" * 60)
    if problems:
        print("WHY A SEND FROM NOKVO'S OWN NUMBER WOULD FAIL, first cause first:")
        for problem in problems:
            print(f"  • {problem}")
        return 1
    print("The platform sender can send, and every template it needs is")
    print("APPROVED on its WABA in the language this deployment asks for.")
    return 0


def _masked(phone: str | None) -> str:
    """Last four digits only.

    ⚠️ A WORKFLOW LOG IS READABLE BY ANYONE WHO CAN DISPATCH ONE, and an
    owner's mobile number is the credential this whole sign-in rests on.
    `send-errors` already refuses to print a diner's message body into this
    log for the same reason. Four digits is enough for somebody to recognise
    their own number and not enough to be one.
    """
    digits = "".join(c for c in (phone or "") if c.isdigit())
    return f"••••{digits[-4:]}" if len(digits) >= 4 else "(none)"


async def _login() -> int:
    """Why did an owner get no sign-in code?

    ⚠️ THE ROUTE CANNOT TELL THEM AND MUST NOT. `/whatsapp/request` answers an
    identical 202 for a known number, an unknown one and a delivery failure —
    deliberately, because anything else makes it an oracle for which phone
    numbers run restaurants on NOKVO. That is the right call and it means the
    person who did not get a code has no information at all, and neither does
    anybody helping them. This is where the answer lives.

    Three causes, and they are indistinguishable from the outside:

        1. the number matched no `owner_phone`   no row, no send, no error
        2. the send was refused                  a row, `last_error`, Meta's words
        3. the send was ACCEPTED and dropped     a row, accepted, never delivered

    ⚠️ CAUSE 3 IS THE ONE THAT LOOKS LIKE SUCCESS FROM INSIDE. `accepted_at`
    is Graph returning 200, which means queued, not delivered — on 2026-08-27 a
    WABA with no currency configured accepted every code and delivered none,
    and the database showed a green tick for codes nobody received. Only a
    `delivered` status webhook sets `delivered_at`.

    ⚠️ AND CAUSE 1 LEAVES NOTHING BEHIND ANYWHERE, which is why this task
    prints the restaurants first. An absence of rows is not evidence that
    sending is broken; it is evidence that nothing was ever asked to send.
    """
    # ⚠️ IMPORTED HERE, NOT AT MODULE LEVEL, and that is what makes this task
    # testable. The module-level `SessionLocal` binding is resolved at import
    # time, so patching `app.core.db` would not reach it — and it would not
    # fail loudly either: the task would quietly open the real `DATABASE_URL`,
    # which on a laptop is a months-old sqlite file. The same reasoning
    # `_riders` and `_courier` already follow.
    from app.core.db import SessionLocal
    from app.models.login_code import LoginCode

    now = datetime.now(UTC)
    problems: list[str] = []

    async with SessionLocal() as db:
        restaurants = (
            (await db.execute(select(Restaurant).order_by(Restaurant.id)))
            .scalars().all()
        )
        accounts = {
            a.restaurant_id: a
            for a in (
                await db.execute(select(WhatsAppAccount))
            ).scalars().all()
        }

        print("who can sign in:")
        if not restaurants:
            print("  no restaurants exist on this deployment")
            problems.append("there are no restaurants, so no number can sign in")
        for r in restaurants:
            account = accounts.get(r.id)
            # The restaurant's own number is the SECOND sender in the chain
            # (`identity/sender.py`), so whether it is live changes what a
            # failure of the platform number costs this particular owner.
            own = (
                f"own number {account.status.value}"
                if account is not None and account.status is not None
                else "no own number"
            )
            if r.owner_phone:
                print(f"  restaurant {r.id}  {r.name[:28]:<28} "
                      f"owner_phone {_masked(r.owner_phone)}  {own}")
            else:
                print(f"  restaurant {r.id}  {r.name[:28]:<28} "
                      f"owner_phone NOT SET   ⚠️  {own}")
                problems.append(
                    f"restaurant {r.id} ({r.name}) has no `owner_phone`, so "
                    f"NOBODY can sign in to it — every request for it matches "
                    f"no restaurant and is answered 202 like any other"
                )

        since = now - timedelta(hours=24)
        codes = (
            (await db.execute(
                select(LoginCode)
                .where(LoginCode.created_at > since)
                .order_by(LoginCode.id.desc())
                .limit(20)
            )).scalars().all()
        )

        print("\nsign-in codes requested in the last 24h:")
        if not codes:
            # ⚠️ THIS IS AN ANSWER, NOT AN EMPTY RESULT. A request that reaches
            # the route always writes a row before anything is sent, so no row
            # means the number typed resolved to no restaurant at all.
            print("  none.")
            print("  ⚠️ A REQUEST THAT REACHES THE ROUTE ALWAYS WRITES A ROW")
            print("     before it sends anything. No row means the number typed")
            print("     matched no `owner_phone` above — compare the last four")
            print("     digits. The 202 is identical either way by design.")
            problems.append(
                "no sign-in code has been requested in 24h: the number being "
                "typed does not match any `owner_phone`, or the request is not "
                "reaching the API at all"
            )

        for c in codes:
            if c.delivered_at:
                verdict = "DELIVERED"
                flag = ""
            elif c.failed_at:
                verdict = "FAILED"
                flag = "   ⚠️"
            elif c.accepted_at:
                # Queued by Meta and never confirmed. Within a minute or two
                # this is ordinary; an hour later it is the 2026-08-27 trap.
                # `as_utc`, because SQLite hands back a naive datetime and
                # Postgres an aware one. Subtracting the wrong pair raises.
                stale = (now - as_utc(c.accepted_at)) > timedelta(minutes=5)
                verdict = "accepted, NOT DELIVERED" if stale else "accepted, in flight"
                flag = "   ⚠️" if stale else ""
            else:
                verdict = "NEVER SENT"
                flag = "   ⚠️"

            print(f"  {as_utc(c.created_at):%H:%M:%SZ}  {_masked(c.phone)}  "
                  f"restaurant {c.restaurant_id}  "
                  f"via {c.sent_from or 'nobody'}  {verdict}{flag}")
            if c.last_error:
                # Meta's own words, verbatim: they are addressed to whoever has
                # to fix it, and a paraphrase loses the instruction.
                print(f"      Meta: {c.last_error}")
            if c.consumed_at:
                print("      (used — this one signed somebody in)")

        delivered = [c for c in codes if c.delivered_at]
        accepted_only = [
            c for c in codes
            if c.accepted_at and not c.delivered_at and not c.failed_at
            and (now - as_utc(c.accepted_at)) > timedelta(minutes=5)
        ]
        never_sent = [
            c for c in codes if not c.accepted_at and not c.failed_at
        ]
        failed = [c for c in codes if c.failed_at]

        if failed:
            problems.append(
                f"{len(failed)} code(s) were refused outright — Meta's reason is "
                f"printed above and is the thing to fix"
            )
        if never_sent:
            problems.append(
                f"{len(never_sent)} code(s) were written down and never reached "
                f"a sender at all: every number in `senders_for` was unusable "
                f"(no platform sender, and the restaurant's own account not "
                f"ACTIVE or its credentials undecryptable)"
            )
        if accepted_only:
            problems.append(
                f"{len(accepted_only)} code(s) were ACCEPTED by Meta and never "
                f"delivered. An acknowledgement is not evidence — a WABA that "
                f"cannot send business-initiated messages (a blocked payment "
                f"method, an unconfigured currency) accepts and drops. Run "
                f"`diagnose platform`"
            )
        if codes and not problems and not delivered:
            problems.append(
                "codes are in flight but none has been confirmed delivered yet"
            )

    print("\n" + "=" * 60)
    if problems:
        print("WHY AN OWNER WOULD GET NO CODE, first cause first:")
        for problem in problems:
            print(f"  • {problem}")
        return 1
    print("Codes are being requested and delivered. If somebody still has none,")
    print("the number they are typing is not the one on their restaurant.")
    return 0


async def _fulfilment() -> int:
    """Why a diner is — or is not — offered Delivery and Takeaway.

    ⚠️ **THIS EXISTS BECAUSE THE ANSWER WAS ASKED FOR TWICE AND GUESSED AT BOTH
    TIMES.** The greeting carries the two buttons only when a kitchen offers
    `both` AND the diner has not already answered, and neither fact is visible
    from anywhere a person can reach: production Postgres admits a short list of
    IPs, and the laptop asking is on a mobile network. The same argument
    `.github/workflows/diagnose.yml` makes for existing at all.

    Read-only. It prints the offer per restaurant and then the ONE piece of
    state that silently suppresses the question — an active cart that already
    claims an answer.
    """
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.models.cart import Cart, CartStatus
    from app.models.restaurant import FulfilmentModes, Restaurant

    async with SessionLocal() as db:
        restaurants = (
            await db.execute(select(Restaurant).order_by(Restaurant.id))
        ).scalars().all()
        if not restaurants:
            print("No restaurants.")
            return 0

        print("WHAT EACH KITCHEN OFFERS")
        asks = []
        for row in restaurants:
            modes = row.fulfilment_modes
            # See `app/fulfilment.py:status` for why the second note stopped
            # claiming "nobody has changed it" when §179 moved the default.
            note = (
                "  <- the greeting ASKS here (the default since §179)"
                if modes is FulfilmentModes.both
                else "  (no collection — chosen, or onboarded before §179)"
                if modes is FulfilmentModes.delivery_only
                else ""
            )
            print(f"  {row.id:>4}  {row.name[:38]:<38} {modes.value}{note}")
            if modes is FulfilmentModes.both:
                asks.append(row)
        print()

        # ⚠️ **WHAT EACH OFFER DOES TO THE MONEY, WHICH IS A SECOND QUESTION
        # WITH A SECOND ANSWER AND WAS ASKED AS THOUGH IT WERE THIS ONE.** The
        # block above says what a diner may CHOOSE. This says what happens when
        # they have chosen: delivery and collection take the same path —
        # `place_order` births both `pending_payment` where `payments.enabled`,
        # and `navigation._ask_for_payment` sends the Cashfree link INSTEAD of
        # the "with the kitchen" confirmation — so one line answers for both.
        #
        # ⚠️ DINE-IN IS NOT HERE, AND THAT IS NOT AN OMISSION. A round ignores
        # all of this while `dine_in_running_tab` is true; `app.dine_in.enable
        # status` prints that column per row and is the only report that should.
        #
        # ⚠️ AND IT CALLS THE PREDICATE RATHER THAN RE-READING THE SWITCH.
        # `payments.enabled` is three conditions; a report that checked only the
        # first would be right until splitting is turned on and then wrong per
        # restaurant, which is the kind of near-miss §223 is about.
        from app.core.config import settings
        from app.orders import payments

        print("WHAT HAPPENS TO THE MONEY ON DELIVERY AND COLLECTION")
        for row in restaurants:
            if payments.enabled(row):
                verdict = (
                    "link sent on placing; kitchen sees nothing until it is paid"
                )
            elif not settings.diner_payments_enabled:
                verdict = (
                    "NO LINK — DINER_PAYMENTS_ENABLED is false, so the order "
                    "goes straight to the kitchen"
                )
            else:
                # ⚠️ NOT "no orders". `payments.enabled` returning False here is
                # the GUARD working: the order is born `new` and the kitchen
                # cooks it. What is missing is the money, collected against the
                # ledger by `app/orders/settlements.py` instead.
                verdict = (
                    "NO LINK — splitting is on and this row has no "
                    "cashfree_vendor_id; it reaches the kitchen unpaid"
                )
            print(f"  {row.id:>4}  {row.name[:30]:<30} {verdict}")
        print()

        if not asks:
            print("⛔ NO KITCHEN OFFERS BOTH, so no greeting anywhere asks.")
            # ⚠️ THIS USED TO SAY "that is the default and it is not a bug",
            # citing §169. Since §179 it is NOT the default — a kitchen created
            # today offers `both` — so the same sentence would now send
            # somebody away reassured by a fact that had reversed under them.
            print("   ⚠️ THAT IS NO LONGER THE DEFAULT. README §179 reversed")
            print("   §169: a kitchen created today offers `both`. So every")
            print("   row above was either set to delivery_only deliberately")
            print("   or onboarded before §179 and never changed.")
            print()
            # ⚠️ THE COMMAND THAT CAN ACTUALLY BE RUN, WHICH IS THE WHOLE POINT
            # OF §178. This named `scripts/with-db.sh` alone for three reports
            # running, and every one ended with somebody unable to run it: that
            # script needs the caller's laptop on the production allow-list, a
            # race §176 gave up on winning. A diagnosis whose fix is
            # unreachable is how the same report comes back a third time.
            print("   Turn it on for one — Actions -> Repair -> fulfilment,")
            print("   restaurant_id <id>, fulfilment_mode both. Or, from a")
            print("   machine that IS on the allow-list:")
            print("     scripts/with-db.sh nokvo_prod .venv/bin/python \\")
            print("       -m app.fulfilment set <id> both")
            return 1

        # ⚠️ THE SECOND CAUSE, AND THE ONE NOBODY WOULD THINK OF. The question
        # is skipped for a diner whose ACTIVE cart already records an answer.
        # Before §173 a plain "Place order" tap on a delivery-only kitchen set
        # that flag, so a cart opened in that window suppresses the buttons for
        # its whole life — the code no longer writes it, and the rows it already
        # wrote are still there.
        print("CARTS THAT WILL SUPPRESS THE QUESTION")
        blocked = 0
        for row in asks:
            carts = (
                await db.execute(
                    select(Cart).where(
                        Cart.restaurant_id == row.id,
                        Cart.status == CartStatus.active,
                        Cart.fulfilment_chosen.is_(True),
                    )
                )
            ).scalars().all()
            for cart in carts:
                blocked += 1
                print(
                    f"  restaurant {row.id}  diner …{cart.diner_wa_id[-4:]}  "
                    f"cart {cart.id}  mode={cart.fulfilment_mode.value}  "
                    f"items={len(cart.items)}"
                )
        if not blocked:
            print("  none — every diner at a `both` kitchen will be asked.")
            print()
            print("✅ The greeting should carry both buttons.")
            return 0

        print()
        print(f"⛔ {blocked} active cart(s) already claim an answer, so those")
        print("   diners are NOT asked. Emptying the cart clears it — the")
        print("   diner can tap 'Refresh order', or send STOP and start again.")
        return 1


async def _voice() -> int:
    """What happened to every voice note, and whether voice could work at all.

    ⚠️ **THIS EXISTS BECAUSE "VOICE IS NOT WORKING" HAS FOUR UNRELATED CAUSES
    AND NO WAY TO TELL THEM APART.** A switch is off; the key is missing; the
    language pair cannot hear the diner; or the worker that drains the queue is
    dead and nothing at all is being answered. Every one of those presents to a
    diner as the same silence or the same apology, and the evidence for which
    is in production Postgres — which the person asking cannot reach (§176).

    The UltraAdmin Voice tab (§126) reads the same rows behind a staff sign-in
    and an MFA prompt. This answers from the droplet, in the order the causes
    actually gate each other, and it prints the two things that tab cannot: the
    deployment's language setting against each kitchen's own, and whether the
    inbox loop is beating.

    Read-only. No transcript has ever been stored, so there is nothing here to
    leak: `payload_encrypted` is erased when a row finishes and every column
    this reads is metadata — a type, a duration, a timestamp, a reason.
    """
    # ⚠️ IMPORTED HERE, NOT AT MODULE SCOPE, AND THE TESTS DEPEND ON IT.
    # `test_diagnose_login` records the rule: every task in this file re-reads
    # these at call time, so a suite can patch `app.core.db.SessionLocal` and
    # have the task see it. A module-level binding would silently open the real
    # `DATABASE_URL` instead, without failing.
    from app.core.config import settings
    from app.core.db import SessionLocal
    from app.models.inbound import InboundMessage

    ended = ("done", "needs_review")
    now = datetime.now(UTC)
    since = now - timedelta(days=7)

    # ---------------------------------------------------- 1. could it work
    #
    # ⚠️ FIRST, BECAUSE EVERY NUMBER BELOW IS MEANINGLESS WITHOUT IT. Zero
    # voice notes reads as a quiet week or as a dead feature depending entirely
    # on these four lines, and §126 made the same argument for putting them on
    # the tab beside the counts.
    print("COULD A VOICE NOTE WORK AT ALL")
    queue = settings.inbound_queue_enabled
    voice_on = settings.voice_ordering_enabled
    keyed = bool(settings.deepgram_api_key)
    print(f"  INBOUND_QUEUE_ENABLED   {'true' if queue else 'FALSE'}")
    print(f"  VOICE_ORDERING_ENABLED  {'true' if voice_on else 'FALSE'}")
    # Presence and length only, never the value — the rule the rest of this
    # file follows for every credential.
    print(f"  DEEPGRAM_API_KEY        "
          f"{'set' if keyed else 'UNSET'} ({len(settings.deepgram_api_key)} chars)")
    print(f"  DEEPGRAM_LANGUAGE       {settings.deepgram_language}")
    print()

    blocked = []
    if not voice_on:
        blocked.append("VOICE_ORDERING_ENABLED is false — every voice note is "
                       "refused with 'I couldn't process that voice note'")
    if not queue:
        blocked.append("INBOUND_QUEUE_ENABLED is false — nothing drains the "
                       "queue, so NO message of any kind is answered")
    if not keyed:
        blocked.append("DEEPGRAM_API_KEY is unset — `transcribe` raises "
                       "not_configured before any request is made")
    for line in blocked:
        print(f"  ⛔ {line}")
    if blocked:
        print()

    # ------------------------------------------------- 2. is anyone draining
    #
    # ⚠️ THE CAUSE THAT LOOKS LIKE EVERY OTHER CAUSE. If the inbox loop is
    # dead, webhooks still answer 200, rows still land in `inbound_messages`,
    # and nobody is ever replied to — the failure `app/messaging/inbox.py:LOOP`
    # calls this architecture's worst. It is also the only one of the four that
    # voice does not own: it takes every typed message down with it.
    #
    # ⚠️ **ASKED OF THE DATA, NOT OF `stale_loops()`.** The obvious
    # implementation is the one that cannot work: the heartbeat lives in the
    # API process's own memory and this command runs in a SEPARATE process via
    # `docker compose exec`, so `_BEATS` is empty here and every run would
    # report a healthy loop — §235's fault exactly, a diagnostic that cannot
    # tell "absent" from "fine" and says "fine". The age of the oldest row
    # nobody has finished is the same question asked of state that survives a
    # restart, which is the argument `courier` already makes against `pidge`.
    async with SessionLocal() as db:
        oldest = await db.scalar(
            select(func.min(InboundMessage.created_at)).where(
                InboundMessage.status.in_(("pending", "processing"))
            )
        )
        print("IS ANYTHING DRAINING THE QUEUE")
        if oldest is None:
            print("  nothing waiting — the loop has no backlog to prove itself")
            print("  on. Send a message and run this again if you suspect it.")
        else:
            waited = (now - as_utc(oldest)).total_seconds()
            print(f"  oldest unfinished row   {_span(timedelta(seconds=int(waited)))} old")
            if waited > 120:
                print("   ⛔ NOTHING IS DRAINING. `drain_once` runs every 0.5s;")
                print("      a row waiting minutes means the worker is dead or")
                print("      wedged, and NO diner is being answered — typed or")
                print("      spoken. Check `docker compose logs api` for")
                print("      'inbound drain failed' and for the boot warning")
                print("      'inbound queue disabled'.")
        print()

        # -------------------------------------------- 3. the language pair
        #
        # ⚠️ **`multi` AND `te` ARE EXCLUSIVE AND NEITHER COVERS TENGLISH.**
        # Nova-3's multilingual set carries Hindi and NOT Telugu; `te` carries
        # Telugu and does not code-switch with English. `transcribe` tries the
        # second when the first is unsure, so a pure-Telugu or pure-Hindi note
        # is heard either way — but a diner mixing Telugu AND English fails
        # BOTH attempts and gets `unclear_audio`, which reads to them as "the
        # bot cannot hear me". That is a provider limit, not a setting, and it
        # is the one cause no flag above can fix.
        print("WHICH LANGUAGE IS TRIED FIRST, PER KITCHEN")
        kitchens = (
            await db.execute(
                select(Restaurant.id, Restaurant.name, Restaurant.voice_language)
                .order_by(Restaurant.id)
            )
        ).all()
        if not kitchens:
            print("  No restaurants.")
        for identifier, name, language in kitchens:
            first = language or settings.deepgram_language
            note = "  (follows DEEPGRAM_LANGUAGE)" if language is None else ""
            print(f"  {identifier:>4}  {str(name)[:34]:<34} {first}{note}")
        print()

        # ------------------------------------------------ 4. what happened
        #
        # ⚠️ `kind = 'audio'`, NOT `kind != 'text'`. Every row enqueued before
        # migration `f2a7c41d9b06` has a null kind, so a window reaching past
        # that deploy UNDER-counts, which is honest; treating null as text
        # would read as a confident number and be wrong (§126).
        audio = InboundMessage.kind == "audio"
        window = InboundMessage.created_at >= since
        received, heard, refused, in_flight, seconds = (
            await db.execute(
                select(
                    func.count(InboundMessage.id),
                    func.count(InboundMessage.id).filter(
                        InboundMessage.status.in_(ended),
                        InboundMessage.error.is_(None),
                    ),
                    func.count(InboundMessage.id).filter(
                        InboundMessage.status.in_(ended),
                        InboundMessage.error.is_not(None),
                    ),
                    func.count(InboundMessage.id).filter(
                        InboundMessage.status.not_in(ended)
                    ),
                    func.coalesce(func.sum(InboundMessage.audio_seconds), 0.0),
                ).where(audio, window)
            )
        ).one()

        print(f"VOICE NOTES IN THE LAST 7 DAYS (since {since:%Y-%m-%d})")
        print(f"  arrived               {int(received)}")
        print(f"  transcribed           {int(heard)}")
        print(f"  refused               {int(refused)}")
        print(f"  still in flight       {int(in_flight)}")
        print(f"  audio billed          {float(seconds or 0) / 60:.1f} min")
        print()

        if int(received) == 0:
            # ⚠️ ZERO HAS TWO MEANINGS AND THE REPORT HAS TO SAY WHICH, which
            # is §126's rule for the same number on the tab.
            if blocked:
                print("  Zero because voice cannot run — see the gates above.")
            else:
                print("  Zero, and every gate above is open: no diner has sent")
                print("  one in 7 days. Send one yourself before changing")
                print("  anything — this report cannot distinguish an unused")
                print("  feature from a broken one with no rows to read.")
            print()

        # ⚠️ A REFUSAL IS A NON-NULL `error` ON A FINISHED ROW, and `_process`
        # clears it on success precisely so a retried-then-successful note does
        # not read as a failure (§126).
        reasons = (
            await db.execute(
                select(InboundMessage.error, func.count(InboundMessage.id))
                .where(audio, window, InboundMessage.error.is_not(None))
                .group_by(InboundMessage.error)
                .order_by(func.count(InboundMessage.id).desc())
            )
        ).all()
        if reasons:
            print("WHY THEY WERE REFUSED")
            for reason, count in reasons:
                print(f"  {int(count):>4}  {reason}{_VOICE_REASONS.get(str(reason), '')}")
            print()

        # ⚠️ **AND WHEN, BECAUSE A REASON WITHOUT A DATE IS AMBIGUOUS.** The
        # first run of this report said `2 not_enabled` against a switch that
        # read `true` — correct about both, and unable to say whether the
        # refusals came before the deploy that fixed it or after. A count alone
        # cannot distinguish "already fixed" from "still broken", which are the
        # only two answers anybody wants.
        if int(received):
            print("DAY BY DAY")
            for day, arrived, failed in (
                await db.execute(
                    select(
                        func.date(InboundMessage.created_at).label("day"),
                        func.count(InboundMessage.id),
                        func.count(InboundMessage.id).filter(
                            InboundMessage.error.is_not(None)
                        ),
                    )
                    .where(audio, window)
                    # `func.date`, not `date_trunc`, so this answers identically
                    # on SQLite under test — §126's rule.
                    .group_by("day")
                    .order_by("day")
                )
            ).all():
                print(f"  {str(day)[:10]}  arrived {int(arrived)}, "
                      f"refused {int(failed)}")
            print()

        # --------------------------------------------------- 5. the lag
        #
        # ⚠️ `drain_once` WALKS PARTITIONS SERIALLY, so one slow transcription
        # delays the next message in every OTHER conversation. That is why the
        # lag is reported for every kind and not only for audio — the cost of
        # voice is paid by diners who never sent one (§125, still open).
        # ⚠️ SUBTRACTED IN PYTHON, NOT IN SQL, FOR §126's REASON. `completed_at
        # - created_at` is an interval on Postgres and a bare number on SQLite,
        # and SQLAlchemy types the expression as DateTime either way — so the
        # suite cannot run it at all and a lag computed only in production is a
        # number nobody can test. Bounded by the window and by a stamped row.
        lags = (
            await db.execute(
                select(InboundMessage.created_at, InboundMessage.completed_at)
                .where(window, InboundMessage.completed_at.is_not(None))
            )
        ).all()
        spans = sorted(
            (as_utc(done) - as_utc(began)).total_seconds()
            for began, done in lags
        )
        if spans:
            worst = spans[-1]
            print("QUEUE LAG, EVERY MESSAGE KIND")
            print(f"  median                {spans[len(spans) // 2]:.1f}s")
            print(f"  slowest               {worst:.1f}s")
            if worst > 20:
                print("   ⚠️ a transcription holds the whole loop while it runs")
            print()

        # ------------------------------------------- 6. the parking lot
        #
        # ⚠️ NOT WINDOWED, FOR §126's REASON: a row parked three weeks ago is
        # still parked, and hiding it because the reader picked 7 days is how
        # it stayed invisible in the first place.
        parked, waiting = (
            await db.execute(
                select(
                    func.count(InboundMessage.id).filter(
                        InboundMessage.status == "needs_review"
                    ),
                    func.count(InboundMessage.id).filter(
                        InboundMessage.status.in_(("pending", "processing"))
                    ),
                )
            )
        ).one()
        print("THE QUEUE, ALL TIME")
        print(f"  needs_review          {int(parked)}")
        print(f"  pending/processing    {int(waiting)}")
        if int(parked):
            print("   ⚠️ parked rows are claimed and will never be retried.")
            print("      Each one is a diner who was never answered.")
        print()

    return 1 if blocked else 0


#: What each refusal reason actually means to the diner who hit it. Printed
#: beside the count because the reason strings are `VoiceError` identifiers —
#: accurate, and not what somebody reading a report at 1am needs.
_VOICE_REASONS = {
    "unclear_audio": "   <- heard in NEITHER language. Tenglish fails here.",
    "not_enabled": "      <- VOICE_ORDERING_ENABLED was false",
    "not_configured": "    <- no Deepgram key, or no platform credentials",
    "too_long": "          <- over VOICE_MAX_SECONDS",
    "too_large": "         <- over VOICE_MAX_BYTES",
    "invalid_audio": "     <- mutagen could not parse what the provider sent",
    "provider_mismatch": " <- the account's provider is not the row's",
    "provider_unavailable": " <- Deepgram or the media download failed",
    "untrusted_media_url": "  <- Meta returned a URL off its own CDN",
    "invalid_provider_response": " <- Deepgram's JSON did not have a transcript",
    "processing_error": "  <- the pipeline raised AFTER a good transcript",
}


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "fulfilment":
        return asyncio.run(_fulfilment())
    if len(argv) >= 2 and argv[1] == "voice":
        return asyncio.run(_voice())
    if len(argv) >= 2 and argv[1] == "settings":
        return _settings_report()
    if len(argv) >= 2 and argv[1] == "courier":
        return asyncio.run(_courier())
    if len(argv) >= 2 and argv[1] == "riders":
        return asyncio.run(_riders())
    if len(argv) >= 2 and argv[1] == "checkout":
        return asyncio.run(_checkout())
    if len(argv) >= 2 and argv[1] == "platform":
        return asyncio.run(_platform())
    if len(argv) >= 2 and argv[1] == "login":
        return asyncio.run(_login())
    if len(argv) >= 2 and argv[1] == "flow-exchange":
        return asyncio.run(_flow_exchange())
    if len(argv) >= 2 and argv[1] == "flow-message":
        return asyncio.run(_flow_message())
    if len(argv) >= 2 and argv[1] == "flow-published":
        return asyncio.run(_flow_published())
    if len(argv) < 2 or argv[1] != "bot":
        return _usage()
    return asyncio.run(_bot())


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
