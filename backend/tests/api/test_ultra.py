"""The tier above staff: what it can do that a superadmin cannot.

⚠️ THE WHOLE FILE IS ABOUT ONE DISTINCTION. `app/models/user.py` warns that a
tier "with nothing behind it is a lie the type system tells" — so every test
here needs BOTH roles in the fixture to mean anything. A suite that only signed
in as an ultraadmin would pass identically if `require_ultraadmin` were an alias
for `require_superadmin`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core import mfa
from app.models import Subscription, SubscriptionStatus, User, UserRole

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def ultra(client, make_user, sign_in):
    user = await make_user("boss", role=UserRole.ultraadmin)
    sign_in(client, user)
    return client, user


@pytest.fixture
async def superadmin(client, make_user, sign_in):
    user = await make_user("rep", role=UserRole.superadmin)
    sign_in(client, user)
    return client, user


# ------------------------------------------------------------- the boundary


async def test_a_superadmin_is_refused_everywhere(superadmin):
    """⚠️ IF THIS EVER PASSES FOR A SUPERADMIN, THE TIER IS DECORATIVE."""
    client, _ = superadmin

    for method, path in (
        ("get", "/api/ultra/staff"),
        ("get", "/api/ultra/restaurants"),
        ("get", "/api/ultra/audit"),
        ("get", "/api/ultra/messages"),
        ("post", "/api/ultra/staff"),
        ("post", "/api/ultra/staff/1/disable"),
        ("get", "/api/ultra/voice"),
    ):
        r = await getattr(client, method)(
            path, **({"json": {"name": "someone"}} if method == "post" else {})
        )
        assert r.status_code == 403, f"{method} {path} -> {r.status_code}"


async def test_an_owner_is_refused_too(client, make_user, sign_in, restaurant):
    owner = await make_user("kitchen", role=UserRole.owner, restaurant=restaurant)
    sign_in(client, owner)

    assert (await client.get("/api/ultra/staff")).status_code == 403


async def test_an_ultraadmin_is_admitted(ultra):
    client, _ = ultra

    assert (await client.get("/api/ultra/staff")).status_code == 200


async def test_config_reports_the_allowed_domains(ultra, client):
    """README §76. What the console form validates a typed address against."""
    r = await client.get("/api/ultra/config")

    assert r.status_code == 200
    assert r.json()["staff_email_domains"] == ["nokvo.org"]


# --------------------------------------------------------- creating a staffer


_NEW_REP = {"google_email": "new-rep@nokvo.org"}


async def test_only_an_ultraadmin_can_create_a_superadmin(
    ultra, superadmin, client, make_user, sign_in, db
):
    """⚠️ THE ONE THING THAT MAKES THE TIER REAL."""
    _, rep = superadmin
    sign_in(client, rep)
    assert (
        await client.post("/api/ultra/staff", json=_NEW_REP)
    ).status_code == 403

    _, boss = ultra
    sign_in(client, boss)
    r = await client.post("/api/ultra/staff", json=_NEW_REP)
    assert r.status_code == 201, r.text
    assert r.json()["staff"]["role"] == "superadmin"
    # README §76. No `name` in the request any more — derived from the
    # local part of the email.
    assert r.json()["staff"]["name"] == "new-rep"


async def test_the_new_account_can_actually_sign_in(
    ultra, client, db, sign_in, google
):
    """README §76: a created account that cannot be used is a row, not an
    account. There is no password any more — Google, matched by the email
    this route provisioned, is the only way in."""
    _, boss = ultra
    await client.post("/api/ultra/staff", json=_NEW_REP)

    client.cookies.clear()
    google.email = _NEW_REP["google_email"]
    r = await client.post("/api/auth/google", json={"code": "c"})
    # ⚠️ IT WORKS BECAUSE CREATION OPENED A WINDOW. Without one they would need
    # a second factor to sign in, and a session to enrol one — a circle nobody
    # inside the product can break.
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "superadmin"


async def test_the_new_account_has_no_password_column_at_all(ultra, client, db):
    """README §76: nothing generated, nothing hashed, nothing to relay —
    there is no `password_hash` attribute on `User` for this to even check."""
    await client.post("/api/ultra/staff", json=_NEW_REP)

    user = await db.scalar(select(User).where(User.name == "new-rep"))
    assert not hasattr(user, "password_hash")
    assert user.google_email == _NEW_REP["google_email"]
    assert user.google_sub is None  # not yet bound — that happens on sign-in


async def test_the_new_account_gets_a_window_that_expires(ultra, client, db):
    await client.post("/api/ultra/staff", json=_NEW_REP)

    user = await db.scalar(select(User).where(User.name == "new-rep"))
    assert user.mfa_grace_ends_at is not None
    assert mfa.in_grace(user) is True


async def test_it_cannot_create_its_own_tier(ultra, client, db):
    """⚠️ A TIER THAT CAN REPLICATE ITSELF THROUGH AN HTTP CALL is one
    compromised session away from being permanent."""
    await client.post("/api/ultra/staff", json=_NEW_REP)

    user = await db.scalar(select(User).where(User.name == "new-rep"))
    assert user.role is UserRole.superadmin


async def test_a_colliding_local_part_is_suffixed_not_refused(
    ultra, client, make_user, db
):
    """README §76. Nobody types a name any more, so a collision cannot be a
    typo to reject — `derive_username` just picks the next free one."""
    await make_user("taken", role=UserRole.superadmin)

    r = await client.post(
        "/api/ultra/staff", json={"google_email": "taken@nokvo.org"}
    )

    assert r.status_code == 201, r.text
    assert r.json()["staff"]["name"] == "taken-2"


async def test_a_duplicate_google_email_is_refused(ultra, client, make_user, db):
    existing = await make_user("existing", role=UserRole.superadmin)
    existing.google_email = "shared@nokvo.org"
    await db.commit()

    r = await client.post(
        "/api/ultra/staff",
        json={"google_email": "shared@nokvo.org"},
    )

    assert r.status_code == 409


async def test_an_off_domain_address_is_refused(ultra, client):
    """README §76. The domain half of the allowlist rule — an address off
    `settings.staff_email_domains` cannot be provisioned, whatever it is."""
    r = await client.post(
        "/api/ultra/staff", json={"google_email": "rep@gmail.com"}
    )

    assert r.status_code == 422


async def test_the_created_response_carries_no_secret(ultra, client, db):
    from app.models import AdminAuditEvent

    body = (await client.post("/api/ultra/staff", json=_NEW_REP)).json()

    assert "temporary_password" not in body

    row = await db.scalar(
        select(AdminAuditEvent).where(AdminAuditEvent.action == "staff.created")
    )
    assert row.detail["google_email"] == _NEW_REP["google_email"]


# ---------------------------------------------------------------- disabling


async def test_disabling_takes_staff_access_away(ultra, client, make_user, db):
    victim = await make_user("old-rep", role=UserRole.superadmin)

    r = await client.post(f"/api/ultra/staff/{victim.id}/disable")

    assert r.status_code == 200
    await db.refresh(victim)
    assert victim.role is UserRole.owner
    assert victim.is_superadmin is False


async def test_a_disabled_account_cannot_sign_in(
    ultra, client, make_user, db, google
):
    victim = await make_user(
        "old-rep",
        role=UserRole.superadmin,
        google_email="old-rep@nokvo.org",
        google_sub="old-rep-sub",
    )
    await client.post(f"/api/ultra/staff/{victim.id}/disable")

    client.cookies.clear()
    google.email = "old-rep@nokvo.org"
    google.subject = "old-rep-sub"
    r = await client.post("/api/auth/google", json={"code": "c"})
    assert r.status_code == 403


async def test_it_demotes_rather_than_deletes(ultra, client, make_user, db):
    """⚠️ THE AUDIT TRAIL IS THE REASON. Deleting the row would orphan every
    action they ever took."""
    victim = await make_user("old-rep", role=UserRole.superadmin)

    await client.post(f"/api/ultra/staff/{victim.id}/disable")

    assert await db.get(User, victim.id) is not None


async def test_an_ultraadmin_cannot_disable_themselves(ultra, client):
    """⚠️ NOT PATERNALISM — A LOCKOUT. They would lose the tier that undoes it."""
    _, boss = ultra

    r = await client.post(f"/api/ultra/staff/{boss.id}/disable")

    assert r.status_code == 409


# ------------------------------------------------------- re-provisioning


async def test_reprovisioning_repoints_the_address_and_clears_the_subject(
    ultra, client, make_user, db
):
    """README §76. The repair a password used to make unnecessary — a
    Workspace address changed, and this is the only way back in."""
    staffer = await make_user(
        "moved",
        role=UserRole.superadmin,
        google_email="moved@nokvo.org",
        google_sub="moved-old-sub",
    )

    r = await client.post(
        f"/api/ultra/staff/{staffer.id}/email",
        json={"google_email": "moved-new@nokvo.org"},
    )

    assert r.status_code == 200, r.text
    await db.refresh(staffer)
    assert staffer.google_email == "moved-new@nokvo.org"
    assert staffer.google_sub is None


async def test_reprovisioning_refuses_an_off_domain_address(
    ultra, client, make_user
):
    staffer = await make_user("moved", role=UserRole.superadmin)

    r = await client.post(
        f"/api/ultra/staff/{staffer.id}/email",
        json={"google_email": "moved@gmail.com"},
    )

    assert r.status_code == 422


async def test_reprovisioning_refuses_an_address_already_taken(
    ultra, client, make_user
):
    await make_user("holder", role=UserRole.superadmin, google_email="taken@nokvo.org")
    staffer = await make_user("moved", role=UserRole.superadmin)

    r = await client.post(
        f"/api/ultra/staff/{staffer.id}/email",
        json={"google_email": "taken@nokvo.org"},
    )

    assert r.status_code == 409


async def test_reprovisioning_an_owner_is_404(ultra, client, make_user, restaurant):
    owner = await make_user("kitchen", role=UserRole.owner, restaurant=restaurant)

    r = await client.post(
        f"/api/ultra/staff/{owner.id}/email",
        json={"google_email": "kitchen@nokvo.org"},
    )

    assert r.status_code == 404


# ------------------------------------------------------------- the MFA window


async def test_a_window_can_be_opened_for_a_locked_out_colleague(
    ultra, client, make_user, db
):
    stuck = await make_user("stuck", role=UserRole.superadmin)

    r = await client.post(f"/api/ultra/staff/{stuck.id}/grace", json={"days": 3})

    assert r.status_code == 200
    await db.refresh(stuck)
    assert mfa.in_grace(stuck) is True


async def test_a_window_is_refused_for_somebody_already_enrolled(
    ultra, client, make_user, db
):
    """It would be ignored anyway — saying so beats appearing to work."""
    fine = await make_user("fine", role=UserRole.superadmin)
    await mfa.enrol(db, fine, confirmed=True)

    r = await client.post(f"/api/ultra/staff/{fine.id}/grace", json={"days": 3})

    assert r.status_code == 409


async def test_the_staff_list_shows_who_is_unprotected(
    ultra, client, make_user, db
):
    """An open window is an account reduced to one credential; it belongs on the
    row rather than a click away."""
    enrolled = await make_user("enrolled", role=UserRole.superadmin)
    await mfa.enrol(db, enrolled, confirmed=True)
    windowed = await make_user("windowed", role=UserRole.superadmin)
    windowed.mfa_grace_ends_at = datetime.now(UTC) + timedelta(days=2)
    await db.commit()

    rows = {r["name"]: r for r in (await client.get("/api/ultra/staff")).json()}

    assert rows["enrolled"]["mfa_enrolled"] is True
    assert rows["enrolled"]["recovery_codes_left"] == mfa.RECOVERY_CODES
    assert rows["windowed"]["mfa_enrolled"] is False
    assert rows["windowed"]["mfa_grace_ends_at"] is not None


# --------------------------------------------------------------- the tenants


async def test_the_tenant_list_carries_the_compliance_facts(
    ultra, client, db, restaurant
):
    db.add(
        Subscription(
            restaurant_id=restaurant.id,
            plan_code="growth_12",
            term_months=12,
            status=SubscriptionStatus.active,
            charges_collected=3,
        )
    )
    await db.commit()

    rows = (await client.get("/api/ultra/restaurants")).json()

    row = next(r for r in rows if r["id"] == restaurant.id)
    assert row["plan_code"] == "growth_12"
    assert row["subscription_status"] == "active"
    assert row["charges_collected"] == 3
    # Nothing uploaded and nothing accepted, and the row says so rather than
    # rounding up.
    assert row["documents_verified"] is False
    assert row["terms_accepted"] is False


async def test_documents_count_only_when_a_human_ticked_them(
    ultra, client, db, restaurant
):
    """⚠️ UPLOADED IS NOT VERIFIED, and the panel must not blur the two."""
    from app.models import DocumentKind, RestaurantDocument

    for kind in (DocumentKind.incorporation, DocumentKind.business_pan):
        db.add(
            RestaurantDocument(
                restaurant_id=restaurant.id,
                kind=kind,
                blob_name=f"kyc/{kind.value}.pdf",
                content_type="application/pdf",
                size_bytes=10,
            )
        )
    await db.commit()

    rows = (await client.get("/api/ultra/restaurants")).json()
    assert next(r for r in rows if r["id"] == restaurant.id)[
        "documents_verified"
    ] is False

    # Tick one only — still not verified, because both are required.
    doc = (await db.execute(select(RestaurantDocument))).scalars().first()
    doc.verified_at = datetime.now(UTC)
    await db.commit()

    rows = (await client.get("/api/ultra/restaurants")).json()
    assert next(r for r in rows if r["id"] == restaurant.id)[
        "documents_verified"
    ] is False


async def test_sole_proprietor_document_verification_needs_only_pan(
    ultra, client, db, restaurant
):
    """A proprietor has no incorporation certificate to verify."""
    from app.models import DocumentKind, RestaurantDocument

    restaurant.business_type = "sole_proprietor"
    db.add(
        RestaurantDocument(
            restaurant_id=restaurant.id,
            kind=DocumentKind.business_pan,
            blob_name="kyc/business_pan.pdf",
            content_type="application/pdf",
            size_bytes=10,
            verified_at=datetime.now(UTC),
        )
    )
    await db.commit()

    rows = (await client.get("/api/ultra/restaurants")).json()
    assert next(r for r in rows if r["id"] == restaurant.id)[
        "documents_verified"
    ] is True


# ----------------------------------------------------------------- the audit


async def test_the_audit_view_shows_other_staffs_actions(
    ultra, client, make_user, db
):
    """⚠️ THE THIRD THING THAT MAKES THE TIER REAL."""
    await client.post("/api/ultra/staff", json=_NEW_REP)

    rows = (await client.get("/api/ultra/audit")).json()

    assert any(r["action"] == "staff.created" for r in rows)
    assert rows[0]["actor_name"] == "boss"


# ------------------------------------------------------- the message tracker


async def _usage(db, restaurant_id, category, *, billable=True, days_ago=0, n=1,
                 status="delivered", tag=""):
    """`n` outbound messages of one category, `days_ago` days back."""
    from app.models import MessageUsage, category_of

    for i in range(n):
        db.add(
            MessageUsage(
                provider_message_id=f"wamid.{tag}{category}{days_ago}{i}",
                restaurant_id=restaurant_id,
                phone_number_id="pnid-1",
                category=category_of(category),
                billable=billable,
                status=status,
                occurred_at=datetime.now(UTC) - timedelta(days=days_ago, minutes=1),
            )
        )
    await db.commit()


async def test_the_tracker_splits_messages_four_ways(ultra, client, db, restaurant):
    """The taxonomy the tab is built on, straight through the endpoint."""
    await _usage(db, restaurant.id, "service", n=5)
    await _usage(db, restaurant.id, "marketing", n=3)
    await _usage(db, restaurant.id, "utility", n=2)
    await _usage(db, restaurant.id, "authentication", n=1)

    body = (await client.get("/api/ultra/messages")).json()

    assert [t["category"] for t in body["totals"]] == [
        "service", "marketing", "utility", "authentication",
    ]
    assert [t["messages"] for t in body["totals"]] == [5, 3, 2, 1]
    assert body["total"] == 11


async def test_billable_is_counted_apart_from_sent(ultra, client, db, restaurant):
    """⚠️ A FREE SERVICE MESSAGE IS STILL A SERVICE MESSAGE.

    The two numbers are what makes the tab reconcilable against an invoice.
    """
    await _usage(db, restaurant.id, "service", billable=False, n=4)
    await _usage(db, restaurant.id, "utility", billable=True, n=2)

    body = (await client.get("/api/ultra/messages")).json()

    assert body["total"] == 6
    assert body["billable"] == 2
    service = next(t for t in body["totals"] if t["category"] == "service")
    assert (service["messages"], service["billable"]) == (4, 0)


async def test_the_window_excludes_older_messages(ultra, client, db, restaurant):
    await _usage(db, restaurant.id, "utility", n=2, days_ago=1, tag="in")
    await _usage(db, restaurant.id, "utility", n=9, days_ago=40, tag="out")

    body = (await client.get("/api/ultra/messages?days=7")).json()

    assert body["days"] == 7
    assert body["total"] == 2


async def test_the_window_is_capped(ultra, client, db):
    """One row per outbound message platform-wide — `days=99999` is not a query."""
    body = (await client.get("/api/ultra/messages?days=100000")).json()

    assert body["days"] == 90


async def test_it_reads_across_every_tenant(ultra, client, db, restaurant):
    """⚠️ THE CROSS-TENANT READ IS THE REASON THIS SITS IN /ultra AT ALL."""
    from app.models import Restaurant

    other = Restaurant(slug="rival", name="Rival Dosa")
    db.add(other)
    await db.commit()
    await db.refresh(other)

    await _usage(db, restaurant.id, "marketing", n=2, tag="a")
    await _usage(db, other.id, "marketing", n=7, tag="b")

    body = (await client.get("/api/ultra/messages")).json()

    rows = {r["name"]: r for r in body["by_restaurant"]}
    assert rows["Rival Dosa"]["marketing"] == 7
    assert rows["Victim Biryani House"]["marketing"] == 2
    # Busiest first — the page is opened to find who is spending.
    assert body["by_restaurant"][0]["name"] == "Rival Dosa"


async def test_the_platform_numbers_own_spend_gets_a_row(ultra, client, db):
    """⚠️ SIGN-IN CODES BELONG TO NO TENANT AND ARE STILL BILLED."""
    await _usage(db, None, "authentication", n=3)

    body = (await client.get("/api/ultra/messages")).json()

    (row,) = body["by_restaurant"]
    assert row["restaurant_id"] is None
    assert row["name"] == "NOKVO platform number"
    assert row["authentication"] == 3


async def test_unclassified_messages_are_surfaced_not_hidden(
    ultra, client, db, restaurant
):
    """A climbing number here means the tracker is going blind."""
    await _usage(db, restaurant.id, None, n=2)

    body = (await client.get("/api/ultra/messages")).json()

    assert body["unclassified"] == 2
    assert body["total"] == 2


async def test_the_daily_series_groups_by_day(ultra, client, db, restaurant):
    await _usage(db, restaurant.id, "utility", n=2, days_ago=0, tag="t")
    await _usage(db, restaurant.id, "marketing", n=1, days_ago=0, tag="t")
    await _usage(db, restaurant.id, "service", n=4, days_ago=2, tag="t")

    body = (await client.get("/api/ultra/messages")).json()

    assert len(body["daily"]) == 2
    # Oldest first: a chart reads left to right.
    assert body["daily"][0]["service"] == 4
    assert body["daily"][-1]["utility"] == 2
    assert body["daily"][-1]["marketing"] == 1


async def test_failures_are_counted_per_category(ultra, client, db, restaurant):
    await _usage(db, restaurant.id, "marketing", n=3, status="delivered", tag="ok")
    await _usage(db, restaurant.id, "marketing", n=2, status="failed", tag="no")

    body = (await client.get("/api/ultra/messages")).json()

    marketing = next(t for t in body["totals"] if t["category"] == "marketing")
    assert (marketing["messages"], marketing["failed"]) == (5, 2)


async def test_an_empty_tracker_answers_cleanly(ultra, client):
    """A new deployment has no messages, and the tab must still draw."""
    body = (await client.get("/api/ultra/messages")).json()

    assert body["total"] == 0
    assert body["daily"] == []
    assert body["by_restaurant"] == []
    assert [t["messages"] for t in body["totals"]] == [0, 0, 0, 0]


# -------------------------------------------------------- the voice tracker


async def _inbound(db, *, kind="audio", status="done", error=None, seconds=None,
                   days_ago=0, lag=None, tag="", n=1):
    """`n` inbound rows, as `messaging/inbox.py` would leave them.

    ⚠️ WRITTEN IN THE FINISHED SHAPE, payload already erased, because that is
    the only shape the tracker ever sees. A fixture that left `payload_encrypted`
    populated would be testing a row that cannot exist by the time anyone opens
    the page.
    """
    from app.models.inbound import InboundMessage

    made = datetime.now(UTC) - timedelta(days=days_ago, minutes=1)
    for i in range(n):
        db.add(
            InboundMessage(
                provider_message_id=f"wamid.{tag}{kind}{status}{days_ago}{i}",
                provider="meta_cloud",
                partition=f"part-{tag}{i}",
                payload_encrypted="",
                kind=kind,
                status=status,
                error=error,
                audio_seconds=seconds,
                created_at=made,
                available_at=made,
                completed_at=(
                    made + timedelta(seconds=lag)
                    if lag is not None
                    else (made if status in ("done", "needs_review") else None)
                ),
            )
        )
    await db.commit()


async def test_a_voice_note_that_worked_is_not_counted_as_one_that_failed(
    ultra, client, db
):
    """⚠️ THE DISTINCTION THE WHOLE TAB RESTS ON.

    A refusal is a non-null `error` on a finished row. `_process` clears the
    error when the pipeline succeeds, so a note that failed once with a
    retryable provider error and then went through must land in `transcribed`.
    """
    await _inbound(db, seconds=6.0, n=3, tag="ok")
    await _inbound(db, error="unclear_audio", seconds=2.0, tag="bad")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["received"] == 4
    assert body["transcribed"] == 3
    assert body["refused"] == 1


async def test_typed_messages_are_not_voice_notes(ultra, client, db):
    await _inbound(db, kind="text", n=9, tag="typed")
    await _inbound(db, kind="audio", seconds=3.0, n=2, tag="spoken")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["received"] == 2


async def test_rows_from_before_the_tracker_are_not_guessed_at(ultra, client, db):
    """⚠️ `kind IS NULL` MEANS "ENQUEUED BEFORE MIGRATION f2a7c41d9b06".

    Reading null as text would make every pre-deploy row a confident non-voice
    number. Under-counting is honest; mis-counting is not.
    """
    await _inbound(db, kind=None, n=5, tag="old")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["received"] == 0


async def test_the_audio_minutes_are_what_deepgram_bills_for(ultra, client, db):
    await _inbound(db, seconds=30.0, n=4, tag="m")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["audio_minutes"] == 2.0


async def test_refusals_are_broken_down_by_reason(ultra, client, db):
    await _inbound(db, error="unclear_audio", n=3, tag="a")
    await _inbound(db, error="too_long", n=1, tag="b")

    body = (await client.get("/api/ultra/voice")).json()

    assert [(r["reason"], r["count"]) for r in body["reasons"]] == [
        ("unclear_audio", 3),
        ("too_long", 1),
    ]


async def test_a_note_still_in_flight_is_neither_outcome(ultra, client, db):
    await _inbound(db, status="pending", tag="wait")

    body = (await client.get("/api/ultra/voice")).json()

    assert (body["received"], body["in_flight"]) == (1, 1)
    assert (body["transcribed"], body["refused"]) == (0, 0)


async def test_the_window_excludes_older_notes(ultra, client, db):
    await _inbound(db, seconds=1.0, days_ago=1, tag="in")
    await _inbound(db, seconds=1.0, days_ago=40, n=6, tag="out")

    body = (await client.get("/api/ultra/voice?days=7")).json()

    assert body["received"] == 1


async def test_the_parking_lot_is_never_windowed_away(ultra, client, db):
    """⚠️ A ROW PARKED THREE WEEKS AGO IS STILL PARKED.

    `needs_review` is terminal and waiting for a human. Hiding it because it
    fell out of the selected range is how it became invisible to begin with.
    """
    await _inbound(db, kind="text", status="needs_review", days_ago=40, tag="old")

    body = (await client.get("/api/ultra/voice?days=7")).json()

    assert body["queue"]["needs_review"] == 1


async def test_queue_lag_is_measured_across_every_kind(ultra, client, db):
    """Voice turned the queue on for everyone, so the lag is everyone's."""
    await _inbound(db, kind="text", lag=2, tag="t1")
    await _inbound(db, kind="text", lag=10, tag="t2")
    await _inbound(db, kind="audio", seconds=4.0, lag=6, tag="a1")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["queue"]["median_lag_seconds"] == 6.0


async def test_it_says_whether_the_feature_is_even_on(ultra, client, db, monkeypatch):
    """⚠️ ZERO HAS TWO MEANINGS AND THE PAGE MUST TELL THEM APART."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "voice_ordering_enabled", False)
    monkeypatch.setattr(settings, "deepgram_api_key", "")

    body = (await client.get("/api/ultra/voice")).json()

    assert body["enabled"] is False
    assert body["configured"] is False


async def test_the_voice_window_is_capped(ultra, client, db):
    body = (await client.get("/api/ultra/voice?days=100000")).json()

    assert body["days"] == 90
