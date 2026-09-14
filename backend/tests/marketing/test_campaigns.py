"""Composing, freezing, paying and sending a campaign.

⚠️ THE TWO PROPERTIES EVERYTHING ELSE HANGS OFF, and both are tested here:

    the number quoted is the number charged AND the number in the send list
    consent beats the snapshot, always, even after the money is taken
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.marketing import audience, campaigns, consent, pricing
from app.marketing.sender import CampaignSender
from app.models.campaign import Campaign, CampaignStatus, RecipientStatus
from app.models.marketing_consent import ConsentSource
from app.models.marketing_template import MarketingTemplate
from app.models.order import Order, OrderStatus
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

# `pytest.ini` sets `asyncio_mode = auto`; a module-level mark would only be
# wrong for the synchronous pricing tests below.


class Recorder:
    """A channel that records what it was asked to send."""

    def __init__(self, fail_for: set[str] | None = None):
        self.sent: list[dict] = []
        self.fail_for = fail_for or set()

    async def send(self, payload):
        from app.channels.base import SendError

        if payload["to"] in self.fail_for:
            raise SendError("Meta said no")
        self.sent.append(payload)
        return f"wamid.C{len(self.sent)}"

    async def mark_read(self, message_id):
        pass


@pytest.fixture(autouse=True)
def _crypto(monkeypatch):
    from app.core import crypto

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _on_a_marketing_plan(db, restaurant, plan_code="marketing_3"):
    """⚠️ MARKETING IS A PAID UNLOCK, so a fixture without a subscription is
    refused — which is the gate working, not the fixture being wrong."""
    from app.models.subscription import Subscription, SubscriptionStatus

    db.add(
        Subscription(
            restaurant_id=restaurant.id,
            plan_code=plan_code,
            term_months=3,
            status=SubscriptionStatus.active,
        )
    )
    await db.commit()


async def _setup(db, restaurant, *, diners=3, approved=("offer",)):
    """A restaurant with an approved template and `diners` opted-in customers."""
    from app.core import crypto

    await _on_a_marketing_plan(db, restaurant)

    db.add(
        WhatsAppAccount(
            restaurant_id=restaurant.id,
            provider=ChannelProvider.meta_cloud,
            status=ConnectionStatus.live,
            phone_number_id="pnid-1",
            waba_id="waba-1",
            credentials_encrypted=crypto.encrypt_json({"access_token": "tok"}),
        )
    )
    for key in approved:
        db.add(
            MarketingTemplate(
                restaurant_id=restaurant.id,
                shape_key=key,
                template_name=f"nokvo_{key}",
                status="APPROVED",
            )
        )
    wa_ids = []
    for i in range(diners):
        wa_id = f"9190000000{i:02d}"
        wa_ids.append(wa_id)
        db.add(
            Order(
                restaurant_id=restaurant.id,
                code=f"NDCAMP{i:03d}",
                diner_wa_id=wa_id,
                diner_name=f"Diner{i}",
                status=OrderStatus.completed,
                subtotal_paise=30_000,
                tax_paise=0,
                delivery_paise=0,
                total_paise=30_000,
            )
        )
    await db.commit()
    for wa_id in wa_ids:
        await consent.grant(
            db, restaurant.id, wa_id, source=ConsentSource.checkout
        )
    return wa_ids


async def _recipient_count(db, campaign) -> int:
    """⚠️ A QUERY, NOT `campaign.recipients`. The relationship lazy-loads, and a
    lazy load on an AsyncSession raises `MissingGreenlet`."""
    from sqlalchemy import func, select

    from app.models.campaign import CampaignRecipient

    return int(
        (
            await db.execute(
                select(func.count(CampaignRecipient.id)).where(
                    CampaignRecipient.campaign_id == campaign.id
                )
            )
        ).scalar_one()
    )


async def _draft(db, restaurant, message="20% off this weekend"):
    return await campaigns.create(
        db,
        restaurant.id,
        shape_key="offer",
        message=message,
        filters=audience.Filter(),
    )


# ------------------------------------------------------------------ pricing


def test_the_quote_is_recipients_times_the_rate():
    quote = pricing.quote(1_000)

    assert quote.price_paise_each == 150
    assert quote.amount_paise == 150_000
    assert quote.rupees == "₹1,500.00"


def test_a_price_at_or_below_cost_is_refused(monkeypatch):
    """⚠️ SELLING UNDER META'S LANDED COST IS NOT A PROMOTION.

    It is paying diners' message costs on a restaurant's behalf, at a volume
    the restaurant chooses.
    """
    monkeypatch.setattr(settings, "marketing_price_paise", 100)
    monkeypatch.setattr(settings, "marketing_cost_floor_paise", 102)

    with pytest.raises(pricing.PriceRefused):
        pricing.quote(10)


def test_an_empty_audience_is_not_a_campaign():
    with pytest.raises(pricing.NothingToSend):
        pricing.quote(0)


def test_an_absurd_audience_is_refused():
    """A guard against one click costing five figures."""
    with pytest.raises(pricing.NothingToSend):
        pricing.quote(pricing.MAX_RECIPIENTS + 1)


# --------------------------------------------------------------- composing


async def test_an_unapproved_shape_cannot_be_composed_against(db, restaurant):
    """⚠️ THE CATALOGUE IS WHAT EXISTS; `sendable` IS WHAT META ALLOWS."""
    await _setup(db, restaurant, approved=())

    with pytest.raises(campaigns.CampaignError):
        await _draft(db, restaurant)


async def test_an_empty_message_is_refused(db, restaurant):
    await _setup(db, restaurant)

    with pytest.raises(campaigns.CampaignError):
        await _draft(db, restaurant, message="   ")


# ----------------------------------------------------------------- freezing


async def test_freezing_fixes_the_audience_and_the_price(db, restaurant):
    await _setup(db, restaurant, diners=3)
    campaign = await _draft(db, restaurant)

    await campaigns.freeze(db, campaign)

    assert campaign.status is CampaignStatus.awaiting_payment
    assert campaign.recipients_quoted == 3
    assert campaign.amount_paise == 3 * 150
    assert await _recipient_count(db, campaign) == 3


async def test_the_quote_does_not_move_when_the_audience_does(db, restaurant):
    """⚠️ THE POINT OF FREEZING.

    Somebody opts out after the price is fixed. The campaign still says what it
    said — and the send path is what refuses to message them.
    """
    wa_ids = await _setup(db, restaurant, diners=3)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)

    await consent.opt_out(db, wa_ids[0], restaurant_id=restaurant.id)

    assert campaign.recipients_quoted == 3
    assert campaign.amount_paise == 450


async def test_a_frozen_campaign_cannot_be_re_priced(db, restaurant):
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)

    with pytest.raises(campaigns.CampaignError):
        await campaigns.freeze(db, campaign)


async def test_a_template_paused_before_payment_stops_the_freeze(db, restaurant):
    """Refusing here costs a sentence; refusing after payment costs money."""
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)

    row = (
        await db.execute(
            __import__("sqlalchemy").select(MarketingTemplate).where(
                MarketingTemplate.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    row.status = "PAUSED"
    await db.commit()

    with pytest.raises(campaigns.CampaignError):
        await campaigns.freeze(db, campaign)


async def test_the_txnid_says_it_is_a_campaign(db, restaurant):
    """⚠️ THE `mk` PREFIX IS HOW THE PAYU WEBHOOK TELLS THE TWO APART."""
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)

    assert campaign.txnid.startswith(f"mk{campaign.id}-")
    assert campaigns.is_campaign_txnid(campaign.txnid)
    assert not campaigns.is_campaign_txnid("nk7-2609-abcd")


# ------------------------------------------------------------------ payment


async def test_payment_is_idempotent(db, restaurant):
    """PayU delivers a webhook more than once, and the browser returns too."""
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)

    await campaigns.mark_paid(db, campaign, payment_id="pay-1")
    first = campaign.paid_at
    await campaigns.mark_paid(db, campaign, payment_id="pay-2")

    assert campaign.paid_at == first
    assert campaign.gateway_payment_id == "pay-1"


async def test_an_unpaid_campaign_can_be_cancelled_and_its_rows_go(db, restaurant):
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)

    await campaigns.cancel(db, campaign)

    assert campaign.status is CampaignStatus.cancelled
    assert await _recipient_count(db, campaign) == 0


async def test_a_paid_campaign_cannot_be_cancelled(db, restaurant):
    await _setup(db, restaurant)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)
    await campaigns.mark_paid(db, campaign, payment_id="p")

    with pytest.raises(campaigns.CampaignError):
        await campaigns.cancel(db, campaign)


# ------------------------------------------------------------------ sending


async def _paid(db, restaurant, **kw):
    await _setup(db, restaurant, **kw)
    campaign = await _draft(db, restaurant)
    await campaigns.freeze(db, campaign)
    await campaigns.mark_paid(db, campaign, payment_id="pay-1")
    return campaign


async def test_a_paid_campaign_sends_to_everyone_frozen(db, sessions, restaurant):
    campaign = await _paid(db, restaurant, diners=3)
    channel = Recorder()

    sender = CampaignSender(sessions, channel=channel)
    await sender.drain_once()
    await sender.drain_once()

    assert len(channel.sent) == 3
    assert all(p["type"] == "template" for p in channel.sent)


async def test_consent_withdrawn_after_payment_still_wins(
    db, sessions, restaurant
):
    """⚠️ THE MOST IMPORTANT TEST IN THIS FILE.

    The restaurant paid for three messages. One diner replied STOP before the
    loop reached them. They are NOT messaged — the money does not buy back a
    withdrawn consent — and the unspent amount is credited.
    """
    campaign = await _paid(db, restaurant, diners=3)
    await consent.opt_out(db, "919000000000", restaurant_id=restaurant.id)
    channel = Recorder()

    sender = CampaignSender(sessions, channel=channel)
    await sender.drain_once()
    await sender.drain_once()

    assert [p["to"] for p in channel.sent] == ["919000000001", "919000000002"]

    await db.refresh(campaign)
    counts = await campaigns.progress(db, campaign)
    assert counts["skipped_opted_out"] == 1
    assert campaign.credited_paise == 150


async def test_a_refused_send_is_credited_not_retried(db, sessions, restaurant):
    """⚠️ A TEMPLATE REFUSAL WILL STILL BE TRUE IN FIVE MINUTES.

    Retrying spends the restaurant's money on the same refusal.
    """
    campaign = await _paid(db, restaurant, diners=2)
    channel = Recorder(fail_for={"919000000000"})

    sender = CampaignSender(sessions, channel=channel)
    await sender.drain_once()
    await sender.drain_once()

    await db.refresh(campaign)
    assert campaign.sent_count == 1
    assert campaign.failed_count == 1
    assert campaign.credited_paise == 150


async def test_the_bot_switch_pauses_rather_than_skips(db, sessions, restaurant):
    """⚠️ AN OWNER WHO TURNED THE BOT OFF HAS TAKEN THEIR WHATSAPP BACK.

    The messages are paid for and nobody asked for a refund, so they wait.
    """
    campaign = await _paid(db, restaurant, diners=2)
    account = (
        await db.execute(
            __import__("sqlalchemy").select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    account.bot_enabled = False
    await db.commit()

    channel = Recorder()
    await CampaignSender(sessions, channel=channel).drain_once()

    assert channel.sent == []
    await db.refresh(campaign)
    counts = await campaigns.progress(db, campaign)
    assert counts["pending"] == 2, "the messages wait rather than being skipped"


async def test_the_weekly_cap_protects_the_number(db, sessions, restaurant, monkeypatch):
    """⚠️ THE QUALITY RATING IS SHARED WITH ORDERING AND SIGN-IN CODES."""
    monkeypatch.setattr(settings, "marketing_max_per_diner_per_week", 1)

    first = await _paid(db, restaurant, diners=1)
    channel = Recorder()
    sender = CampaignSender(sessions, channel=channel)
    await sender.drain_once()
    await sender.drain_once()
    assert len(channel.sent) == 1

    second = await _draft(db, restaurant, message="another one")
    await campaigns.freeze(db, second)
    await campaigns.mark_paid(db, second, payment_id="p2")

    channel2 = Recorder()
    sender2 = CampaignSender(sessions, channel=channel2)
    await sender2.drain_once()
    await sender2.drain_once()

    assert channel2.sent == []
    await db.refresh(second)
    assert second.credited_paise == 150


async def test_credit_is_applied_to_the_next_campaign(db, sessions, restaurant):
    """Unspent money comes back as credit rather than as a refund rail."""
    await _paid(db, restaurant, diners=2)
    await consent.opt_out(db, "919000000000", restaurant_id=restaurant.id)
    sender = CampaignSender(sessions, channel=Recorder())
    await sender.drain_once()
    await sender.drain_once()

    assert await campaigns.available_credit(db, restaurant.id) == 150

    nxt = await _draft(db, restaurant, message="next")
    await campaigns.freeze(db, nxt)

    # One remaining consented diner at ₹1.50, less ₹1.50 of credit.
    assert nxt.recipients_quoted == 1
    assert nxt.credit_applied_paise == 150
    assert nxt.amount_paise == 0


async def test_a_finished_campaign_reports_what_happened(db, sessions, restaurant):
    campaign = await _paid(db, restaurant, diners=2)
    sender = CampaignSender(sessions, channel=Recorder())
    await sender.drain_once()
    await sender.drain_once()

    await db.refresh(campaign)
    assert campaign.status is CampaignStatus.sent
    assert campaign.sent_count == 2
    assert campaign.finished_at is not None


async def test_the_message_carries_the_owners_words_and_the_diners_name(
    db, sessions, restaurant
):
    await _paid(db, restaurant, diners=1)
    channel = Recorder()
    await CampaignSender(sessions, channel=channel).drain_once()

    params = [
        p["text"] for p in channel.sent[0]["template"]["components"][0]["parameters"]
    ]
    assert params == ["Diner0", restaurant.name, "20% off this weekend"]
