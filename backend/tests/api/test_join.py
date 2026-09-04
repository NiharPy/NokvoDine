"""The join-the-network form: what a stranger may do, and what they may not.

⚠️ `POST /api/join` IS THE ONLY UNAUTHENTICATED WRITE SURFACE IN THE PRODUCT.
Every other route either carries a session, a shared secret, or a signed token
in the path. That makes the interesting tests here the negative ones — what the
endpoint refuses, what it does not reveal, and what a caller who can write
still cannot read.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LeadStatus, PartnerLead, UserRole

pytestmark = pytest.mark.asyncio


def body(**over) -> dict:
    """A valid application. Overridden per test so that a test which omits
    something says so, rather than every call site restating the whole form."""
    payload = {
        "restaurant_name": "Spice Route Kitchen",
        "owner_name": "Nihar",
        "phone": "+91 75696 72503",
        "area": "Banjara Hills, Hyderabad",
        "cuisine": "Hyderabadi",
        "daily_orders": "20 - 60",
        "notes": "Two riders of our own.",
    }
    payload.update(over)
    return payload


@pytest.fixture(autouse=True)
def _fresh_limits():
    """The real limiter, emptied between tests.

    ⚠️ NOT DISABLED, AND NOT REPLACED. The limit is part of what makes a public
    write surface defensible, so `test_rate_limited` below asserts it bites —
    which it cannot do against a stub. Replacing the module attribute would not
    work anyway: `limiter(_APPLY_LIMIT, ...)` captures the object in a closure
    when the decorator runs at import, so a later `monkeypatch.setattr` on the
    module changes a name nothing reads.

    What has to be cleared is the SHARED state. Both objects are
    process-global and every test in this file arrives from the same client
    address, so without this the fourth request of the session 429s inside
    whichever test happens to make it.
    """
    from app.api import partners

    partners._APPLY_LIMIT.reset()
    partners._APPLY_CEILING.reset()
    yield
    partners._APPLY_LIMIT.reset()
    partners._APPLY_CEILING.reset()


async def test_a_stranger_can_apply(client: AsyncClient, db: AsyncSession):
    r = await client.post("/api/join", json=body())

    assert r.status_code == 202
    assert r.json() == {"received": True}

    lead = (await db.execute(select(PartnerLead))).scalar_one()
    assert lead.restaurant_name == "Spice Route Kitchen"
    assert lead.status is LeadStatus.new
    assert lead.source == "partners_page"


async def test_the_phone_is_canonicalised(client: AsyncClient, db: AsyncSession):
    """README §41. The number a rep dials must not depend on how it was typed."""
    await client.post("/api/join", json=body(phone="75696 72503"))
    await client.post("/api/join", json=body(phone="+91-75696-72503", notes="second"))

    stored = (await db.execute(select(PartnerLead.phone))).scalars().all()
    assert stored == ["917569672503"]  # one row: the second was the same number


async def test_a_number_that_cannot_be_dialled_is_refused(client: AsyncClient):
    r = await client.post("/api/join", json=body(phone="12"))
    assert r.status_code == 422


async def test_an_empty_optional_field_is_stored_as_absent(
    client: AsyncClient, db: AsyncSession
):
    """The form posts every input it has, so an untouched box arrives as ''."""
    await client.post("/api/join", json=body(cuisine="", notes=""))

    lead = (await db.execute(select(PartnerLead))).scalar_one()
    assert lead.cuisine is None
    assert lead.notes is None


async def test_an_unknown_volume_band_is_refused(client: AsyncClient):
    r = await client.post("/api/join", json=body(daily_orders="a few"))
    assert r.status_code == 422


async def test_extra_fields_are_refused(client: AsyncClient):
    """`extra="forbid"`. An open write surface accepts exactly what it declares."""
    r = await client.post("/api/join", json=body(role="superadmin"))
    assert r.status_code == 422


async def test_the_options_the_form_renders_are_the_options_it_accepts(
    client: AsyncClient,
):
    """The select and the validator are one list, served from one place."""
    from app.api import partners

    offered = (await client.get("/api/join/options")).json()["daily_orders"]
    assert offered, "the form would render an empty select"

    for index, band in enumerate(offered):
        # There are more bands than the per-address limit allows in a minute,
        # and the limit is not what this test is about.
        partners._APPLY_LIMIT.reset()
        r = await client.post(
            "/api/join",
            json=body(phone=f"90000000{index:02d}", daily_orders=band),
        )
        assert r.status_code == 202, f"the form offers {band!r} and the API refuses it"


async def test_resubmitting_updates_rather_than_duplicates(
    client: AsyncClient, db: AsyncSession
):
    """A double-tapped button is one kitchen, not two."""
    await client.post("/api/join", json=body(area="Banjara Hills"))
    r = await client.post("/api/join", json=body(area="Jubilee Hills"))

    assert r.status_code == 202
    # Indistinguishable from the first answer: this endpoint must not be usable
    # to ask whether a number is already in the database.
    assert r.json() == {"received": True}

    lead = (await db.execute(select(PartnerLead))).scalar_one()
    assert lead.area == "Jubilee Hills"


async def test_resubmitting_does_not_reopen_a_lead_a_rep_has_worked(
    client: AsyncClient, db: AsyncSession
):
    """⚠️ The owner's resubmission must not drop the lead back into the inbox."""
    await client.post("/api/join", json=body())
    lead = (await db.execute(select(PartnerLead))).scalar_one()
    lead.status = LeadStatus.contacted
    lead.rep_notes = "Called. Wants to start after Diwali."
    await db.commit()

    await client.post("/api/join", json=body(notes="changed my mind about the fee"))

    await db.refresh(lead)
    assert lead.status is LeadStatus.contacted
    assert lead.rep_notes == "Called. Wants to start after Diwali."
    assert lead.notes == "changed my mind about the fee"


async def test_rate_limited(client: AsyncClient):
    """The configured limit, asserted at its real value rather than a stub's."""
    from app.api import partners

    allowed = partners._APPLY_LIMIT.limit
    for index in range(allowed):
        r = await client.post("/api/join", json=body(phone=f"90000001{index:02d}"))
        assert r.status_code == 202

    refused = await client.post("/api/join", json=body(phone="9000000199"))
    assert refused.status_code == 429


# ----------------------------------------------------------------- the list


async def test_a_stranger_cannot_read_the_leads(client: AsyncClient):
    """The whole reason the two routers are separate objects."""
    await client.post("/api/join", json=body())

    r = await client.get("/api/admin/leads")
    assert r.status_code == 401


async def test_an_owner_cannot_read_the_leads(
    client: AsyncClient, make_user, restaurant, sign_in
):
    """A restaurant owner is signed in and still has no business here."""
    owner = await make_user("Owner", role=UserRole.owner, restaurant=restaurant)
    sign_in(client, owner)

    r = await client.get("/api/admin/leads")
    assert r.status_code == 403


async def test_staff_read_the_list_with_counts(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    await client.post("/api/join", json=body(phone="9000000001"))
    await client.post("/api/join", json=body(phone="9000000002"))
    lead = (
        await db.execute(select(PartnerLead).order_by(PartnerLead.id))
    ).scalars().first()
    lead.status = LeadStatus.contacted
    await db.commit()

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    payload = (await client.get("/api/admin/leads")).json()

    assert payload["total"] == 2
    assert payload["by_status"] == {"new": 1, "contacted": 1}
    assert len(payload["leads"]) == 2


async def test_the_counts_ignore_the_filter(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    """A header that reported the filter back to itself would say nothing."""
    await client.post("/api/join", json=body(phone="9000000001"))
    await client.post("/api/join", json=body(phone="9000000002"))

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    payload = (await client.get("/api/admin/leads?status=declined")).json()

    assert payload["leads"] == []
    assert payload["total"] == 2


async def test_staff_move_a_lead_along(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    await client.post("/api/join", json=body())
    lead = (await db.execute(select(PartnerLead))).scalar_one()

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    r = await client.patch(
        f"/api/admin/leads/{lead.id}",
        json={"status": "contacted", "rep_notes": "Visiting Thursday."},
    )

    assert r.status_code == 200
    assert r.json()["status"] == "contacted"
    assert r.json()["rep_notes"] == "Visiting Thursday."


async def test_a_rep_can_erase_their_own_note(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    """`exclude_unset`, not `exclude_none` — an explicit null means erase."""
    await client.post("/api/join", json=body())
    lead = (await db.execute(select(PartnerLead))).scalar_one()

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    await client.patch(f"/api/admin/leads/{lead.id}", json={"rep_notes": "typo"})
    r = await client.patch(f"/api/admin/leads/{lead.id}", json={"rep_notes": None})

    assert r.json()["rep_notes"] is None


async def test_a_patch_cannot_rewrite_what_the_owner_typed(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    await client.post("/api/join", json=body())
    lead = (await db.execute(select(PartnerLead))).scalar_one()

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    r = await client.patch(
        f"/api/admin/leads/{lead.id}", json={"restaurant_name": "Somewhere Else"}
    )

    assert r.status_code == 422


async def test_a_status_change_is_audited(
    client: AsyncClient, db: AsyncSession, make_user, sign_in
):
    from app.models import AdminAuditEvent

    await client.post("/api/join", json=body())
    lead = (await db.execute(select(PartnerLead))).scalar_one()

    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    await client.patch(f"/api/admin/leads/{lead.id}", json={"status": "onboarded"})

    event = (await db.execute(select(AdminAuditEvent))).scalar_one()
    assert event.action == "partner_lead.update"
    assert event.target_id == lead.id
    # The transition, never the owner's own words.
    assert event.detail == {"status": "onboarded", "fields": ["status"]}


async def test_patching_a_lead_that_is_not_there(
    client: AsyncClient, make_user, sign_in
):
    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    r = await client.patch("/api/admin/leads/9999", json={"status": "declined"})
    assert r.status_code == 404
