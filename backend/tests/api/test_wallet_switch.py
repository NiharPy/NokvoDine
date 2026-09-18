"""The delivery wallet no longer gates who delivers — README §145.

⚠️ THIS FILE ASSERTED THE EXACT OPPOSITE UNTIL §145, AND THE INVERSION IS
DELIBERATE. The old rule was "you may not go in-house while the delivery wallet
still holds money": the balance was prepaid to NOKVO's delivery partners, so a
kitchen spent it down and was then free to switch to its own rider. That rule
made an empty wallet an exit rather than a dead end.

With no couriers in rotation it inverts into a trap. There is nothing left to
spend the balance on, so "spend it down first" can never be satisfied, and the
rule would refuse the only mode that still exists — a restaurant locked out of
delivering at all by money it cannot use.

⚠️ SO THE BALANCE IS NOW MONEY OWED BACK, AND THE GUARD MOVED RATHER THAN
VANISHING. Migration `c81f4a27e6d3` refuses to run while any wallet holds
anything, which puts the decision in front of a human before couriers go away —
instead of in front of a restaurant afterwards, when it is too late to act on.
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


def _patch(client, restaurant_id: int, **fields):
    return client.patch(f"/api/admin/restaurants/{restaurant_id}", json=fields)


async def test_a_funded_wallet_does_not_block_the_only_remaining_mode(
    client, db, restaurant, staff, funded
):
    """⚠️ THE REFUSAL THIS ASSERTED IS GONE. A restaurant holding prepaid money
    must still be able to set its rider fee and take orders; the money is a
    refund waiting to happen, not a reason to stop the kitchen working."""
    response = await _patch(client, restaurant.id, self_delivery_per_km_paise=1_000)

    assert response.status_code == 200
    await db.refresh(restaurant)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_per_km_paise == 1_000


async def test_switching_back_to_couriers_is_refused(
    client, db, restaurant, staff, funded
):
    """⚠️ ALSO AN INVERSION. "Going back TO delivery partners is what the wallet
    is for" was this file's last test; there is nowhere to go back to, and a
    restaurant with the switch off matches neither dispatch path — its food is
    cooked with nobody assigned. A funded wallet does not buy an exception."""
    response = await _patch(client, restaurant.id, self_delivery=False)

    assert response.status_code == 400
    assert "no delivery partners" in response.json()["detail"]
    await db.refresh(restaurant)
    assert restaurant.self_delivery is True


async def test_the_money_is_still_there_to_be_refunded(
    client, db, restaurant, staff, funded
):
    """The balance is untouched by any of this. Nothing in §145 spends, moves
    or writes off a restaurant's money — that is a payout somebody makes
    deliberately, and the migration stops the cutover until they have."""
    purse = await service.wallet_for(db, restaurant.id)
    assert purse is not None
    assert purse.balance_paise == MIN_TOPUP_PAISE
