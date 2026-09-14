"""Who may be marketed to, and the ways that answer must not be reachable.

⚠️ EVERY TEST HERE IS ABOUT SOMETHING FAILING CLOSED. The cost of a false
negative is a campaign that under-delivers by one diner; the cost of a false
positive is an unsolicited promotion, which is a DPDP breach and a WABA at
risk. The asymmetry is the whole reason this file is longer than the module.
"""

from __future__ import annotations

import pytest

from app.marketing import consent
from app.models.marketing_consent import (
    MARKETING_CONSENT_VERSION,
    ConsentSource,
    MarketingConsent,
)

pytestmark = pytest.mark.asyncio

DINER = "919000000001"


async def test_nobody_is_consented_by_default(db, restaurant):
    """⚠️ THE AUDIENCE IS EMPTY ON DAY ONE, WHATEVER THE ORDER HISTORY SAYS.

    There is no backfill from `orders` and there must never be one. An order is
    not consent to be marketed to.
    """
    assert await consent.status(db, restaurant.id, DINER) is None


async def test_a_granted_diner_may_be_marketed_to(db, restaurant):
    row = await consent.grant(
        db, restaurant.id, DINER, source=ConsentSource.checkout
    )

    assert row.may_be_marketed_to is True
    assert row.consent_version == MARKETING_CONSENT_VERSION
    assert row.source is ConsentSource.checkout


async def test_consent_is_per_restaurant(db, restaurant, other_restaurant):
    """⚠️ THE REASON THIS IS NOT A COLUMN ON `diners`.

    Agreeing to hear from one restaurant is not agreeing to hear from every
    restaurant on the platform.
    """
    await consent.grant(db, restaurant.id, DINER, source=ConsentSource.checkout)

    assert await consent.status(db, other_restaurant.id, DINER) is None


async def test_a_version_bump_withdraws_consent(db, restaurant, monkeypatch):
    """A diner agreed to a description, not to a column being non-null."""
    row = await consent.grant(
        db, restaurant.id, DINER, source=ConsentSource.checkout
    )
    assert row.may_be_marketed_to is True

    monkeypatch.setattr(
        "app.models.marketing_consent.MARKETING_CONSENT_VERSION",
        MARKETING_CONSENT_VERSION + 1,
    )

    assert row.may_be_marketed_to is False


async def test_stop_revokes_every_restaurant_at_once(
    db, restaurant, other_restaurant
):
    """⚠️ A DINER TYPING STOP IS NOT CONDUCTING A PER-TENANT NEGOTIATION."""
    await consent.grant(db, restaurant.id, DINER, source=ConsentSource.checkout)
    await consent.grant(
        db, other_restaurant.id, DINER, source=ConsentSource.checkout
    )

    revoked = await consent.opt_out(db, DINER, restaurant_id=restaurant.id)

    assert revoked == 2
    for r in (restaurant, other_restaurant):
        row = await consent.status(db, r.id, DINER)
        assert row.opted_out_at is not None
        assert row.may_be_marketed_to is False


async def test_a_pre_emptive_stop_leaves_a_record(db, restaurant):
    """⚠️ AN UPDATE TOUCHING ZERO ROWS RECORDS NOTHING.

    Somebody can type STOP before a single restaurant has asked them. Without a
    row written here, `opted_out_anywhere` finds nothing and the suppression
    lasts exactly until the first restaurant asks.
    """
    revoked = await consent.opt_out(db, DINER, restaurant_id=restaurant.id)

    assert revoked == 1
    assert await consent.opted_out_anywhere(db, DINER) is True


async def test_a_checkout_tick_cannot_undo_a_stop(db, restaurant):
    """⚠️ OTHERWISE THE OPT-OUT IS A SUGGESTION.

    A restaurant could put the tick in front of the same diner on their next
    order and have them back on the list.
    """
    await consent.opt_out(db, DINER, restaurant_id=restaurant.id)

    row = await consent.grant(
        db, restaurant.id, DINER, source=ConsentSource.checkout
    )

    assert row.may_be_marketed_to is False
    assert row.consented_at is None


async def test_a_stop_applies_to_restaurants_met_afterwards(
    db, restaurant, other_restaurant
):
    """⚠️ THE PER-ROW CHECK WOULD MISS THIS ONE ENTIRELY.

    Opt out, then order from a restaurant you have never used. There is no row
    for that pair, so a per-restaurant lookup reads "never asked" — and consents
    somebody who has already said stop.
    """
    await consent.opt_out(db, DINER, restaurant_id=restaurant.id)

    row = await consent.grant(
        db, other_restaurant.id, DINER, source=ConsentSource.checkout
    )

    assert row.may_be_marketed_to is False


async def test_declining_is_not_opting_out(db, restaurant):
    """Both mean "do not send", and only one of them is terminal forever."""
    row = await consent.decline(db, restaurant.id, DINER)

    assert row.may_be_marketed_to is False
    assert row.opted_out_at is None
    # A decline at one restaurant says nothing about any other.
    assert await consent.opted_out_anywhere(db, DINER) is False


async def test_somebody_who_declined_is_never_asked_again(db, restaurant):
    row = await consent.decline(db, restaurant.id, DINER)

    assert row.may_be_asked is False


async def test_the_one_time_question_is_asked_once(db, restaurant):
    row = await consent.status(db, restaurant.id, DINER)
    assert row is None

    await consent.mark_asked(db, restaurant.id, DINER)
    row = await consent.status(db, restaurant.id, DINER)

    assert row.asked_at is not None
    assert row.may_be_asked is False


async def test_forget_me_revokes_rather_than_deletes(db, restaurant):
    """⚠️ ERASURE MUST NOT PUT SOMEBODY BACK INTO AN AUDIENCE.

    Deleting the row makes the next audience query read "never asked", so a
    diner who asked to be forgotten returns as a fresh prospect. What survives
    is a phone id and a timestamp — the least that keeps the promise.
    """
    from app.taste import consent as taste_consent

    await consent.grant(db, restaurant.id, DINER, source=ConsentSource.checkout)

    await taste_consent.forget(db, DINER)

    row = await consent.status(db, restaurant.id, DINER)
    assert row is not None, "the suppression record was deleted"
    assert row.opted_out_at is not None
    assert row.may_be_marketed_to is False


async def test_one_answer_per_diner_per_restaurant(db, restaurant):
    """The pair IS the identity — a second grant updates, never duplicates."""
    from sqlalchemy import func, select

    await consent.grant(db, restaurant.id, DINER, source=ConsentSource.checkout)
    await consent.grant(db, restaurant.id, DINER, source=ConsentSource.asked)

    count = (
        await db.execute(
            select(func.count(MarketingConsent.id)).where(
                MarketingConsent.restaurant_id == restaurant.id,
                MarketingConsent.wa_id == DINER,
            )
        )
    ).scalar_one()
    assert count == 1
