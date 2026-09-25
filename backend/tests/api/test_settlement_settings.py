"""Restaurant Settings uses its own tenant, with the same bank safeguards as staff."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.billing import cashfree
from app.models import Restaurant
from app.models.audit import AdminAuditEvent
from tests.api.test_bank_onboarding import BANK


# ⚠️ SPLIT IS OPTED INTO HERE BECAUSE IT IS NO LONGER THE DEFAULT. Production
# has had `diner_payments_split_enabled` false throughout; the CODE defaulted to
# true, so these tests were exercising the split path by accident rather than by
# choice. Now the default is off — registering a Cashfree vendor sends money
# outward and must never be what happens when nobody chose — and every test that
# wants the split says so.
@pytest.fixture(autouse=True)
def _split_on(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "diner_payments_split_enabled", True)


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in, monkeypatch):
    sign_in(client, await make_user("settlement-owner", restaurant=restaurant))
    monkeypatch.setattr(cashfree, "create_vendor", AsyncMock(return_value={"status": "IN_BANK_VALIDATION"}))
    monkeypatch.setattr(cashfree, "get_vendor", AsyncMock(side_effect=cashfree.CashfreeError("unavailable")))
    return client


@pytest.mark.parametrize("method", ["GET", "PATCH"])
async def test_anonymous_cannot_access_bank_settings(client, method):
    response = await client.request(method, "/api/settlement", **({"json": BANK} if method == "PATCH" else {}))
    assert response.status_code == 401


async def test_unlinked_account_cannot_choose_a_restaurant(client, make_user, sign_in, restaurant):
    sign_in(client, await make_user("unlinked-owner"))
    response = await client.patch(f"/api/settlement?restaurant_id={restaurant.id}", json=BANK)
    assert response.status_code == 409


async def test_owner_can_save_and_register_without_account_number_readback(owner, restaurant, db):
    response = await owner.patch("/api/settlement", json={**BANK, "bank_account_number": "0001 2345 6789", "bank_ifsc": " yesb0000262 "})
    assert response.status_code == 200, response.text
    assert response.json()["bank_ifsc"] == BANK["bank_ifsc"]
    assert response.json()["cashfree_vendor_id"]
    assert "bank_account_number" not in response.json()
    read = await owner.get("/api/settlement")
    assert read.json() == response.json()
    assert BANK["bank_account_number"] not in read.text
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    cashfree.create_vendor.assert_awaited_once()
    events = (await db.scalars(select(AdminAuditEvent))).all()
    assert len(events) == 1
    assert events[0].action == "restaurant.settlement_updated"
    assert events[0].target_id == restaurant.id
    assert all(value not in str(events[0].detail) for value in BANK.values())


@pytest.mark.parametrize("body", [
    {"bank_account_number": BANK["bank_account_number"]},
    {**BANK, "bank_account_holder": " "},
    {**BANK, "bank_ifsc": "invalid"},
    {**BANK, "bank_account_number": 123456789},
    {**BANK, "accepts_orders": True},
    {**BANK, "restaurant_id": 2},
    {**BANK, "cashfree_vendor_id": "rest2"},
])
async def test_invalid_or_unrelated_fields_are_rejected(owner, restaurant, db, body):
    response = await owner.patch("/api/settlement", json=body)
    assert response.status_code == 422
    await db.refresh(restaurant)
    assert restaurant.bank_account_number is None
    cashfree.create_vendor.assert_not_awaited()


async def test_query_cannot_redirect_a_save_to_another_restaurant(owner, restaurant, db):
    other = Restaurant(name="Another kitchen", slug="settlement-other", **{**BANK, "bank_account_holder": "Other Owner"})
    db.add(other)
    await db.commit()
    response = await owner.patch(f"/api/settlement?restaurant_id={other.id}", json=BANK)
    assert response.status_code == 200
    await db.refresh(other)
    await db.refresh(restaurant)
    assert other.bank_account_holder == "Other Owner"
    assert other.cashfree_vendor_id is None
    assert restaurant.bank_account_holder == BANK["bank_account_holder"]
    response = await owner.get(f"/api/settlement?restaurant_id={other.id}")
    assert response.json()["bank_account_holder"] == BANK["bank_account_holder"]


async def test_saved_details_survive_outage_and_empty_patch_retries(owner, restaurant, db):
    cashfree.create_vendor.side_effect = cashfree.CashfreeError("unavailable")
    response = await owner.patch("/api/settlement", json=BANK)
    assert response.status_code == 503
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    cashfree.create_vendor.side_effect = None
    response = await owner.patch("/api/settlement", json={})
    assert response.status_code == 200
    assert response.json()["cashfree_vendor_id"]


async def test_registered_account_cannot_be_changed_from_settings(owner, restaurant, db):
    assert (await owner.patch("/api/settlement", json=BANK)).status_code == 200
    response = await owner.patch("/api/settlement", json={**BANK, "bank_account_number": "999123456789"})
    assert response.status_code == 409
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    cashfree.create_vendor.assert_awaited_once()


# ------------------------------------------- settling without Easy Split (§132)


async def test_saving_a_bank_account_does_not_register_a_vendor_without_split(
    owner, restaurant, db, monkeypatch
):
    """⚠️ A VENDOR EXISTS FOR EASY SPLIT, SO WITHOUT IT THERE IS NOTHING TO
    REGISTER.

    `payments.enabled` and `payments.checkout` both branch on
    `DINER_PAYMENTS_SPLIT_ENABLED`, and `app/orders/settlements.py` is the whole
    stopgap it selects. This route was the one consumer that ignored it, so a
    deployment correctly configured for manual settlement still made a call to
    Cashfree on every save — one that cannot succeed until Easy Split is
    activated.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "diner_payments_split_enabled", False)

    response = await owner.patch("/api/settlement", json=BANK)

    assert response.status_code == 200, response.text
    cashfree.create_vendor.assert_not_awaited()

    # The bank details are saved, which is everything the manual ledger needs:
    # `settlements.mark_settled` asks Cashfree nothing.
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    assert restaurant.bank_ifsc == BANK["bank_ifsc"]
    assert restaurant.cashfree_vendor_id is None


async def test_easy_split_being_off_at_cashfree_is_not_the_operators_problem(
    owner, restaurant, db
):
    """⚠️ "Merchant not enabled with easy splits" DESCRIBES NOKVO, NOT THE
    ACCOUNT THE OPERATOR TYPED.

    It arrives as a 4xx, so without special handling it was reported as "the
    payment provider would not accept this account" — in front of somebody
    holding a perfectly good account number, with no correction available to
    them. The save is genuinely complete; the restaurant is settled by transfer
    against the ledger until Cashfree activates the product.
    """
    cashfree.create_vendor.side_effect = cashfree.CashfreeError(
        "Merchant not enabled with easy splits", status_code=400
    )

    response = await owner.patch("/api/settlement", json=BANK)

    assert response.status_code == 200, response.text
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    assert restaurant.cashfree_vendor_id is None


async def test_a_real_rejection_still_reaches_the_operator(owner, restaurant, db):
    """⚠️ THE GUARD ON THE GUARD. Suppressing our own account's state must not
    suppress a refusal the operator CAN act on — a wrong IFSC, a name Cashfree
    will not take. Those name a field, and §132's rule is that the gateway's own
    words reach whoever has to fix them."""
    cashfree.create_vendor.side_effect = cashfree.CashfreeError(
        "bank_ifsc : invalid IFSC code", status_code=400
    )

    response = await owner.patch("/api/settlement", json=BANK)

    assert response.status_code == 400
    assert "invalid IFSC code" in response.json()["detail"]
    # Saved anyway — retyping an account number is the chance to make the typo
    # that sends money to a stranger.
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
