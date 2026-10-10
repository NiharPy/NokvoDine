"""Onboarding a restaurant — the only way one comes into existence.

Two tests carry the weight.

`test_a_waba_the_grant_does_not_cover_creates_nothing` is the confused-deputy
case at the HTTP layer. The popup runs on a NOKVO rep's laptop and hands the
browser a `waba_id`; trusting it would let that machine claim a WhatsApp
account the owner never consented to share. The server derives the WABA from
the token instead, and the browser's value is only ever a cross-check.

`test_a_failure_after_the_grant_leaves_a_resumable_restaurant` is the ordering
test. A Meta authorization code is single-use and short-lived, so spending one
and losing the result is not recoverable by retrying. The token is therefore
committed BEFORE the subscribe and register calls — anything that fails after
that point can be finished with `retry`, without a second popup.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from app.core import crypto
from app.models import Restaurant, UserRole
from app.models.whatsapp import ConnectionStatus, WhatsAppAccount


@pytest.fixture
async def staff(client, make_user, sign_in):
    user = await make_user("rep", role=UserRole.superadmin)
    sign_in(client, user)
    return client, user


from tests.api.conftest import onboard, pay  # noqa: E402
from tests.api.conftest import onboard_body as _body  # noqa: E402


async def _connections(db) -> list[WhatsAppAccount]:
    """Every linked WABA. The thing a refused popup must not produce."""
    return list((await db.execute(select(WhatsAppAccount))).scalars().all())


async def _accounts(db) -> list[WhatsAppAccount]:
    return list((await db.execute(select(WhatsAppAccount))).scalars().all())


async def _restaurants(db) -> list[Restaurant]:
    return list((await db.execute(select(Restaurant))).scalars().all())


# ------------------------------------------------------------------ the config


async def test_signup_config_is_served_not_baked_in(staff, graph):
    client, _ = staff
    config = (await client.get("/api/admin/signup-config")).json()

    assert config["app_id"] == "1380264684311808"
    assert config["config_id"] == "config-1"
    assert config["ready"] is True


async def test_config_reports_not_ready_when_unset(staff, graph, monkeypatch):
    """The console shows why rather than opening a popup that cannot return."""
    from app.core.config import settings

    client, _ = staff
    monkeypatch.setattr(settings, "whatsapp_signup_config_id", "")

    assert (await client.get("/api/admin/signup-config")).json()["ready"] is False


# ----------------------------------------------------------- the happy path


async def test_onboarding_creates_the_restaurant_and_takes_it_live(staff, graph, db):
    client, _ = staff
    graph.happy()

    response = await onboard(client, db)

    assert response.status_code == 201
    payload = response.json()
    assert payload["restaurant"]["slug"] == "paradise-biryani"
    assert payload["whatsapp"]["status"] == "live"
    assert payload["whatsapp"]["waba_id"] == "waba-1"
    assert payload["whatsapp"]["subscription_verified"] is True


async def test_the_waba_is_subscribed_and_read_back(staff, graph, db):
    """README §2's trap: a POST returning success is not evidence of delivery."""
    client, _ = staff
    graph.happy()

    await onboard(client, db)

    subs = [r for r in graph.requests if "subscribed_apps" in str(r.url)]
    # Read, write, re-read — the last one is the assertion that it took.
    assert [r.method for r in subs] == ["GET", "POST", "GET"]


async def test_the_number_is_subscribed_before_it_is_registered(staff, graph, db):
    """A registered number receives immediately, and Meta does not replay
    messages delivered while nobody was subscribed."""
    client, _ = staff
    graph.happy()

    await onboard(client, db)

    order = [
        "subscribe" if "subscribed_apps" in str(r.url) else "register"
        for r in graph.requests
        if "subscribed_apps" in str(r.url) or "/register" in str(r.url)
    ]
    assert order.index("subscribe") < order.index("register")


async def test_the_token_is_stored_encrypted_and_never_returned(staff, graph, db):
    client, _ = staff
    graph.happy()

    response = await onboard(client, db)

    assert "business-token" not in response.text
    assert "access_token" not in response.text

    account = (await _accounts(db))[0]
    assert account.credentials_encrypted
    assert "business-token" not in account.credentials_encrypted  # Fernet blob
    assert crypto.decrypt_json(account.credentials_encrypted)["access_token"] == (
        "business-token"
    )


# ------------------------------------------------- nothing written on refusal


async def test_a_waba_the_grant_does_not_cover_creates_nothing(staff, graph, db):
    """THE CONFUSED-DEPUTY TEST.

    The browser claims `waba-someone-else`; the token grants only `waba-1`.
    A hint may narrow, never introduce.
    """
    client, _ = staff
    graph.happy()

    response = await onboard(client, db, waba_id="waba-someone-else")

    assert response.status_code == 503
    assert "not granted" in response.json()["detail"]
    # ⚠️ A META REFUSAL NOW LEAVES A SHUT RESTAURANT, NOT NOTHING (§124).
    # Payment is a hard gate before the popup, so the row has to exist before
    # there is anything to charge for. What still holds is that it cannot
    # trade and has no WABA; `OnboardingReconciler._reap_abandoned` removes it
    # after a day.
    assert await _connections(db) == []
    assert all(r.accepts_orders is False for r in await _restaurants(db))
    assert await _accounts(db) == []


async def test_an_empty_grant_names_the_missing_permission(staff, graph, db):
    """What Standard access actually looks like from the rep's side.

    Without ADVANCED `whatsapp_business_management` a customer's WABA never
    appears in the grant at all. Staff are the audience, so the refusal says
    which permission is missing rather than a generic failure.
    """
    client, _ = staff

    def handle(request: httpx.Request) -> httpx.Response:
        if "oauth/access_token" in str(request.url):
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(200, json={"data": {
            "app_id": "1380264684311808", "is_valid": True,
            "granular_scopes": [
                {"scope": "whatsapp_business_management", "target_ids": []}
            ],
        }})

    graph.respond(handle)
    response = await onboard(client, db)

    assert response.status_code == 503
    assert "ADVANCED whatsapp_business_management" in response.json()["detail"]
    # ⚠️ A META REFUSAL NOW LEAVES A SHUT RESTAURANT, NOT NOTHING (§124).
    # Payment is a hard gate before the popup, so the row has to exist before
    # there is anything to charge for. What still holds is that it cannot
    # trade and has no WABA; `OnboardingReconciler._reap_abandoned` removes it
    # after a day.
    assert await _connections(db) == []
    assert all(r.accepts_orders is False for r in await _restaurants(db))


async def test_a_refused_code_creates_nothing(staff, graph, db):
    client, _ = staff
    graph.respond(lambda r: httpx.Response(400, json={
        "error": {"message": "This authorization code has expired."}
    }))

    response = await onboard(client, db)

    assert response.status_code == 503
    # ⚠️ A META REFUSAL NOW LEAVES A SHUT RESTAURANT, NOT NOTHING (§124).
    # Payment is a hard gate before the popup, so the row has to exist before
    # there is anything to charge for. What still holds is that it cannot
    # trade and has no WABA; `OnboardingReconciler._reap_abandoned` removes it
    # after a day.
    assert await _connections(db) == []
    assert all(r.accepts_orders is False for r in await _restaurants(db))


async def test_a_number_already_connected_elsewhere_is_a_409(staff, graph, db):
    """`phone_number_id` is the inbound ROUTING key and is UNIQUE.

    Two restaurants sharing one number would mean a diner's order reaching
    whichever row was found first.
    """
    client, _ = staff
    graph.happy()
    await onboard(client, db)

    second = await onboard(client, db, restaurant={"name": "Copycat"})

    assert second.status_code == 409
    assert "already connected" in second.json()["detail"]
    # ⚠️ THE INVARIANT IS ONE CONNECTION, NOT ONE RESTAURANT. Since §124 the
    # second restaurant row exists — it was created and paid for before Meta
    # was called — but the number it tried to claim is already routing to the
    # first, which is the thing that must never be true twice.
    assert len(await _connections(db)) == 1
    assert len(await _restaurants(db)) == 2


# ------------------------------------------------------- resumable, not lost


async def test_a_failure_after_the_grant_leaves_a_resumable_restaurant(
    staff, graph, db
):
    """THE ORDERING TEST.

    Subscribe fails. The code is spent and cannot be replayed — so the
    restaurant must survive with its token, not vanish.
    """
    client, _ = staff
    graph.happy()
    graph.subscribed = False  # the read-back never lists us

    response = await onboard(client, db)

    # Created, and honestly NOT live.
    assert response.status_code == 201
    assert response.json()["whatsapp"]["status"] != "live"

    account = (await _accounts(db))[0]
    assert account.status is ConnectionStatus.pending
    assert account.credentials_encrypted, "the grant must survive the failure"
    assert "does not read back as ours" in (account.last_error or "")

    # And it finishes with no second popup.
    graph.subscribed = True
    retry = await client.post(
        f"/api/admin/restaurants/{account.restaurant_id}/whatsapp/retry"
    )

    assert retry.status_code == 200
    assert retry.json()["status"] == "live"


async def test_retry_on_a_restaurant_with_no_connection_is_409(staff, graph, db):
    client, _ = staff
    restaurant = Restaurant(slug="bare", name="Bare")
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)

    response = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/whatsapp/retry"
    )
    assert response.status_code == 409


async def test_retry_on_an_unknown_restaurant_is_404(staff, graph):
    client, _ = staff
    assert (
        await client.post("/api/admin/restaurants/99999/whatsapp/retry")
    ).status_code == 404


# ----------------------------------------------------------------- audit, authz


async def test_the_connection_event_names_the_rep_not_the_console(staff, graph, db):
    from app.models.whatsapp import WhatsAppAccountEvent

    client, user = staff
    graph.happy()
    await onboard(client, db)

    events = list(
        (await db.execute(select(WhatsAppAccountEvent))).scalars().all()
    )
    assert events
    # `admin:` not `console:` — "did the merchant do this, or did NOKVO do it
    # to them" has to stay answerable.
    assert all(e.actor == f"admin:{user.id}" for e in events)


async def test_an_owner_cannot_onboard(client, make_user, sign_in, graph, db):
    sign_in(client, await make_user("owner", role=UserRole.owner))
    response = await onboard(client, db)
    assert response.status_code == 403


async def test_anonymous_cannot_onboard(client, graph, db):
    response = await onboard(client, db)
    assert response.status_code == 401


# ------------------------------------------------- the number discovery reads
#
# THE BUG THIS SECTION EXISTS FOR, found on the first real onboarding rather
# than in a test. `activate()` learned the connected number from Meta and wrote
# it to `whatsapp_accounts.display_phone_number` — a row nothing else reads.
# `app/api/discovery.py` builds the diner handoff from
# `restaurants.whatsapp_phone`, which no onboarding path ever set. So a
# restaurant went live, took messages, and could not be handed a diner: five
# call sites read a column that stayed NULL forever.


async def test_going_live_gives_the_restaurant_a_handoff_number(staff, graph, db):
    client, _ = staff
    graph.happy()

    await onboard(client, db)

    restaurant = (await _restaurants(db))[0]
    # `+91 90000 00001` from the provider, as `wa.me/<number>` needs it.
    assert restaurant.whatsapp_phone == "919000000001"


async def test_the_handoff_number_is_the_connected_one_not_the_owners(
    staff, graph, db
):
    """The two columns are different facts and must not be conflated.

    `owner_phone` is the person; `whatsapp_phone` is the business line a diner
    is handed off to. A one-person shop may use the same digits for both, which
    is exactly why a test has to pin that the business line comes from the WABA
    rather than from whatever the rep typed.
    """
    client, _ = staff
    graph.happy()
    graph.pnid = "pnid-1"

    await onboard(client, db, restaurant={"name": "Paradise", "owner_phone": "917569672503"})

    restaurant = (await _restaurants(db))[0]
    assert restaurant.owner_phone == "917569672503"
    assert restaurant.whatsapp_phone == "919000000001"


async def test_the_connected_number_replaces_one_a_human_typed(staff, graph, db):
    """The provider wins, because its number is the one that answers.

    A staff-entered number that disagrees with the WABA is not a preference —
    it is a `wa.me` link to a phone the bot does not receive on.
    """
    client, _ = staff
    graph.happy()

    await onboard(client, db, restaurant={"name": "Paradise", "whatsapp_phone": "911111111111"})

    assert (await _restaurants(db))[0].whatsapp_phone == "919000000001"


async def test_retry_also_sets_it(staff, graph, db):
    """`retry` finishes a stalled connection, so it must finish this too.

    Without it, the restaurants most likely to be missing a handoff number are
    exactly the ones that already needed a second attempt.
    """
    client, _ = staff

    # Subscribe never reads back as ours, so the first attempt cannot promote.
    graph.happy()
    graph.subscribed = False
    await onboard(client, db)

    restaurant = (await _restaurants(db))[0]
    restaurant.whatsapp_phone = None
    await db.commit()

    graph.subscribed = True
    response = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/whatsapp/retry"
    )

    assert response.status_code == 200
    await db.refresh(restaurant)
    assert restaurant.whatsapp_phone == "919000000001"


@pytest.mark.parametrize(
    "given,expected",
    [
        ("+1 555-484-4639", "15554844639"),   # a Meta test number, as reported
        ("+91 90000 00001", "919000000001"),
        ("919000000001", "919000000001"),
        ("+1 (555) 484 4639", "15554844639"),
        (None, None),
        ("", None),
        ("12345", None),                      # too short to be a real number
        ("1234567890123456", None),           # too long
        ("not a number", None),
    ],
)
def test_to_wa_me(given, expected):
    """The '+' is the whole point: `wa.me/+91...` looks right and opens nothing."""
    from app.onboarding.service import OnboardingService

    assert OnboardingService.to_wa_me(given) == expected


async def test_an_unparseable_number_leaves_the_column_null(staff, graph, db):
    """Null over wrong. Discovery falls back cleanly on null; it cannot fall
    back from a number that simply does not answer."""
    import httpx as _httpx

    client, _ = staff
    graph.happy()
    handler = graph.handler

    def junk(request: _httpx.Request) -> _httpx.Response:
        if "phone_numbers" in str(request.url):
            return _httpx.Response(200, json={"data": [{
                "id": graph.pnid,
                "display_phone_number": "n/a",
                "verified_name": "Test Kitchen",
            }]})
        return handler(request)

    graph.respond(junk)

    await onboard(client, db)

    assert (await _restaurants(db))[0].whatsapp_phone is None


# ------------------------------------------------------------- coexistence
#
# WHY THIS PATH EXISTS AT ALL. A number belongs to one WhatsApp account at a
# time, so the ordinary Cloud API flow asks an owner to DELETE the WhatsApp
# Business account they run their kitchen on. No rep wins that conversation.
# Meta's Coexistence flow connects the number without freeing it, and the two
# paths differ in exactly one call: a coexistence number is already registered,
# so registering it again fails — and succeeding would be worse, because it
# would take the number away from the person using it.


def _registers(graph) -> list:
    return [r for r in graph.requests if "/register" in str(r.url)]


async def test_a_cloud_api_number_is_registered(staff, graph, db):
    """The ordinary path is unchanged."""
    client, _ = staff
    graph.happy()

    await onboard(client, db)

    assert _registers(graph), "a Meta-hosted number must still be registered"
    assert (await _accounts(db))[0].platform_type == "CLOUD_API"


async def test_a_business_app_number_is_never_registered(staff, graph, db):
    """THE WHOLE POINT. Registering would seize a number the owner is using."""
    client, _ = staff
    graph.happy()
    handler = graph.handler

    def smb(request: httpx.Request) -> httpx.Response:
        if "phone_numbers" in str(request.url):
            return httpx.Response(200, json={"data": [{
                "id": graph.pnid,
                "display_phone_number": "+91 90000 00001",
                "verified_name": "Deccan Dum",
                "quality_rating": "GREEN",
                "platform_type": "SMB_APP",
            }]})
        return handler(request)

    graph.respond(smb)

    await onboard(client, db)

    assert _registers(graph) == [], "coexistence numbers must not be registered"


async def test_a_business_app_number_still_reaches_live(staff, graph, db):
    """Skipping registration must not cost the restaurant its promotion."""
    client, _ = staff
    graph.happy()
    handler = graph.handler

    def smb(request: httpx.Request) -> httpx.Response:
        if "phone_numbers" in str(request.url):
            return httpx.Response(200, json={"data": [{
                "id": graph.pnid,
                "display_phone_number": "+91 90000 00001",
                "verified_name": "Deccan Dum",
                "platform_type": "SMB_APP",
            }]})
        return handler(request)

    graph.respond(smb)

    await onboard(client, db)

    account = (await _accounts(db))[0]
    assert account.status is ConnectionStatus.live
    assert account.on_business_app is True


async def test_the_platform_is_taken_from_meta_not_the_browser(staff, graph, db):
    """The browser is told which path the owner took. It is not evidence.

    A request CLAIMING coexistence while Meta reports a Cloud API number must
    still be registered — otherwise the claim decides whether we seize
    somebody's number.
    """
    client, _ = staff
    graph.happy()

    await onboard(client, db, waba_id=graph.waba, phone_number_id=graph.pnid)

    account = (await _accounts(db))[0]
    assert account.platform_type == "CLOUD_API"
    assert account.on_business_app is False
    assert _registers(graph)


async def test_an_unknown_platform_is_treated_as_cloud_api(staff, graph, db):
    """A null must read as "we never asked", not as "it's on the handset".

    Every account onboarded before this field existed has one, and defaulting
    them to coexistence would silently stop registering new numbers.
    """
    client, _ = staff
    graph.happy()
    handler = graph.handler

    def bare(request: httpx.Request) -> httpx.Response:
        if "phone_numbers" in str(request.url):
            return httpx.Response(200, json={"data": [{
                "id": graph.pnid, "display_phone_number": "+91 90000 00001",
            }]})
        return handler(request)

    graph.respond(bare)

    await onboard(client, db)

    account = (await _accounts(db))[0]
    assert account.on_business_app is False
    assert _registers(graph)


async def test_a_trial_attaches_to_the_subscription_the_same_call_created(
    staff, db, graph
):
    """`free_trial` must not be refused by the row the same request just added.

    ⚠️ **THE SESSION DOES NOT AUTOFLUSH** (`app/core/db.py`), so the
    `Subscription` added a few lines above `start_trial` is pending and
    invisible to a `SELECT` until something flushes it. `start_trial` opens with
    exactly that SELECT, so without a flush between them every trial onboarding
    was refused with "This restaurant has no subscription to attach a trial to."
    — a message whose whole point is to describe a state a fresh restaurant
    cannot be in.

    The create call is the assertion: a 422 here is the bug.
    """
    client, _ = staff
    graph.happy()

    created = await client.post(
        "/api/admin/restaurants",
        # No plan and no price: §215 refuses a trial that names either.
        json=_body(free_trial=True, plan_code=None),
    )

    assert created.status_code == 201, created.text

    from app.models import Subscription
    from app.models.subscription import SubscriptionStatus
    from app.billing.trial import TRIAL_PLAN_CODE

    row = await db.scalar(
        select(Subscription).where(
            Subscription.restaurant_id == created.json()["restaurant"]["id"]
        )
    )
    assert row is not None
    assert row.status is SubscriptionStatus.trialing
    assert row.trial_started_at is not None
    # The trial grants its own plan, not whatever the rep sold.
    assert row.plan_code == TRIAL_PLAN_CODE


# ------------------------------------- a trial is sold with no plan (§215)


async def test_a_trial_is_refused_if_it_names_a_plan(staff, db, graph):
    """⚠️ **ABSENT, NOT IGNORED, AND THAT IS THE WHOLE RULE.** Accepting a plan
    on a trial and quietly dropping it is how the old behaviour looked correct
    for a year: a rep agreed 12 months, the field carried it, `start_trial`
    overwrote it, and nothing ever put it back (§214). A 422 is what makes "no
    plan is chosen here" true rather than merely documented.
    """
    client, _ = staff
    graph.happy()

    refused = await client.post(
        "/api/admin/restaurants",
        json=_body(free_trial=True, plan_code="growth_12"),
    )

    assert refused.status_code == 422
    assert "without a plan" in refused.text
    assert await _restaurants(db) == []


async def test_a_trial_is_refused_if_it_names_a_price(staff, db, graph):
    """Nothing is charged on a trial, so there is no price to agree yet."""
    client, _ = staff
    graph.happy()

    refused = await client.post(
        "/api/admin/restaurants",
        json=_body(free_trial=True, plan_code=None, monthly_paise=500_000),
    )

    assert refused.status_code == 422
    assert "without a price" in refused.text
    assert await _restaurants(db) == []


async def test_a_sale_still_cannot_be_created_without_a_plan(staff, db, graph):
    """⚠️ `plan_code` WENT OPTIONAL ON THE MODEL FOR THE TRIAL'S SAKE ONLY. It
    is where the mandate's amount and cycle come from, so every other path
    still requires it — and a model-level `str | None` would otherwise have
    quietly made it skippable on a real sale."""
    client, _ = staff
    graph.happy()

    refused = await client.post(
        "/api/admin/restaurants", json=_body(plan_code=None)
    )

    assert refused.status_code == 422
    assert "plan_code is required" in refused.text
    assert await _restaurants(db) == []


async def test_a_trial_row_carries_a_price_that_cannot_become_a_mandate(
    staff, db, graph
):
    """⚠️ **0 MEANS "NEVER AGREED", AND THE POINT IS WHAT IT IS *NOT*.**

    `monthly_paise` is not nullable, so a trial needs some figure until
    somebody converts. The list price is the dangerous one: `consent_form`
    reads this column straight onto a mandate and freezes it for the whole
    term, so a forgotten conversion would debit ₹7,500 a month that nobody
    ever said out loud.

    0 is outside the range a rep may agree, which is what makes it
    unmistakable — and `price_is_agreed` is the one predicate both the card and
    the gateway path ask.
    """
    from app.billing.service import price_is_agreed
    from app.models import Subscription

    client, _ = staff
    graph.happy()

    created = await client.post(
        "/api/admin/restaurants", json=_body(free_trial=True, plan_code=None)
    )
    assert created.status_code == 201, created.text
    assert created.json()["monthly_paise"] == 0

    row = await db.scalar(
        select(Subscription).where(
            Subscription.restaurant_id == created.json()["restaurant"]["id"]
        )
    )
    assert row.monthly_paise == 0
    assert price_is_agreed(row) is False


# -------------------------- connecting a restaurant the wizard left behind
#
# ⚠️ **§216: A REFUSED POPUP LEAVES NO CONNECTION ROW, AND THAT USED TO BE A
# DEAD END.** `test_a_waba_the_grant_does_not_cover_creates_nothing` above
# asserts exactly that state — a restaurant that exists, cannot trade and has
# no WABA. `retry` cannot help: it finishes a connection that exists, and there
# is none. The onboarding wizard is one-way and cannot be re-entered for an
# existing restaurant, so the staff console's `WhatsAppCard` now runs the popup
# itself against `POST .../whatsapp/connect` — and these are the server-side
# facts that makes true.


async def test_a_restaurant_whose_popup_failed_can_connect_on_a_second_attempt(
    staff, graph, db
):
    """The recovery the console now offers, proven at the HTTP layer.

    ⚠️ IT IS A FRESH CODE, NOT A RETRY. Meta's authorization code is single-use,
    so the first attempt's is gone — the second attempt is a whole new popup,
    which is why this goes through `connect` rather than `retry`.
    """
    client, _ = staff
    graph.happy()

    # The confused-deputy refusal: a paid restaurant, and no connection at all.
    refused = await onboard(client, db, waba_id="waba-someone-else")
    assert refused.status_code == 503
    assert await _accounts(db) == []

    restaurant = (await _restaurants(db))[0]

    # The rep runs the popup again from the restaurant's own page, this time
    # claiming nothing the grant does not cover.
    again = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/whatsapp/connect",
        json={"code": "a-fresh-code"},
    )

    assert again.status_code == 200, again.text
    assert len(await _accounts(db)) == 1


async def test_a_second_popup_is_refused_once_a_connection_exists(
    staff, graph, db
):
    """⚠️ THE GUARD THE CARD MUST NOT INVITE A REP PAST. A second popup against
    a connected restaurant would attach a SECOND WABA, so the server refuses —
    and `WhatsAppCard` only offers the popup when there is no row, offering
    Retry instead when there is one."""
    client, _ = staff
    graph.happy()

    await onboard(client, db)
    restaurant = (await _restaurants(db))[0]

    again = await client.post(
        f"/api/admin/restaurants/{restaurant.id}/whatsapp/connect",
        json={"code": "another-code"},
    )

    assert again.status_code == 409
    assert "already has a WhatsApp connection" in again.json()["detail"]
    assert len(await _accounts(db)) == 1
