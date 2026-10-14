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
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows publish 1 table
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows publish 1 table --yes
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows publish 1 all --yes
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows keys
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows keys 1
    ../scripts/with-db.sh nokvo_prod .venv/bin/python -m app.onboarding.flows probe

⚠️ `probe` ASKS META A QUESTION AND STORES NOTHING. It uploads one throwaway
DRAFT carrying a routing model this repository has not proven — a cycle among
non-root screens, which is what a way BACK to §202's section list would need —
and prints `validation_errors` verbatim. No column references it, no diner can
be sent it, and re-running updates the same object rather than minting another.
It exists because §191 asserts Meta refuses a cycle while citing two refusals
that are about something else, and an assertion of that weight should be a
measurement.

⚠️ `publish` IS THE ONLY IRREVERSIBLE COMMAND HERE, and without `--yes` it only
prints what it would do. `status` shows DRAFT vs PUBLISHED, which is the
distinction that matters and the one a stored flow id does not tell you.

⚠️ **IT NAMES ONE FLOW, AND `publish 1 --yes` NOW REFUSES RATHER THAN DOING
EVERYTHING.** It used to publish every draft on the account, which meant
shipping dine-in would have taken `checkout_v3` live with it — a flow
deliberately held in draft. `all` still exists and has to be typed.

⚠️ **AND "CANNOT BE UPDATED AFTERWARDS" IS NO LONGER TRUE**, though it is still
close enough to treat this as one-way. Meta's Lifecycle page documents editing a
published flow; doing so returns it to DRAFT, which renders to nobody but
role-holders — so an edit takes the flow OUT OF SERVICE until it is published
again, and Meta keeps only the last five versions. See `app/onboarding/meta.py`.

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

from app.chat.flow_publish import record_flow_status
from app.core.crypto import decrypt_json
from app.core.db import SessionLocal
from app.models import WhatsAppAccount

log = logging.getLogger("nokvo.onboarding.flows")


#: Every flow a tenant can have: the name an operator types, and the column.
#:
#: ⚠️ **ONE TABLE, BECAUSE THIS FILE HAS DRIFTED FROM THE MODEL THREE TIMES.**
#: The columns used to be retyped in two places — the tuple `_meta_status`
#: fetches and the labels `status` prints — and each addition missed one of
#: them: v2 and v3 were absent from the fetch, then present in the fetch and
#: absent from the printer, then §191's table flow was absent from both. Every
#: occurrence was silent in the same way, because the id was stored.
#:
#: The cost was never cosmetic. **`publish` takes its candidate set from
#: `_meta_status`**, so a flow missing from that tuple could be provisioned, sit
#: in DRAFT, render to nobody, and be unpublishable by the only command that
#: publishes.
#:
#: The names match `repair`'s vocabulary deliberately: an operator who read
#: "repaired checkout_v3" should be able to type `publish 1 checkout_v3`.
FLOWS: tuple[tuple[str, str], ...] = (
    ("cart", "cart_flow_id"),
    ("customize", "customize_flow_id"),
    ("tracking", "tracking_flow_id"),
    ("menu", "menu_flow_id"),
    ("checkout_v2", "cart_flow_v2_id"),
    ("checkout_v3", "cart_flow_v3_id"),
    ("table", "table_flow_id"),
)

#: What `publish` accepts in place of a name to mean "every draft", spelled out
#: rather than implied by omission — see `_publish`.
EVERY = "all"


def _column(name: str) -> str | None:
    """The column one typed flow name refers to, or None."""
    return next((attr for label, attr in FLOWS if label == name), None)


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

    # ⚠️ AN UNSET KEY HERE IS NOT A CORRUPT TOKEN THERE, and reporting them the
    # same way sent this investigation down a dead end once already.
    # `scripts/with-db.sh` sets DATABASE_URL and nothing else, so running this
    # against production from a laptop reads the LOCAL `whatsapp_credentials_key`
    # — usually unset — and every healthy row then reads as UNREADABLE. The
    # database is production's; the key is not.
    from app.core import crypto

    if not crypto.configured():
        return "cannot tell — no whatsapp_credentials_key in THIS environment"
    try:
        creds = decrypt_json(account.credentials_encrypted)
    except Exception:  # noqa: BLE001
        return "UNREADABLE — key mismatch (rotated or wrong key)"
    return "present" if creds.get("access_token") else "MISSING access_token"


async def _meta_status(account) -> dict[str, str]:
    """What Meta says about each stored flow id, or {} when it cannot be asked.

    ⚠️ A STORED ID IS NOT A USABLE FLOW, AND THAT IS THE WHOLE REASON THIS
    EXISTS. README §2's first trap is the same shape: registering a callback URL
    and the WABA actually delivering to it are separate facts, and the second is
    the one that silently is not true. Here it is `cart_flow_id is not None`
    versus `status == "PUBLISHED"`. A DRAFT flow reaches only people holding a
    role on the app, so it renders for whoever built it and for nobody else —
    and every counter in §68 stays silent, because the id IS set.
    """
    from app.core import crypto

    if not crypto.configured():
        return {}
    try:
        token = decrypt_json(account.credentials_encrypted).get("access_token")
    except Exception:  # noqa: BLE001
        return {}
    if not token:
        return {}

    import httpx

    from app.channels.meta import GRAPH_VERSION

    out: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=15.0) as http:
        # ⚠️ v2 AND v3 WERE MISSING FROM THIS TUPLE, which made every tool
        # built on it blind to them: `flows status` reported four flows for a
        # tenant that has six, and `flows publish` — whose draft set comes from
        # exactly this dict — could not publish the checkout flow at all. The
        # §68 shape once more: the id was stored, so nothing looked wrong.
        # ⚠️ FROM `FLOWS`, NOT RETYPED. Three separate occurrences of this list
        # drifting from the model is what put that table at the top of the file.
        for _, attr in FLOWS:
            flow_id = getattr(account, attr, None)
            if not flow_id:
                continue
            try:
                r = await http.get(
                    f"https://graph.facebook.com/{GRAPH_VERSION}/{flow_id}",
                    params={"fields": "status"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                # ⚠️ **"UNREADABLE" IS NOT A STATUS, AND PUTTING IT IN THE
                # STATUS SLOT MADE THE REPORT ACCUSE ITSELF (§238).** This wrote
                # `HTTP 400` where a status belongs, and §226's mismatch check
                # then compared it against our recorded `PUBLISHED` and
                # announced that Meta and our record disagree. Seen at 13:10 on
                # 2026-10-14 while restaurant 17 was being torn down: four
                # flows, every one reported as a disagreement, when the truth
                # was that the token had lost access mid-read. §235 fixed the
                # same conflation in `flow-published`; this is the third tool.
                if r.status_code != 200:
                    out[attr] = f"UNREADABLE (HTTP {r.status_code})"
                else:
                    out[attr] = (r.json() or {}).get("status") or "no status field"
            except Exception as exc:  # noqa: BLE001 — a probe must not crash the report
                out[attr] = f"unreachable ({type(exc).__name__})"
    return out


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
            live = await _meta_status(a)
            # ⚠️ **ALSO FROM `FLOWS`.** This printer is the half that drifted
            # the second time: v2 and v3 were added to the fetch above and not
            # here, so `Diagnose -> flows-status` reported four flows for a
            # tenant that has six — and the two it omitted were the CHECKOUT,
            # the one a restaurant cannot trade without.
            for label, value in (
                ("waba_id", a.waba_id),
                ("access_token", _token_state(a)),
                *((attr, getattr(a, attr)) for _, attr in FLOWS),
            ):
                suffix = ""
                if label in live:
                    state = live[label]
                    # ⚠️ DRAFT IS THE FAILURE THAT LOOKS LIKE SUCCESS. Flagged
                    # rather than merely printed, because "the id is set" is
                    # exactly what makes it invisible everywhere else.
                    mark = "  ⚠️ never reaches a diner" if state == "DRAFT" else ""
                    suffix = f"  [{state}]{mark}"
                    # ⚠️ **AND WHAT WE RECORDED, BECAUSE THAT IS WHAT THE SEND
                    # PATH READS (§226).** `flow_status` decides `mode: draft`
                    # per tenant. Meta's answer and ours disagreeing is its own
                    # fault — a flow published outside `flows publish`, or a
                    # status recorded before someone edited the object — and it
                    # is invisible unless both are on the same line.
                    recorded = (a.flow_status or {}).get(label)
                    if recorded is None:
                        suffix += "  (status not recorded; the send falls back "
                        suffix += "to the deployment flag)"
                    elif state.startswith("UNREADABLE"):
                        # §238: nothing to compare against. Our record stands
                        # on its own and saying so is the honest line.
                        suffix += f"  (we recorded {recorded})"
                    elif str(recorded).upper() != state:
                        suffix += f"  ⚠️ we recorded {recorded}"
                print(f"  {label:<18}{value or 'NULL'}{suffix}")
            if not live and a.cart_flow_id:
                print(
                    "  (flow status not checked — no readable token in this "
                    "environment; run from the droplet to see DRAFT vs PUBLISHED)"
                )
            # The tracker is the only flow with a data-exchange endpoint, so it
            # can be null while the other two are fine — a different fault with
            # the same symptom. See README §68.
            #
            # ⚠️ **PER ACCOUNT, AND CALLING IT WITH NO ARGUMENT CRASHED THE WHOLE
            # REPORT.** `_tracking_endpoint` took no argument when this line was
            # written and takes one now — one endpoint per WABA, because a
            # request that names no tenant cannot have its private key chosen.
            # The call here was never updated, so `flows status` raised
            # `TypeError` on the FIRST account and printed nothing for any of
            # the others: the §68 shape once more, where the tool built to make
            # a thing answerable is the thing that is broken. Verified against
            # production on 2026-10-11 — restaurant 15 printed, then the
            # traceback.
            from app.onboarding.service import _tracking_endpoint

            if not a.tracking_flow_id and _tracking_endpoint(a) is None:
                print(
                    "  ⚠️ tracking flow cannot provision: PUBLIC_BASE_URL is "
                    "unset, or this account has no flow_endpoint_token"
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
            # ⚠️ **FROM `PROVISIONED`, AND THIS LIST WAS A FOURTH COPY (§234).**
            # It named `cart`, `customize` and `tracking` — the three flows that
            # existed when it was written — so after §233 retired the static
            # cart it reported a deliberately-absent flow as missing and exited
            # NON-ZERO every time. Measured on restaurant 17's first repair:
            # "repaired nothing; still missing ['cart']", about a flow nothing
            # provisions by design. The same drift this file's own `FLOWS` table
            # was created to end, in this file, below that table.
            from app.onboarding.service import PROVISIONED

            missing = [
                name
                for name, attr in PROVISIONED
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


async def _publish(
    restaurant_id: int, which: str, *, confirmed: bool
) -> int:
    """Move this tenant's DRAFT flows to PUBLISHED.

    ⚠️ ONE WAY, AND THE ONLY IRREVERSIBLE COMMAND IN THIS FILE. Meta's own
    words are that a published flow "cannot be deleted or updated afterwards",
    which is why `ensure_order_flow` deliberately does not publish and why this
    is a separate, typed-out act rather than something the reconciler does on a
    tick. A flow published from a broken JSON is permanent.

    ⚠️ IT IS ALSO THE STEP THAT WAS MISSING ENTIRELY. `publish_flow` existed on
    the Meta provider and had **no caller anywhere in the application** — so
    every tenant's flows sat in DRAFT, which renders for whoever holds a role on
    the app and for no diner at all. Nothing detected it: the ids were set, so
    §68's `not_provisioned` counter stayed silent, and the symptom was
    indistinguishable from "the bot just does not use flows".

    ⚠️ **`which` IS REQUIRED, AND THAT IS THE WHOLE POINT OF THIS ARGUMENT.**
    This command used to publish EVERY draft on the account, so
    `publish 1 --yes` — typed to ship one flow — would also publish
    `checkout_v3`, which `ordering_flow_v3_published` says is deliberately not
    ready and which §103 provisioned as a draft on purpose. An operator shipping
    dine-in would have taken the consolidated checkout live as a side effect, on
    the surface a restaurant cannot trade without.

    So the name is positional and has no default. `all` still does what it
    always did — but it has to be typed, which is the difference between
    choosing to publish everything and not realising you had.
    """
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    from app.core import crypto
    from app.onboarding.meta import MetaOnboardingProvider

    if not crypto.configured():
        print(
            "refused: whatsapp_credentials_key is unset here, so the tenant "
            "token cannot be read. Run this where the key is configured."
        )
        return 1

    async with SessionLocal() as db:
        account = (
            await db.execute(
                select(WhatsAppAccount).where(
                    WhatsAppAccount.restaurant_id == restaurant_id
                )
            )
        ).scalar_one_or_none()
        if account is None:
            print(f"no whatsapp_accounts row for restaurant {restaurant_id}")
            return 1

        live = await _meta_status(account)
        drafts = {k: v for k, v in live.items() if v == "DRAFT"}

        if which != EVERY:
            # Validated in `main` before this opened a session; kept as an
            # assertion rather than a message, so a programmatic caller cannot
            # quietly publish nothing.
            column = _column(which)
            assert column is not None, which
            if column not in drafts:
                # ⚠️ **SAY WHAT IT IS INSTEAD, because "nothing to do" reads as
                # success and is the answer to a different question.** A flow
                # that is already PUBLISHED, or not provisioned at all, or whose
                # status could not be fetched, are three situations an operator
                # has to tell apart — and the third is the one that looks like
                # the first.
                state = live.get(column) or (
                    "already published"
                    if getattr(account, column, None)
                    else "not provisioned"
                )
                print(
                    f"restaurant {restaurant_id}: {which} is not in DRAFT "
                    f"({state}) — nothing to do"
                )
                return 0
            drafts = {column: drafts[column]}

        if not drafts:
            print(f"restaurant {restaurant_id}: nothing in DRAFT — nothing to do")
            return 0

        print(f"restaurant {restaurant_id} would publish, PERMANENTLY:")
        for attr in drafts:
            print(f"  {attr:<18}{getattr(account, attr)}")
        if not confirmed:
            print("\nre-run with --yes to publish. This cannot be undone.")
            return 2

        token = decrypt_json(account.credentials_encrypted).get("access_token")
        meta = MetaOnboardingProvider()
        failed = False
        for attr in drafts:
            flow_id = getattr(account, attr)
            try:
                ok = await meta.publish_flow(flow_id, token)
            except Exception:  # noqa: BLE001 — one flow must not lose the rest
                log.exception("publishing %s (%s) failed", attr, flow_id)
                ok = False
            print(f"  {attr}: {'PUBLISHED' if ok else 'FAILED'}")
            # ⚠️ **RECORDED, OR THE SEND PATH STILL THINKS IT IS A DRAFT
            # (§226).** `whatsapp_accounts.flow_status` is what decides whether
            # a send carries `mode: draft`, per tenant, and publishing is the
            # moment the answer changes. Leaving it unrecorded would mean a
            # successfully published flow kept being sent as a draft — rendering
            # to nobody but role-holders, with an accepted API response and a
            # message id, which is the silent half of §103's pair.
            if ok:
                record_flow_status(account, attr, "PUBLISHED")
            failed = failed or not ok
        await db.commit()
        return 1 if failed else 0



async def _keys(restaurant_id: int | None) -> int:
    """What Meta holds as each tenant's Flow encryption key.

    ⚠️ `signature_status` IS THE WHOLE ANSWER, and nothing read it for months.
    A tracker cannot be opened by a diner unless the number it is sent from
    holds a matching public key; `MISMATCH` or a blank key means every tracker
    on that number fails to decrypt while the flow id, the endpoint and the
    account all look perfectly healthy.

    Replaces `python -m app.flow_keys show`, which could only ever ask about
    `PLATFORM_PHONE_NUMBER_ID` — the one number no tracker is sent from.
    """
    from app.core import crypto
    from app.onboarding.meta import MetaOnboardingProvider

    if not crypto.configured():
        print(
            "refused: whatsapp_credentials_key is unset here, so tenant tokens "
            "cannot be read. Run where the key is configured."
        )
        return 1

    async with SessionLocal() as db:
        query = select(WhatsAppAccount).order_by(WhatsAppAccount.id)
        if restaurant_id is not None:
            query = query.where(WhatsAppAccount.restaurant_id == restaurant_id)
        rows = (await db.execute(query)).scalars().all()
        if not rows:
            print("no matching whatsapp_accounts row")
            return 1

        meta = MetaOnboardingProvider()
        bad = False
        for a in rows:
            bundle = decrypt_json(a.credentials_encrypted)
            token = bundle.get("access_token")
            held: dict = {}
            if token and a.phone_number_id:
                try:
                    held = await meta.business_encryption(a.phone_number_id, token)
                except Exception as exc:  # noqa: BLE001
                    held = {"error": f"{type(exc).__name__}"}
            status_text = (
                held.get("business_public_key_signature_status")
                or held.get("error")
                or "unknown"
            )
            print(f"restaurant {a.restaurant_id}  (number {a.phone_number_id})")
            print(f"  private key stored  {'yes' if bundle.get('flow_private_key') else 'NO'}")
            print(f"  uploaded at         {a.flow_key_uploaded_at or 'NEVER'}")
            print(f"  endpoint token      {'set' if a.flow_endpoint_token else 'NOT SET'}")
            print(f"  Meta says           {status_text}")
            if status_text != "VALID":
                print("  ⚠️ the tracker cannot be decrypted on this number")
                bad = True
            print()
        return 1 if bad else 0


#: The flow object the probe uploads. ONE NAME, FOREVER, because
#: `ensure_order_flow` is idempotent on it: a second probe UPDATES this object
#: through `POST /<id>/assets` rather than minting another. There is no
#: `delete_flow` on the Meta client, so an accumulating pile of probes is a pile
#: somebody has to clear by hand in the Flow Builder.
PROBE_NAME = "NOKVO Dine routing probe v1"


def _probe_json() -> dict:
    """The routing model §202 could not prove, as the smallest flow that asks.

    ⚠️ **THE QUESTION: DOES META ACCEPT A CYCLE AMONG NON-ROOT SCREENS?**
    `order_flow_v3` is a drill-down — sections, then the dishes in one of them —
    and a diner cannot get back to the section list. §119's rule is that the
    entry screen may have no incoming edges, so the list cannot be returned to
    while it is the root; and reaching it from anywhere later makes a CYCLE.
    §191 asserts Meta refuses one ("nothing navigates backwards"), but the two
    refusals it cites are about same-screen navigation and about entry screens —
    neither of them is this. The claim has never been tested.

    ⚠️ **AND IT IS A QUESTION ONLY META CAN ANSWER**, which is why this exists as
    a probe rather than as a judgement. `ensure_order_flow` reports layout
    problems in `validation_errors` on a **200**, so asking costs one upload and
    changes nothing: this object is referenced by no column and sent to no
    diner.

    ⚠️ **EVERY SCREEN IS DELIBERATELY TRIVIAL.** One data slot, one `TextBody`
    bound to it, one `Footer` — the proven shape, so that the only thing in this
    flow capable of failing validation is the routing model. A probe that fails
    for an unrelated reason answers the wrong question and is worse than none.

    The shape mirrors what §202 would ship if the answer is yes:

        SECTIONS -> ITEMS -> CART -> SECTIONS_AGAIN -> ITEMS
                                  -> DONE

    `SECTIONS` is the only root. `SECTIONS_AGAIN` is a second copy of the list,
    reached from the cart, which is what "add from another section" needs.
    """
    from app.chat import order_flow_v3 as v3

    def screen(name: str, *, terminal: bool = False) -> dict:
        footer = {
            "type": "Footer",
            "label": "Continue",
            "on-click-action": (
                {"name": "complete", "payload": {}}
                if terminal
                else {"name": "data_exchange", "payload": {}}
            ),
        }
        body: dict = {
            "id": name,
            "title": name.replace("_", " ").title()[:30],
            "data": {"line": {"type": "string", "__example__": name}},
            "layout": {
                "type": "SingleColumnLayout",
                "children": [
                    {
                        "type": "Form",
                        "name": f"{name.lower()}_form",
                        "children": [
                            {"type": "TextBody", "text": "${data.line}"},
                            footer,
                        ],
                    }
                ],
            },
        }
        if terminal:
            body["terminal"] = True
            body["success"] = True
        return body

    return {
        "version": v3.FLOW_VERSION,
        "data_api_version": v3.DATA_API_VERSION,
        "routing_model": {
            "SECTIONS": ["ITEMS"],
            "ITEMS": ["CART"],
            "CART": ["SECTIONS_AGAIN", "DONE"],
            "SECTIONS_AGAIN": ["ITEMS"],
            "DONE": [],
        },
        "screens": [
            screen("SECTIONS"),
            screen("ITEMS"),
            screen("CART"),
            screen("SECTIONS_AGAIN"),
            screen("DONE", terminal=True),
        ],
    }


async def _probe(restaurant_id: int | None) -> int:
    """Upload the probe and print Meta's verdict verbatim. Stores nothing.

    ⚠️ **EXITS 0 FOR BOTH ANSWERS, AND THAT IS NOT CARELESSNESS.** `repair.yml`
    keeps exit codes because "a repair exits non-zero when something is STILL
    missing after it ran". A probe has done its job the moment Meta answers —
    a clean refusal is a RESULT, and a red run would read as the probe itself
    being broken. Non-zero is reserved for not being able to ask at all.
    """
    from app.onboarding.meta import MetaOnboardingProvider
    from app.onboarding.service import _tracking_endpoint

    async with SessionLocal() as db:
        query = select(WhatsAppAccount).where(
            WhatsAppAccount.waba_id.is_not(None)
        )
        if restaurant_id is not None:
            query = query.where(WhatsAppAccount.restaurant_id == restaurant_id)
        account = (await db.execute(query.limit(1))).scalar_one_or_none()
        if account is None:
            print("no WABA to probe against")
            return 1

        try:
            token = decrypt_json(account.credentials_encrypted).get("access_token")
        except Exception:  # noqa: BLE001 — an unset local key, usually
            token = None
        if not token:
            # The same trap `_token_state` documents: run from a laptop,
            # `whatsapp_credentials_key` is unset and every healthy row reads as
            # unreadable. Say which it is.
            print(
                "refused: no readable access token on restaurant "
                f"{account.restaurant_id}. Run this where "
                "`whatsapp_credentials_key` is configured."
            )
            return 1

        endpoint = _tracking_endpoint(account)
        print(f"probing waba {account.waba_id} (restaurant {account.restaurant_id})")
        print(f"  name     {PROBE_NAME}")
        print("  model    SECTIONS -> ITEMS -> CART -> SECTIONS_AGAIN -> ITEMS")
        print(f"  endpoint {endpoint or 'NONE'}")

        provider = MetaOnboardingProvider()
        try:
            result = await provider.ensure_order_flow(
                account.waba_id, token, PROBE_NAME, _probe_json(),
                endpoint_uri=endpoint,
            )
        except Exception as exc:  # noqa: BLE001 — the message IS the answer
            # ⚠️ PASSED THROUGH VERBATIM. `app/api/admin.py` makes the same call
            # for onboarding refusals: staff are the audience, and Meta's own
            # words name the construct it would not take.
            print(f"\n  REFUSED AT THE REQUEST: {type(exc).__name__}: {exc}")
            return 0

        errors = result.get("validation_errors") or []
        print(f"\n  flow id  {result.get('id')}")
        print(f"  status   {result.get('status')}")
        if errors:
            print(f"  errors   {len(errors)}")
            for error in errors:
                print(f"    - {error}")
            print(
                "\n  VERDICT: the cycle is REFUSED. §202's drill-down keeps its "
                "one-section-per-opening cost, and the comments that say so are "
                "right."
            )
        else:
            print("  errors   0")
            print(
                "\n  VERDICT: the cycle is ACCEPTED. A return path to the "
                "section list is buildable — see §202 for the shape, and bump "
                "`order_flow_v3.NAME` to ship it."
            )
        print(
            "\n  Nothing was stored: no column references this flow and no "
            "diner can be sent it. Delete it in the Flow Builder when done."
        )
        return 0


async def _prepare_ordering(restaurant_id: int) -> int:
    """Create versioned drafts. Publication remains an explicit separate action."""
    from app.chat import flow, menu_picker
    from app.chat.checkout import enabled
    from app.onboarding.meta import MetaOnboardingProvider

    if not enabled(restaurant_id):
        print("Enable fast checkout for this pilot restaurant before changing Flow IDs.")
        return 1
    async with SessionLocal() as db:
        account = (await db.execute(select(WhatsAppAccount).where(
            WhatsAppAccount.restaurant_id == restaurant_id))).scalar_one_or_none()
        if account is None:
            return 1
        token = decrypt_json(account.credentials_encrypted).get("access_token")
        if not token or not account.waba_id:
            print("A Meta WABA and access token are required.")
            return 1
        provider = MetaOnboardingProvider()
        prepared = {}
        for attr, name, definition in (
            ("cart_flow_id", "NOKVO Dine order review v2", flow.flow_json(review_first=True)),
            ("menu_flow_id", menu_picker.NAME, menu_picker.flow_json()),
        ):
            result = await provider.ensure_order_flow(account.waba_id, token, name, definition)
            if result.get("validation_errors") or not result.get("id"):
                print(f"{attr}: validation failed; no local IDs changed")
                return 1
            prepared[attr] = result["id"]
        for attr, identifier in prepared.items():
            print(f"{attr}: {getattr(account, attr) or 'unset'} -> {identifier}")
            setattr(account, attr, identifier)
        await db.commit()
        print("Prepared. Check status, then use the separate publish command.")
        return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return _usage()
    command = argv[1]
    if command == "prepare-ordering":
        if len(argv) != 3 or not argv[2].isdigit():
            print("Usage: python -m app.onboarding.flows prepare-ordering RESTAURANT_ID")
            return 2
        return asyncio.run(_prepare_ordering(int(argv[2])))
    if command == "status":
        return asyncio.run(_status())
    if command == "keys":
        target = None
        if len(argv) > 2:
            try:
                target = int(argv[2])
            except ValueError:
                print(f"not a restaurant id: {argv[2]!r}")
                return 2
        return asyncio.run(_keys(target))
    if command == "publish":
        if len(argv) < 3:
            print("publish needs a restaurant id: ... flows publish 1 table")
            return 2
        try:
            target = int(argv[2])
        except ValueError:
            print(f"not a restaurant id: {argv[2]!r}")
            return 2
        # ⚠️ **THE NAME IS REQUIRED, AND `publish 1 --yes` NOW REFUSES.** It used
        # to publish every draft on the account, so shipping one flow took
        # `checkout_v3` live with it. Refusing an under-specified command is the
        # correct failure for an irreversible one — and the refusal names the
        # flows, so the next thing typed is right.
        names = [a for a in argv[3:] if not a.startswith("-")]
        if not names:
            available = ", ".join(label for label, _ in FLOWS)
            print(
                "publish needs to know WHICH flow:\n"
                f"  ... flows publish {target} <{available}>\n"
                f"  ... flows publish {target} {EVERY}   "
                "(every draft on the account — including any you did not mean)"
            )
            return 2
        if len(names) > 1:
            print(f"one flow at a time, or {EVERY}. Got: {' '.join(names)}")
            return 2
        # ⚠️ CHECKED HERE, BEFORE ANY CONNECTION. `_publish` opens a session and
        # reads an encrypted token, so validating the name inside it meant a
        # typo was answered with a database error from production rather than
        # with the list of names.
        if names[0] != EVERY and _column(names[0]) is None:
            available = ", ".join(label for label, _ in FLOWS)
            print(f"unknown flow {names[0]!r}. Try one of: {available}, or {EVERY}")
            return 2
        return asyncio.run(
            _publish(target, names[0], confirmed="--yes" in argv)
        )
    if command == "repair":
        target = None
        if len(argv) > 2:
            try:
                target = int(argv[2])
            except ValueError:
                print(f"not a restaurant id: {argv[2]!r}")
                return 2
        return asyncio.run(_repair(target))
    if command == "probe":
        target = None
        if len(argv) > 2 and argv[2]:
            try:
                target = int(argv[2])
            except ValueError:
                print(f"not a restaurant id: {argv[2]!r}")
                return 2
        return asyncio.run(_probe(target))
    return _usage()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
