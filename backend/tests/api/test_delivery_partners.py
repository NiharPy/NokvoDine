"""The riders a self-delivery restaurant sends orders to.

WHAT THESE ROUTES ARE FOR. README §56 gave a restaurant a switch that turns the
courier router off — no quote, no booking, no `deliveries` row — on the grounds
that the kitchen has a driver standing in it. It did not say who that driver is.
Without a number the system can reach, "self delivery" means the console shows
an order and somebody in the kitchen shouts.

TWO RULES WORTH THE FILE ON THEIR OWN:

  * **A rider is deactivated, never deleted.** `delivery_runs.partner_id` is
    `ON DELETE SET NULL`, so a real delete anonymises every delivery that person
    made — and "who carried this order" is precisely the question asked when
    one goes wrong.
  * **Re-adding a deactivated number reactivates them.** `uq_partner_phone`
    makes a second row impossible, and the realistic way a rep hits it is a
    rider coming back, for whom an error about a row the console never displayed
    would be nonsense.
"""

from __future__ import annotations

import pytest

from app.models import DeliveryPartner, UserRole


@pytest.fixture
async def staff(client, make_user, sign_in):
    sign_in(client, await make_user("staff", role=UserRole.superadmin))


def _url(restaurant_id: int, partner_id: int | None = None) -> str:
    base = f"/api/admin/restaurants/{restaurant_id}/partners"
    return base if partner_id is None else f"{base}/{partner_id}"


# ------------------------------------------------------------------ adding one


async def test_a_rider_is_registered_with_a_normalised_number(
    client, restaurant, staff
):
    """⚠️ THE NUMBER IS COMPLETED, NOT REFUSED.

    A rep standing in a restaurant types the ten digits printed on the rider's
    helmet. `owner_phone` learned this the expensive way — the same human
    existed twice in production under two spellings and sign-in matched neither
    reliably — so `to_e164` completes the short form here too.
    """
    response = await client.post(
        _url(restaurant.id), json={"name": "  Ravi  ", "phone": "9876543210"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["phone"] == "919876543210"
    assert body["name"] == "Ravi"
    assert body["active"] is True


async def test_a_number_that_is_not_digits_is_refused(client, restaurant, staff):
    response = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "+91 98765 43210"}
    )
    assert response.status_code == 422


async def test_a_blank_name_is_refused(client, restaurant, staff):
    """A rider list of one blank row is worse than an empty one — the console
    would render a button nobody can identify."""
    response = await client.post(
        _url(restaurant.id), json={"name": "   ", "phone": "9876543210"}
    )
    assert response.status_code == 422


async def test_the_same_active_number_twice_is_a_conflict(
    client, restaurant, staff
):
    """A genuine duplicate. Succeeding silently would suggest something
    changed when nothing did."""
    await client.post(_url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"})

    response = await client.post(
        _url(restaurant.id), json={"name": "Ravi Kumar", "phone": "9876543210"}
    )

    assert response.status_code == 409
    assert "already registered" in response.json()["detail"]


async def test_re_adding_a_deactivated_rider_brings_them_back(
    client, db, restaurant, staff
):
    """⚠️ NOT A 409, AND THIS IS THE CASE THAT ACTUALLY HAPPENS.

    `uq_partner_phone` makes a second row impossible, so without this the only
    way to re-hire a rider would be an endpoint that un-deletes something the
    console never showed as deleted. The row is reused and renamed.
    """
    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]
    await client.delete(_url(restaurant.id, partner_id))

    response = await client.post(
        _url(restaurant.id), json={"name": "Ravi K", "phone": "9876543210"}
    )

    assert response.status_code == 201
    assert response.json()["id"] == partner_id, "a second row was created"
    assert response.json()["active"] is True
    assert response.json()["name"] == "Ravi K"


# ------------------------------------------------------------------- listing


async def test_deactivated_riders_are_listed_too(client, restaurant, staff):
    """The console needs them in order to offer "reactivate". A rider who is
    off this week is not the same fact as one who never existed."""
    first = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    await client.post(_url(restaurant.id), json={"name": "Sunil", "phone": "9876543211"})
    await client.delete(_url(restaurant.id, first.json()["id"]))

    body = (await client.get(_url(restaurant.id))).json()

    assert [(p["name"], p["active"]) for p in body] == [
        ("Sunil", True),
        ("Ravi", False),
    ], "active riders should sort first"


# --------------------------------------------------------------------- editing


async def test_a_rider_can_be_renamed_and_renumbered(client, restaurant, staff):
    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    response = await client.patch(
        _url(restaurant.id, partner_id), json={"name": "Ravi K", "phone": "9876500000"}
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Ravi K"
    assert response.json()["phone"] == "919876500000"


async def test_moving_a_number_onto_another_rider_is_refused(
    client, restaurant, staff
):
    """The unique constraint would raise a 500 here; this turns it into an
    answer the console can show."""
    await client.post(_url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"})
    second = await client.post(
        _url(restaurant.id), json={"name": "Sunil", "phone": "9876543211"}
    )

    response = await client.patch(
        _url(restaurant.id, second.json()["id"]), json={"phone": "9876543210"}
    )

    assert response.status_code == 409
    assert "already has that number" in response.json()["detail"]


async def test_patching_a_rider_with_their_own_number_is_not_a_clash(
    client, restaurant, staff
):
    """Saving a form without editing the phone must not 409."""
    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )

    response = await client.patch(
        _url(restaurant.id, created.json()["id"]),
        json={"name": "Ravi K", "phone": "9876543210"},
    )

    assert response.status_code == 200


# ---------------------------------------------------------------- deactivating


async def test_delete_deactivates_and_keeps_the_row(client, db, restaurant, staff):
    """⚠️ A DELETE THAT DOES NOT DELETE, and the verb is honest about what the
    console is asking for rather than about what the SQL does."""
    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    response = await client.delete(_url(restaurant.id, partner_id))

    assert response.status_code == 200
    assert response.json()["active"] is False
    assert await db.get(DeliveryPartner, partner_id) is not None, "the row was destroyed"


async def test_deactivating_twice_is_idempotent(client, restaurant, staff):
    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    await client.delete(_url(restaurant.id, partner_id))
    response = await client.delete(_url(restaurant.id, partner_id))

    assert response.status_code == 200
    assert response.json()["active"] is False


# ------------------------------------------------------------------- isolation


async def test_another_restaurants_rider_is_invisible(
    client, db, restaurant, staff, make_user
):
    """⚠️ 404, NOT 403, for both "no such rider" and "not this restaurant's".

    The rule the rest of the tenant-scoped code follows: a 403 would confirm
    the rider exists, which is the fact being protected.
    """
    from app.models import Restaurant

    other = Restaurant(slug="other", name="Other Kitchen")
    db.add(other)
    await db.commit()
    await db.refresh(other)

    created = await client.post(
        _url(other.id), json={"name": "Theirs", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    assert (await client.get(_url(restaurant.id))).json() == []
    assert (
        await client.patch(_url(restaurant.id, partner_id), json={"name": "Mine"})
    ).status_code == 404
    assert (await client.delete(_url(restaurant.id, partner_id))).status_code == 404


async def test_a_rider_on_a_restaurant_that_does_not_exist_is_404(client, staff):
    assert (await client.get(_url(99999))).status_code == 404
    assert (
        await client.post(_url(99999), json={"name": "R", "phone": "9876543210"})
    ).status_code == 404


# ----------------------------------------------------------------------- audit


async def test_every_change_is_recorded(client, db, restaurant, staff):
    """The audit trail is how "who put this number in" is answered later.

    Recorded for the same reason the §56 switch is: a rider list decides where
    food goes, and a change nobody can attribute is one nobody can undo.
    """
    from sqlalchemy import select

    from app.models import AdminAuditEvent

    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]
    await client.patch(_url(restaurant.id, partner_id), json={"name": "Ravi K"})
    await client.delete(_url(restaurant.id, partner_id))
    await client.post(_url(restaurant.id), json={"name": "Ravi K", "phone": "9876543210"})

    actions = [
        row.action
        for row in (
            await db.execute(
                select(AdminAuditEvent)
                .where(AdminAuditEvent.target_type == "delivery_partner")
                .order_by(AdminAuditEvent.id)
            )
        )
        .scalars()
        .all()
    ]

    assert actions == [
        "partner.added",
        "partner.updated",
        "partner.deactivated",
        "partner.reactivated",
    ]


async def test_saving_without_editing_records_nothing(client, db, restaurant, staff):
    """A PATCH that changes nothing is not a change. `changed_fields` compares
    values rather than trusting the request body, so a form saved twice does not
    double the log."""
    from sqlalchemy import func, select

    from app.models import AdminAuditEvent

    created = await client.post(
        _url(restaurant.id), json={"name": "Ravi", "phone": "9876543210"}
    )
    before = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()

    await client.patch(
        _url(restaurant.id, created.json()["id"]),
        json={"name": "Ravi", "phone": "9876543210"},
    )

    after = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()
    assert after == before
