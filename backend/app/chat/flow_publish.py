"""Whether ONE TENANT's flow is published, and what to do when nobody knows.

⚠️ **THIS EXISTS BECAUSE THE QUESTION HAD A DEPLOYMENT-WIDE ANSWER AND A
PER-TENANT TRUTH (§226).** `ordering_table_flow_published` and
`ordering_flow_v3_published` are single booleans deciding whether every send
carries `mode: draft`. A Flow object belongs to one WABA; `ensure_order_flow`
creates every one as a DRAFT; publishing is a deliberate act per tenant per
flow. So the flags can only ever be right for a deployment whose tenants are all
in the same state — which is a deployment with one tenant.

Meta refuses the mismatch from both directions, and only one of them is loud:

  * flag says published, flow is DRAFT → `(#131009) Sending a flow in a draft
    state requires setting the mode to 'draft'`. The send fails; the diner gets
    the covering text and no form. **This is the live hazard** — the flag is
    true in production and every new tenant's flows are born DRAFT, so the next
    restaurant onboarded gets exactly the symptom §223 started from.
  * flag says draft, flow IS published → `mode: draft` on a live flow, which
    delivers to nobody but numbers holding a role on the Meta app. Accepted
    API response, a message id, and silence — §103's note on how 2026-08-29 was
    spent.

⚠️ **AND "NOT OBSERVED" IS NOT "DRAFT", WHICH IS WHY THIS IS A FUNCTION AND NOT
A COLUMN READ.** `whatsapp_accounts.flow_status` is empty for every account
until something observes a status, so defaulting an unrecorded flow to DRAFT
would flip every tenant's behaviour on deploy. An unrecorded flow falls back to
the deployment flag — today's behaviour, exactly — and the flag keeps working as
the kill switch it is used as.
"""

from __future__ import annotations

import logging

log = logging.getLogger("nokvo.chat.flow_publish")

#: What Meta calls a flow that a diner can open. Anything else — DRAFT,
#: DEPRECATED, BLOCKED, THROTTLED — must be sent with `mode: draft` or not at
#: all, and `diagnose flow-published` is where the difference is read.
PUBLISHED = "PUBLISHED"


def published_flow(account, attr: str, *, default: bool) -> bool:
    """Whether THIS tenant's `attr` flow is published. `default` when unknown.

    `attr` is the id column's own name — `"table_flow_id"`, `"cart_flow_v3_id"`
    — so there is no second vocabulary to keep in step with `flows.FLOWS`.

    ⚠️ CALLERS PASS THE DEPLOYMENT FLAG AS `default`, never `True`. A flow
    nobody has observed is not known to be published, and guessing that it is
    produces the loud failure above on every send.
    """
    recorded = (getattr(account, "flow_status", None) or {}).get(attr)
    if recorded is None:
        return default
    return str(recorded).upper() == PUBLISHED


def known_draft(account, attr: str) -> bool:
    """Whether we KNOW this tenant's `attr` flow will render for nobody.

    ⚠️ **THREE-VALUED, AND THAT IS THE WHOLE POINT (§228).** `published_flow`
    collapses the question to a bool because the send has to stamp `mode: draft`
    or not. This one is for the earlier decision — whether to send the form at
    all — and there the middle value matters:

      * recorded PUBLISHED → send it
      * recorded anything else → **decline**, because a DRAFT renders only for a
        number holding a role on the Meta app. Every other recipient gets an
        accepted API response, a message id, and silence.
      * not recorded → do NOT decline. Every account predates this column, so
        declining on silence would stop the live tenant's working forms.

    ⚠️ **DECLINING IS WHAT MAKES THE LADDER WORK, AND NOTHING DID IT BEFORE.**
    `activate()` provisions all seven flows and `ensure_order_flow` never
    publishes, so a newly onboarded restaurant has seven DRAFTs. `offer`'s
    other refusals — not_enabled, not_provisioned, no_dishes — all fall through
    to a surface that works; this case did not exist, so the send SUCCEEDED and
    the diner got a form that does nothing. A send that succeeds is the one
    thing §103's ladder cannot route around.
    """
    recorded = (getattr(account, "flow_status", None) or {}).get(attr)
    if recorded is None:
        return False
    return str(recorded).upper() != PUBLISHED


def no_flow_key(account) -> bool:
    """Whether this NUMBER holds no Flow encryption key, so nothing can open.

    ⚠️ **THE LAST "THE SEND SUCCEEDED AND IT STILL CANNOT WORK" CASE (§231).**
    Meta encrypts a data-exchange payload with whatever public key is registered
    against the number the flow was SENT from. With none registered, the flow
    message is accepted, the diner taps it, our endpoint cannot decrypt the
    request — `app/api/flows.py` logs "flow request could not be decrypted" —
    and the diner sees "Something went wrong". Nothing failed on the way out, so
    §103's ladder never ran.

    `_provision_flow_key` is best-effort like every other provisioner: it
    catches its own exception, warns, and lets the onboarding finish. So a
    tenant whose key upload was refused gets published, validated, correctly
    endpointed flows that cannot be opened by anyone.

    ⚠️ **AND THIS HAS HAPPENED.** `meta.set_business_encryption`'s own comment
    records it: `app/flow_keys.py` only ever addressed
    `settings.platform_phone_number_id`, so "every restaurant's number held
    nothing and every tracker was undecryptable from the day it was
    provisioned". That was months before anyone noticed, because a tracker is
    secondary. The checkout is not.

    ⚠️ **ONLY FOR THE FOUR FLOWS THAT HAVE AN ENDPOINT.** The static cart,
    customize and `menu_picker` forms carry their data in the send payload and
    are never decrypted, so a missing key costs them nothing — declining them
    would take away surfaces that work.
    """
    return getattr(account, "flow_key_uploaded_at", None) is None


def record_flow_status(account, attr: str, status: str | None) -> None:
    """Remember what Meta said `attr`'s flow is. Called wherever that is learnt.

    ⚠️ **A NEW DICT, NOT A MUTATION.** `flow_status` is a plain `JSONColumn`
    rather than a `MutableDict`, so SQLAlchemy does not see an in-place
    `dict[key] = value` and the UPDATE is silently never issued. That is the
    same trap `DinerSession.pending_flow` documents, and the reason every slot
    writer in `app/chat/navigation.py` reassigns.
    """
    if not status:
        return
    status = str(status).upper()
    current = dict(getattr(account, "flow_status", None) or {})
    if current.get(attr) == status:
        return
    current[attr] = status
    account.flow_status = current
    log.info(
        "restaurant %s: %s is %s",
        getattr(account, "restaurant_id", None), attr, status,
    )


def forget_flow_status(account, attr: str) -> None:
    """Drop a stale record — the id it described is being replaced.

    A re-provisioned flow is a NEW object whose status starts at DRAFT, so
    carrying the old one forward would say PUBLISHED about something that has
    never been published. Called wherever a `_provision_*` nulls its column.
    """
    current = dict(getattr(account, "flow_status", None) or {})
    if current.pop(attr, None) is not None:
        account.flow_status = current
