"""Acceptance is the owner's act, and the record has to prove it was.

⚠️ THE POINT OF EVERY TEST HERE IS WHO, NOT WHETHER. A checkbox the rep ticks
would satisfy "terms accepted" and be worth nothing in a dispute — it is NOKVO's
own employee asserting the counterparty agreed. These pin the evidence that
makes it an agreement instead.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.api import terms as terms_api
from app.models import TermsAcceptance
from app.models.terms import CURRENT_VERSION

pytestmark = pytest.mark.asyncio


async def _link(db, restaurant, user_id=None) -> str:
    token, _ = await terms_api.mint(db, restaurant, sent_by_user_id=user_id)
    await db.commit()
    return token


async def test_the_document_is_public(client):
    """A contract should be readable by their lawyer without a token."""
    r = await client.get("/api/terms")

    assert r.status_code == 200
    body = r.json()
    assert body["version"] == CURRENT_VERSION
    # The clauses the request specifically asked for.
    assert "aggregator" in body["markdown"].lower()
    assert "NOKVO AI LLP" in body["markdown"]
    assert "Meta" in body["markdown"]


async def test_the_owner_sees_their_own_restaurant_named(client, db, restaurant):
    token = await _link(db, restaurant)

    r = await client.get(f"/api/terms/{token}")

    assert r.status_code == 200
    assert r.json()["restaurant_name"] == restaurant.name
    assert r.json()["already_accepted"] is False


async def test_accepting_records_the_evidence(client, db, restaurant):
    """⚠️ VERSION, TIME, ADDRESS, BROWSER, NAME — what a dispute asks about."""
    token = await _link(db, restaurant)

    r = await client.post(
        f"/api/terms/{token}/accept",
        json={"name": "Nihar Reddy"},
        headers={"user-agent": "Mozilla/5.0 (iPhone)"},
    )
    assert r.status_code == 200

    row = await db.scalar(
        select(TermsAcceptance).where(
            TermsAcceptance.restaurant_id == restaurant.id
        )
    )
    await db.refresh(row)
    assert row.accepted_at is not None
    assert row.version == CURRENT_VERSION
    assert row.accepted_name == "Nihar Reddy"
    assert "iPhone" in row.accepted_user_agent
    assert row.accepted_ip


async def test_the_token_is_never_stored_in_the_clear(db, restaurant):
    """A link that reaches a phone over WhatsApp ends up in backups."""
    token = await _link(db, restaurant)

    row = await db.scalar(select(TermsAcceptance))
    assert row.token_hash != token
    assert token not in row.token_hash


async def test_a_second_accept_does_not_overwrite_the_first(client, db, restaurant):
    """⚠️ A DOUBLE TAP MUST NOT RESTATE WHEN AND WHERE SOMEBODY SIGNED."""
    token = await _link(db, restaurant)

    first = await client.post(f"/api/terms/{token}/accept", json={"name": "Owner One"})
    assert first.status_code == 200

    second = await client.post(
        f"/api/terms/{token}/accept", json={"name": "Somebody Else"}
    )
    assert second.status_code == 200
    assert second.json()["accepted_at"] == first.json()["accepted_at"]

    row = await db.scalar(select(TermsAcceptance))
    await db.refresh(row)
    assert row.accepted_name == "Owner One"


async def test_an_expired_link_is_gone_not_missing(client, db, restaurant):
    """410 and 404 tell the owner different things to do."""
    token = await _link(db, restaurant)
    row = await db.scalar(select(TermsAcceptance))
    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()

    assert (await client.get(f"/api/terms/{token}")).status_code == 410
    assert (
        await client.post(f"/api/terms/{token}/accept", json={"name": "Late Owner"})
    ).status_code == 410


async def test_an_unknown_token_is_404(client):
    r = await client.get("/api/terms/not-a-real-token-at-all")
    assert r.status_code == 404


async def test_an_accepted_link_still_opens_and_says_so(client, db, restaurant):
    """Telling somebody to chase a rep when they have already signed is a
    support ticket and a small cruelty."""
    token = await _link(db, restaurant)
    await client.post(f"/api/terms/{token}/accept", json={"name": "Owner One"})

    r = await client.get(f"/api/terms/{token}")
    assert r.status_code == 200
    assert r.json()["already_accepted"] is True


async def test_re_minting_replaces_the_link(client, db, restaurant):
    """⚠️ TWO LIVE LINKS WOULD MEAN REVOKING ONE REVOKED NOTHING."""
    first = await _link(db, restaurant)
    second = await _link(db, restaurant)

    assert first != second
    assert (await client.get(f"/api/terms/{first}")).status_code == 404
    assert (await client.get(f"/api/terms/{second}")).status_code == 200

    rows = (await db.execute(select(TermsAcceptance))).scalars().all()
    assert len(rows) == 1


async def test_re_minting_after_acceptance_does_not_reopen_it(db, restaurant, client):
    """Re-sending must not hand somebody a way to overwrite a signature."""
    token = await _link(db, restaurant)
    await client.post(f"/api/terms/{token}/accept", json={"name": "Owner One"})

    again, row = await terms_api.mint(db, restaurant, sent_by_user_id=None)
    await db.commit()

    assert again == ""
    assert row.accepted is True
    assert row.accepted_name == "Owner One"


async def test_the_helper_reports_the_accepted_version(db, restaurant, client):
    assert await terms_api.accepted_version(db, restaurant.id) is None

    token = await _link(db, restaurant)
    await client.post(f"/api/terms/{token}/accept", json={"name": "Owner One"})

    assert await terms_api.accepted_version(db, restaurant.id) == CURRENT_VERSION


async def test_a_name_is_required_to_accept(client, db, restaurant):
    """Typing a name is what makes it a deliberate act rather than one tap."""
    token = await _link(db, restaurant)

    assert (
        await client.post(f"/api/terms/{token}/accept", json={"name": "x"})
    ).status_code == 422
