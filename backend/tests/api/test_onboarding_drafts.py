"""Parking a half-finished onboarding, and picking it up again.

⚠️ **THE LINE THESE TESTS GUARD IS "A DRAFT IS NOT A RESTAURANT".** §124 put the
first server-side write on the wizard's pay step, and parking a draft must not
move it: no slug is taken, no subscription exists, nothing appears in the
restaurant list, and nothing can trade. `test_parking_a_draft_creates_no_restaurant`
is that assertion.

⚠️ AND THE SECOND IS THE BANK SCRUB. `persist.ts` has never written an account
number to the browser, and moving the storage to a server must not quietly
loosen that — so the strip is asserted against a payload that deliberately
contains one, as a hand-rolled request would.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import OnboardingDraft, Restaurant, UserRole

pytestmark = pytest.mark.asyncio

URL = "/api/admin/onboarding-drafts"


@pytest.fixture
async def staff(client, make_user, sign_in):
    user = await make_user("rep", role=UserRole.superadmin)
    sign_in(client, user)
    return client, user


def _payload(**over) -> dict:
    body = {
        "name": "Paradise Biryani",
        "step": "money",
        "payload": {"draft": {"name": "Paradise Biryani", "cuisine": "Hyderabadi"}},
    }
    body.update(over)
    return body


# ----------------------------------------------------------- parking one


async def test_parking_a_draft_creates_no_restaurant(staff, db):
    """⚠️ **THE §124 LINE, AND THE WHOLE REASON THIS TABLE IS SEPARATE.** A
    parked onboarding holds no slug and takes no name, so two reps can both
    have a half-finished "Paradise Biryani" and neither has reserved anything.
    """
    client, _ = staff

    saved = await client.post(URL, json=_payload())

    assert saved.status_code == 200, saved.text
    assert (await db.execute(select(Restaurant))).scalars().all() == []


async def test_a_parked_draft_comes_back_with_its_form_state(staff, db):
    client, _ = staff
    saved = await client.post(URL, json=_payload())

    loaded = await client.get(f"{URL}/{saved.json()['id']}")

    assert loaded.status_code == 200
    assert loaded.json()["payload"]["draft"]["cuisine"] == "Hyderabadi"
    assert loaded.json()["step"] == "money"


async def test_saving_again_overwrites_rather_than_multiplying(staff, db):
    """⚠️ ONE ROUTE FOR CREATE AND UPDATE, because a rep who saves, keeps
    typing and saves again means "update the thing I parked". A create-only
    route leaves four drafts of one restaurant and no way to know which is
    current."""
    client, _ = staff
    first = await client.post(URL, json=_payload())
    draft_id = first.json()["id"]

    again = await client.post(
        URL, json=_payload(id=draft_id, step="documents")
    )

    assert again.status_code == 200
    assert again.json()["id"] == draft_id
    assert again.json()["step"] == "documents"
    rows = (await db.execute(select(OnboardingDraft))).scalars().all()
    assert len(rows) == 1


async def test_saving_onto_a_deleted_draft_is_a_404_not_a_silent_create(
    staff, db
):
    """⚠️ A REP WHOSE DRAFT A COLLEAGUE DELETED MID-VISIT MUST BE TOLD. A silent
    create hands them a second row that looks like the first and is missing
    whatever the other save had added."""
    client, _ = staff

    refused = await client.post(URL, json=_payload(id=4242))

    assert refused.status_code == 404
    assert "no longer exists" in refused.json()["detail"]


# -------------------------------------------------------------- the scrub


async def test_bank_details_are_never_stored(staff, db):
    """⚠️ **STRIPPED AT THE BOUNDARY, NOT ONLY IN THE BROWSER.** The wizard
    strips them before sending; this proves a hand-rolled request cannot get
    one in either. An account number is not something to hold for a deal
    nobody has agreed to, and that rule must not loosen because the storage
    moved from sessionStorage to a table.
    """
    client, _ = staff

    saved = await client.post(
        URL,
        json=_payload(
            payload={
                "draft": {
                    "name": "Paradise Biryani",
                    "bank_account_number": "000123456789",
                    "bank_ifsc": "YESB0000262",
                    "bank_account_holder": "Spice Route Foods LLP",
                }
            }
        ),
    )

    assert saved.status_code == 200
    row = await db.get(OnboardingDraft, saved.json()["id"])
    stored = row.payload["draft"]
    assert stored["bank_account_number"] == ""
    assert stored["bank_ifsc"] == ""
    assert stored["bank_account_holder"] == ""
    # The rest of the draft survives — the scrub is surgical, not a wipe.
    assert stored["name"] == "Paradise Biryani"
    # And nothing is hiding in the serialized row.
    assert "000123456789" not in str(row.payload)


async def test_an_enormous_payload_is_refused(staff, db):
    """An unbounded JSON column on a writable route is a row somebody can make
    arbitrarily large. The ceiling is far above any real draft."""
    client, _ = staff

    refused = await client.post(
        URL, json=_payload(payload={"draft": {"cuisine": "x" * 70_000}})
    )

    assert refused.status_code == 413
    assert (await db.execute(select(OnboardingDraft))).scalars().all() == []


# --------------------------------------------------------------- the list


async def test_the_list_is_newest_first_and_carries_no_payloads(staff, db):
    """⚠️ THE PAYLOAD IS OFF THE LIST ON PURPOSE. It is the whole form state per
    row, and sending every one to render a list of names would make the
    restaurants page carry a dozen half-filled forms nobody asked to see."""
    client, _ = staff
    await client.post(URL, json=_payload(name="First"))
    await client.post(URL, json=_payload(name="Second"))

    listed = await client.get(URL)

    assert listed.status_code == 200
    names = [row["name"] for row in listed.json()]
    assert names == ["Second", "First"]
    assert "payload" not in listed.json()[0]


async def test_a_colleagues_draft_is_listed_and_resumable(
    client, make_user, sign_in, db
):
    """⚠️ **NOT FILTERED TO THE CALLER, DELIBERATELY.** Every route here is
    superadmin-only and a superadmin can already read every restaurant, so a
    draft a colleague started is one they may finish — which is the point when
    the rep who began it is on leave and the owner is waiting.
    """
    asha = await make_user("asha", role=UserRole.superadmin)
    sign_in(client, asha)
    saved = await client.post(URL, json=_payload())
    assert saved.status_code == 200

    ravi = await make_user("ravi", role=UserRole.superadmin)
    sign_in(client, ravi)

    listed = await client.get(URL)
    assert [row["id"] for row in listed.json()] == [saved.json()["id"]]
    # And it says whose visit it was, rather than hiding it.
    assert listed.json()[0]["created_by_user_id"] == asha.id

    loaded = await client.get(f"{URL}/{saved.json()['id']}")
    assert loaded.status_code == 200


# ------------------------------------------------------------- throwing away


async def test_deleting_a_draft_removes_it(staff, db):
    client, _ = staff
    saved = await client.post(URL, json=_payload())

    gone = await client.delete(f"{URL}/{saved.json()['id']}")

    assert gone.status_code == 204
    assert (await db.execute(select(OnboardingDraft))).scalars().all() == []


async def test_deleting_a_draft_twice_is_not_an_error(staff, db):
    """⚠️ IDEMPOTENT, BECAUSE THE WIZARD DELETES THE DRAFT IT RESUMED FROM once
    the restaurant has been created. That call must not fail the visit because
    a colleague tidied up first."""
    client, _ = staff
    saved = await client.post(URL, json=_payload())
    draft_id = saved.json()["id"]

    assert (await client.delete(f"{URL}/{draft_id}")).status_code == 204
    assert (await client.delete(f"{URL}/{draft_id}")).status_code == 204


# -------------------------------------------------------------- the gate


async def test_a_non_superadmin_cannot_touch_drafts(client, make_user, sign_in):
    """A parked onboarding carries a business's PAN and GSTIN. Same gate as
    every other route on this router."""
    # An OWNER: the role a restaurant's own account has. A parked onboarding is
    # a staff artefact and carries somebody else's business identity.
    owner = await make_user("kitchen", role=UserRole.owner)
    sign_in(client, owner)

    assert (await client.get(URL)).status_code in (401, 403)
    assert (await client.post(URL, json=_payload())).status_code in (401, 403)
