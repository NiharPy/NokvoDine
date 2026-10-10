"""The payment gate, the checkout form, and PayU's word coming back.

⚠️ THE FILE THAT PROVES §124's CENTRAL CLAIM: a restaurant cannot be connected
to WhatsApp until money has actually moved. The gate is asserted against the
API rather than the frontend on purpose — the wizard's own check is a
convenience, and this is the one that holds when somebody calls the route
directly.

The second half is the return-and-webhook pair. Both carry the same signed field
shape, both converge on one state machine, and the interesting cases are the
ones where a caller is lying or repeating itself.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.billing import payu
from app.core.config import settings
from app.models import (
    ChargeStatus,
    Restaurant,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)
from app.models.user import UserRole
from app.models.whatsapp import WhatsAppAccount
from tests.api.conftest import onboard_body, pay

KEY = "testkey"
SALT = "testsalt"
TOKEN = "callback-token-high-entropy"


@pytest.fixture(autouse=True)
def payu_configured(monkeypatch):
    monkeypatch.setattr(settings, "payu_key", KEY)
    monkeypatch.setattr(settings, "payu_salt", SALT)
    monkeypatch.setattr(settings, "payu_mode", "test")
    monkeypatch.setattr(settings, "payu_callback_token", TOKEN)
    monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")


@pytest.fixture
async def staff(client, make_user, sign_in, graph):
    sign_in(client, await make_user("rep", role=UserRole.superadmin))
    graph.happy()
    return client


async def _create(client, **over) -> dict:
    body = onboard_body(**over)
    for key in ("code", "waba_id", "phone_number_id"):
        body.pop(key, None)
    response = await client.post("/api/admin/restaurants", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def _signed(**over) -> dict:
    """A PayU response that verifies. Signed with the real chain."""
    fields = {
        "txnid": "nk1-2609-abcd",
        "status": "success",
        "mihpayid": "403993715524582001",
        "amount": "7500.00",
        "mode": "UPI",
        "payment_source": "sist",
        "email": "",
        "firstname": "",
        "productinfo": "",
    }
    fields.update(over)
    fields["hash"] = payu.response_hash(fields)
    return fields


# --------------------------------------------------------------- the hard gate


async def test_connecting_whatsapp_is_refused_until_the_restaurant_has_paid(
    staff, db
):
    """⚠️ §124's WHOLE POINT, AS ONE ASSERTION."""
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    assert response.status_code == 409
    # ⚠️ ON THE REMEDY, NOT ON THE PREFIX. §216 changed the opening words from
    # "has not paid" to "cannot connect WhatsApp yet", because a trialling
    # restaurant is refused by neither — it is now allowed through. What must
    # stay true of an UNPAID one is that the sentence names the payment, which
    # is `why_not`'s half and the part a rep acts on.
    assert "payment has not been collected" in response.json()["detail"]


async def test_the_refusal_names_the_missing_payment(staff, db):
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    assert "payment" in response.json()["detail"].lower()


async def test_meta_is_never_called_for_an_unpaid_restaurant(staff, db, graph):
    """⚠️ THE CODE IS SINGLE-USE. Spending it on a restaurant that cannot trade
    costs the owner another trip through the popup, so the gate has to refuse
    BEFORE the exchange, not after it."""
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    before = len(graph.requests)

    await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    assert len(graph.requests) == before


async def test_connecting_succeeds_once_a_charge_has_landed(staff, db):
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    await pay(db, rid)

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    assert response.status_code == 200, response.text
    account = await db.scalar(
        select(WhatsAppAccount).where(WhatsAppAccount.restaurant_id == rid)
    )
    assert account is not None


async def test_a_second_connection_attempt_is_refused(staff, db):
    """Re-running the popup would attach a second WABA; `retry` is the route
    for finishing a stalled activation."""
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    await pay(db, rid)
    await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    again = await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect", json={"code": "c"}
    )

    assert again.status_code == 409
    assert "already has a WhatsApp connection" in again.json()["detail"]


async def test_a_new_restaurant_is_created_shut_and_unpaid(staff, db):
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    restaurant = await db.get(Restaurant, rid)
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert restaurant.accepts_orders is False
    assert sub.status is SubscriptionStatus.pending_mandate
    assert sub.charges_collected == 0
    assert sub.serving is False


# ---------------------------------------------------------------- the checkout


async def test_the_checkout_form_is_signed_and_complete(staff, db):
    created = await _create(staff, plan_code="growth_12")
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"] == "https://test.payu.in/_payment"
    fields = body["fields"]
    assert fields["si"] == "1"
    assert fields["amount"] == "7500.00"
    assert fields["hash"] == payu.request_hash(fields, fields["si_details"])


async def test_the_checkout_amount_comes_from_the_plan_not_the_request(staff, db):
    """⚠️ What a restaurant is charged is what we set, not what a page proposed
    — the rule `app/wallet/razorpay.py:create_order` already states."""
    created = await _create(staff, plan_code="basic_1")
    rid = created["restaurant"]["id"]

    fields = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()["fields"]

    assert fields["amount"] == "7500.00"


async def test_asking_twice_reuses_the_same_transaction_id(staff, db):
    """⚠️ THE IDEMPOTENT MINT. A refresh must not open a second in-flight
    registration, either of which could complete later with the other unaware.
    """
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    first = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()["fields"]
    second = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()["fields"]

    assert first["txnid"] == second["txnid"]


async def test_a_payu_checkout_carries_no_cashfree_keys(staff, db):
    """The mirror of the Cashfree assertion, and the other half of the contract.

    ⚠️ ONE MODEL, TWO GATEWAYS, AND THE BROWSER PICKS A BRANCH FROM THE KEYS.
    A PayU form arriving with `session_id: null` is the same trap read the other
    way round — see `test_a_cashfree_checkout_carries_no_payu_keys`.
    """
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    body = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()

    assert "session_id" not in body
    assert "mode" not in body
    assert body.keys() == {"action", "fields"}


async def test_checkout_refuses_once_the_mandate_is_registered(staff, db):
    """Re-signing would take a second ₹7,500 and leave two mandates, where
    cancelling one would cancel nothing."""
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    await pay(db, rid)

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 409


async def test_checkout_refuses_when_payu_is_not_configured(staff, db, monkeypatch):
    monkeypatch.setattr(settings, "payu_key", "")
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 503


async def test_production_creates_cashfree_subscription_rows(staff, db, monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    sub = await db.scalar(select(Subscription).where(Subscription.restaurant_id == rid))
    assert sub.gateway == "cashfree"


async def test_checkout_refuses_without_a_public_base_url(staff, db, monkeypatch):
    """⚠️ The return URL is inside the hash, so a wrong one fails at PayU —
    after the owner has entered their card. Refuse up front instead."""
    created = await _create(staff)
    rid = created["restaurant"]["id"]
    monkeypatch.setattr(settings, "public_base_url", "")

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 503
    assert "PUBLIC_BASE_URL" in response.json()["detail"]


# ------------------------------------------------------- the webhook and return


async def _with_mandate(client, db, **over) -> tuple[int, str]:
    created = await _create(client, **over)
    rid = created["restaurant"]["id"]
    fields = (
        await client.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()["fields"]
    return rid, fields["txnid"]


async def test_a_signed_webhook_collects_the_first_charge(staff, db):
    rid, txnid = await _with_mandate(staff, db)

    response = await staff.post(
        f"/api/webhooks/billing/payu/{TOKEN}", data=_signed(txnid=txnid)
    )

    assert response.status_code == 200
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.status is SubscriptionStatus.active
    assert sub.charges_collected == 1


async def test_a_tampered_webhook_is_refused(staff, db):
    rid, txnid = await _with_mandate(staff, db)
    fields = _signed(txnid=txnid)
    fields["amount"] = "1.00"

    response = await staff.post(f"/api/webhooks/billing/payu/{TOKEN}", data=fields)

    assert response.status_code == 403
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.charges_collected == 0


async def test_a_failure_flipped_to_a_success_is_refused(staff, db):
    """⚠️ THE ATTACK THAT MATTERS: a real failed payment with `status` edited.
    It would otherwise open a kitchen on money that never moved."""
    rid, txnid = await _with_mandate(staff, db)
    failed = _signed(txnid=txnid, status="failure")
    failed["status"] = "success"

    response = await staff.post(f"/api/webhooks/billing/payu/{TOKEN}", data=failed)

    assert response.status_code == 403


async def test_a_bad_path_token_is_refused(staff, db):
    rid, txnid = await _with_mandate(staff, db)

    response = await staff.post(
        "/api/webhooks/billing/payu/not-the-token", data=_signed(txnid=txnid)
    )

    assert response.status_code == 403


async def test_an_unset_callback_token_refuses_rather_than_degrading(
    staff, db, monkeypatch
):
    rid, txnid = await _with_mandate(staff, db)
    monkeypatch.setattr(settings, "payu_callback_token", "")

    response = await staff.post(
        f"/api/webhooks/billing/payu/{TOKEN}", data=_signed(txnid=txnid)
    )

    assert response.status_code == 503


async def test_an_unknown_txnid_is_answered_with_200(staff, db):
    """⚠️ PayU retries anything it is told failed. An error for a transaction
    belonging to the other environment sharing this endpoint would be a
    permanent retry loop over somebody else's data."""
    response = await staff.post(
        f"/api/webhooks/billing/payu/{TOKEN}", data=_signed(txnid="not-ours")
    )

    assert response.status_code == 200


async def test_a_redelivered_webhook_does_not_collect_twice(staff, db):
    rid, txnid = await _with_mandate(staff, db)
    fields = _signed(txnid=txnid)

    await staff.post(f"/api/webhooks/billing/payu/{TOKEN}", data=fields)
    await staff.post(f"/api/webhooks/billing/payu/{TOKEN}", data=fields)

    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.charges_collected == 1
    charges = (
        await db.scalars(
            select(SubscriptionCharge).where(
                SubscriptionCharge.subscription_id == sub.id
            )
        )
    ).all()
    assert len(charges) == 1
    assert charges[0].status is ChargeStatus.captured


async def test_the_return_redirects_the_browser_into_the_console(staff, db):
    rid, txnid = await _with_mandate(staff, db)

    response = await staff.post(
        f"/api/webhooks/billing/payu/return/{TOKEN}",
        data=_signed(txnid=txnid),
        follow_redirects=False,
    )

    # ⚠️ 303, NOT 302. A 302 after a POST may be re-POSTed by some clients.
    assert response.status_code == 303
    assert f"/admin/restaurants/{rid}/connect" in response.headers["location"]
    assert "paid=1" in response.headers["location"]


async def test_the_return_and_the_webhook_together_collect_once(staff, db):
    """⚠️ THE REAL SEQUENCE. Both legs are genuine, both are verified, and they
    can arrive in either order minutes apart."""
    rid, txnid = await _with_mandate(staff, db)
    fields = _signed(txnid=txnid)

    await staff.post(
        f"/api/webhooks/billing/payu/return/{TOKEN}",
        data=fields,
        follow_redirects=False,
    )
    await staff.post(f"/api/webhooks/billing/payu/{TOKEN}", data=fields)

    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.charges_collected == 1


async def test_a_failed_return_sends_the_browser_back_without_paying(staff, db):
    rid, txnid = await _with_mandate(staff, db)

    response = await staff.post(
        f"/api/webhooks/billing/payu/return/{TOKEN}",
        data=_signed(txnid=txnid, status="failure"),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "pending=1" in response.headers["location"]
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.status is SubscriptionStatus.pending_mandate
