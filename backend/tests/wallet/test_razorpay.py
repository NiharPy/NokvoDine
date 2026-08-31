"""Taking money: what is proved, and what is merely claimed.

⚠️ THE WEBHOOK IS THE ONLY THING THAT CREDITS. Razorpay's checkout hands the
browser a payment id and a signature, and the browser then POSTs them wherever
we told it to. A page can send whatever it likes — a different amount, a
different order, a signature copied from a real ₹1 payment. So there is no
"confirm my payment" endpoint at all, and this file asserts its absence as
loudly as it asserts what the webhook does.

⚠️ AND AN UNSET SECRET REFUSES EVERYTHING. `app/api/delivery.py` lets an unset
Uber secret through because a path token is still checked there and that route
moves no money. This one credits a wallet, so unset is not "checking is off" —
it is "top up any wallet for anyone who finds the URL". README §23 records the
day that confusion left a live endpoint accepting forged payloads.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import settings
from app.core.db import get_session
from app.models.wallet import TopupStatus, WalletEntry, WalletTopup
from app.wallet import razorpay, service

SECRET = "razorpay-webhook-secret-for-tests"
TOKEN = "delivery-callback-token-for-tests"


def _body(
    *, event: str = "payment.captured", payment: str = "pay_TEST",
    order: str = "order_TEST", amount: int = 50_000,
) -> bytes:
    return json.dumps({
        "event": event,
        "payload": {"payment": {"entity": {
            "id": payment, "order_id": order, "amount": amount,
            "currency": "INR", "status": "captured",
        }}},
    }).encode()


def _sign(raw: bytes, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "razorpay_webhook_secret", SECRET)
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_KEY")
    monkeypatch.setattr(settings, "razorpay_key_secret", "shhh")
    monkeypatch.setattr(settings, "delivery_callback_token", TOKEN)


@pytest_asyncio.fixture
async def hooks(db):
    from fastapi import FastAPI

    from app.api.wallet import hooks as router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


@pytest_asyncio.fixture
async def intent(db, wallet):
    """A top-up this deployment actually started."""
    row = WalletTopup(
        restaurant_id=wallet.restaurant_id,
        razorpay_order_id="order_TEST",
        amount_paise=50_000,
        status=TopupStatus.pending,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _post(client, raw: bytes, signature: str | None, token: str = TOKEN):
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-Razorpay-Signature"] = signature
    return client.post(f"/api/webhooks/wallet/{token}", content=raw, headers=headers)


# ------------------------------------------------------------------ signature


def test_a_body_signed_with_the_secret_is_accepted():
    raw = _body()
    assert razorpay.verify(raw, _sign(raw)) is True


def test_a_body_signed_with_the_wrong_secret_is_refused():
    raw = _body()
    assert razorpay.verify(raw, _sign(raw, "not-the-secret")) is False


def test_a_missing_signature_is_refused():
    assert razorpay.verify(_body(), None) is False


def test_an_unset_secret_refuses_everything(monkeypatch):
    """⚠️ FAIL CLOSED. There is no second credential on this route and it
    credits money."""
    raw = _body()
    signature = _sign(raw)
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "")

    assert razorpay.verify(raw, signature) is False


def test_the_signature_is_over_the_raw_body_not_a_reserialised_one():
    """⚠️ `json.dumps(json.loads(x))` IS NOT `x` — key order, spacing and
    unicode escaping all move, and a signature computed over the round trip
    fails for a reason nobody can see in a log."""
    raw = b'{"event":"payment.captured",  "payload": {}}'
    assert razorpay.verify(raw, _sign(raw)) is True
    assert razorpay.verify(json.dumps(json.loads(raw)).encode(), _sign(raw)) is False


# ------------------------------------------------------------------- the route


async def test_a_forged_body_credits_nothing(hooks, db, wallet, intent):
    response = await _post(hooks, _body(), _sign(_body(), "forged"))

    assert response.status_code == 403
    await db.refresh(wallet)
    assert wallet.balance_paise == 0


async def test_a_bad_path_token_is_refused(hooks, db, wallet, intent):
    raw = _body()
    response = await _post(hooks, raw, _sign(raw), token="not-the-token")

    assert response.status_code == 403
    await db.refresh(wallet)
    assert wallet.balance_paise == 0


async def test_a_verified_capture_credits_the_wallet(hooks, db, wallet, intent):
    raw = _body()
    response = await _post(hooks, raw, _sign(raw))

    assert response.status_code == 200
    await db.refresh(wallet)
    await db.refresh(intent)
    assert wallet.balance_paise == 50_000
    assert intent.status is TopupStatus.paid
    assert intent.payment_id == "pay_TEST"


async def test_a_redelivered_capture_credits_once(hooks, db, wallet, intent):
    """⚠️ RAZORPAY RETRIES UNTIL IT GETS A FAST 2XX, so this is the normal case
    rather than an attack — and crediting twice is real money."""
    raw = _body()
    await _post(hooks, raw, _sign(raw))
    second = await _post(hooks, raw, _sign(raw))

    assert second.status_code == 200
    await db.refresh(wallet)
    assert wallet.balance_paise == 50_000
    entries = (
        await db.execute(
            select(WalletEntry).where(WalletEntry.payment_id == "pay_TEST")
        )
    ).scalars().all()
    assert len(entries) == 1


async def test_a_payment_for_an_order_we_never_created_is_not_credited(
    hooks, db, wallet
):
    """The only ways here are a shared endpoint or somebody else's integration
    pointed at us. Acked so it stops retrying, credited to nobody."""
    raw = _body(order="order_SOMEONE_ELSE")
    response = await _post(hooks, raw, _sign(raw))

    assert response.status_code == 200
    await db.refresh(wallet)
    assert wallet.balance_paise == 0


async def test_events_other_than_capture_are_acked_and_ignored(
    hooks, db, wallet, intent
):
    """Razorpay sends several events per payment to the same endpoint. Treating
    one we do not act on as an error would mean no 200, and therefore retries
    forever."""
    raw = _body(event="payment.authorized")
    response = await _post(hooks, raw, _sign(raw))

    assert response.status_code == 200
    await db.refresh(wallet)
    assert wallet.balance_paise == 0


async def test_a_malformed_body_is_acked_rather_than_retried_forever(
    hooks, db, wallet
):
    raw = b"{not json at all"
    response = await _post(hooks, raw, _sign(raw))

    assert response.status_code == 200


async def test_the_amount_credited_is_razorpays_not_our_intent(
    hooks, db, wallet, intent
):
    """⚠️ IF SOMEBODY PAID A DIFFERENT AMOUNT, THE WALLET GETS WHAT WAS PAID.
    Inventing the difference in either direction would be worse than recording
    what actually happened."""
    raw = _body(amount=30_000)
    await _post(hooks, raw, _sign(raw))

    await db.refresh(wallet)
    assert wallet.balance_paise == 30_000


# --------------------------------------------------------- what does not exist


def test_there_is_no_endpoint_a_browser_can_credit_with():
    """⚠️ THE ABSENCE IS THE DESIGN, so it is asserted rather than assumed.

    Razorpay's checkout hands the page a payment id and a signature. Any route
    that accepted those from a browser would accept them from anyone, because a
    page is not a trusted client — the signature it holds proves a payment
    happened, not that THIS payment belongs to THIS restaurant's wallet.
    """
    from app.api import wallet as module

    paths = {
        route.path for route in module.router.routes + module.hooks.routes
    }
    assert paths == {
        "/api/wallet",
        "/api/wallet/topup",
        "/api/webhooks/wallet/{path_token}",
    }


async def test_starting_a_topup_returns_the_key_id_and_never_the_secret(
    db, wallet, monkeypatch
):
    """The key id is public by design — it identifies the merchant in the
    checkout script. The secret never leaves the server."""
    from fastapi import FastAPI

    from app.api.wallet import router
    from app.core.tenancy import current_restaurant_id

    async def _fake_order(amount_paise, *, receipt, restaurant_id):
        return "order_CREATED"

    monkeypatch.setattr(razorpay, "create_order", _fake_order)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_restaurant_id] = lambda: wallet.restaurant_id
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(
            "/api/wallet/topup", json={"amount_paise": 50_000}
        )

    body = response.json()
    assert response.status_code == 200
    assert body["razorpay_key_id"] == "rzp_test_KEY"
    assert "shhh" not in json.dumps(body)
    # And nothing has been credited by asking.
    await db.refresh(wallet)
    assert wallet.balance_paise == 0


async def test_a_topup_below_the_minimum_is_refused(db, wallet, monkeypatch):
    """₹500 is the floor, and the constant lives on the model so it cannot
    drift between the validator, the console and here."""
    from fastapi import FastAPI

    from app.api.wallet import router
    from app.core.tenancy import current_restaurant_id
    from app.models.wallet import MIN_TOPUP_PAISE

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[current_restaurant_id] = lambda: wallet.restaurant_id
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.post(
            "/api/wallet/topup", json={"amount_paise": MIN_TOPUP_PAISE - 1}
        )

    assert response.status_code == 422
