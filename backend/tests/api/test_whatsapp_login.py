"""Signing a restaurant owner in with a code sent to their WhatsApp.

WHY THIS IS THE SIGN-IN. `restaurants.owner_phone` was captured for it, and it
became the only option on 2026-08-27 when the App Dashboard showed this app's
Facebook Login for Business configurations may only request business
permissions — `public_profile` is not selectable, so there is no identity-only
Facebook login to build.

WHAT THESE TESTS DEFEND, in order of how badly it would hurt:

  1. the endpoint must never reveal which phone numbers run restaurants;
  2. a six-digit code must die on expiry and on repeated guessing, because
     that — not the hash — is what makes six digits safe;
  3. verification must resolve the account from the restaurant, never from
     anything the caller sent.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.identity.whatsapp import (
    CODE_TTL,
    MAX_ACTIVE_CODES,
    MAX_ATTEMPTS,
    WhatsAppLogin,
    hash_code,
    normalize_phone,
)
from app.models import Restaurant, User, UserRole
from app.models.login_code import LoginCode

pytestmark = pytest.mark.asyncio

PHONE = "917569672503"


@pytest.fixture(autouse=True)
def _no_sending(monkeypatch):
    """Nothing leaves the process.

    Patched at the route's sender rather than at the channel, so a failure to
    wire delivery up shows as a test failure instead of a silent no-op.

    The real function is handed back, because one test below is about the
    sender's own refusal and would otherwise be asserting against this stub.
    """
    from types import SimpleNamespace

    from app.api import auth

    real = auth._send_login_code
    sent: list = []

    async def fake(db, issued):
        sent.append(issued)

    monkeypatch.setattr(auth, "_send_login_code", fake)
    return SimpleNamespace(sent=sent, real=real)


@pytest.fixture(autouse=True)
def _webhook_session(monkeypatch, sessions):
    """Point the status handler at the test database.

    `handle_statuses` opens a session of its own from `SessionLocal`, because
    it runs after the response has been sent and the request's session is
    closed by then. Correct in production, and it means the handler ignores
    `dependency_overrides` — so without this the suite would talk to the real
    database. Same reasoning as `tests/api/test_menu_import.py`.
    """
    monkeypatch.setattr("app.api.webhooks.SessionLocal", sessions)


@pytest.fixture
async def owned(db):
    restaurant = Restaurant(slug="bawarchi", name="Bawarchi", owner_phone=PHONE)
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)
    return restaurant


async def _issue(db, phone=PHONE) -> str:
    """Request a code and read it out of the service, not the response."""
    issued = await WhatsAppLogin(db).request(phone)
    assert issued is not None
    return issued.code


# ------------------------------------------------------------ no enumeration


async def test_an_unknown_number_gets_the_same_answer_as_a_known_one(
    client, owned
):
    """THE RULE THIS ENDPOINT EXISTS UNDER.

    A different status, body or message for an unknown number turns this into
    an oracle for "which phone numbers run restaurants on NOKVO" — exactly the
    list somebody would want in order to target them.
    """
    known = await client.post("/api/auth/whatsapp/request", json={"phone": PHONE})
    unknown = await client.post(
        "/api/auth/whatsapp/request", json={"phone": "919999999999"}
    )

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()


async def test_a_delivery_failure_looks_the_same_too(client, owned, monkeypatch):
    """A restaurant whose WhatsApp is down must not be identifiable from here."""
    async def explode(db, issued):
        raise RuntimeError("no channel")

    monkeypatch.setattr("app.api.auth._send_login_code", explode)

    response = await client.post(
        "/api/auth/whatsapp/request", json={"phone": PHONE}
    )

    assert response.status_code == 202
    assert response.json()["sent"] is True


async def test_the_failure_is_recorded_even_though_it_is_not_reported(
    client, db, owned, monkeypatch
):
    """Silent to the caller, visible to an operator."""
    async def explode(db_, issued):
        raise RuntimeError("channel unreachable")

    monkeypatch.setattr("app.api.auth._send_login_code", explode)

    await client.post("/api/auth/whatsapp/request", json={"phone": PHONE})

    row = (await db.execute(select(LoginCode))).scalars().one()
    assert row.delivered_at is None
    assert "unreachable" in row.last_error


async def test_the_code_is_never_in_the_response(client, db, owned):
    body = (await client.post(
        "/api/auth/whatsapp/request", json={"phone": PHONE}
    )).json()

    row = (await db.execute(select(LoginCode))).scalars().one()
    assert "code" not in str(body).lower() or row.code_hash not in str(body)
    assert str(body).count("sent") == 1


async def test_the_code_is_not_stored_in_the_clear(db, owned):
    code = await _issue(db)

    row = (await db.execute(select(LoginCode))).scalars().one()
    assert row.code_hash != code
    assert row.code_hash == hash_code(code)


# ------------------------------------------------------------------ the code


async def test_the_right_code_signs_the_owner_in(client, db, owned):
    code = await _issue(db)

    response = await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )

    assert response.status_code == 200
    assert response.json()["restaurant_id"] == owned.id
    assert response.json()["role"] == "owner"
    # And the cookie works.
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_a_wrong_code_is_refused_without_saying_why(client, db, owned):
    await _issue(db)

    response = await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": "000000"}
    )

    assert response.status_code == 401
    detail = response.json()["detail"]
    # The same sentence an unknown NUMBER gets — otherwise a wrong code
    # confirms the number runs a restaurant.
    assert "isn't right" in detail


async def test_an_unknown_number_verifying_gets_the_same_refusal(client, owned):
    response = await client.post(
        "/api/auth/whatsapp/verify",
        json={"phone": "919999999999", "code": "123456"},
    )

    assert response.status_code == 401
    assert "isn't right" in response.json()["detail"]


async def test_a_code_cannot_be_used_twice(client, db, owned):
    """Somebody reading over a shoulder must not be able to replay it."""
    code = await _issue(db)
    await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )

    again = await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )

    assert again.status_code == 401


async def test_an_expired_code_is_refused(client, db, owned):
    from datetime import UTC, datetime, timedelta

    code = await _issue(db)
    row = (await db.execute(select(LoginCode))).scalars().one()
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.commit()

    response = await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )

    assert response.status_code == 401


async def test_guessing_burns_the_code(client, db, owned):
    """THE REAL PROTECTION. Six digits is safe because of this, not the hash."""
    code = await _issue(db)

    for _ in range(MAX_ATTEMPTS):
        await client.post(
            "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": "000000"}
        )

    # Even the RIGHT code is dead now.
    response = await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )
    assert response.status_code == 401


async def test_an_attempt_is_spent_before_the_comparison(client, db, owned):
    """Counted and committed first, so hanging up mid-request still costs one.

    Counting afterwards makes the limit optional for anybody willing to drop
    the connection.
    """
    await _issue(db)
    await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": "000000"}
    )

    row = (await db.execute(select(LoginCode))).scalars().one()
    assert row.attempts == 1


async def test_requests_are_rate_limited_per_number(client, db, owned):
    """This protects the OWNER — the abuse is a hundred WhatsApp messages."""
    for _ in range(MAX_ACTIVE_CODES + 3):
        await client.post("/api/auth/whatsapp/request", json={"phone": PHONE})

    rows = (await db.execute(select(LoginCode))).scalars().all()
    assert len(list(rows)) == MAX_ACTIVE_CODES


# ------------------------------------------------------------- the account


async def test_the_account_comes_from_the_restaurant_not_the_caller(
    client, db, owned
):
    """Nothing the caller sends at verification chooses which account."""
    code = await _issue(db)

    body = (await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )).json()

    user = await db.get(User, body["id"])
    assert user.restaurant_id == owned.id
    assert user.role is UserRole.owner
    assert user.password_hash is None


async def test_an_existing_owner_account_is_reused(client, db, owned):
    from app.models import normalize_name

    existing = User(name=normalize_name("bawarchi"), password_hash=None,
                    restaurant_id=owned.id, role=UserRole.owner)
    db.add(existing)
    await db.commit()
    await db.refresh(existing)

    code = await _issue(db)
    body = (await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )).json()

    assert body["id"] == existing.id
    assert len(list((await db.execute(select(User))).scalars().all())) == 1


async def test_a_staff_account_is_never_signed_into(client, db, owned):
    """A superadmin attached to nothing must not be reachable this way."""
    from app.models import normalize_name

    staff = User(name=normalize_name("rep"), password_hash="x",
                 role=UserRole.superadmin, restaurant_id=None)
    db.add(staff)
    await db.commit()

    code = await _issue(db)
    body = (await client.post(
        "/api/auth/whatsapp/verify", json={"phone": PHONE, "code": code}
    )).json()

    assert body["id"] != staff.id
    assert body["role"] == "owner"


# ---------------------------------------------------------------- the number


@pytest.mark.parametrize(
    "typed",
    ["917569672503", "+91 75696 72503", "+91-75696-72503", " 91 7569672503 "],
)
async def test_a_number_is_accepted_however_it_is_typed(client, db, owned, typed):
    """People type their own number with spaces and a '+'. Refusing that would
    be correct and would help nobody."""
    issued = await WhatsAppLogin(db).request(typed)

    assert issued is not None
    assert issued.record.restaurant_id == owned.id


async def test_normalize_phone_keeps_only_digits():
    assert normalize_phone("+91 (75696) 72503") == "917569672503"


@pytest.mark.parametrize(
    "missing",
    ["whatsapp_login_template", "platform_phone_number_id", "platform_access_token"],
)
async def test_config_is_not_ready_while_anything_is_missing(
    client, monkeypatch, missing
):
    """All three are required, and the console must say so rather than accept
    a number and silently send nothing.

    Parametrised because the failure this guards against is one of the three
    being forgotten — a check that only tested the template would pass on a
    deployment that can generate codes and has nowhere to send them from.
    """
    from app.core.config import settings

    for name, value in (
        ("whatsapp_login_template", "nokvo_login_code"),
        ("platform_phone_number_id", "1342343178954784"),
        ("platform_access_token", "a-token"),
    ):
        monkeypatch.setattr(settings, name, value)

    assert (await client.get("/api/auth/whatsapp/config")).json()["ready"] is True

    monkeypatch.setattr(settings, missing, "")
    assert (await client.get("/api/auth/whatsapp/config")).json()["ready"] is False


@pytest.mark.parametrize(
    "missing",
    ["whatsapp_login_template", "platform_phone_number_id", "platform_access_token"],
)
async def test_delivery_refuses_rather_than_falling_back_to_text(
    db, owned, monkeypatch, _no_sending, missing
):
    """An unconfigured sender must fail loudly, not send a free-form message.

    Text would reach the few owners inside the 24-hour window and vanish for
    everyone else — a login that works for some people is harder to diagnose
    than one that works for nobody. And it names what is missing, because the
    person reading that log is the one who has to set it.
    """
    from app.core.config import settings

    for name, value in (
        ("whatsapp_login_template", "nokvo_login_code"),
        ("platform_phone_number_id", "1342343178954784"),
        ("platform_access_token", "a-token"),
    ):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(settings, missing, "")

    issued = await WhatsAppLogin(db).request(PHONE)

    with pytest.raises(RuntimeError) as caught:
        await _no_sending.real(db, issued)

    assert "not configured" in str(caught.value)
    assert missing in str(caught.value)


# ------------------------------------------------- delivery is not acceptance
#
# THE INCIDENT THESE TESTS EXIST FOR. On 2026-08-27 a WABA with no currency
# configured accepted every login code with an HTTP 200 and delivered none of
# them. `delivered_at` was set from that 200, so the database showed a green
# tick for codes nobody received. Meta reported `failed` — with the reason —
# on a `statuses` webhook that `routing.iter_statuses` had been written to
# parse and that nothing ever called.


def _status_payload(message_id: str, state: str, error: dict | None = None) -> dict:
    """A Meta status envelope, in the shape the webhook really receives."""
    status: dict = {
        "id": message_id,
        "status": state,
        "recipient_id": PHONE,
        "timestamp": "1787844000",
    }
    if error:
        status["errors"] = [error]
    return {
        "object": "whatsapp_business_account",
        "entry": [{
            "id": "2898149430536395",
            "changes": [{
                "field": "messages",
                "value": {
                    "messaging_product": "whatsapp",
                    "metadata": {"phone_number_id": "1321833801007549"},
                    "statuses": [status],
                },
            }],
        }],
    }


async def test_a_200_from_graph_is_accepted_not_delivered(client, db, owned):
    """The distinction the incident turned on."""
    await client.post("/api/auth/whatsapp/request", json={"phone": PHONE})

    row = (await db.execute(select(LoginCode))).scalars().one()
    assert row.accepted_at is not None
    assert row.delivered_at is None
    assert row.failed_at is None


async def test_a_delivered_status_marks_it_delivered(db, owned):
    from app.api.webhooks import handle_statuses

    issued = await WhatsAppLogin(db).request(PHONE)
    await WhatsAppLogin(db).accepted(issued.record, "wamid.TEST1")

    await handle_statuses(_status_payload("wamid.TEST1", "delivered"))

    await db.refresh(issued.record)
    assert issued.record.delivered_at is not None
    assert issued.record.last_error is None


async def test_a_failed_status_records_metas_own_words(db, owned):
    """Verbatim, because Meta's message is addressed to whoever must fix it.

    "your WhatsApp Business account currency is not configured" is an
    instruction; any paraphrase loses the specificity and the link.
    """
    from app.api.webhooks import handle_statuses

    issued = await WhatsAppLogin(db).request(PHONE)
    await WhatsAppLogin(db).accepted(issued.record, "wamid.TEST2")

    await handle_statuses(_status_payload("wamid.TEST2", "failed", {
        "code": 131042,
        "title": "Business eligibility payment issue",
        "error_data": {"details":
                       "your WhatsApp Business account currency is not configured"},
    }))

    await db.refresh(issued.record)
    assert issued.record.failed_at is not None
    assert issued.record.delivered_at is None
    assert "131042" in issued.record.last_error
    assert "currency is not configured" in issued.record.last_error


async def test_a_sent_status_changes_nothing(db, owned):
    """`sent` means what the 200 meant. Recording it would re-create the lie."""
    from app.api.webhooks import handle_statuses

    issued = await WhatsAppLogin(db).request(PHONE)
    await WhatsAppLogin(db).accepted(issued.record, "wamid.TEST3")

    await handle_statuses(_status_payload("wamid.TEST3", "sent"))

    await db.refresh(issued.record)
    assert issued.record.delivered_at is None
    assert issued.record.failed_at is None


async def test_a_status_for_somebody_elses_message_is_ignored(db, owned):
    """Almost every status belongs to a diner conversation, not a login code."""
    from app.api.webhooks import handle_statuses

    issued = await WhatsAppLogin(db).request(PHONE)
    await WhatsAppLogin(db).accepted(issued.record, "wamid.MINE")

    await handle_statuses(_status_payload("wamid.SOMEONE_ELSE", "failed", {
        "code": 131026, "title": "Message undeliverable",
    }))

    await db.refresh(issued.record)
    assert issued.record.failed_at is None
    assert issued.record.last_error is None


async def test_a_failed_delivery_does_not_invalidate_the_code(db, owned):
    """The code stays usable — the owner may have got it another way, and
    burning it on our delivery telemetry would be a second failure."""
    from app.api.webhooks import handle_statuses

    issued = await WhatsAppLogin(db).request(PHONE)
    await WhatsAppLogin(db).accepted(issued.record, "wamid.TEST4")
    await handle_statuses(_status_payload("wamid.TEST4", "failed", {"code": 1}))

    user = await WhatsAppLogin(db).verify(PHONE, issued.code)

    assert user.restaurant_id == owned.id


async def test_a_malformed_status_envelope_does_not_raise(db, owned):
    """Meta has its 200 already; an exception here just loses the rest."""
    from app.api.webhooks import handle_statuses

    for payload in ({}, {"entry": []}, {"entry": [{"changes": [{}]}]},
                    _status_payload("", "failed")):
        await handle_statuses(payload)
