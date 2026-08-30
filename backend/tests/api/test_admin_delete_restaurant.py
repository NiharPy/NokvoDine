"""Hard-deleting a restaurant, and the four ways that could go wrong.

⚠️ THIS IS THE ONLY IRREVERSIBLE ROUTE IN THE API. Everything else in
`app/api/admin.py` either creates something or flips a status — `disconnect`
even says so: *"Retire a connection. The row is kept — it is the audit trail."*
This one keeps nothing, so the tests are about what it REFUSES as much as what
it removes.

The four:

    the wrong tenant           a mistyped id, confirmed by the id it mistyped
    orders mid-service         food somebody is waiting for, silently binned
    the audit trail            deleted along with the thing it was recording
    an orphaned owner          an account that signs in and belongs to nothing

The cascade itself is exercised rather than asserted from the model
definitions: `tests/api/conftest.py` sets `PRAGMA foreign_keys=ON`, so a row
written here really is removed by the database, not by this test's own
bookkeeping.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, text

from app.models import Restaurant, UserRole
from app.models.audit import AdminAuditEvent
from app.models.order import Order, OrderStatus
from app.models.user import User


@pytest.fixture
async def staff(client, make_user, sign_in):
    user = await make_user("staff", role=UserRole.superadmin)
    sign_in(client, user)
    return user


async def _order(db, restaurant, *, code: str, status: OrderStatus) -> Order:
    order = Order(
        restaurant_id=restaurant.id,
        code=code,
        status=status,
        diner_wa_id="919000000000",
        subtotal_paise=50_000,
        delivery_paise=4_500,
        tax_paise=0,
        total_paise=54_500,
    )
    db.add(order)
    await db.commit()
    return order


# ------------------------------------------------------------ the guard rail


async def test_the_confirmation_is_the_slug_not_the_id(client, restaurant, staff):
    """⚠️ THE ID IS ALREADY IN THE PATH.

    Confirming with it would only prove the caller can copy a number they may
    have typed wrong in the first place — which is the exact mistake worth
    catching. Naming the tenant is an independent statement of intent.
    """
    response = await client.delete(
        f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.id}"
    )

    assert response.status_code == 400
    assert restaurant.slug in response.json()["detail"]


async def test_a_missing_confirmation_is_rejected_by_validation(
    client, restaurant, staff
):
    """Required, so it cannot be forgotten rather than merely discouraged."""
    response = await client.delete(f"/api/admin/restaurants/{restaurant.id}")
    assert response.status_code == 422


async def test_the_wrong_slug_does_not_delete_a_real_restaurant(
    client, db, restaurant, staff
):
    """The scenario the guard exists for: right slug, WRONG id."""
    other = Restaurant(slug="other-kitchen", name="Other Kitchen")
    db.add(other)
    await db.commit()

    # Confirming with `other`'s slug while pointing at `restaurant`'s id.
    response = await client.delete(
        f"/api/admin/restaurants/{restaurant.id}?confirm={other.slug}"
    )

    assert response.status_code == 400
    assert await db.get(Restaurant, restaurant.id) is not None
    assert await db.get(Restaurant, other.id) is not None


async def test_a_restaurant_that_does_not_exist_is_404(client, staff):
    response = await client.delete("/api/admin/restaurants/999999?confirm=anything")
    assert response.status_code == 404


# ---------------------------------------------------------- orders in flight


@pytest.mark.parametrize(
    "status", [OrderStatus.new, OrderStatus.preparing, OrderStatus.out_for_delivery]
)
async def test_orders_still_in_flight_refuse_the_delete(
    client, db, restaurant, staff, status
):
    """⚠️ FOOD SOMEBODY IS WAITING FOR.

    `app/orders/sla.py:39-41` refuses to touch orders mid-cook "because only a
    human can decide what happened to real food". Here a human CAN decide, so
    this is a 409 they may override — not a prohibition.
    """
    await _order(db, restaurant, code=f"ND{status.value[:4].upper()}1", status=status)

    response = await client.delete(
        f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
    )

    assert response.status_code == 409
    assert "in flight" in response.json()["detail"]
    assert await db.get(Restaurant, restaurant.id) is not None


@pytest.mark.parametrize("status", [OrderStatus.completed, OrderStatus.cancelled])
async def test_settled_orders_do_not_block(client, db, restaurant, staff, status):
    """Only LIVE orders block. A finished restaurant is deletable."""
    await _order(db, restaurant, code=f"NDDONE{status.value[:2]}", status=status)

    response = await client.delete(
        f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
    )

    assert response.status_code == 200
    assert response.json()["deleted"]["orders"] == 1


async def test_force_overrides_the_in_flight_refusal(client, db, restaurant, staff):
    await _order(db, restaurant, code="NDLIVE1", status=OrderStatus.preparing)

    response = await client.delete(
        f"/api/admin/restaurants/{restaurant.id}"
        f"?confirm={restaurant.slug}&force=true"
    )

    assert response.status_code == 200
    assert await db.get(Restaurant, restaurant.id) is None


# ------------------------------------------------------------- the cascade


async def test_the_restaurant_and_its_orders_are_really_gone(
    client, db, restaurant, staff
):
    """Exercised against the database, not asserted from the model definitions.

    `PRAGMA foreign_keys=ON` in the conftest is what makes this meaningful: the
    order is removed by the CASCADE, not by anything this test or the endpoint
    does explicitly.
    """
    await _order(db, restaurant, code="NDGONE1", status=OrderStatus.completed)
    restaurant_id = restaurant.id

    response = await client.delete(
        f"/api/admin/restaurants/{restaurant_id}?confirm={restaurant.slug}"
    )

    assert response.status_code == 200
    assert await db.get(Restaurant, restaurant_id) is None
    remaining = (
        await db.execute(
            select(func.count()).select_from(Order)
            .where(Order.restaurant_id == restaurant_id)
        )
    ).scalar_one()
    assert remaining == 0


async def test_the_counts_are_taken_before_the_delete(client, db, restaurant, staff):
    """⚠️ AFTERWARDS THERE IS NOTHING LEFT TO COUNT.

    The response is the only place these numbers can come from, which is why
    they are gathered while the rows still exist.
    """
    for i in range(3):
        await _order(db, restaurant, code=f"NDC{i}", status=OrderStatus.completed)

    body = (
        await client.delete(
            f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
        )
    ).json()

    assert body["deleted"]["orders"] == 3
    assert body["slug"] == restaurant.slug
    # Empty tables are omitted rather than reported as zero — a response full
    # of `"carts": 0` buries the numbers that matter.
    assert all(v > 0 for v in body["deleted"].values())


async def test_an_untouched_restaurant_reports_nothing_deleted(
    client, db, restaurant, staff
):
    body = (
        await client.delete(
            f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
        )
    ).json()
    assert body["deleted"] == {}
    assert body["orphaned"] == {}


# ------------------------------------------------------------------- owners


async def test_the_owner_is_deleted_with_the_restaurant(
    client, db, restaurant, make_user, staff
):
    """⚠️ `users.restaurant_id` IS `ON DELETE SET NULL`.

    Left alone, the owner would survive as an account that can sign in and
    belongs to nothing — and `app/api/admin.py` notes that a user with no
    `restaurant_id` is the shape a STAFF account has.
    """
    owner = await make_user("owner", role=UserRole.owner)
    owner.restaurant_id = restaurant.id
    await db.commit()

    body = (
        await client.delete(
            f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
        )
    ).json()

    assert body["deleted"]["users"] == 1
    assert await db.get(User, owner.id) is None


async def test_a_superadmin_is_never_deleted(
    client, db, restaurant, make_user, staff
):
    """⚠️ STAFF OUTLIVE TENANTS, whatever their `restaurant_id` says.

    A staff account that happens to carry a restaurant id must not be removed
    by deleting that restaurant — that is how an operator deletes their own
    ability to log in.
    """
    stray = await make_user("stray-staff", role=UserRole.superadmin)
    stray.restaurant_id = restaurant.id
    await db.commit()

    await client.delete(
        f"/api/admin/restaurants/{restaurant.id}?confirm={restaurant.slug}"
    )

    # ⚠️ ASKED OF THE DATABASE, NOT THE ORM. The app and this test share one
    # session, so `db.get` would hand back the identity-mapped object and never
    # see the database-level `SET NULL` — the assertion would be about
    # SQLAlchemy's cache rather than about what actually happened. (`expire_all`
    # is not the fix either: it defers the load to attribute access, which then
    # attempts IO outside the greenlet.)
    row = (
        await db.execute(
            text("SELECT id, restaurant_id FROM users WHERE id = :id"),
            {"id": stray.id},
        )
    ).first()

    assert row is not None          # staff outlive tenants
    assert row.restaurant_id is None  # SET NULL, not deleted


# -------------------------------------------------------------- audit trail


async def test_the_audit_row_survives_the_restaurant(
    client, db, restaurant, staff
):
    """⚠️ THE ONLY REMAINING EVIDENCE THE TENANT EXISTED.

    `admin_audit_log` has no foreign key to `restaurants` — checked against the
    live database, not assumed — so the cascade cannot take the record of its
    own deletion with it.
    """
    await _order(db, restaurant, code="NDAUD1", status=OrderStatus.completed)
    restaurant_id, slug = restaurant.id, restaurant.slug

    await client.delete(f"/api/admin/restaurants/{restaurant_id}?confirm={slug}")

    row = (
        await db.execute(
            select(AdminAuditEvent)
            .where(AdminAuditEvent.action == "restaurant.deleted")
            .order_by(AdminAuditEvent.id.desc())
        )
    ).scalars().first()

    assert row is not None
    assert row.target_id == restaurant_id
    assert row.detail["slug"] == slug
    # The counts are in the record too, so "what did we lose" is answerable
    # from the audit log alone once the response is gone.
    assert row.detail["deleted"]["orders"] == 1


async def test_a_refused_delete_writes_no_audit_row(client, db, restaurant, staff):
    """A guard that fires must leave no trace of a deletion that never was."""
    before = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()

    await client.delete(f"/api/admin/restaurants/{restaurant.id}?confirm=wrong")

    after = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()
    assert after == before


async def test_a_forced_delete_records_what_it_overrode(
    client, db, restaurant, staff
):
    """The override is the interesting part, so it is in the record."""
    await _order(db, restaurant, code="NDFRC1", status=OrderStatus.preparing)

    await client.delete(
        f"/api/admin/restaurants/{restaurant.id}"
        f"?confirm={restaurant.slug}&force=true"
    )

    row = (
        await db.execute(
            select(AdminAuditEvent)
            .where(AdminAuditEvent.action == "restaurant.deleted")
            .order_by(AdminAuditEvent.id.desc())
        )
    ).scalars().first()
    assert row.detail["live_orders_forced"] == 1


# ------------------------------------------------------- the lists vs reality


def test_the_cascade_lists_match_the_actual_schema():
    """⚠️ THE LISTS EXIST ONLY TO COUNT, AND A STALE ONE UNDER-REPORTS SILENTLY.

    `_CASCADES` and `_ORPHANS` are not what performs the delete — the database
    does that — so a table missing from them costs nothing at runtime and
    produces a response that quietly understates what was destroyed. Nobody
    would notice.

    This walks `Base.metadata` for every foreign key pointing at `restaurants`
    and checks the two tuples against it, so adding a table with
    `ondelete="CASCADE"` fails here rather than shipping an incomplete count.
    Written against the metadata rather than a live connection so it runs
    offline — and the same comparison was run against the production schema,
    which is how `menu_item_taste_edges` was found missing in the first place.
    """
    import app.models  # noqa: F401  (register every mapper)
    from app.core.db import Base
    from app.api.admin import _CASCADES, _ORPHANS, _UNCOUNTED_CASCADE

    cascade, set_null, other_column = set(), set(), set()
    for table in Base.metadata.tables.values():
        for column in table.columns:
            for fk in column.foreign_keys:
                if fk.column.table.name != "restaurants":
                    continue
                rule = (fk.ondelete or "").upper()
                if column.name != "restaurant_id":
                    other_column.add(table.name)
                elif rule == "CASCADE":
                    cascade.add(table.name)
                elif rule == "SET NULL":
                    set_null.add(table.name)

    assert cascade - set(_CASCADES) == set(), "a CASCADE table is not being counted"
    assert set(_CASCADES) - cascade == set(), "a listed table does not cascade"

    # `users` is handled explicitly by the route, so it is knowingly excluded.
    assert set_null - set(_ORPHANS) == {"users"}
    assert set(_ORPHANS) - set_null == set()

    # And the one that cannot be counted by `restaurant_id` is accounted for.
    assert other_column == set(_UNCOUNTED_CASCADE)
