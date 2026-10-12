"""A flow we know is a DRAFT is not sent, because a DRAFT renders for nobody.

⚠️ **THIS IS THE GAP BETWEEN "ONBOARDED" AND "WORKS FOR DINERS" (§228).**
`activate()` provisions all seven flows the moment an account goes live, and
`ensure_order_flow` deliberately never publishes — `publish_flow` has exactly
one caller, the `flows publish` CLI behind the workflow gated on typing PUBLISH.
So every newly onboarded restaurant has seven DRAFT flows.

A DRAFT is delivered only to a WhatsApp number belonging to a Meta account
holding a role on the app. Every other recipient gets an accepted API response,
a message id, and **silence** — and a send that succeeds is the one outcome
§103's ladder cannot route around. Every other refusal in these functions
(`not_enabled`, `not_provisioned`, `no_dishes`) falls through to a surface that
works; this case had no refusal at all, so the diner got a form that does
nothing and the working fallback never ran.

⚠️ **AND SILENCE IS NOT A DRAFT.** Every account predates `flow_status`, so an
unrecorded flow must still be sent — declining on "we have not looked" would
have switched off the live tenant's working forms.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.chat import table_flow
from app.chat.flow_publish import known_draft
from app.models.table import RestaurantTable

from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio

#: A number that HAS a Flow encryption key registered. §231 declines every
#: endpoint-backed flow without one, because Meta encrypts the exchange with
#: whatever key the sending number holds and nothing can read it otherwise.
_KEYED = datetime(2026, 10, 1, tzinfo=UTC)

ALICE = DINER


def _account(status=None, **ids):
    return SimpleNamespace(
        restaurant_id=15, flow_status=status, **ids,
    )


@pytest.fixture
async def seated(db, restaurant, monkeypatch):
    """A restaurant with dine-in on, one table, and Alice sitting at it.

    The same fixture `test_table_flow.py` declares. Duplicated rather than
    imported: a fixture reaching across test modules is the thing conftest is
    for, and this one is three lines.
    """
    from app.core.config import settings
    from app.dine_in import sittings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    restaurant.dine_in_enabled = True
    row = RestaurantTable(restaurant_id=restaurant.id, code="TBLK7M2P", label="7")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await sittings.open_at(db, row, ALICE, display_name="Alice")
    return row


# ------------------------------------------------------------ the predicate


def test_only_a_recorded_non_published_status_counts_as_a_draft():
    for state in ("DRAFT", "DEPRECATED", "BLOCKED"):
        account = _account({"table_flow_id": state}, table_flow_id="f")
        assert known_draft(account, "table_flow_id") is True, state

    published = _account({"table_flow_id": "PUBLISHED"}, table_flow_id="f")
    assert known_draft(published, "table_flow_id") is False


def test_an_unrecorded_flow_is_not_treated_as_a_draft():
    """⚠️ THE ASSERTION THAT KEEPS THIS ADDITIVE. Declining on silence would
    have stopped every form the live tenant was successfully sending — all of
    restaurant 15's flows are unrecorded and all of them work."""
    assert known_draft(_account(None, table_flow_id="f"), "table_flow_id") is False
    assert known_draft(_account({}, table_flow_id="f"), "table_flow_id") is False
    # Another flow's status says nothing about this one.
    other = _account({"cart_flow_id": "DRAFT"}, table_flow_id="f")
    assert known_draft(other, "table_flow_id") is False


# --------------------------------------------------- the dine-in form itself


async def test_a_newly_onboarded_restaurant_falls_back_instead_of_sending_a_draft(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **THE WHOLE POINT: THE TABLE GETS A WORKING MENU, NOT A DEAD FORM.**

    This is the state every restaurant is in the moment it goes live: ids set,
    flows provisioned, nothing published. Before §228 `offer` built and sent the
    form, Meta accepted it, and the diner saw a card that would not open.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "DRAFT"},
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is None, (
        "a draft form renders for nobody; the chat path is the honest answer"
    )


async def test_the_refusal_is_counted_so_it_stays_answerable(
    db, restaurant, menu, seated, monkeypatch
):
    """§68's rule: falling back is correct, falling back for a reason nobody can
    name is not. `draft` is its own reason, distinct from `not_provisioned`."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    seen: list[tuple[str, str, int]] = []

    from app.chat import navigation

    monkeypatch.setattr(
        navigation, "_flow_skipped",
        lambda flow, reason, rid: seen.append((flow, reason, rid)),
    )
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "DRAFT"},
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert ("table_flow", "draft", restaurant.id) in seen


async def test_a_published_flow_is_still_sent(
    db, restaurant, menu, seated, monkeypatch
):
    """The decline must be narrow. A tenant whose flow IS published must be
    unaffected, or §228 becomes an outage."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "PUBLISHED"},
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is not None


async def test_an_unrecorded_tenant_is_still_sent_the_form(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ ADDITIVE. Restaurant 15's flows are all unrecorded, and they work."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id, flow_status=None,
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is not None


# ------------------------------------- no encryption key, no exchange (§231)


async def test_a_number_with_no_flow_key_declines_instead_of_sending(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **THE LAST "THE SEND SUCCEEDED AND IT STILL CANNOT WORK" CASE.**

    Meta encrypts a data-exchange payload with whatever public key is registered
    against the number the flow was SENT from. With none registered the message
    is accepted, the diner taps it, and `app/api/flows.py` logs "flow request
    could not be decrypted" while the diner reads "Something went wrong".
    Nothing failed on the way out, so §103's ladder never ran.

    `_provision_flow_key` is best-effort like every provisioner — it catches,
    warns, and lets the onboarding finish — so a tenant whose key upload was
    refused gets published, validated, correctly endpointed flows that nobody
    can open.

    ⚠️ **AND THIS HAS HAPPENED.** `set_business_encryption`'s own comment: "every
    restaurant's number held nothing and every tracker was undecryptable from
    the day it was provisioned."
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "PUBLISHED"},
        flow_key_uploaded_at=None,
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is None, (
        "a form nothing can decrypt must not be sent"
    )


async def test_the_key_refusal_is_counted_apart_from_the_others(
    db, restaurant, menu, seated, monkeypatch
):
    """§68: `no_key` is its own cause. "Not provisioned" and "nobody can decrypt
    it" have different fixes, and a single counter cannot tell them apart."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    seen: list[tuple[str, str, int]] = []

    from app.chat import navigation

    monkeypatch.setattr(
        navigation, "_flow_skipped",
        lambda flow, reason, rid: seen.append((flow, reason, rid)),
    )
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "PUBLISHED"},
        flow_key_uploaded_at=None,
    )

    await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert ("table_flow", "no_key", restaurant.id) in seen


async def test_a_registered_key_sends_as_normal(
    db, restaurant, menu, seated, monkeypatch
):
    """The decline must be narrow — a tenant holding a key is unaffected."""
    from datetime import UTC, datetime

    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "PUBLISHED"},
        flow_key_uploaded_at=datetime.now(UTC),
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is not None
