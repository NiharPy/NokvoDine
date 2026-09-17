"""README §73: a provider can be taken out of rotation by configuration.

`build_courier` is pure — no I/O, no database — so the kill-switch is tested
directly against it rather than through the dispatcher's fan-out. This is the
only place that checks `settings.delivery_providers_enabled`, so a provider
missing from it must produce exactly the same `None` `couriers_for` already
treats as "not usable" — never a different code path a caller would have to
special-case.
"""

from __future__ import annotations

import pytest

from datetime import UTC, datetime, timedelta

from app.core.config import settings
from app.delivery import registry
from app.delivery.fake import FakeCourier
from app.delivery.pidge import Pidge
from app.delivery.uber import UberDirect
from app.models.delivery import FUNDS_COOLING, CourierAccount, CourierProvider


@pytest.fixture(autouse=True)
def _restore_providers():
    """Every test gets the real default list; none may leak a change."""
    original = list(settings.delivery_providers_enabled)
    yield
    settings.delivery_providers_enabled = original


def _account(provider: CourierProvider, **kwargs) -> CourierAccount:
    # Unpersisted on purpose: `build_courier` reads only `provider`,
    # `credentials_encrypted` and `coverage`, and touches no session.
    return CourierAccount(
        restaurant_id=1, provider=provider, enabled=True, **kwargs
    )


def test_pidge_is_off_by_default_like_every_other_courier():
    """⚠️ THIS ASSERTED THE OPPOSITE UNTIL README §145, AND THE INVERSION IS
    THE POINT. `delivery_providers_enabled` is now empty: NOKVO Dine delivers
    in-house only, so a perfectly good Pidge account with readable credentials
    builds nothing, exactly as Uber Direct's has since §73."""
    from app.core import crypto

    account = _account(
        CourierProvider.pidge,
        credentials_encrypted=crypto.encrypt_json(
            {"username": "u", "password": "p"}
        ),
    )
    assert registry.build_courier(account) is None


def test_pidge_returns_the_moment_it_is_put_back():
    """The adapter survives being switched off — §73's whole argument for
    configuration over deletion, now load-bearing for Pidge too. If couriers
    ever come back this is the line that proves nothing else has to."""
    from app.core import crypto

    settings.delivery_providers_enabled = ["pidge"]
    account = _account(
        CourierProvider.pidge,
        credentials_encrypted=crypto.encrypt_json(
            {"username": "u", "password": "p"}
        ),
    )
    assert isinstance(registry.build_courier(account), Pidge)


def test_uber_direct_is_off_by_default():
    from app.core import crypto

    account = _account(
        CourierProvider.uber_direct,
        credentials_encrypted=crypto.encrypt_json(
            {"client_id": "c", "client_secret": "s"}
        ),
    )
    assert registry.build_courier(account) is None


def test_uber_direct_returns_the_moment_it_is_put_back():
    from app.core import crypto

    settings.delivery_providers_enabled = ["pidge", "shadowfax", "fake", "uber_direct"]
    account = _account(
        CourierProvider.uber_direct,
        credentials_encrypted=crypto.encrypt_json(
            {"client_id": "c", "client_secret": "s"}
        ),
    )
    assert isinstance(registry.build_courier(account), UberDirect)


def test_a_provider_off_by_config_beats_valid_credentials():
    """Being disabled here is checked before any per-provider branch runs —
    a good token or a good password does not put the provider back."""
    from app.core import crypto

    settings.delivery_providers_enabled = ["pidge"]
    account = _account(
        CourierProvider.fake,
        credentials_encrypted=crypto.encrypt_json({}),
    )
    assert registry.build_courier(account) is None


def test_fake_is_enabled_by_default_so_the_rest_of_the_suite_keeps_working():
    account = _account(CourierProvider.fake)
    assert isinstance(registry.build_courier(account), FakeCourier)


# --------------------------------------------------- all_funds_exhausted


async def test_no_enabled_accounts_is_not_exhausted(db, restaurant):
    """Nothing to be dry — the normal, courier-less restaurant, unchanged."""
    assert await registry.all_funds_exhausted(db, restaurant.id) is False


async def test_an_enabled_account_with_money_is_not_exhausted(db, restaurant, account):
    await account(restaurant, provider=CourierProvider.pidge)
    assert await registry.all_funds_exhausted(db, restaurant.id) is False


async def test_a_freshly_exhausted_account_holds(db, restaurant, account):
    row = await account(restaurant, provider=CourierProvider.pidge)
    row.funds_exhausted_at = datetime.now(UTC)
    await db.commit()
    assert await registry.all_funds_exhausted(db, restaurant.id) is True


async def test_the_hold_releases_once_funds_cooling_elapses(db, restaurant, account):
    row = await account(restaurant, provider=CourierProvider.pidge)
    row.funds_exhausted_at = datetime.now(UTC) - FUNDS_COOLING - timedelta(seconds=1)
    await db.commit()
    assert await registry.all_funds_exhausted(db, restaurant.id) is False


async def test_one_funded_account_is_enough(db, restaurant, account):
    """Two accounts, one dry — the restaurant can still dispatch."""
    dry = await account(restaurant, provider=CourierProvider.pidge)
    dry.funds_exhausted_at = datetime.now(UTC)
    await account(restaurant, provider=CourierProvider.fake)
    await db.commit()
    assert await registry.all_funds_exhausted(db, restaurant.id) is False


async def test_a_disabled_exhausted_account_does_not_count(db, restaurant, account):
    """Only accounts the restaurant has actually agreed to use are asked —
    `couriers_for`'s own rule, applied here too."""
    row = await account(restaurant, provider=CourierProvider.pidge)
    row.enabled = False
    row.funds_exhausted_at = datetime.now(UTC)
    await db.commit()
    assert await registry.all_funds_exhausted(db, restaurant.id) is False
