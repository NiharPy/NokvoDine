"""Restaurant Settings uses its own tenant, with the same bank safeguards as staff."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.billing import cashfree
from app.models import Restaurant
from app.models.audit import AdminAuditEvent
from tests.api.test_bank_onboarding import BANK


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
