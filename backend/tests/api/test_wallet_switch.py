"""You may not go in-house while the delivery wallet still holds money.

⚠️ THE RULE THE WHOLE PREPAID MODEL TURNS ON. Money already put in is committed
to NOKVO's delivery partners: a kitchen spends it down and is then free to
switch to its own rider. It also makes an empty wallet an exit rather than a
dead end — the balance reaches zero, couriers stop, and going in-house is
precisely what the restaurant is now allowed to do.

⚠️ A RESTAURANT WITH NO WALLET IS NOT BOUND BY IT. `self_delivery` defaults to
false, so on release day every restaurant is nominally on courier delivery and
none of them has a wallet. If absence read as a zero balance this rule would do
nothing; if it read as "on the model" it would trap everybody. The presence of
the row is the flag — `app/models/wallet.py`.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.models import UserRole
from app.models.wallet import MIN_TOPUP_PAISE
from app.wallet import service


@pytest.fixture
async def staff(client, make_user, sign_in):
    sign_in(client, await make_user("staff", role=UserRole.superadmin))


@pytest_asyncio.fixture
async def wallet(db, restaurant):
    opened = await service.open_wallet(db, restaurant.id)
    await db.commit()
    await db.refresh(opened)
    return opened


@pytest_asyncio.fixture
async def funded(db, wallet):
    await service.credit(db, wallet, MIN_TOPUP_PAISE, payment_id="pay_SWITCH")
    await db.commit()
    await db.refresh(wallet)
    return wallet


def _switch_on(client, restaurant_id: int, **extra):
    return client.patch(
        f"/api/admin/restaurants/{restaurant_id}",
        json={"self_delivery": True, "self_delivery_fee_paise": 2_000, **extra},
    )


async def test_it_is_refused_while_the_wallet_holds_money(
    client, db, restaurant, staff, funded
):
    response = await _switch_on(client, restaurant.id)

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "500" in detail, "the refusal has to name what is left"
    await db.refresh(restaurant)
    assert restaurant.self_delivery is False


async def test_it_is_allowed_once_the_wallet_is_empty(
    client, db, restaurant, staff, funded
):
    await service.debit(db, funded, MIN_TOPUP_PAISE)
    await db.commit()

    response = await _switch_on(client, restaurant.id)

    assert response.status_code == 200
    assert response.json()["self_delivery"] is True


async def test_a_restaurant_with_no_wallet_switches_freely(
    client, db, restaurant, staff
):
    """⚠️ THE ROLLOUT GUARD. Not on the prepaid model, so not bound by it."""
    assert await service.wallet_for(db, restaurant.id) is None

    assert (await _switch_on(client, restaurant.id)).status_code == 200


async def test_an_overdrawn_wallet_does_not_trap_them(
    client, db, restaurant, staff, funded
):
    """A negative balance is money they OWE, not money they are holding.
    Keeping them on courier delivery over it is the opposite of the point."""
    await service.debit(db, funded, MIN_TOPUP_PAISE + 3_000)
    await db.commit()

    assert (await _switch_on(client, restaurant.id)).status_code == 200


async def test_a_fee_only_edit_is_not_refused(
    client, db, restaurant, staff, wallet
):
    """⚠️ THE RULE IS ABOUT A REQUEST THAT TURNS THE SWITCH ON, not about the
    resulting state on its own. Written against the state alone, a later credit
    would lock a self-delivering restaurant out of editing its own fee."""
    assert (await _switch_on(client, restaurant.id)).status_code == 200
    await service.credit(db, wallet, MIN_TOPUP_PAISE, payment_id="pay_after")
    await db.commit()

    response = await client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"self_delivery_fee_paise": 2_500},
    )

    assert response.status_code == 200


async def test_re_sending_the_switch_it_already_has_is_not_refused(
    client, db, restaurant, staff, wallet
):
    """A console that saves the same form twice must not be told off for it."""
    assert (await _switch_on(client, restaurant.id)).status_code == 200
    await service.credit(db, wallet, MIN_TOPUP_PAISE, payment_id="pay_x")
    await db.commit()

    assert (await _switch_on(client, restaurant.id)).status_code == 200


async def test_switching_back_to_couriers_is_never_blocked(
    client, restaurant, staff, funded
):
    """Going back TO delivery partners is what the wallet is for."""
    response = await client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"self_delivery": False},
    )
    assert response.status_code == 200
