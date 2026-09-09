"""A coexistence restaurant changing phone, and coming back.

WHY THIS EXISTS. When a restaurant onboarded through Coexistence changes
handset, reinstalls the WhatsApp Business app or re-registers its number, Meta
detaches the Cloud API companion on its own and reattaches it once
registration finishes. Meta documents that Cloud API sends FAIL throughout.

Without handling, that window is invisible: a burst of send errors, no state
anywhere explaining them, and every diner message in those minutes unanswered
for no legible reason. The owner did nothing wrong and nothing is broken —
which is precisely why it must not look like breakage.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api.webhooks import handle_account_updates
from app.models import Restaurant
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
    WhatsAppAccountEvent,
)

pytestmark = pytest.mark.asyncio

WABA = "2898149430536395"


@pytest.fixture(autouse=True)
def _webhook_session(monkeypatch, sessions):
    """`handle_account_updates` opens its own session — see test_menu_import."""
    monkeypatch.setattr("app.api.webhooks.SessionLocal", sessions)


@pytest.fixture
async def account(db):
    restaurant = Restaurant(slug="deccan-dum", name="Deccan Dum")
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)

    row = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live,
        waba_id=WABA,
        phone_number_id="pnid-1",
        platform_type="SMB_APP",
        credentials_encrypted="x",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _event(event: str, waba: str = WABA) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": waba,
            "time": 1787900000,
            "changes": [{"field": "account_update", "value": {"event": event}}],
        }],
    }


async def test_offboarding_pauses_sending(db, account):
    """THE POINT. `reconnecting` is absent from ACTIVE, so `can_send` is False
    and the registry hands back a NullChannel — no new check anywhere."""
    assert account.can_send is True

    await handle_account_updates(_event("ACCOUNT_OFFBOARDED"))

    await db.refresh(account)
    assert account.status is ConnectionStatus.reconnecting
    assert account.is_active is False
    assert account.can_send is False


async def test_reconnecting_resumes_sending(db, account):
    await handle_account_updates(_event("ACCOUNT_OFFBOARDED"))
    await handle_account_updates(_event("ACCOUNT_RECONNECTED"))

    await db.refresh(account)
    assert account.status is ConnectionStatus.live
    assert account.can_send is True


async def test_both_ends_are_recorded_as_events(db, account):
    """A restaurant that could not send for ten minutes must be explainable
    afterwards, and a status column alone cannot say when or why."""
    await handle_account_updates(_event("ACCOUNT_OFFBOARDED"))
    await handle_account_updates(_event("ACCOUNT_RECONNECTED"))

    events = list((await db.execute(select(WhatsAppAccountEvent))).scalars().all())
    detail = [e.detail.get("event") for e in events if e.detail]
    assert "ACCOUNT_OFFBOARDED" in detail
    assert "ACCOUNT_RECONNECTED" in detail
    assert all(e.actor == "meta:webhook" for e in events)


async def test_a_suspended_account_is_not_moved(db, account):
    """`suspended` means Meta stopped the account and a human must look.

    Quietly promoting it into a waiting state would hide a real problem behind
    a message that says "back in a few minutes".
    """
    account.status = ConnectionStatus.suspended
    await db.commit()

    await handle_account_updates(_event("ACCOUNT_OFFBOARDED"))

    await db.refresh(account)
    assert account.status is ConnectionStatus.suspended


async def test_reconnected_never_promotes_an_account_we_did_not_pause(db, account):
    """Inventing a recovery is worse than missing one."""
    account.status = ConnectionStatus.suspended
    await db.commit()

    await handle_account_updates(_event("ACCOUNT_RECONNECTED"))

    await db.refresh(account)
    assert account.status is ConnectionStatus.suspended


async def test_an_event_for_a_waba_that_is_not_ours_is_ignored(db, account):
    await handle_account_updates(_event("ACCOUNT_OFFBOARDED", waba="9999999999"))

    await db.refresh(account)
    assert account.status is ConnectionStatus.live


async def test_other_account_update_events_are_left_alone(db, account):
    """`account_update` also carries review results, capability changes and the
    PARTNER_ADDED that fires on signup. None are ours to act on here."""
    for event in ("PARTNER_ADDED", "ACCOUNT_VIOLATION", "ACCOUNT_UPDATE"):
        await handle_account_updates(_event(event))

    await db.refresh(account)
    assert account.status is ConnectionStatus.live


async def test_a_malformed_envelope_does_not_raise(db, account):
    for payload in ({}, {"entry": [{}]}, {"entry": [{"id": WABA, "changes": [{}]}]},
                    {"entry": [{"id": "", "changes": [
                        {"field": "account_update",
                         "value": {"event": "ACCOUNT_OFFBOARDED"}}]}]}):
        await handle_account_updates(payload)

    await db.refresh(account)
    assert account.status is ConnectionStatus.live


async def test_reconnecting_marks_the_flow_key_for_re_upload(db, account):
    """⚠️ META INVALIDATES THE FLOW KEY WHEN A NUMBER RE-REGISTERS, and
    Coexistence reonboarding is a re-registration. The key the account holds is
    attached to nothing afterwards, so the tracker would open to a decryption
    error forever with every other signal healthy — the exact shape of the
    original bug.

    The marker is cleared rather than the key re-uploaded inline: this runs in
    a webhook handler with no retry behind it, and `repair_flows` already
    handles a Meta failure without losing the tenant.
    """
    from datetime import UTC, datetime

    from app.onboarding.service import OnboardingService

    account.status = ConnectionStatus.reconnecting
    account.flow_key_uploaded_at = datetime.now(UTC)
    await db.commit()

    await OnboardingService(db, provider=None).reconnected(account, actor="test")

    assert account.status is ConnectionStatus.live
    assert account.flow_key_uploaded_at is None, "the repair must revisit it"
