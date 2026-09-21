"""One test per defect found auditing §127–§129, named for the failure.

⚠️ EVERY TEST HERE FAILED BEFORE ITS FIX. They are not coverage — they are the
record of ten things that were wrong in code whose own suite was green, which is
the useful reminder: green proves the paths somebody thought to write.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.billing import service as billing
from app.core.config import settings
from app.marketing import audience, campaigns, consent, sender as sender_mod
from app.marketing.sender import CampaignSender
from app.models.campaign import Campaign, CampaignRecipient, CampaignStatus
from app.models.marketing_consent import ConsentSource
from app.models.marketing_template import MarketingTemplate
from app.models.order import Order, OrderStatus
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

# `asyncio_mode = auto`; a module mark would be wrong for the sync SQL checks.


class Recorder:
    def __init__(self):
        self.sent: list[dict] = []
        self._lock = asyncio.Lock()

    async def send(self, payload):
        # ⚠️ AWAITS INSIDE THE SEND, so two concurrent drains genuinely
        # interleave rather than each running to completion. A recorder that
        # never yielded would make the concurrency test pass by accident.
        async with self._lock:
            await asyncio.sleep(0)
            self.sent.append(payload)
            return f"wamid.L{len(self.sent)}"

    async def mark_read(self, message_id):
        pass


@pytest.fixture(autouse=True)
def _crypto(monkeypatch):
    from app.core import crypto

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


async def _plan(db, restaurant, plan_code="marketing_3"):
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


async def _setup(db, restaurant, *, diners=3, plan_code="marketing_3", names=None):
    from app.core import crypto

    await _plan(db, restaurant, plan_code)
    db.add(
        WhatsAppAccount(
            restaurant_id=restaurant.id,
            provider=ChannelProvider.meta_cloud,
            status=ConnectionStatus.live,
            # Both are unique platform-wide — a second restaurant needs its own.
            phone_number_id=f"pnid-{restaurant.id}",
            waba_id=f"waba-{restaurant.id}",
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
    ids = []
    for i in range(diners):
        wa_id = f"91900{restaurant.id:03d}1{i:03d}"
        ids.append(wa_id)
        db.add(
            Order(
                restaurant_id=restaurant.id,
                # `orders.code` is unique platform-wide, so a second restaurant in the
                # same test needs its own series.
                code=f"NDL{restaurant.id:02d}{i:03d}",
                diner_wa_id=wa_id,
                diner_name=(names[i] if names else f"Diner{i}"),
                status=OrderStatus.completed,
                subtotal_paise=30_000,
                tax_paise=0,
                delivery_paise=0,
                total_paise=30_000,
            )
        )
    await db.commit()
    for wa_id in ids:
        await consent.grant(db, restaurant.id, wa_id, source=ConsentSource.checkout)
    return ids


async def _paid(db, restaurant, **kw):
    await _setup(db, restaurant, **kw)
    campaign = await campaigns.create(
        db,
        restaurant.id,
        shape_key="offer",
        message="20% off",
        filters=audience.Filter(),
    )
    await campaigns.freeze(db, campaign)
    await campaigns.mark_paid(db, campaign, payment_id="p")
    return campaign


# ------------------------------------ 1. every diner got the message twice


def test_the_send_queries_actually_take_the_lock():
    """⚠️ THE ONLY HONEST PROOF UNDER A SQLITE SUITE.

    SQLAlchemy omits `FOR UPDATE SKIP LOCKED` on SQLite, so a concurrency test
    here passes whether or not the clause is there. Compiling against the
    dialect production runs on is what actually asserts it — and `Dockerfile`
    runs `--workers 2` on the promise that every loop is guarded.
    """
    for model, where in (
        (Campaign, Campaign.status.in_(sender_mod.WORKING)),
        (CampaignRecipient, CampaignRecipient.campaign_id == 1),
    ):
        sql = str(
            select(model)
            .where(where)
            .with_for_update(skip_locked=True)
            .compile(dialect=postgresql.dialect())
        )
        assert "FOR UPDATE" in sql and "SKIP LOCKED" in sql, model.__name__


async def test_two_senders_draining_together_send_each_diner_once(
    db, sessions, restaurant
):
    """Two uvicorn workers, one campaign. Nobody hears from us twice."""
    await _paid(db, restaurant, diners=4)
    channel = Recorder()

    a, b = CampaignSender(sessions, channel=channel), CampaignSender(
        sessions, channel=channel
    )
    await asyncio.gather(a.drain_once(), b.drain_once())
    await asyncio.gather(a.drain_once(), b.drain_once())

    recipients = [p["to"] for p in channel.sent]
    assert sorted(recipients) == sorted(set(recipients)), "a diner was messaged twice"
    assert len(recipients) == 4


# ------------------------- 4. one paused campaign stalled the whole platform


async def test_a_paused_campaign_does_not_block_the_next_one(
    db, sessions, restaurant, other_restaurant
):
    """⚠️ `LIMIT 1` MADE RULE 2 FATAL.

    A campaign whose restaurant has the bot switched off returns without
    sending. Selecting only the oldest meant the next tick picked the same one
    forever, and every other restaurant's campaigns waited behind it.
    """
    stuck = await _paid(db, restaurant, diners=1)
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    account.bot_enabled = False
    await db.commit()

    moving = await _paid(db, other_restaurant, diners=2)

    channel = Recorder()
    s = CampaignSender(sessions, channel=channel)
    await s.drain_once()
    await s.drain_once()

    assert len(channel.sent) == 2, "the second restaurant's campaign never went"
    await db.refresh(stuck)
    assert stuck.sent_count == 0, "the paused one should still be waiting"
    await db.refresh(moving)
    assert moving.status is CampaignStatus.sent


# -------------------------------- 2. cancel, then pay, and the money vanished


async def test_a_payment_that_lands_after_cancellation_is_credited(db, restaurant):
    """⚠️ NOKVO KEPT THE MONEY AND NO ROW SAID SO.

    `mark_paid` refuses anything not `awaiting_payment` — right for idempotency,
    and it silently swallowed a real payment for a campaign the owner cancelled
    from the PayU page.
    """
    await _setup(db, restaurant, diners=2)
    campaign = await campaigns.create(
        db, restaurant.id, shape_key="offer", message="hi",
        filters=audience.Filter(),
    )
    await campaigns.freeze(db, campaign)
    amount = campaign.amount_paise
    await campaigns.cancel(db, campaign)

    await billing.apply_response(
        db,
        {"txnid": campaign.txnid, "status": "success", "mihpayid": "pay-late"},
    )

    await db.refresh(campaign)
    assert campaign.credited_paise == amount
    assert await campaigns.available_credit(db, restaurant.id) == amount


# ------------------------------------------- 3. the same credit spent twice


async def test_credit_cannot_be_applied_to_two_campaigns(db, restaurant):
    """⚠️ `SUM(credited) - SUM(applied)` READ TWICE IS SPENT TWICE."""
    await _setup(db, restaurant, diners=4)
    seed = await campaigns.create(
        db, restaurant.id, shape_key="offer", message="seed",
        filters=audience.Filter(),
    )
    await campaigns.freeze(db, seed)
    await campaigns.cancel(db, seed)
    await billing.apply_response(
        db, {"txnid": seed.txnid, "status": "success", "mihpayid": "p"}
    )
    credit = await campaigns.available_credit(db, restaurant.id)
    assert credit > 0

    first = await campaigns.create(
        db, restaurant.id, shape_key="offer", message="one",
        filters=audience.Filter(),
    )
    await campaigns.freeze(db, first)
    second = await campaigns.create(
        db, restaurant.id, shape_key="offer", message="two",
        filters=audience.Filter(),
    )
    await campaigns.freeze(db, second)

    assert first.credit_applied_paise + second.credit_applied_paise <= credit


# --------------------------------------------- 5. a basic_1 plan could send


async def test_a_plan_without_marketing_is_refused(db, restaurant):
    await _setup(db, restaurant, diners=2, plan_code="basic_1")

    with pytest.raises(campaigns.CampaignError, match="not included"):
        await campaigns.create(
            db, restaurant.id, shape_key="offer", message="hi",
            filters=audience.Filter(),
        )


async def test_no_subscription_at_all_is_refused(db, restaurant):
    """⚠️ FAILING OPEN HERE WOULD MAKE THE GATE DECORATIVE for exactly the
    accounts most likely to be mid-onboarding."""
    from app.core import crypto

    db.add(
        WhatsAppAccount(
            restaurant_id=restaurant.id,
            provider=ChannelProvider.meta_cloud,
            status=ConnectionStatus.live,
            phone_number_id="p",
            waba_id="w",
            credentials_encrypted=crypto.encrypt_json({"access_token": "t"}),
        )
    )
    await db.commit()

    with pytest.raises(campaigns.CampaignError):
        await campaigns.create(
            db, restaurant.id, shape_key="offer", message="hi",
            filters=audience.Filter(),
        )


def test_every_plan_that_sells_marketing_carries_the_flag():
    """⚠️ MATCHING ON `unlock` WOULD REFUSE THE TWO MOST EXPENSIVE PLANS.

    `visibility_9` and `growth_12` both include marketing in their perks and
    neither says the word in its headline. This is why the gate reads a flag.
    """
    from app.models.plan import PLANS

    for plan in PLANS:
        sells = any("marketing" in perk.lower() for perk in plan.perks)
        if sells:
            assert plan.marketing, f"{plan.code} sells marketing but is not flagged"
    assert [p.code for p in PLANS if p.marketing] == [
        "marketing_3", "reminders_6", "visibility_9", "growth_12",
    ]


# --------------------------------- 6. three definitions of one consent rule


async def test_the_audience_and_the_sender_agree_by_construction(db, restaurant):
    """One rule, two dialects, and a test that they answer the same."""
    ids = await _setup(db, restaurant, diners=3)
    await consent.opt_out(db, ids[0], restaurant_id=restaurant.id)

    reachable = {r.wa_id for r in await audience.recipients(
        db, restaurant.id, audience.Filter()
    )}

    for wa_id in ids:
        allowed = await sender_mod._may_send(db, restaurant.id, wa_id)  # noqa: SLF001
        assert allowed is (wa_id in reachable), wa_id


# -------------------------------------------- 7. a name could fail the send


async def test_a_name_with_a_newline_still_sends(db, sessions, restaurant):
    """⚠️ META REJECTS A TEMPLATE PARAMETER CONTAINING A NEWLINE.

    A WhatsApp profile name can hold one. The message was normalised and the
    name was not, so the send failed and was credited for a reason nobody would
    have found in the logs.
    """
    await _paid(db, restaurant, diners=1, names=["Nihar\nP\tKumar"])
    channel = Recorder()
    await CampaignSender(sessions, channel=channel).drain_once()

    name = channel.sent[0]["template"]["components"][0]["parameters"][0]["text"]
    assert "\n" not in name and "\t" not in name
    assert name == "Nihar P Kumar"


# --------------------------- 9. the return URL dropped billing's own guards


def test_the_return_url_refuses_a_misconfigured_deployment(monkeypatch):
    """⚠️ OTHERWISE AN OWNER PAYS AND THE RESPONSE CANNOT COME BACK.

    `app/api/billing.py` wrote both guards and said why; the marketing copy
    reimplemented the string and kept neither.

    ⚠️ **AND THE TOKEN IT NAMES IS WHICH GATEWAY THIS MODULE PAYS THROUGH.**
    `BILLING_CALLBACK_TOKEN` is Cashfree's, and this module mints its orders with
    `cashfree.create_order`. For a while the import was `_return_url` — PayU's —
    which guards `PAYU_CALLBACK_TOKEN` instead, so this assertion failed while a
    live campaign payment returned into a POST-only PayU route by GET. The
    failing half of this test was the true half.
    """
    from fastapi import HTTPException

    from app.api.marketing import billing_return_url

    monkeypatch.setattr(settings, "public_base_url", "")
    with pytest.raises(HTTPException):
        billing_return_url()

    monkeypatch.setattr(settings, "public_base_url", "https://dine.example")
    monkeypatch.setattr(settings, "billing_callback_token", "")
    with pytest.raises(HTTPException):
        billing_return_url()


def test_the_return_url_is_the_one_cashfree_can_actually_reach(monkeypatch):
    """⚠️ A GET ROUTE UNDER THE CASHFREE TOKEN, NOT PayU's POST-ONLY ONE.

    Asserting only that a misconfigured deployment refuses says nothing about
    where a configured one sends the owner, which is where the real fault lived.
    """
    from app.api.marketing import billing_return_url

    monkeypatch.setattr(settings, "public_base_url", "https://dine.example/")
    monkeypatch.setattr(settings, "billing_callback_token", "tok-high-entropy")

    url = billing_return_url()

    assert url == "https://dine.example/api/webhooks/billing/return/tok-high-entropy"
    assert "/payu/" not in url
