"""The owner's console account, made by the signup that connects them.

WHY THIS IS THE LOAD-BEARING TEST FILE. Restaurant owners cannot sign up and
cannot use a password, so if `provision_owner` does not run — or runs and
attaches the wrong row — the restaurant is connected, taking orders, and
NOBODY CAN SEE IT. That failure is silent: the WhatsApp connection goes live,
the rep drives away, and the gap only shows up when the owner tries to sign in
days later.

The refusals matter as much as the happy path. Each of them is a way somebody
ELSE's account changes because a popup was completed on a rep's laptop, and
each leaves every existing row untouched by design.
"""

from __future__ import annotations

import pytest

from sqlalchemy import select

from app.identity.owner import OwnerOutcome
from app.models import Restaurant, User, UserRole
from app.models.whatsapp import WhatsAppAccount

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def staff(client, make_user, sign_in, graph):
    """A signed-in rep, with Graph answering happily.

    Local rather than in `conftest.py` for the reason the other admin test
    modules keep their own: `test_admin_onboard.py`'s deliberately does NOT
    prime `graph`, because its subject is what happens when Meta refuses.
    """
    sign_in(client, await make_user("nokvo-staff", role=UserRole.superadmin))
    graph.happy()
    return client


async def run_onboarding(staff, db, name: str = "Paradise Biryani", **extra):
    """Create, pay and connect. Named so it cannot shadow the conftest helper
    it delegates to — an earlier draft called this `onboard` and recursed."""
    from tests.api.conftest import onboard as _flow
    from tests.api.conftest import onboard_body

    body = onboard_body(restaurant={"name": name, **extra}, code="signup-code")
    return await _flow(staff, db, **body)


async def user_by_facebook(db, facebook_user_id: str) -> User | None:
    from sqlalchemy import select

    return (
        await db.execute(
            select(User).where(User.facebook_user_id == facebook_user_id)
        )
    ).scalar_one_or_none()


# ------------------------------------------------------------- the happy path


async def test_onboarding_creates_the_owners_account(staff, graph, db):
    response = await run_onboarding(staff, db)

    assert response.status_code == 201
    body = response.json()
    assert body["owner"]["outcome"] == OwnerOutcome.created.value
    assert body["owner"]["can_sign_in"] is True

    owner = await user_by_facebook(db, graph.fb_user_id)
    assert owner is not None
    assert owner.restaurant_id == body["restaurant"]["id"]
    assert owner.role is UserRole.owner


async def test_the_owner_has_no_staff_credential(staff, graph, db):
    """No password anywhere (README §76), and no Google credential either.
    Facebook — asserted elsewhere — is the whole of what an owner proves."""
    await run_onboarding(staff, db)

    owner = await user_by_facebook(db, graph.fb_user_id)
    assert owner.google_sub is None
    assert owner.google_email is None


async def test_the_name_comes_from_the_restaurant(staff, graph, db):
    """Not from Facebook — a rep reading `users` wants to see the restaurant."""
    body = (await run_onboarding(staff, db, name="Paradise Biryani Secunderabad")).json()

    assert body["owner"]["name"] == body["restaurant"]["slug"][:27]


async def test_a_taken_name_gets_a_suffix_rather_than_failing(
    staff, graph, db, make_user
):
    await make_user("paradise-biryani")

    body = (await run_onboarding(staff, db, name="Paradise Biryani")).json()

    assert body["owner"]["outcome"] == OwnerOutcome.created.value
    assert body["owner"]["name"].startswith("paradise-biryani.")


async def test_the_owner_can_then_sign_in_and_sees_their_restaurant(staff, graph, client, db):
    """THE WHOLE POINT, end to end.

    The rep onboards; the owner walks away; later, on their own machine, they
    press "Continue with Facebook" and land in their own console. Nothing was
    typed, mailed, or shared in between.
    """
    created = (await run_onboarding(staff, db)).json()

    client.cookies.clear()
    signed_in = await client.post("/api/auth/facebook", json={"code": "login-code"})

    assert signed_in.status_code == 200
    assert signed_in.json()["restaurant_id"] == created["restaurant"]["id"]
    assert signed_in.json()["role"] == "owner"


# ----------------------------------------------------------------- the refusals


async def test_a_staff_facebook_account_is_never_made_a_merchant(
    staff, graph, db, make_user
):
    """The rep finished the popup with their own Facebook — a real mistake.

    Attaching them would turn a NOKVO staff account into a restaurant's
    merchant account, and `require_superadmin` would then be answering for
    somebody who also holds a tenant.
    """
    rep = await make_user(
        "the-rep", role=UserRole.superadmin, facebook_user_id=graph.fb_user_id
    )

    body = (await run_onboarding(staff, db)).json()

    assert body["owner"]["outcome"] == OwnerOutcome.is_staff.value
    assert body["owner"]["can_sign_in"] is False
    # Deliberately unnamed: it is a staff account, not this restaurant's owner.
    assert body["owner"]["name"] is None

    await db.refresh(rep)
    assert rep.restaurant_id is None
    assert rep.role is UserRole.superadmin
    # And the restaurant itself is still real and connected.
    assert body["whatsapp"]["status"] == "live"


async def test_an_owner_of_another_restaurant_is_not_moved(
    staff, graph, db, make_user, restaurant
):
    """Moving them would strip their FIRST restaurant of its only account."""
    incumbent = await make_user(
        "victim", facebook_user_id=graph.fb_user_id, restaurant=restaurant
    )

    body = (await run_onboarding(staff, db)).json()

    assert body["owner"]["outcome"] == OwnerOutcome.runs_another.value
    assert body["owner"]["can_sign_in"] is False

    await db.refresh(incumbent)
    assert incumbent.restaurant_id == restaurant.id


async def test_an_unattached_account_is_attached_rather_than_duplicated(
    staff, graph, db, make_user
):
    orphan = await make_user("already-here", facebook_user_id=graph.fb_user_id)

    body = (await run_onboarding(staff, db)).json()

    assert body["owner"]["outcome"] == OwnerOutcome.attached.value
    await db.refresh(orphan)
    assert orphan.restaurant_id == body["restaurant"]["id"]
    # One account for one Facebook identity, still.
    assert len((await db.execute(User.__table__.select())).all()) == 2  # + the rep


async def test_a_grant_naming_no_user_still_produces_a_restaurant(staff, graph, db):
    """An app or system-user token authorises things without being anybody.

    The restaurant is connected and takes orders; only the owner account is
    missing, and the rep is told so rather than losing a live WABA.
    """
    graph.fb_user_id = ""

    response = await run_onboarding(staff, db)

    assert response.status_code == 201
    body = response.json()
    assert body["owner"]["outcome"] == OwnerOutcome.no_user.value
    assert body["owner"]["can_sign_in"] is False
    assert body["whatsapp"]["status"] == "live"


async def test_a_refused_connection_creates_no_owner(staff, graph, db):
    """No owner account, and the restaurant that exists cannot trade.

    ⚠️ THIS USED TO ASSERT THAT NOTHING AT ALL WAS WRITTEN, AND §124 TRADED THAT
    AWAY. Payment is now a hard gate before Meta's popup, so the restaurant has
    to exist before there is anything to charge for — a Meta refusal therefore
    leaves a row behind where it once left none.

    What still holds is the part that mattered: the owner account comes only
    from the grant, so a refusal produces none. And the restaurant is shut,
    unconnected and invisible to diners; `OnboardingReconciler._reap_abandoned`
    removes it.
    """
    import httpx

    graph.respond(lambda request: httpx.Response(400, json={"error": {"message": "no"}}))

    await run_onboarding(staff, db)

    assert (await user_by_facebook(db, graph.fb_user_id)) is None
    rows = (await db.execute(Restaurant.__table__.select())).all()
    assert len(rows) == 1
    restaurant = await db.scalar(select(Restaurant))
    assert restaurant.accepts_orders is False
    assert (
        await db.scalar(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ) is None


async def test_a_duplicate_slug_rolls_back_the_owner_too(staff, graph, db):
    """The savepoint inside `provision_owner` must not survive the outer abort."""
    await run_onboarding(staff, db, name="Bawarchi")
    before = len((await db.execute(User.__table__.select())).all())

    second = await run_onboarding(staff, db, name="Bawarchi")

    assert second.status_code == 409
    assert len((await db.execute(User.__table__.select())).all()) == before


# --------------------------------------------------------------- the audit trail


async def test_the_audit_row_names_the_outcome_but_not_the_facebook_id(
    staff, graph, db
):
    """An incident reader needs to know an account was made, and which one.

    A durable identifier for a third party's Meta profile is not part of that,
    and `tests/api/test_admin_audit.py` already refuses credentials in here for
    the same reason.
    """
    from app.models.audit import AdminAuditEvent
    from sqlalchemy import select

    body = (await run_onboarding(staff, db)).json()

    row = (
        await db.execute(
            # The owner account is made when the WABA is linked, so the
            # outcome is recorded on `restaurant.connected` — the second of the
            # two rows onboarding now writes (§124).
            select(AdminAuditEvent).where(
                AdminAuditEvent.action == "restaurant.connected"
            )
        )
    ).scalar_one()

    assert row.detail["owner_account"] == OwnerOutcome.created.value
    assert row.detail["owner_user_id"] is not None
    assert graph.fb_user_id not in str(row.detail)
    assert body["owner"]["can_sign_in"] is True
