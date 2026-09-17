from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.core import crypto
from app.core.config import settings
from app.delivery.pidge import Pidge
from app.delivery.wallet import PidgeWalletMonitor, sync_account
from app.models.delivery import CourierAccount, CourierProvider


@pytest.fixture(autouse=True)
def _pidge_in_rotation(monkeypatch):
    """⚠️ PIDGE IS OUT OF ROTATION PLATFORM-WIDE (README §145), and this file is
    not about that. `sync_account` reads the balance through
    `registry.build_courier`, which returns None for a provider missing from
    `delivery_providers_enabled` — so without this every test here fails at the
    rotation check instead of exercising the wallet sync it was written for.

    Whether a courier is in rotation is `tests/delivery/test_registry.py`'s
    subject. Whether the adapter still works when one is belongs here, and has
    to keep being answerable for the day couriers come back.
    """
    monkeypatch.setattr(
        settings, "delivery_providers_enabled",
        [*settings.delivery_providers_enabled, "pidge"],
    )


class RecordingMailer:
    def __init__(self, *, accept: bool = True) -> None:
        self.accept = accept
        self.sent: list[dict] = []

    async def send(self, *, to, subject, plain_text, reply_to=None) -> bool:
        self.sent.append(
            {
                "to": to,
                "subject": subject,
                "plain_text": plain_text,
                "reply_to": reply_to,
            }
        )
        return self.accept


@pytest.fixture
def crypto_key(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


def _pidge_routes(http, *, balance_payload: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/login"):
            return httpx.Response(200, json={"data": {"token": "Bearer test-token"}})
        if request.url.path.endswith("/wallet"):
            return httpx.Response(200, json=balance_payload)
        return httpx.Response(404, json={"error": "unknown"})

    http.respond(handler)


async def test_pidge_can_read_a_configured_wallet_balance_endpoint(http):
    _pidge_routes(http, balance_payload={"data": {"wallet_balance": "82.50"}})

    balance = await Pidge({"username": "nokvo", "password": "secret"}).wallet_balance(
        "/wallet"
    )

    assert balance == 8_250
    request = next(r for r in http.requests if r.url.path.endswith("/wallet"))
    assert request.headers["Authorization"] == "Bearer test-token"


async def test_pidge_wallet_sync_stores_balance_and_alerts_below_100(
    db, restaurant, monkeypatch, http, crypto_key
):
    monkeypatch.setattr(settings, "pidge_wallet_balance_path", "/wallet")
    restaurant.support_email = "support@example.com"
    account = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.pidge,
        enabled=True,
        credentials_encrypted=crypto.encrypt_json(
            {"username": "nokvo", "password": "secret"}
        ),
    )
    db.add(account)
    await db.commit()
    _pidge_routes(http, balance_payload={"data": {"balance_paise": 9_900}})
    mailer = RecordingMailer()

    assert await sync_account(db, account, restaurant, mailer=mailer) is True
    await db.commit()
    await db.refresh(account)

    assert account.balance_paise == 9_900
    assert account.balance_checked_at is not None
    assert account.funds_warned_at is not None
    assert mailer.sent[0]["to"] == "support@example.com"
    assert "₹99" in mailer.sent[0]["plain_text"]


async def test_pidge_wallet_sync_rearms_after_balance_recovers(
    db, restaurant, monkeypatch, http, crypto_key
):
    monkeypatch.setattr(settings, "pidge_wallet_balance_path", "/wallet")
    account = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.pidge,
        enabled=True,
        funds_exhausted_at=datetime.now(UTC),
        funds_warned_at=datetime.now(UTC),
        credentials_encrypted=crypto.encrypt_json(
            {"username": "nokvo", "password": "secret"}
        ),
    )
    db.add(account)
    await db.commit()
    _pidge_routes(http, balance_payload={"data": {"wallet_balance": "250.00"}})

    await sync_account(db, account, restaurant, mailer=RecordingMailer())
    await db.commit()
    await db.refresh(account)

    assert account.balance_paise == 25_000
    assert account.funds_exhausted_at is None
    assert account.funds_warned_at is None


async def test_pidge_wallet_monitor_warns_from_a_funds_refusal_without_balance_endpoint(
    sessions, db, restaurant, monkeypatch, crypto_key
):
    monkeypatch.setattr(settings, "pidge_wallet_balance_path", "")
    restaurant.support_email = "support@example.com"
    account = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.pidge,
        enabled=True,
        funds_exhausted_at=datetime.now(UTC),
        credentials_encrypted=crypto.encrypt_json(
            {"username": "nokvo", "password": "secret"}
        ),
    )
    db.add(account)
    await db.commit()
    mailer = RecordingMailer()

    result = await PidgeWalletMonitor(sessions, mailer=mailer).drain_once()
    await db.refresh(account)

    assert result == {"checked": 1, "synced": 0}
    assert account.balance_paise is None
    assert account.funds_warned_at is not None
    assert "refused a delivery booking" in mailer.sent[0]["plain_text"]


async def test_pidge_wallet_monitor_does_not_stamp_when_email_is_missing(
    sessions, db, restaurant, monkeypatch, crypto_key
):
    monkeypatch.setattr(settings, "pidge_wallet_balance_path", "")
    account = CourierAccount(
        restaurant_id=restaurant.id,
        provider=CourierProvider.pidge,
        enabled=True,
        funds_exhausted_at=datetime.now(UTC),
        credentials_encrypted=crypto.encrypt_json(
            {"username": "nokvo", "password": "secret"}
        ),
    )
    db.add(account)
    await db.commit()
    mailer = RecordingMailer()

    await PidgeWalletMonitor(sessions, mailer=mailer).drain_once()
    await db.refresh(account)

    assert mailer.sent == []
    assert account.funds_warned_at is None
