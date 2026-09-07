"""No restaurant exists without a plan, its documents, and an agreement.

⚠️ THE GATE IS THE REQUIREMENT. "Compulsory" enforced by a note in a runbook is
a field, not a control — and the moment to insist on a PAN card is while the
owner is standing in front of the rep with their phone, not in a chase-up a
fortnight later. Every test here is about the refusal happening at that moment.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import (
    DocumentKind,
    Restaurant,
    RestaurantDocument,
    Subscription,
    SubscriptionStatus,
    TermsAcceptance,
    UserRole,
)
from tests.api.conftest import onboard_body, staged_documents

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def staff(client, make_user, sign_in):
    user = await make_user("rep", role=UserRole.superadmin)
    sign_in(client, user)
    return client, user


async def _post(client, **over):
    return await client.post(
        "/api/admin/restaurants/onboard", json=onboard_body(**over)
    )


@pytest.fixture(autouse=True)
def _meta_says_yes(graph):
    """Every leg of the Embedded Signup succeeding.

    These tests are about the gate in front of Meta, not about Meta — so the
    provider answers happily and any refusal below is one this code made.
    """
    graph.happy()
    return graph


async def _restaurants(db):
    return (await db.execute(select(Restaurant))).scalars().all()


# ------------------------------------------------------------------- refusals


async def test_a_plan_is_required(staff, db, graph):
    client, _ = staff
    body = onboard_body()
    del body["plan_code"]

    r = await client.post("/api/admin/restaurants/onboard", json=body)

    assert r.status_code == 422
    assert not await _restaurants(db)


async def test_an_unknown_plan_names_the_real_ones(staff, db, graph):
    client, _ = staff

    r = await _post(client, plan_code="platinum_99")

    assert r.status_code == 422
    assert "basic_1" in r.json()["detail"]
    assert not await _restaurants(db)


async def test_the_incorporation_certificate_is_required(staff, db, graph):
    client, _ = staff

    r = await _post(client, documents=staged_documents(DocumentKind.business_pan))

    assert r.status_code == 422
    assert "incorporation" in r.json()["detail"]
    assert not await _restaurants(db)


async def test_a_sole_proprietor_does_not_need_incorporation(staff, db, graph):
    client, _ = staff

    r = await _post(
        client,
        business_type="sole_proprietor",
        documents=staged_documents(DocumentKind.business_pan),
    )

    assert r.status_code == 201, r.text
    kinds = {
        d.kind
        for d in (await db.execute(select(RestaurantDocument))).scalars().all()
    }
    assert kinds == {DocumentKind.business_pan}


async def test_a_sole_proprietor_still_needs_pan(staff, db, graph):
    client, _ = staff

    r = await _post(
        client,
        business_type="sole_proprietor",
        documents=staged_documents(DocumentKind.incorporation),
    )

    assert r.status_code == 422
    assert "business pan" in r.json()["detail"].lower()
    assert not await _restaurants(db)


async def test_the_business_pan_is_required(staff, db, graph):
    client, _ = staff

    r = await _post(client, documents=staged_documents(DocumentKind.incorporation))

    assert r.status_code == 422
    assert "business pan" in r.json()["detail"].lower()
    assert not await _restaurants(db)


async def test_no_documents_at_all_is_refused(staff, db, graph):
    client, _ = staff

    r = await _post(client, documents=[])

    assert r.status_code == 422
    assert not await _restaurants(db)


async def test_unknown_business_type_is_refused(staff, db, graph):
    client, _ = staff

    r = await _post(client, business_type="partnership")

    assert r.status_code == 422
    assert not await _restaurants(db)


async def test_a_tampered_handle_is_refused(staff, db, graph):
    """⚠️ THE HANDLE IS SIGNED, so a hand-written one names nothing."""
    client, _ = staff

    r = await _post(client, documents=["not-a-real-handle", *staged_documents()])

    assert r.status_code == 422
    assert not await _restaurants(db)


async def test_the_refusals_happen_before_meta_is_called(staff, db, graph):
    """⚠️ META'S CODE IS SINGLE-USE AND SPENDING IT COSTS THE OWNER A REDO.

    Everything answerable without a network call has to be answered first, or a
    forgotten PAN card sends the owner back through the Embedded Signup popup.
    """
    client, _ = staff

    await _post(client, plan_code="nonsense")

    assert graph.requests == [], (
        "Meta was called before the payload was checked; the owner's "
        "single-use code would have been spent on a refusal."
    )


# ------------------------------------------------------------------ successes


async def test_a_gstin_certificate_is_optional(staff, db, graph):
    """§65 already treats a missing GSTIN as "receipts, not tax invoices"."""
    client, _ = staff

    r = await _post(client)

    assert r.status_code == 201, r.text
    kinds = {
        d.kind
        for d in (await db.execute(select(RestaurantDocument))).scalars().all()
    }
    assert kinds == set(("incorporation", "business_pan")) or kinds == {
        DocumentKind.incorporation,
        DocumentKind.business_pan,
    }


async def test_a_gstin_certificate_is_stored_when_given(staff, db, graph):
    client, _ = staff

    r = await _post(
        client,
        documents=staged_documents(
            DocumentKind.incorporation,
            DocumentKind.business_pan,
            DocumentKind.gstin,
        ),
    )

    assert r.status_code == 201, r.text
    rows = (await db.execute(select(RestaurantDocument))).scalars().all()
    assert len(rows) == 3


async def test_documents_arrive_unverified(staff, db, graph):
    """⚠️ THE REP WHO UPLOADED THEM IS NOT THE CHECK."""
    client, _ = staff
    await _post(client)

    rows = (await db.execute(select(RestaurantDocument))).scalars().all()
    assert rows
    assert all(r.verified_at is None for r in rows)
    assert all(r.verified_by_user_id is None for r in rows)


async def test_the_plan_becomes_a_pending_subscription(staff, db, graph):
    """⚠️ `pending_mandate` IS NORMAL. UPI Autopay is approved on the owner's
    phone later, and blocking go-live on it would strand a working kitchen."""
    client, _ = staff

    r = await _post(client, plan_code="growth_12")

    assert r.status_code == 201, r.text
    sub = await db.scalar(select(Subscription))
    assert sub.plan_code == "growth_12"
    assert sub.term_months == 12
    assert sub.status is SubscriptionStatus.pending_mandate
    assert sub.charges_collected == 0


# ------------------------------------------------------------- the kitchen shut


async def test_a_new_restaurant_cannot_take_orders_yet(staff, db, graph):
    """⚠️ CREATED SHUT. Nobody has agreed to anything yet, and a kitchen taking
    money under an unaccepted agreement is what the agreement is for."""
    client, _ = staff

    r = await _post(client)

    assert r.status_code == 201, r.text
    restaurant = (await _restaurants(db))[0]
    assert restaurant.accepts_orders is False


async def test_the_response_carries_the_owners_terms_link(staff, db, graph):
    """The rep reads it out or shows the QR; they do not click it."""
    client, _ = staff

    body = (await _post(client)).json()

    assert body["terms_url"], body
    assert "/a/" in body["terms_url"]
    assert body["plan_code"] == "basic_1"


async def test_accepting_the_terms_opens_the_kitchen(staff, db, graph):
    """The one transition that turns a created restaurant into a trading one."""
    client, _ = staff
    url = (await _post(client)).json()["terms_url"]
    token = url.rsplit("/", 1)[-1]

    restaurant = (await _restaurants(db))[0]
    assert restaurant.accepts_orders is False

    r = await client.post(
        f"/api/terms/{token}/accept", json={"name": "The Owner"}
    )
    assert r.status_code == 200, r.text

    await db.refresh(restaurant)
    assert restaurant.accepts_orders is True

    row = await db.scalar(select(TermsAcceptance))
    assert row.accepted_name == "The Owner"


async def test_the_audit_row_names_the_plan_and_the_document_kinds(
    staff, db, graph
):
    """⚠️ KINDS, NEVER BLOB NAMES. The audit log is read during incidents and
    should not double as a directory of object keys."""
    from app.models import AdminAuditEvent

    client, _ = staff
    await _post(client, plan_code="visibility_9")

    row = await db.scalar(
        select(AdminAuditEvent).where(
            AdminAuditEvent.action == "restaurant.onboarded"
        )
    )
    assert row.detail["plan"] == "visibility_9"
    assert sorted(row.detail["documents"]) == ["business_pan", "incorporation"]
    assert "kyc/" not in str(row.detail)
