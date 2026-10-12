"""Whether a flow is published is a per-tenant fact, and the send path reads it.

⚠️ **THE BUG THIS FILE IS ABOUT WOULD HAVE BROKEN THE NEXT RESTAURANT
ONBOARDED, NOT THE CURRENT ONE (§226).** `ordering_table_flow_published` is a
deployment-wide boolean and it decided `mode: draft` for every send. A Flow
object belongs to one WABA, `ensure_order_flow` creates every one as a DRAFT,
and publishing is deliberate per tenant — so the flag can only be right on a
deployment whose tenants are all in the same state, which is a deployment with
one tenant.

Production has that flag true. A new tenant's flows are born DRAFT. Meta's
answer to the mismatch is `(#131009) Sending a flow in a draft state requires
setting the mode to 'draft'` — the send fails, the diner gets the covering text
and no form. That is the symptom README §223 started from, and restaurant 16
would have had it on day one.
"""

from __future__ import annotations

from types import SimpleNamespace


from app.chat.flow_publish import (
    forget_flow_status,
    published_flow,
    record_flow_status,
)




def _account(**status) -> SimpleNamespace:
    return SimpleNamespace(restaurant_id=15, flow_status=dict(status) or None)


# ------------------------------------------------------------ the predicate


def test_an_unobserved_flow_falls_back_to_the_deployment_flag():
    """⚠️ **"NOT OBSERVED" IS NOT "DRAFT", AND CONFLATING THEM IS A CUTOVER.**

    Every existing account has an empty `flow_status`, so defaulting to DRAFT
    would change what every tenant is sent the moment this deploys — and for the
    one tenant whose flows ARE published that means `mode: draft` on a live
    flow, which delivers to nobody but role-holders with an accepted API
    response and a message id. Silent, which is worse than refused.
    """
    account = _account()

    assert published_flow(account, "table_flow_id", default=True) is True
    assert published_flow(account, "table_flow_id", default=False) is False


def test_a_recorded_status_beats_the_deployment_flag_both_ways():
    """The whole point: the tenant's own answer wins over the deployment's."""
    published = _account(table_flow_id="PUBLISHED")
    draft = _account(table_flow_id="DRAFT")

    # The live hazard: the flag says published, this tenant's flow is not.
    assert published_flow(draft, "table_flow_id", default=True) is False
    # And the inverse, which fails silently rather than loudly.
    assert published_flow(published, "table_flow_id", default=False) is True


def test_each_flow_is_asked_about_separately():
    """⚠️ ONE TENANT IS ROUTINELY IN TWO STATES AT ONCE. §224 left restaurant
    15 with a PUBLISHED table flow and a DRAFT tracker on the same account, so a
    per-account boolean would have been the same bug one level down."""
    account = _account(table_flow_id="PUBLISHED", tracking_flow_id="DRAFT")

    assert published_flow(account, "table_flow_id", default=False) is True
    assert published_flow(account, "tracking_flow_id", default=True) is False


def test_anything_that_is_not_published_is_not_published():
    """DEPRECATED and BLOCKED open for nobody either, and neither is DRAFT's
    spelling. Only `PUBLISHED` counts as published."""
    for state in ("DRAFT", "DEPRECATED", "BLOCKED", "THROTTLED", ""):
        account = _account(table_flow_id=state)
        assert published_flow(account, "table_flow_id", default=True) is False, state


# -------------------------------------------------------------- the recorder


def test_recording_reassigns_rather_than_mutating():
    """⚠️ **AN IN-PLACE `dict[key] = value` IS AN UPDATE SQLALCHEMY NEVER
    ISSUES.** `flow_status` is a plain JSON column, not a `MutableDict`, so a
    mutation is invisible to the session and the write is silently lost — the
    trap `DinerSession.pending_flow` documents and every slot writer in
    `navigation.py` avoids the same way.
    """
    account = _account(table_flow_id="DRAFT")
    before = account.flow_status

    record_flow_status(account, "table_flow_id", "PUBLISHED")

    assert account.flow_status is not before, "mutated in place; the UPDATE is lost"
    assert account.flow_status["table_flow_id"] == "PUBLISHED"


def test_recording_nothing_is_not_recording_draft():
    """`ensure_order_flow` can answer without a status. Writing None as a status
    would claim an observation nobody made."""
    account = _account()

    record_flow_status(account, "table_flow_id", None)

    assert published_flow(account, "table_flow_id", default=True) is True


def test_a_replaced_flow_does_not_inherit_the_old_ones_status():
    """⚠️ **THE RECORD DESCRIBES AN OBJECT, AND A NAME BUMP MINTS A NEW ONE.**
    A re-provisioned flow starts at DRAFT; carrying PUBLISHED forward would say
    it is live when it has never been published, which is the loud failure."""
    account = _account(table_flow_id="PUBLISHED")

    forget_flow_status(account, "table_flow_id")

    assert published_flow(account, "table_flow_id", default=False) is False
    assert "table_flow_id" not in (account.flow_status or {})
