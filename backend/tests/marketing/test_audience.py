"""Who a campaign reaches, and every way it must not widen.

⚠️ THE ASYMMETRY THAT SHAPES THIS FILE. A segment that is too narrow costs a
restaurant some reach. A segment that is too wide sends an unsolicited
promotion — a DPDP breach, a report from the recipient, and a WABA quality
downgrade that degrades messaging for every restaurant on the platform. So
nearly every test here asserts that somebody is ABSENT.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.marketing import consent
from app.marketing.audience import FALLBACK_NAME, Filter, Segment, count, recipients
from app.models.marketing_consent import ConsentSource
from app.models.order import Order, OrderItem, OrderStatus

pytestmark = pytest.mark.asyncio


async def _order(
    db,
    restaurant_id,
    wa_id,
    *,
    name="Nihar",
    total=30_000,
    days_ago=0,
    status=OrderStatus.completed,
    demo=False,
    dish=None,
    code=None,
):
    made = datetime.now(UTC) - timedelta(days=days_ago, minutes=1)
    order = Order(
        restaurant_id=restaurant_id,
        code=code or f"ND{wa_id[-4:]}{days_ago}{int(total)%1000}{status.value[:2]}",
        diner_wa_id=wa_id,
        diner_name=name,
        status=status,
        subtotal_paise=total,
        tax_paise=0,
        delivery_paise=0,
        total_paise=total,
        is_demo=demo,
        created_at=made,
    )
    db.add(order)
    await db.flush()
    if dish:
        db.add(
            OrderItem(
                order_id=order.id, name=dish, qty=1, price_paise=total
            )
        )
    await db.commit()
    return order


async def _opted_in(db, restaurant_id, wa_id):
    await consent.grant(
        db, restaurant_id, wa_id, source=ConsentSource.checkout
    )


# --------------------------------------------------------------- consent first


async def test_a_diner_who_never_opted_in_is_not_reachable(db, restaurant):
    """⚠️ ORDER HISTORY IS NOT CONSENT, AND THIS IS WHERE THAT IS ENFORCED."""
    await _order(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 0
    assert await recipients(db, restaurant.id, Filter()) == []


async def test_consent_at_another_restaurant_does_not_carry(
    db, restaurant, other_restaurant
):
    await _order(db, restaurant.id, "919000000001")
    await _opted_in(db, other_restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 0


async def test_an_opted_out_diner_leaves_every_segment(db, restaurant):
    await _order(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000001")
    assert await count(db, restaurant.id, Filter()) == 1

    await consent.opt_out(db, "919000000001", restaurant_id=restaurant.id)

    for segment in Segment:
        got = await count(db, restaurant.id, Filter(segment=segment, dish="x"))
        assert got == 0, f"{segment.value} still reaches an opted-out diner"


async def test_a_version_bump_empties_the_audience(db, restaurant, monkeypatch):
    """A diner agreed to a description, not to a column being non-null."""
    await _order(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000001")

    # The rule lives on the model now — `audience.py` no longer holds a copy.
    monkeypatch.setattr(
        "app.models.marketing_consent.MARKETING_CONSENT_VERSION", 99
    )

    assert await count(db, restaurant.id, Filter()) == 0


# ------------------------------------------------------------------- segments


async def test_everyone_is_one_row_per_person(db, restaurant):
    """Three orders, one diner, one message — and one charge."""
    for i in range(3):
        await _order(db, restaurant.id, "919000000001", days_ago=i)
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 1


async def test_lapsed_excludes_somebody_who_just_ordered(db, restaurant):
    await _order(db, restaurant.id, "919000000001", days_ago=90)
    await _order(db, restaurant.id, "919000000002", days_ago=1)
    await _opted_in(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000002")

    got = await recipients(
        db, restaurant.id, Filter(segment=Segment.lapsed, days=30)
    )

    assert [r.wa_id for r in got] == ["919000000001"]


async def test_lapsed_reads_the_most_recent_order_not_any_order(db, restaurant):
    """⚠️ A DINER WITH AN OLD ORDER AND A NEW ONE HAS NOT LAPSED."""
    await _order(db, restaurant.id, "919000000001", days_ago=90)
    await _order(db, restaurant.id, "919000000001", days_ago=1)
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter(segment=Segment.lapsed)) == 0


async def test_regulars_counts_orders(db, restaurant):
    for i in range(3):
        await _order(db, restaurant.id, "919000000001", days_ago=i)
    await _order(db, restaurant.id, "919000000002")
    await _opted_in(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000002")

    got = await recipients(
        db, restaurant.id, Filter(segment=Segment.regulars, orders=3)
    )

    assert [r.wa_id for r in got] == ["919000000001"]


async def test_big_spenders_sums_lifetime_spend(db, restaurant):
    await _order(db, restaurant.id, "919000000001", total=60_000)
    await _order(db, restaurant.id, "919000000001", total=60_000, days_ago=2)
    await _order(db, restaurant.id, "919000000002", total=20_000)
    await _opted_in(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000002")

    got = await recipients(
        db, restaurant.id, Filter(segment=Segment.big_spenders, spend_paise=100_000)
    )

    assert [r.wa_id for r in got] == ["919000000001"]


async def test_ordered_dish_matches_the_item(db, restaurant):
    await _order(db, restaurant.id, "919000000001", dish="Chicken Biryani")
    await _order(db, restaurant.id, "919000000002", dish="Paneer Tikka")
    await _opted_in(db, restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000002")

    got = await recipients(
        db, restaurant.id, Filter(segment=Segment.ordered_dish, dish="biryani")
    )

    assert [r.wa_id for r in got] == ["919000000001"]


async def test_an_empty_dish_matches_nobody(db, restaurant):
    """⚠️ A BLANK FIELD MUST NOT WIDEN A TARGETED CAMPAIGN INTO A BLAST.

    The restaurant is charged per recipient, so "matches everybody" is not a
    harmless default — it is a bill.
    """
    await _order(db, restaurant.id, "919000000001", dish="Chicken Biryani")
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(
        db, restaurant.id, Filter(segment=Segment.ordered_dish, dish="  ")
    ) == 0


# ----------------------------------------------------------------- exclusions


async def test_demo_orders_are_not_customers(db, restaurant):
    await _order(db, restaurant.id, "919000000001", demo=True)
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 0


async def test_a_cancelled_order_is_not_a_relationship(db, restaurant):
    await _order(db, restaurant.id, "919000000001", status=OrderStatus.cancelled)
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 0


async def test_another_restaurants_orders_are_invisible(
    db, restaurant, other_restaurant
):
    await _order(db, other_restaurant.id, "919000000001")
    await _opted_in(db, restaurant.id, "919000000001")

    assert await count(db, restaurant.id, Filter()) == 0


# -------------------------------------------------------------------- naming


async def test_an_unnamed_diner_gets_a_usable_greeting(db, restaurant):
    """⚠️ AN EMPTY TEMPLATE PARAMETER IS A REJECTED SEND, not a blank space."""
    await _order(db, restaurant.id, "919000000001", name=None)
    await _opted_in(db, restaurant.id, "919000000001")

    got = await recipients(db, restaurant.id, Filter())

    assert got[0].name == FALLBACK_NAME


async def test_the_count_and_the_list_agree(db, restaurant):
    """⚠️ ONE IS WHAT THEY PAY, THE OTHER IS WHO IS MESSAGED."""
    for i in range(5):
        await _order(db, restaurant.id, f"91900000000{i}", days_ago=i)
        await _opted_in(db, restaurant.id, f"91900000000{i}")

    filters = Filter(segment=Segment.regulars, orders=1)

    assert await count(db, restaurant.id, filters) == len(
        await recipients(db, restaurant.id, filters)
    )
