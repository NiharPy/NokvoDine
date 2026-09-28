"""A price a rep agreed, and every place it has to reach.

Until §174 the subscription price was a module constant, and
`app/models/plan.py` said why it was not a column: *"a column that is the same
on every row invites somebody to make it differ."* It differs now — a rep agrees
anything from ₹2,500 to ₹7,500 with the owner in the room.

⚠️ **THE RISK IS NOT THAT THE NUMBER IS WRONG ON A SCREEN. It is that the
number on the MANDATE and the number this system bills stop being the same.**
Cashfree registers `plan_amount`, `plan_max_amount` and `authorization_amount`
at authorisation and the bank honours that for the whole term. A recurring debit
raised for the list price against a mandate registered for ₹2,500 is not a
cosmetic mismatch — it is a refused debit, every month, on a restaurant that is
paying exactly what it agreed to.

So these follow the figure rather than checking it once: into the row, onto the
mandate, and into the charge the reconciler raises a month later.
"""

from __future__ import annotations

import pytest

from app.models.plan import (
    MIN_MONTHLY_PAISE,
    MONTHLY_PAISE,
    monthly_within_bounds,
)
from app.models.subscription import Subscription, SubscriptionStatus
from app.schemas.admin import RestaurantCreateIn

pytestmark = pytest.mark.asyncio

NEGOTIATED = 250_000  # ₹2,500 — the floor, and the number most unlike the old one


# ------------------------------------------------------------------ the range


def test_the_floor_and_the_ceiling_are_the_ones_that_were_asked_for():
    """⚠️ THE CEILING IS THE OLD FIXED PRICE, which is what makes this change
    incapable of signing anybody up for MORE than they could have been before."""
    assert MIN_MONTHLY_PAISE == 250_000
    assert MONTHLY_PAISE == 750_000


@pytest.mark.parametrize(
    "paise,allowed",
    [
        (250_000, True),
        (750_000, True),
        (500_000, True),
        (249_900, False),
        (750_100, False),
        (0, False),
        (-250_000, False),
    ],
)
def test_the_bounds_are_refused_at_the_edges(paise, allowed):
    assert monthly_within_bounds(paise) is allowed


def test_the_api_refuses_an_out_of_range_price_rather_than_the_browser(
):
    """⚠️ **REFUSED IN THE SCHEMA, NOT ONLY IN THE WIZARD.** The wizard is one
    caller, and the figure it sets is registered on a mandate a bank honours for
    a whole term — a typo that got past a browser would debit the wrong sum
    every month until somebody noticed and re-registered."""
    with pytest.raises(ValueError, match="between 2500 and 7500"):
        RestaurantCreateIn._within_bounds(100_000)

    assert RestaurantCreateIn._within_bounds(NEGOTIATED) == NEGOTIATED
    # ⚠️ OMITTED IS NOT AN ERROR. `app/api/admin.py` argues it for the per-km
    # rate: a 422 would fail a caller that has no opinion about a price, and
    # "choose deliberately" belongs in front of the person choosing.
    assert RestaurantCreateIn._within_bounds(None) is None


# --------------------------------------------------- the row, and what bills it


async def _subscription(db, restaurant, *, paise: int | None = None) -> Subscription:
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code="basic_1",
        term_months=1,
        status=SubscriptionStatus.pending_mandate,
        mandate_txnid="nk1-negotiated",
        **({"monthly_paise": paise} if paise is not None else {}),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def test_a_row_written_without_a_price_is_the_list_price(db, restaurant):
    """⚠️ THE COMPATIBILITY ASSERTION, and the one the migration rests on. Every
    subscription ever written was ₹7,500, so a row that says nothing must still
    say ₹7,500 — not zero, and not null."""
    row = await _subscription(db, restaurant)

    assert row.monthly_paise == MONTHLY_PAISE


async def test_the_negotiated_price_is_what_reaches_the_mandate(
    db, restaurant, monkeypatch
):
    """⚠️ **THE ASSERTION THIS FILE EXISTS FOR.** `consent_form` is where the
    figure is frozen: it becomes the amount the bank is authorised for."""
    from app.billing import cashfree, service

    row = await _subscription(db, restaurant, paise=NEGOTIATED)
    row.gateway = "cashfree"
    await db.commit()

    seen: dict = {}

    async def _create(**kwargs):
        seen.update(kwargs)
        return {"subscription_session_id": "sess_1", "cf_subscription_id": "cf_1"}

    monkeypatch.setattr(cashfree, "configured", lambda: True)
    monkeypatch.setattr(cashfree, "create_subscription", _create)

    await service.consent_form(
        db, row, restaurant, surl="https://x/ok", furl="https://x/no"
    )

    assert seen["amount_paise"] == NEGOTIATED, "the mandate carries the deal"
    assert seen["amount_paise"] != MONTHLY_PAISE


async def test_a_recurring_charge_is_raised_for_the_negotiated_price(
    db, restaurant
):
    """⚠️ A MONTH LATER, WHICH IS WHERE THIS WOULD HAVE GONE WRONG QUIETLY. The
    first payment goes through the consent transaction; every one after it is
    raised by the reconciler, which read the CATALOGUE. A debit for ₹7,500
    against a mandate registered for ₹2,500 is simply refused — and the
    restaurant that looks delinquent is the one paying what it agreed."""
    from app.billing import service

    row = await _subscription(db, restaurant, paise=NEGOTIATED)

    # `_plan_paise` is what a gateway response with no amount in it falls back
    # to, and it fed the same wrong number into the recorded charge.
    assert service._plan_paise(row) == NEGOTIATED


async def test_two_subscriptions_on_one_plan_may_be_priced_differently(db, restaurant):
    """The whole feature, stated as the thing that used to be impossible.

    One restaurant, two terms — a renegotiated renewal is the same shape as two
    restaurants, and the billing suite has one tenant fixture.
    """
    cheap = await _subscription(db, restaurant, paise=MIN_MONTHLY_PAISE)
    plan_code, cheap_paise = cheap.plan_code, cheap.monthly_paise

    await db.delete(cheap)
    await db.commit()

    full = Subscription(
        restaurant_id=restaurant.id,
        plan_code=plan_code,
        term_months=1,
        status=SubscriptionStatus.pending_mandate,
        monthly_paise=MONTHLY_PAISE,
    )
    db.add(full)
    await db.commit()
    await db.refresh(full)

    assert full.plan_code == plan_code, "the same plan"
    assert full.monthly_paise != cheap_paise, "at two different prices"
