"""Settlement onboarding through the staff boundary, with no gateway calls."""
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.billing import cashfree
from app.models import Restaurant, UserRole
from app.models.audit import AdminAuditEvent
from app.orders import payments
from tests.api.conftest import onboard_body


# ⚠️ THIS FILE IS ABOUT REGISTERING A CASHFREE VENDOR, so it opts into the
# split explicitly. `diner_payments_split_enabled` now defaults to OFF —
# registering a settlement destination sends money outward and must never be
# what happens when nobody chose.
@pytest.fixture(autouse=True)
def _split_on(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "diner_payments_split_enabled", True)

BANK = {"bank_account_number": "000123456789", "bank_ifsc": "YESB0000262",
        "bank_account_holder": "Kitchen Owner"}


@pytest.fixture
async def staff(client, make_user, sign_in, monkeypatch):
    sign_in(client, await make_user("bank-rep", role=UserRole.superadmin))
    monkeypatch.setattr(cashfree, "create_vendor", AsyncMock(return_value={"status": "IN_BANK_VALIDATION"}))
    monkeypatch.setattr(cashfree, "get_vendor", AsyncMock(side_effect=cashfree.CashfreeError("not found")))
    return client


async def create(staff, **bank):
    body = onboard_body(restaurant={"name": "Bank Kitchen", "owner_phone": "919000000001", **bank})
    body.pop("code")
    return await staff.post("/api/admin/restaurants", json=body)


async def test_normalised_bank_details_register_without_leaking_account(staff, db):
    response = await create(staff, **{**BANK, "bank_account_number": "0001 2345 6789",
                                     "bank_ifsc": " yesb0000262 ",
                                     "bank_account_holder": " Kitchen   Owner "})
    assert response.status_code == 201, response.text
    result = response.json()
    row = await db.get(Restaurant, result["restaurant"]["id"])
    assert row.bank_account_number == BANK["bank_account_number"]
    assert row.bank_ifsc == BANK["bank_ifsc"]
    assert row.bank_account_holder == BANK["bank_account_holder"]
    assert row.cashfree_vendor_id == payments.vendor_id_for(row.id)
    assert "bank_account_number" not in result["restaurant"]
    assert BANK["bank_account_number"] not in response.text
    assert result["terms_url"]
    cashfree.create_vendor.assert_awaited_once()


@pytest.mark.parametrize("bank", [
    {"bank_account_number": BANK["bank_account_number"]},
    {**BANK, "bank_account_holder": "   "},
    {**BANK, "bank_ifsc": "YESB1000262"},
    {**BANK, "bank_account_number": 123456789},
    {**BANK, "bank_account_number": "１２３４５６７８９"},
    {**BANK, "bank_account_holder": "x" * 101},
])
async def test_bad_bank_details_create_nothing(staff, db, bank):
    response = await create(staff, **bank)
    assert response.status_code == 422
    assert await db.scalar(select(Restaurant.id).where(Restaurant.name == "Bank Kitchen")) is None
    cashfree.create_vendor.assert_not_awaited()


async def test_gateway_failure_keeps_created_identity_and_retry_uses_same_row(staff, db):
    cashfree.create_vendor.side_effect = cashfree.CashfreeError("unavailable")
    response = await create(staff, **BANK)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["settlement_warning"]
    assert result["terms_url"]
    restaurant_id = result["restaurant"]["id"]
    cashfree.create_vendor.side_effect = None
    retry = await staff.patch(f"/api/admin/restaurants/{restaurant_id}", json={})
    assert retry.status_code == 200, retry.text
    assert retry.json()["cashfree_vendor_id"] == payments.vendor_id_for(restaurant_id)
    rows = (await db.scalars(select(Restaurant).where(Restaurant.name == "Bank Kitchen"))).all()
    assert len(rows) == 1


async def test_timeout_recovers_only_a_matching_remote_vendor(staff):
    cashfree.create_vendor.side_effect = cashfree.CashfreeError("timed out")
    async def existing(vendor_id):
        return {"vendor_id": vendor_id, "bank": {
            "account_number": BANK["bank_account_number"], "ifsc": BANK["bank_ifsc"],
            "account_holder": BANK["bank_account_holder"]}, "status": "IN_BANK_VALIDATION"}
    cashfree.get_vendor.side_effect = existing
    response = await create(staff, **BANK)
    assert response.status_code == 201
    assert response.json()["restaurant"]["cashfree_vendor_id"]
    assert response.json()["settlement_warning"] is None


async def test_mismatched_remote_account_is_never_linked(staff):
    cashfree.create_vendor.side_effect = cashfree.CashfreeError("duplicate")
    cashfree.get_vendor.side_effect = None
    cashfree.get_vendor.return_value = {"vendor_id": "rest1", "bank": {"account_number": "999999999"}}
    response = await create(staff, **BANK)
    assert response.json()["restaurant"]["cashfree_vendor_id"] is None
    assert response.json()["settlement_warning"]


async def test_registered_bank_cannot_silently_diverge_from_cashfree(staff, restaurant, db):
    for key, value in BANK.items(): setattr(restaurant, key, value)
    restaurant.cashfree_vendor_id = "rest-existing"
    await db.commit()
    response = await staff.patch(f"/api/admin/restaurants/{restaurant.id}", json={**BANK, "bank_account_number": "999123456789"})
    assert response.status_code == 409
    await db.refresh(restaurant)
    assert restaurant.bank_account_number == BANK["bank_account_number"]
    cashfree.create_vendor.assert_not_awaited()


async def test_update_audit_records_change_without_bank_values(staff, restaurant, db):
    response = await staff.patch(f"/api/admin/restaurants/{restaurant.id}", json=BANK)
    assert response.status_code == 200, response.text
    events = (await db.scalars(select(AdminAuditEvent))).all()
    details = str([event.detail for event in events])
    assert "bank_account_number" in details
    assert all(value not in details for value in BANK.values())
