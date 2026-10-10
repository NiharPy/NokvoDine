"""The payment gate, the checkout session, and Cashfree's word coming back.

⚠️ THE FILE THAT PROVES §124's CENTRAL CLAIM: a restaurant cannot be connected
to WhatsApp until money has actually moved. The gate is asserted against the
API rather than the frontend on purpose — the wizard's own check is a
convenience, and this is the one that holds when somebody calls the route
directly.

The second half is the return-and-webhook pair. ⚠️ THEY ARE NO LONGER THE SAME
SHAPE, which is the change §131 made here: the webhook is a signed JSON body and
the return is an unsigned browser redirect that only READS. Both still converge
on one state machine, and the interesting cases are still the ones where a
caller is lying or repeating itself.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest
from sqlalchemy import select

from app.billing import cashfree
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

APP_ID = "TEST1234567890"
SECRET = "cfsk_test_secret"
WEBHOOK_SECRET = "cf-webhook-secret"
TOKEN = "callback-token-high-entropy"
TIMESTAMP = "1757836800"


def test_cashfree_plan_name_removes_unsupported_punctuation():
    assert cashfree.provider_plan_name("NOKVO Dine 6 Months — Marketing + Reminders") == (
        "NOKVO Dine 6 Months Marketing Reminders"
    )


def test_cashfree_customer_name_removes_unsupported_punctuation():
    assert cashfree.provider_customer_name("A&B's Café (North)") == "ABsCafNorth"


@pytest.fixture(autouse=True)
def cashfree_configured(monkeypatch):
    monkeypatch.setattr(settings, "cashfree_app_id", APP_ID)
    monkeypatch.setattr(settings, "cashfree_secret_key", SECRET)
    monkeypatch.setattr(settings, "cashfree_webhook_secret", WEBHOOK_SECRET)
    monkeypatch.setattr(settings, "cashfree_mode", "sandbox")
    monkeypatch.setattr(settings, "billing_callback_token", TOKEN)
    monkeypatch.setattr(settings, "public_base_url", "https://api.example.com")


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    """Cashfree, stubbed.

    ⚠️ **THE CHECKOUT ROUTE MAKES A NETWORK CALL NOW, WHICH THE PayU ONE DID
    NOT.** That is the one regression §131 gives back, and it shows up first
    right here: every test that renders a pay step has to stand in for a
    gateway. Recording the calls lets a test assert what was SENT, which is
    where the plan amount and the id reuse are proven.
    """
    calls: list[dict] = []

    async def create_subscription(**kwargs):
        calls.append(kwargs)
        return {
            "subscription_id": kwargs["subscription_id"],
            "cf_subscription_id": "cf-sub-1",
            "subscription_session_id": f"sess_{kwargs['subscription_id']}",
            "subscription_status": "INITIALIZED",
        }

    monkeypatch.setattr(cashfree, "create_subscription", create_subscription)
    return calls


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


def _webhook(subscription_id: str, *, status: str = "SUCCESS", amount: str = "7500.00"):
    """A Cashfree webhook, as bytes, with the headers that prove it is theirs.

    ⚠️ **BYTES, NOT A DICT, AND THE SIGNATURE COVERS THEM.** This is the whole
    inversion §131 turns on: PayU hashed a named field subset, so a test could
    build a dict and sign it. Here the signature is over the exact payload, so
    the test has to hold the bytes and post them unchanged — which is also the
    only way it can prove tampering is caught.
    """
    raw = json.dumps(
        {
            "type": "SUBSCRIPTION_PAYMENT_WEBHOOK",
            "data": {
                "subscription": {
                    "subscription_id": subscription_id,
                    "cf_subscription_id": "cf-sub-1",
                    "subscription_status": "ACTIVE",
                },
                "payment": {
                    "cf_payment_id": "403993715524582001",
                    "payment_status": status,
                    "payment_amount": amount,
                    "payment_method": {"upi": {}},
                },
            },
        },
        separators=(",", ":"),
    ).encode()
    digest = hmac.new(
        WEBHOOK_SECRET.encode(), TIMESTAMP.encode() + raw, hashlib.sha256
    ).digest()
    headers = {
        "x-webhook-timestamp": TIMESTAMP,
        "x-webhook-signature": base64.b64encode(digest).decode(),
        "content-type": "application/json",
    }
    return raw, headers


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


async def test_the_checkout_returns_a_session_for_the_sdk(staff, db, gateway):
    created = await _create(staff, plan_code="growth_12")
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_id"].startswith("sess_")
    assert body["subscription_id"].startswith("nk")
    # ⚠️ THE MODE CROSSES TO THE BROWSER rather than being compiled in. A build
    # that hardcoded it would send a sandbox session to the live gateway and
    # fail with nothing useful said.
    assert body["mode"] == "sandbox"


async def test_a_cashfree_checkout_carries_no_payu_keys(staff, db, gateway):
    """⚠️ **THE BUG THAT MADE CASHFREE UNREACHABLE FOR THREE RELEASES.**

    One `CheckoutOut` covers both gateways, so without `response_model_exclude_none`
    a Cashfree checkout answered `{"action": null, "fields": null, "session_id": …}`.
    The console discriminated the union with `"action" in checkout`, and `in` is
    true for a key holding null — so every Cashfree mandate took the PayU branch
    and died in `Object.entries(null)`, showing the rep "could not open the
    payment page" while the session id sat unread beside it.

    Asserting the VALUES is what the old tests did, and it is exactly what let
    this through. The contract is which keys are PRESENT.
    """
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    body = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()

    assert "action" not in body
    assert "fields" not in body
    assert body.keys() == {"subscription_id", "session_id", "mode"}


async def test_the_checkout_amount_comes_from_the_plan_not_the_request(
    staff, db, gateway
):
    """⚠️ What a restaurant is charged is what we set, not what a page proposed
    — the rule `app/wallet/razorpay.py:create_order` already states."""
    created = await _create(staff, plan_code="basic_1")
    rid = created["restaurant"]["id"]

    await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")

    assert gateway[0]["amount_paise"] == 750_000


async def test_asking_twice_reuses_the_same_transaction_id(staff, db):
    """⚠️ THE IDEMPOTENT MINT. A refresh must not open a second in-flight
    registration, either of which could complete later with the other unaware.
    """
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    first = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()
    second = (
        await staff.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()

    assert first["subscription_id"] == second["subscription_id"]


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


async def test_checkout_refuses_when_the_gateway_is_not_configured(
    staff, db, monkeypatch
):
    monkeypatch.setattr(settings, "cashfree_app_id", "")
    created = await _create(staff)
    rid = created["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 503


async def test_checkout_refuses_without_a_public_base_url(staff, db, monkeypatch):
    """⚠️ A wrong return URL fails at Cashfree — after the owner has entered
    their card. Refuse up front instead."""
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
    body = (
        await client.post(f"/api/admin/restaurants/{rid}/subscription/checkout")
    ).json()
    return rid, body["subscription_id"]


async def test_a_signed_webhook_collects_the_first_charge(staff, db):
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers
    )

    assert response.status_code == 200
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.status is SubscriptionStatus.active
    assert sub.charges_collected == 1


async def test_a_tampered_webhook_is_refused(staff, db):
    """⚠️ THE BYTES ARE WHAT IS SIGNED, so editing one costs the signature."""
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)
    tampered = raw.replace(b'"payment_amount":"7500.00"', b'"payment_amount":"1.00"')

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=tampered, headers=headers
    )

    assert response.status_code == 403
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.charges_collected == 0


async def test_a_failure_flipped_to_a_success_is_refused(staff, db):
    """⚠️ THE ATTACK THAT MATTERS: a real failed payment with `payment_status`
    edited. It would otherwise open a kitchen on money that never moved."""
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id, status="FAILED")
    flipped = raw.replace(b'"payment_status":"FAILED"', b'"payment_status":"SUCCESS"')

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=flipped, headers=headers
    )

    assert response.status_code == 403


async def test_a_reserialised_body_is_refused(staff, db):
    """⚠️ **THE MIGRATION'S RISKIEST CHANGE, ASSERTED AT THE ROUTE.**

    `test_cashfree_webhook.py` proves the verifier rejects a re-dumped payload.
    This proves the ROUTE never re-serializes before verifying — which is the
    mistake that would pass every test built from dicts and reject every live
    webhook.
    """
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)
    reserialised = json.dumps(json.loads(raw)).encode()
    assert reserialised != raw

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=reserialised, headers=headers
    )

    assert response.status_code == 403


async def test_a_bad_path_token_is_refused(staff, db):
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)

    response = await staff.post(
        "/api/webhooks/billing/not-the-token", content=raw, headers=headers
    )

    assert response.status_code == 403


async def test_an_unset_callback_token_refuses_rather_than_degrading(
    staff, db, monkeypatch
):
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)
    monkeypatch.setattr(settings, "billing_callback_token", "")

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers
    )

    assert response.status_code == 503


async def test_an_unset_webhook_secret_refuses_rather_than_degrading(
    staff, db, monkeypatch
):
    """⚠️ TWO CREDENTIALS ON THE MONEY ROUTE, and neither may fail open.

    The path token proves the caller found a secret URL; the webhook secret
    proves the payload is Cashfree's. Unset, the second does not mean "checking
    is off" — it means any party's claim that a restaurant has paid is accepted.
    """
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)
    monkeypatch.setattr(settings, "cashfree_webhook_secret", "")

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers
    )

    assert response.status_code == 403


async def test_an_unknown_subscription_is_answered_with_200(staff, db):
    """⚠️ Cashfree retries anything it is told failed. An error for a
    transaction belonging to the other environment sharing this endpoint would
    be a permanent retry loop over somebody else's data."""
    raw, headers = _webhook("not-ours")

    response = await staff.post(
        f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers
    )

    assert response.status_code == 200


async def test_a_redelivered_webhook_does_not_collect_twice(staff, db):
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)

    await staff.post(f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers)
    await staff.post(f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers)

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
    """⚠️ A GET WITH NO SIGNATURE, AND IT WRITES NOTHING.

    Cashfree returns the browser with a plain redirect. Running the webhook's
    verifier on it would 403 every owner who ever completed a payment; what
    makes that safe is that the webhook is the only thing that marks anything
    paid.
    """
    rid, sub_id = await _with_mandate(staff, db)
    raw, headers = _webhook(sub_id)
    await staff.post(f"/api/webhooks/billing/{TOKEN}", content=raw, headers=headers)

    response = await staff.get(
        f"/api/webhooks/billing/return/{TOKEN}?subscription_id={sub_id}",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert f"/admin/restaurants/{rid}/connect" in response.headers["location"]
    assert "paid=1" in response.headers["location"]


async def test_the_return_alone_collects_nothing(staff, db):
    """⚠️ A BROWSER IS NOT EVIDENCE. §124 drew this line and §129 restated it;
    §131 is where it finally became structural — the return cannot write at all.
    """
    rid, sub_id = await _with_mandate(staff, db)

    response = await staff.get(
        f"/api/webhooks/billing/return/{TOKEN}?subscription_id={sub_id}",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "pending=1" in response.headers["location"]
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert sub.charges_collected == 0
    assert sub.status is SubscriptionStatus.pending_mandate


async def test_a_campaign_return_lands_back_on_marketing(staff, db):
    """⚠️ TWO PRODUCTS RETURN THROUGH ONE ROUTE, AND `mk…` IS A CAMPAIGN.

    A campaign has no subscription to look up, so the lookup found nothing and
    the owner — who had just paid for a campaign — was sent to the restaurant
    LIST. Not a lost payment, since the webhook is the only thing that marks
    anything paid, but no answer either to what they had just spent money on.
    """
    response = await staff.get(
        f"/api/webhooks/billing/return/{TOKEN}?order_id=mk7-2609-abcd1234",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/marketing")


async def test_an_unknown_return_goes_somewhere_neutral(staff, db):
    response = await staff.get(
        f"/api/webhooks/billing/return/{TOKEN}?subscription_id=not-ours",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/restaurants")


# ------------------------------------ converting a trial through the checkout
#
# ⚠️ **§215 MADE THIS ROUTE THE ONLY PLACE A TRIAL'S PLAN IS EVER CHOSEN.** A
# trial is onboarded with no plan and no price, so without a way to supply them
# here a trialling restaurant could never pay — its placeholder price is
# refused by `consent_form` on purpose.


async def _trial(client) -> dict:
    """Onboard a restaurant on a trial: no plan, no price, nothing charged."""
    return await _create(client, free_trial=True, plan_code=None)


async def test_a_trial_cannot_check_out_without_a_plan(staff, db, gateway):
    """⚠️ REFUSED IN THE ROUTE, NOT LEFT TO THE GATEWAY. A rep reading the
    console is told what to do, rather than handed a 409 naming a payment
    provider — and `consent_form` refuses it too, which is the boundary."""
    rid = (await _trial(staff))["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 422
    assert "no plan agreed" in response.json()["detail"]


async def test_supplying_the_agreed_deal_converts_the_trial(staff, db, gateway):
    """The plan and the price land on the row and the session is minted."""
    rid = (await _trial(staff))["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout",
        json={"plan_code": "growth_12", "monthly_paise": 250_000},
    )

    assert response.status_code == 200, response.text
    assert response.json()["session_id"].startswith("sess_")

    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    await db.refresh(row)
    assert row.plan_code == "growth_12"
    # ⚠️ THE TERM COMES FROM THE PLAN, NOT FROM THE REQUEST. `term_months` is
    # the mandate's cycle count; a caller-supplied one could disagree with the
    # plan it was sold under and the bank would honour the request's.
    assert row.term_months == 12
    assert row.monthly_paise == 250_000


async def test_a_price_outside_the_range_is_refused_at_conversion(
    staff, db, gateway
):
    """Same bound as onboarding, and for the stronger reason: this number is
    about to be frozen onto a mandate."""
    rid = (await _trial(staff))["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout",
        json={"plan_code": "basic_1", "monthly_paise": 900_000},
    )

    assert response.status_code == 422


async def test_a_plan_cannot_be_changed_once_it_is_agreed(staff, db, gateway):
    """⚠️ **A 409 RATHER THAN A SILENT RE-PRICE.** The pay step POSTs this route
    repeatedly — a refresh, a back button, a rep who clicked away — and the
    amount is frozen onto a mandate the bank honours for the whole term. Taking
    a body on an agreed row would move a price nobody could see had moved."""
    rid = (await _create(staff, plan_code="basic_1"))["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout",
        json={"plan_code": "growth_12", "monthly_paise": 250_000},
    )

    assert response.status_code == 409
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert row.plan_code == "basic_1"


async def test_an_ordinary_checkout_still_takes_no_body(staff, db, gateway):
    """⚠️ THE CALLER THAT MUST NOT BREAK. The onboarding pay step sends nothing
    at all, and making the body required to serve the trial case would have
    broken every non-trial onboarding."""
    rid = (await _create(staff, plan_code="reminders_6"))["restaurant"]["id"]

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout"
    )

    assert response.status_code == 200, response.text


async def test_a_trial_converts_without_waiting_for_the_kitchen_to_shut(
    staff, db, gateway
):
    """⚠️ **MID-TRIAL, WHICH `consent_form` REFUSED UNTIL §215.** Its status
    check was `is not pending_mandate`, and a trialling row is neither — so the
    only way to pay was to let the window lapse, which closes the kitchen
    first. A rep is supposed to chase this BEFORE then; `trial_days_left` is on
    the payload for exactly that.
    """
    from app.models.subscription import SubscriptionStatus

    rid = (await _trial(staff))["restaurant"]["id"]
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    assert row.status is SubscriptionStatus.trialing, "precondition"

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/subscription/checkout",
        json={"plan_code": "reminders_6", "monthly_paise": 300_000},
    )

    assert response.status_code == 200, response.text


async def test_a_trialling_restaurant_can_connect_whatsapp(staff, db, graph):
    """⚠️ **THE WHOLE POINT OF A TRIAL IS A KITCHEN THAT TRADES FOR A WEEK, AND
    IT CANNOT TRADE WITHOUT A WABA.**

    `connect_whatsapp` gated on `golive.paid`, which is False for a trial by
    §214's explicit design — `paid()` means "money has moved" and a trial has
    moved none. So the last step of every trial onboarding answered "This
    restaurant has not paid yet", the rep's single-use Meta code was spent on a
    refusal, and the restaurant sat open-but-unreachable.

    `entitled()` is the predicate that already draws this distinction, and
    `why_not` was ALREADY using it — this gate was the one place that asked the
    narrower question.
    """
    rid = (await _trial(staff))["restaurant"]["id"]
    graph.happy()

    response = await staff.post(
        f"/api/admin/restaurants/{rid}/whatsapp/connect",
        json={"code": "the-code"},
    )

    assert response.status_code == 200, response.text
