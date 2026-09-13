"""What the audit trail records, and what it must not.

The two that carry weight are
`test_an_update_that_changes_nothing_writes_no_row` and
`test_the_record_survives_the_actor_being_deleted`. The first is what keeps the
table readable — a log that grows every time somebody opens a form and presses
save without editing is a log nobody scrolls through during an incident. The
second is why `actor_name` is denormalised: the FK is SET NULL, and a row that
has forgotten who acted is not an audit row.
"""

from __future__ import annotations

from tests.api.conftest import onboard, onboard_body, pay
import pytest
from sqlalchemy import delete, select

from app.models import User, UserRole
from app.models.audit import AdminAuditEvent


@pytest.fixture
async def staff(client, make_user, sign_in, graph):
    user = await make_user("auditor", role=UserRole.superadmin)
    sign_in(client, user)
    graph.happy()
    return client, user


async def _rows(db) -> list[AdminAuditEvent]:
    return list(
        (await db.execute(select(AdminAuditEvent).order_by(AdminAuditEvent.id)))
        .scalars()
        .all()
    )


# --------------------------------------------------------------------- create


async def test_creating_a_restaurant_is_recorded(staff, db):
    client, actor = staff

    created = (
        await onboard(client, db, restaurant={"name": "Audited Place"}, code="c")
    ).json()["restaurant"]

    # ⚠️ TWO ROWS NOW, NOT ONE, BECAUSE ONBOARDING IS TWO ACTS (§124).
    # Creating a restaurant and linking its WABA are separate decisions taken
    # minutes apart with a payment between them, and collapsing them into one
    # audit entry would lose which of the two a rep actually did — the question
    # somebody reading this log during an incident is asking.
    rows = await _rows(db)
    assert [r.action for r in rows] == [
        "restaurant.created",
        "restaurant.connected",
    ]
    row = rows[0]
    assert row.target_type == "restaurant"
    assert row.target_id == created["id"]
    assert row.actor_user_id == actor.id
    assert row.actor_name == "auditor"
    assert row.detail["slug"] == created["slug"]


async def test_a_refused_create_records_nothing(staff, db):
    """A 409 rolls back. The audit row must roll back with it.

    Both are added in one transaction precisely so a restaurant cannot exist
    without its record — the converse has to hold too, or the log accumulates
    creations that never happened.
    """
    client, _ = staff
    await onboard(client, db, restaurant={"name": "Twice"}, code="c")
    duplicate = await onboard(client, db, restaurant={"name": "Twice"}, code="c")

    assert duplicate.status_code == 409
    # The first onboarding wrote two rows (created, connected); the refused
    # duplicate wrote none.
    assert [r.action for r in await _rows(db)] == [
        "restaurant.created",
        "restaurant.connected",
    ]


# --------------------------------------------------------------------- update


async def test_an_update_records_only_what_moved(staff, db):
    client, _ = staff
    created = (
        await onboard(client, db, restaurant={"name": "Movers", "cuisine": "Biryani", "prep_time_minutes": 30}, code="c")
    ).json()["restaurant"]

    await client.patch(
        f"/api/admin/restaurants/{created['id']}",
        # cuisine changes; prep_time is re-sent unchanged.
        json={"cuisine": "Chinese", "prep_time_minutes": 30},
    )

    update = (await _rows(db))[-1]
    assert update.action == "restaurant.updated"
    assert set(update.detail) == {"cuisine"}, (
        "a field re-sent at its existing value is not a change"
    )
    assert update.detail["cuisine"] == {"from": "Biryani", "to": "Chinese"}


async def test_an_update_that_changes_nothing_writes_no_row(staff, db):
    client, _ = staff
    created = (
        await onboard(client, db, restaurant={"name": "Static", "cuisine": "Biryani"}, code="c")
    ).json()["restaurant"]
    before = len(await _rows(db))

    response = await client.patch(
        f"/api/admin/restaurants/{created['id']}", json={"cuisine": "Biryani"}
    )

    assert response.status_code == 200
    assert len(await _rows(db)) == before


async def test_a_failed_update_records_nothing(staff, db):
    client, _ = staff
    response = await client.patch(
        "/api/admin/restaurants/99999", json={"cuisine": "Ghost"}
    )
    assert response.status_code == 404
    assert await _rows(db) == []


# ------------------------------------------------------------------ durability


async def test_the_record_survives_the_actor_being_deleted(staff, db):
    """SET NULL on the FK, and `actor_name` is why that is not a loss."""
    client, actor = staff
    await onboard(client, db, restaurant={"name": "Outlives"}, code="c")

    await db.execute(delete(User).where(User.id == actor.id))
    await db.commit()

    row = (await _rows(db))[0]
    assert row.actor_user_id is None      # the FK let go
    assert row.actor_name == "auditor"    # the answer did not


async def test_no_audit_detail_carries_a_credential(staff, db):
    client, _ = staff
    created = (
        await onboard(client, db, restaurant={"name": "Careful", "owner_phone": "919000000001"}, code="c")
    ).json()["restaurant"]
    await client.patch(
        f"/api/admin/restaurants/{created['id']}", json={"owner_phone": "919000000002"}
    )

    for row in await _rows(db):
        blob = str(row.detail).lower()
        for forbidden in ("token", "secret", "password", "credential"):
            assert forbidden not in blob


# ------------------------------------------------------------------ ownership


async def test_owner_phone_is_readable_in_detail(staff, db):
    client, _ = staff
    created = (
        await onboard(client, db, restaurant={"name": "Has Owner", "owner_phone": "919000000001"}, code="c")
    ).json()["restaurant"]

    assert created["owner_phone"] == "919000000001"

    detail = (await client.get(f"/api/admin/restaurants/{created['id']}")).json()
    assert detail["owner_phone"] == "919000000001"


async def test_owner_phone_never_appears_in_the_list(staff, db):
    """A staff list that renders 300 owners' personal numbers is a list that
    leaks 300 personal numbers. It belongs on the one restaurant being worked
    on, not on the index.
    """
    client, _ = staff
    await onboard(client, db, restaurant={"name": "Private", "owner_phone": "919876543210"}, code="c")

    listing = await client.get("/api/admin/restaurants")
    assert listing.status_code == 200
    assert "Private" in listing.text          # the row is genuinely there
    assert "919876543210" not in listing.text
    assert "owner_phone" not in listing.text


@pytest.mark.parametrize("bad", ["+919000000001", "9000 000 001", "not-a-number"])
async def test_owner_phone_is_validated_like_the_business_number(staff, bad, db):
    client, _ = staff
    response = await onboard(client, db, restaurant={"name": "Bad Owner", "owner_phone": bad}, code="c")
    assert response.status_code == 422
