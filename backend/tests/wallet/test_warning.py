"""Telling a restaurant before the wallet stops them, not after.

⚠️ THE STAMP MEANS "WARNED", NOT "WENT LOW". `low_balance_warned_at` is set by
whoever actually sent the message, so a send that failed is retried rather than
silently counted as done — and a top-up clears it, so a wallet spent back down
warns again. The same distinction `orders.sla_warned_at` draws, and the reason
it is a timestamp rather than a flag.

⚠️ AN UNCONFIGURED CHANNEL STAMPS NOTHING. The console banner is already
telling these restaurants; a missing template is one human fix, not a reason to
mark twenty wallets as warned when nobody was.
"""

from __future__ import annotations

import pytest

from app.channels.base import SendError
from app.core.config import settings
from app.models.wallet import LOW_BALANCE_PAISE, MIN_TOPUP_PAISE
from app.wallet import service
from app.wallet.warn import WalletWarner


class Recorder:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.sent: list[dict] = []
        self.error = error

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        if self.error is not None:
            raise self.error
        return "wamid.WARN"


@pytest.fixture(autouse=True)
def _template(monkeypatch):
    monkeypatch.setattr(settings, "wallet_low_template", "nokvo_wallet_low")
    monkeypatch.setattr(settings, "platform_phone_number_id", "1342343178954784")
    monkeypatch.setattr(settings, "platform_access_token", "token")


@pytest.fixture
async def owned(db, restaurant):
    restaurant.owner_phone = "919876500000"
    await db.commit()
    return restaurant


async def _spend_to(db, wallet, balance: int):
    await service.debit(db, wallet, wallet.balance_paise - balance)
    await db.commit()


async def test_a_low_wallet_is_warned_once(db, sessions, funded, owned):
    await _spend_to(db, funded, 5_000)
    channel = Recorder()

    first = await WalletWarner(sessions, channel=channel).drain_once()
    second = await WalletWarner(sessions, channel=channel).drain_once()

    assert first["warned"] == 1
    assert second == {"warned": 0, "skipped": 0}
    assert len(channel.sent) == 1
    await db.refresh(funded)
    assert funded.low_balance_warned_at is not None


async def test_the_message_names_the_restaurant_and_what_is_left(
    db, sessions, funded, owned
):
    await _spend_to(db, funded, 5_000)
    channel = Recorder()

    await WalletWarner(sessions, channel=channel).drain_once()

    (payload,) = channel.sent
    assert payload["to"] == owned.owner_phone
    assert payload["type"] == "template"
    body = [p["text"] for p in payload["template"]["components"][0]["parameters"]]
    assert body == [owned.name, "₹50"]


async def test_a_healthy_wallet_is_not_warned(db, sessions, funded, owned):
    assert funded.balance_paise >= LOW_BALANCE_PAISE
    channel = Recorder()

    assert (await WalletWarner(sessions, channel=channel).drain_once()) == {
        "warned": 0, "skipped": 0,
    }
    assert channel.sent == []


async def test_an_overdrawn_wallet_is_the_most_urgent_case_not_an_excluded_one(
    db, sessions, funded, owned
):
    await service.debit(db, funded, MIN_TOPUP_PAISE + 3_000)
    await db.commit()
    channel = Recorder()

    assert (await WalletWarner(sessions, channel=channel).drain_once())["warned"] == 1


async def test_a_restaurant_with_no_wallet_is_never_warned(db, sessions, owned):
    """Not on the prepaid model, so there is nothing to run out of."""
    channel = Recorder()

    assert (await WalletWarner(sessions, channel=channel).drain_once()) == {
        "warned": 0, "skipped": 0,
    }


async def test_topping_up_arms_the_warning_again(db, sessions, funded, owned):
    """⚠️ WITHOUT THE RESET A WALLET WARNS ONCE IN ITS LIFETIME, however many
    times it is topped up and spent back down."""
    await _spend_to(db, funded, 5_000)
    channel = Recorder()
    await WalletWarner(sessions, channel=channel).drain_once()
    # The warner stamped it through ITS OWN session, so this one is holding a
    # stale object. Production reloads the wallet per request; the test has to
    # say so, or the clear below is a no-op against an attribute that was never
    # dirty.
    await db.refresh(funded)

    await service.credit(db, funded, MIN_TOPUP_PAISE, payment_id="pay_again")
    await db.commit()
    await _spend_to(db, funded, 4_000)

    assert (await WalletWarner(sessions, channel=channel).drain_once())["warned"] == 1
    assert len(channel.sent) == 2


async def test_an_unset_template_warns_nobody_and_stamps_nothing(
    db, sessions, funded, owned, monkeypatch
):
    await _spend_to(db, funded, 5_000)
    monkeypatch.setattr(settings, "wallet_low_template", "")

    result = await WalletWarner(sessions).drain_once()

    assert result == {"warned": 0, "skipped": 1}
    await db.refresh(funded)
    assert funded.low_balance_warned_at is None, "stamped without warning anyone"


async def test_a_failed_send_is_retried_rather_than_stamped(
    db, sessions, funded, owned
):
    await _spend_to(db, funded, 5_000)

    await WalletWarner(sessions, channel=Recorder(error=SendError("502"))).drain_once()
    await db.refresh(funded)
    assert funded.low_balance_warned_at is None

    channel = Recorder()
    assert (await WalletWarner(sessions, channel=channel).drain_once())["warned"] == 1


async def test_a_restaurant_with_no_owner_phone_is_stamped_and_skipped(
    db, sessions, funded, restaurant
):
    """There is no number to reach them on, and retrying every two minutes
    forever produces a log nobody will read. The banner still shows."""
    restaurant.owner_phone = None
    await db.commit()
    await _spend_to(db, funded, 5_000)
    channel = Recorder()

    result = await WalletWarner(sessions, channel=channel).drain_once()

    assert result == {"warned": 0, "skipped": 1}
    assert channel.sent == []
    await db.refresh(funded)
    assert funded.low_balance_warned_at is not None
