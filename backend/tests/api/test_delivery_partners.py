"""The riders a self-delivery restaurant sends orders to.

WHAT THESE ROUTES ARE FOR. README §56 gave a restaurant a switch that turns the
courier router off — no quote, no booking, no `deliveries` row — on the grounds
that the kitchen has a driver standing in it. It did not say who that driver is.
Without a number the system can reach, "self delivery" means the console shows
an order and somebody in the kitchen shouts.

⚠️ THESE MOVED FROM `/api/admin` TO THE MERCHANT CONSOLE (README §111). They
were `SuperAdmin`-gated and took a `restaurant_id` in the path, so a kitchen
could not add its own rider without ringing NOKVO. They are now tenant-scoped:
the restaurant comes from the signed-in user and there is no id in any URL
below, which is why the cross-tenant test had to change shape rather than
merely change its address.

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

from app.models import DeliveryPartner


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in):
    """The restaurant's own account — NOT NOKVO staff any more.

    ⚠️ THE WHOLE POINT OF THE MOVE. These routes used to be
    `/api/admin/restaurants/{id}/partners` behind `SuperAdmin`, so a kitchen
    could not add its own rider without ringing us. They are now tenant-scoped
    console routes, and the tenant comes from THIS user's `restaurant_id` —
    there is no id in any URL below to get wrong.
    """
    sign_in(client, await make_user("owner", restaurant=restaurant))


def _url(rider_id: int | None = None) -> str:
    base = "/api/delivery/riders"
    return base if rider_id is None else f"{base}/{rider_id}"


# ------------------------------------------------------------------ adding one


async def test_a_rider_is_registered_with_a_normalised_number(
    client, restaurant, owner
):
    """⚠️ THE NUMBER IS COMPLETED, NOT REFUSED.

    A rep standing in a restaurant types the ten digits printed on the rider's
    helmet. `owner_phone` learned this the expensive way — the same human
    existed twice in production under two spellings and sign-in matched neither
    reliably — so `to_e164` completes the short form here too.
    """
    response = await client.post(
        _url(), json={"name": "  Ravi  ", "phone": "9876543210"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["phone"] == "919876543210"
    assert body["name"] == "Ravi"
    assert body["active"] is True


async def test_a_number_that_is_not_digits_is_refused(client, restaurant, owner):
    response = await client.post(
        _url(), json={"name": "Ravi", "phone": "+91 98765 43210"}
    )
    assert response.status_code == 422


async def test_a_blank_name_is_refused(client, restaurant, owner):
    """A rider list of one blank row is worse than an empty one — the console
    would render a button nobody can identify."""
    response = await client.post(
        _url(), json={"name": "   ", "phone": "9876543210"}
    )
    assert response.status_code == 422


async def test_the_same_active_number_twice_is_a_conflict(
    client, restaurant, owner
):
    """A genuine duplicate. Succeeding silently would suggest something
    changed when nothing did."""
    await client.post(_url(), json={"name": "Ravi", "phone": "9876543210"})

    response = await client.post(
        _url(), json={"name": "Ravi Kumar", "phone": "9876543210"}
    )

    assert response.status_code == 409
    assert "already registered" in response.json()["detail"]


async def test_re_adding_a_deactivated_rider_brings_them_back(
    client, db, restaurant, owner
):
    """⚠️ NOT A 409, AND THIS IS THE CASE THAT ACTUALLY HAPPENS.

    `uq_partner_phone` makes a second row impossible, so without this the only
    way to re-hire a rider would be an endpoint that un-deletes something the
    console never showed as deleted. The row is reused and renamed.
    """
    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]
    await client.delete(_url(partner_id))

    response = await client.post(
        _url(), json={"name": "Ravi K", "phone": "9876543210"}
    )

    assert response.status_code == 201
    assert response.json()["id"] == partner_id, "a second row was created"
    assert response.json()["active"] is True
    assert response.json()["name"] == "Ravi K"


# ------------------------------------------------------------------- listing


async def test_deactivated_riders_are_listed_too(client, restaurant, owner):
    """The console needs them in order to offer "reactivate". A rider who is
    off this week is not the same fact as one who never existed."""
    first = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    await client.post(_url(), json={"name": "Sunil", "phone": "9876543211"})
    await client.delete(_url(first.json()["id"]))

    body = (await client.get(_url())).json()

    assert [(p["name"], p["active"]) for p in body] == [
        ("Sunil", True),
        ("Ravi", False),
    ], "active riders should sort first"


# --------------------------------------------------------------------- editing


async def test_a_rider_can_be_renamed_and_renumbered(client, restaurant, owner):
    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    response = await client.patch(
        _url(partner_id), json={"name": "Ravi K", "phone": "9876500000"}
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Ravi K"
    assert response.json()["phone"] == "919876500000"


async def test_moving_a_number_onto_another_rider_is_refused(
    client, restaurant, owner
):
    """The unique constraint would raise a 500 here; this turns it into an
    answer the console can show."""
    await client.post(_url(), json={"name": "Ravi", "phone": "9876543210"})
    second = await client.post(
        _url(), json={"name": "Sunil", "phone": "9876543211"}
    )

    response = await client.patch(
        _url(second.json()["id"]), json={"phone": "9876543210"}
    )

    assert response.status_code == 409
    assert "already has that number" in response.json()["detail"]


async def test_patching_a_rider_with_their_own_number_is_not_a_clash(
    client, restaurant, owner
):
    """Saving a form without editing the phone must not 409."""
    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )

    response = await client.patch(
        _url(created.json()["id"]),
        json={"name": "Ravi K", "phone": "9876543210"},
    )

    assert response.status_code == 200


# ---------------------------------------------------------------- deactivating


async def test_delete_deactivates_and_keeps_the_row(client, db, restaurant, owner):
    """⚠️ A DELETE THAT DOES NOT DELETE, and the verb is honest about what the
    console is asking for rather than about what the SQL does."""
    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    response = await client.delete(_url(partner_id))

    assert response.status_code == 200
    assert response.json()["active"] is False
    assert await db.get(DeliveryPartner, partner_id) is not None, "the row was destroyed"


async def test_deactivating_twice_is_idempotent(client, restaurant, owner):
    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]

    await client.delete(_url(partner_id))
    response = await client.delete(_url(partner_id))

    assert response.status_code == 200
    assert response.json()["active"] is False


# ------------------------------------------------------------------- isolation


async def test_another_restaurants_rider_is_invisible(
    client, db, restaurant, owner
):
    """⚠️ 404, NOT 403, for both "no such rider" and "not this restaurant's".

    The rule the rest of the tenant-scoped code follows: a 403 would confirm
    the rider exists, which is the fact being protected.

    ⚠️ THE OTHER RESTAURANT'S RIDER IS CREATED IN THE DATABASE, NOT THROUGH THE
    API, and that is the move's dividend rather than a test workaround. There
    is no longer any request this signed-in owner could send that would put a
    rider on another restaurant: the tenant is read from their session and the
    URL carries no id to tamper with. Only the id in the path is still theirs
    to change, so that is the only thing left worth testing.
    """
    from app.models import DeliveryPartner as Rider
    from app.models import Restaurant

    other = Restaurant(slug="other", name="Other Kitchen")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    theirs = Rider(restaurant_id=other.id, name="Theirs", phone="919876543210")
    db.add(theirs)
    await db.commit()
    await db.refresh(theirs)

    assert (await client.get(_url())).json() == []
    assert (
        await client.patch(_url(theirs.id), json={"name": "Mine"})
    ).status_code == 404
    assert (await client.delete(_url(theirs.id))).status_code == 404


async def test_an_account_with_no_restaurant_cannot_reach_the_roster(
    client, make_user, sign_in
):
    """409, not 404 — `app/core/tenancy.py`'s distinction, kept visible here.

    The account is valid; it is simply not attached to a restaurant yet, which
    signup does not ask about. Answering 404 would send somebody looking for a
    missing route instead of a missing link.
    """
    sign_in(client, await make_user("unattached"))
    assert (await client.get(_url())).status_code == 409


# ----------------------------------------------------------------------- audit


async def test_every_change_is_recorded(client, db, restaurant, owner):
    """The audit trail is how "who put this number in" is answered later.

    Recorded for the same reason the §56 switch is: a rider list decides where
    food goes, and a change nobody can attribute is one nobody can undo.
    """
    from sqlalchemy import select

    from app.models import AdminAuditEvent

    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    partner_id = created.json()["id"]
    await client.patch(_url(partner_id), json={"name": "Ravi K"})
    await client.delete(_url(partner_id))
    await client.post(_url(), json={"name": "Ravi K", "phone": "9876543210"})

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


async def test_saving_without_editing_records_nothing(client, db, restaurant, owner):
    """A PATCH that changes nothing is not a change. `changed_fields` compares
    values rather than trusting the request body, so a form saved twice does not
    double the log."""
    from sqlalchemy import func, select

    from app.models import AdminAuditEvent

    created = await client.post(
        _url(), json={"name": "Ravi", "phone": "9876543210"}
    )
    before = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()

    await client.patch(
        _url(created.json()["id"]),
        json={"name": "Ravi", "phone": "9876543210"},
    )

    after = (
        await db.execute(select(func.count()).select_from(AdminAuditEvent))
    ).scalar_one()
    assert after == before
