"""One PayU endpoint, two products, and the prefix that tells them apart.

⚠️ THE DIRECTION THAT MATTERS IS `mk` BEING MISTAKEN FOR `nk`. A subscription
response runs `_apply_consent`, which REGISTERS A TWELVE-MONTH STANDING
INSTRUCTION against the payer. A restaurant buying one ₹1.50-a-head campaign
has agreed to nothing of the sort, and §124 already warns in as many words
about a gateway that "can charge a real card and register a real twelve-month
mandate against a real owner".
"""

from __future__ import annotations

import pytest

from app.billing import service as billing
from app.marketing import audience, campaigns, consent
from app.models.campaign import CampaignStatus
from app.models.marketing_consent import ConsentSource
from app.models.marketing_template import MarketingTemplate
from app.models.order import Order, OrderStatus
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

# `asyncio_mode = auto` in pytest.ini; a module mark would be wrong for the
# synchronous prefix check at the bottom.


@pytest.fixture(autouse=True)
def _crypto(monkeypatch):
    from app.core import crypto
    from app.core.config import settings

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


async def _payable(db, restaurant):
    """A campaign sitting at `awaiting_payment`, exactly as PayU would find it."""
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
    db.add(
        MarketingTemplate(
            restaurant_id=restaurant.id,
            shape_key="offer",
            template_name="nokvo_offer",
            status="APPROVED",
        )
    )
    db.add(
        Order(
            restaurant_id=restaurant.id,
            code="NDPAY001",
            diner_wa_id="919000000001",
            diner_name="Nihar",
            status=OrderStatus.completed,
            subtotal_paise=30_000,
            tax_paise=0,
            delivery_paise=0,
            total_paise=30_000,
        )
    )
    await db.commit()
    await consent.grant(
        db, restaurant.id, "919000000001", source=ConsentSource.checkout
    )

    campaign = await campaigns.create(
        db,
        restaurant.id,
        shape_key="offer",
        message="20% off",
        filters=audience.Filter(),
    )
    return await campaigns.freeze(db, campaign)


def _form(txnid: str, **over) -> dict:
    """A VERIFIED verdict, in the neutral shape `apply_response` reads.

    ⚠️ NOT CASHFREE'S WIRE FORMAT, AND DELIBERATELY SO. The translation from
    their webhook lives in `api/billing.py:_verdict_from` and from their polling
    API in `reconciler._as_verdict`; this tests the STATE MACHINE, which sees
    one shape from both. No signature either — `apply_response` is only ever
    reached after `cashfree.verify_webhook` has accepted the bytes, and
    re-signing here would test the verifier twice.
    """
    fields = {
        "txnid": txnid,
        "status": "SUCCESS",
        "payment_id": "403993715524582001",
        "amount": "1.50",
        "instrument": "UPI",
    }
    fields.update(over)
    return fields


async def test_a_campaign_payment_marks_the_campaign_paid(db, restaurant):
    campaign = await _payable(db, restaurant)

    await billing.apply_response(db, _form(campaign.txnid))

    await db.refresh(campaign)
    assert campaign.status is CampaignStatus.paid
    assert campaign.gateway_payment_id == "403993715524582001"


async def test_a_campaign_payment_never_registers_a_mandate(db, restaurant):
    """⚠️ THE WHOLE REASON FOR THE PREFIX.

    `apply_response` returns a `Subscription` for the subscription path. A
    campaign must come back None having touched no subscription at all.
    """
    campaign = await _payable(db, restaurant)

    result = await billing.apply_response(db, _form(campaign.txnid))

    assert result is None


async def test_a_failed_payment_leaves_it_payable(db, restaurant):
    """⚠️ ONLY `success` PAYS. A campaign sent on a pending payment is a
    campaign NOKVO funded."""
    campaign = await _payable(db, restaurant)

    await billing.apply_response(
        db, _form(campaign.txnid, status="FAILED", reason="card declined")
    )

    await db.refresh(campaign)
    assert campaign.status is CampaignStatus.awaiting_payment
    assert "card declined" in (campaign.last_error or "")


async def test_a_pending_payment_does_not_send(db, restaurant):
    campaign = await _payable(db, restaurant)

    await billing.apply_response(db, _form(campaign.txnid, status="PENDING"))

    await db.refresh(campaign)
    assert campaign.status is CampaignStatus.awaiting_payment


async def test_an_unknown_campaign_txnid_is_ignored_not_raised(db, restaurant):
    """PayU retries anything it is told failed, so an unknown id must not 500."""
    await billing.apply_response(db, _form("mk999-2609-deadbeef"))


async def test_the_webhook_is_idempotent(db, restaurant):
    """PayU delivers more than once, and the browser return lands too."""
    campaign = await _payable(db, restaurant)

    await billing.apply_response(db, _form(campaign.txnid))
    await db.refresh(campaign)
    first = campaign.paid_at

    await billing.apply_response(
        db, _form(campaign.txnid, payment_id="a-second-id")
    )
    await db.refresh(campaign)

    assert campaign.paid_at == first
    assert campaign.gateway_payment_id == "403993715524582001"


def test_the_prefixes_do_not_overlap():
    assert campaigns.is_campaign_txnid("mk7-2609-abcd1234")
    assert not campaigns.is_campaign_txnid("nk7-2609-abcd1234")
    assert not campaigns.is_campaign_txnid("")
    assert not campaigns.is_campaign_txnid(None)
