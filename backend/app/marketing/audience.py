"""Which of a restaurant's diners a campaign goes to.

⚠️ **CONSENT IS A `WHERE` CLAUSE, NOT A FILTER APPLIED AFTERWARDS.**
`app/models/taste.py` states the rule for the taste graph — *"that is what lets
the read path enforce consent as a WHERE clause instead of as a rule someone
has to remember: without consent the query returns nothing"* — and it is the
same rule, with more at stake.

So there is exactly ONE function that produces recipients, every segment is a
narrowing of it, and the consent join is in the base query rather than in each
branch. A second path that assembled diners and then removed the unconsented
ones would work perfectly and be one refactor away from not working at all.

⚠️ **AND THE COUNT AND THE LIST COME FROM THE SAME QUERY.** The count is what a
restaurant is charged on; the list is who gets messaged. Two queries that could
disagree is two queries that eventually will, and the gap between them is
somebody paying for a message nobody received.

Segments are computed from `orders` rather than stored, because a stored
segment is a snapshot that quietly stops being true — and `app/api/analytics.py`
already establishes that aggregation runs in the database rather than over a
full table scan in Python.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.marketing_consent import MarketingConsent
from app.models.order import COUNTED, Order


class Segment(str, enum.Enum):
    """The ways a restaurant may slice its own diners.

    A closed set, because each one is a query. "Everyone" is first and is the
    one most campaigns will use; the rest exist so a restaurant can spend less
    by messaging fewer people, which is the only reason segmentation is worth
    building before it is asked for.
    """

    everyone = "everyone"
    #: No order in the last `days`. The classic win-back.
    lapsed = "lapsed"
    #: At least `orders` orders, ever.
    regulars = "regulars"
    #: Lifetime spend at or above `spend_paise`.
    big_spenders = "big_spenders"
    #: Ordered a dish whose name contains `dish`.
    ordered_dish = "ordered_dish"


@dataclass(frozen=True, slots=True)
class Filter:
    """A segment and its parameters, validated into something queryable."""

    segment: Segment = Segment.everyone
    days: int = 30
    orders: int = 3
    spend_paise: int = 100_000
    dish: str = ""

    def describe(self) -> str:
        """One line for the console, the quote and the campaign record."""
        if self.segment is Segment.lapsed:
            return f"Diners with no order in {self.days} days"
        if self.segment is Segment.regulars:
            return f"Diners with {self.orders} or more orders"
        if self.segment is Segment.big_spenders:
            return f"Diners who have spent ₹{self.spend_paise // 100:,} or more"
        if self.segment is Segment.ordered_dish:
            return f"Diners who ordered “{self.dish}”"
        return "Everyone who has ordered and opted in"


@dataclass(frozen=True, slots=True)
class Recipient:
    wa_id: str
    #: The most recent name this diner gave. `{{1}}` on every template shape.
    #:
    #: ⚠️ FALLS BACK RATHER THAN BEING OMITTED. A template parameter may not be
    #: empty — Meta rejects the send — so a diner who never gave a name is
    #: addressed as "there", which reads as a slightly informal greeting rather
    #: than as a bug.
    name: str


#: What an unnamed diner is called. See `Recipient.name`.
FALLBACK_NAME = "there"


def _clean(name: str | None) -> str:
    """Collapse whitespace, exactly as the owner's message is cleaned.

    ⚠️ **META REJECTS A TEMPLATE PARAMETER CONTAINING A NEWLINE OR TAB**, and a
    WhatsApp profile name can contain both. `campaigns.create` already does this
    to the owner's line; the diner's name was only `.strip()`ed, so a name with
    a line break failed the send, cost a delivery, and was credited back for a
    reason nobody would ever have diagnosed from the logs.
    """
    return " ".join((name or "").split())


def _consented() -> Select:
    """The diners this restaurant may lawfully message, as a subquery.

    ⚠️ THE RULE COMES FROM `MarketingConsent.allowed()`, WHICH IS ALSO WHAT
    THE SEND PATH USES. There is one definition of "may be marketed to" and it
    lives on the model beside its Python twin — this query decides who is
    CHARGED for and the sender decides who is MESSAGED, and those two numbers
    disagreeing is the failure nobody would notice until a diner complained.
    """
    return select(MarketingConsent.wa_id).where(MarketingConsent.allowed())


def _base(restaurant_id: int, filters: Filter) -> Select:
    """Every consented diner of this restaurant, narrowed by the segment.

    Grouped by `diner_wa_id`, so one row per person however many times they
    have ordered. `COUNTED` rather than a literal tuple of statuses — README
    §27's lesson, where a hand-written tuple silently dropped every order that
    was actually in the kitchen.
    """
    consented = _consented().where(
        MarketingConsent.restaurant_id == restaurant_id
    )

    where = [
        Order.restaurant_id == restaurant_id,
        Order.status.in_(COUNTED),
        # ⚠️ DEMO ORDERS ARE NOT CUSTOMERS. `is_demo` rows exist so a restaurant
        # can rehearse; messaging the numbers used to rehearse is at best
        # embarrassing and at worst a message to a NOKVO staff member's phone
        # charged to a restaurant.
        Order.is_demo.is_(False),
        Order.diner_wa_id.in_(consented),
    ]

    having = []
    if filters.segment is Segment.lapsed:
        cutoff = datetime.now(UTC) - timedelta(days=max(1, filters.days))
        having.append(func.max(Order.created_at) < cutoff)
    elif filters.segment is Segment.regulars:
        having.append(func.count(Order.id) >= max(1, filters.orders))
    elif filters.segment is Segment.big_spenders:
        having.append(func.sum(Order.total_paise) >= max(0, filters.spend_paise))
    elif filters.segment is Segment.ordered_dish:
        from app.models.order import OrderItem

        dish = (filters.dish or "").strip()
        if not dish:
            # ⚠️ AN EMPTY DISH MATCHES NOBODY, NOT EVERYBODY. A blank field on
            # the composer must not quietly widen a targeted campaign into a
            # blast the restaurant is then charged for.
            where.append(Order.id.is_(None))
        else:
            where.append(
                Order.id.in_(
                    select(OrderItem.order_id).where(
                        OrderItem.name.ilike(f"%{dish}%")
                    )
                )
            )

    query = (
        select(
            Order.diner_wa_id,
            func.max(Order.diner_name).label("name"),
        )
        .where(and_(*where))
        .group_by(Order.diner_wa_id)
    )
    for clause in having:
        query = query.having(clause)
    return query


async def count(db: AsyncSession, restaurant_id: int, filters: Filter) -> int:
    """How many diners this campaign would reach, right now.

    ⚠️ THE NUMBER A RESTAURANT IS QUOTED ON. It moves — somebody opts out, a new
    diner ticks the box — which is exactly why a campaign FREEZES its audience
    when payment starts rather than trusting this figure to still be true.
    """
    inner = _base(restaurant_id, filters).subquery()
    return int(
        (
            await db.execute(select(func.count()).select_from(inner))
        ).scalar_one()
    )


async def recipients(
    db: AsyncSession, restaurant_id: int, filters: Filter
) -> list[Recipient]:
    """The people, in a stable order.

    ⚠️ ORDERED BY `wa_id`, WHICH IS ARBITRARY AND DELIBERATE. It has to be
    stable so that a campaign frozen in two batches cannot include somebody
    twice or nobody at all; it must not be "most recent first", because that
    would make a truncated send systematically favour the diners who ordered
    most recently and quietly turn an "everyone" campaign into a different one.
    """
    rows = await db.execute(
        _base(restaurant_id, filters).order_by(Order.diner_wa_id)
    )
    return [
        Recipient(wa_id=wa_id, name=_clean(name) or FALLBACK_NAME)
        for wa_id, name in rows
    ]
