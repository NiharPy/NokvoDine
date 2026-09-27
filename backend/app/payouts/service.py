"""Building, releasing and closing payout batches.

⚠️ **EVERYTHING HERE IS AUTOMATED EXCEPT THE MOMENT MONEY LEAVES.** That was the
decision recorded with this feature, and it is the same shape
`publish-flows.yml` takes for the same reason: a loop computes the batch, and a
person performs the irreversible act. A wrong share calculation then costs a
glance at a screen instead of a transfer to every restaurant on the platform.

⚠️ **`split_at` IS STAMPED ON SUCCESS, NEVER ON QUEUE.** A batch that fails must
leave its orders owed — stamping early would mark money as settled that no bank
moved, and the debt would disappear from the only report that shows it.
`payout_items.live` is what stops those same orders being queued twice in the
meantime, and `settlements._owed` reads it.

⚠️ **AND A REFUND AFTER A PAYOUT IS ABSORBED, DELIBERATELY.** The decision was
that NOKVO eats it rather than netting it off the restaurant's next batch. That
is a real, uncapped cost, so `refunded_after_payout` exists to make it a number
somebody can see rather than a silent leak — the same argument
`settlements.py` makes about an unwatched payable.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.order import Order
from app.models.payout import LIVE_PAYOUT, Payout, PayoutItem, PayoutStatus
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.payouts.service")


def _now() -> datetime:
    return datetime.now(UTC)


def transfer_id_for(restaurant_id: int, on: datetime | None = None) -> str:
    """Our id for one transfer. `po<restaurant>-<yymmdd>-<8 hex>`.

    ⚠️ **THE RANDOM SUFFIX IS NOT DECORATION**, for the reason `txnid_for` gives
    about `dk…`: the id must be unique at the gateway forever, including across
    a dropped development database, and Cashfree's refusal for a duplicate does
    not say that is what happened. Stored on the row, so a retried RELEASE reuses
    it rather than minting a second one — which is what makes the retry safe
    rather than a second payment.
    """
    when = on or _now()
    return f"po{restaurant_id}-{when:%y%m%d}-{secrets.token_hex(4)}"


def payable(restaurant: Restaurant) -> bool:
    """Whether we could actually send this restaurant money today.

    All three bank fields or none — the API that collects them refuses partial
    details, and a transfer with a holder name and no account number fails at
    the gateway with the money already promised.
    """
    return bool(
        restaurant.bank_account_number
        and restaurant.bank_ifsc
        and restaurant.bank_account_holder
    )


async def build_batches(
    db: AsyncSession, *, minimum_paise: int = 0
) -> list[Payout]:
    """Queue one batch per restaurant that is owed money and can be paid.

    ⚠️ NOTHING IS SENT HERE. Every row lands `queued`, which is a proposal.

    ⚠️ **AND A RESTAURANT WITH NO BANK DETAILS IS SKIPPED, NOT FAILED.** It is
    owed the money either way; what is missing is somewhere to send it. A failed
    batch would imply an attempt that never happened, and would need clearing
    before the details arriving could help.
    """
    from app.orders.settlements import owed_by_restaurant, owed_orders

    built: list[Payout] = []
    for row in await owed_by_restaurant(db):
        if row["owed_paise"] < minimum_paise:
            continue

        restaurant = await db.get(Restaurant, row["restaurant_id"])
        if restaurant is None:  # pragma: no cover — the join proved it exists
            continue
        if not payable(restaurant):
            log.info(
                "restaurant %s is owed %s paise and has no bank details",
                restaurant.id, row["owed_paise"],
            )
            continue

        orders = await owed_orders(db, restaurant.id)
        # ⚠️ **WHAT A QUEUED BATCH ALREADY HOLDS IS DROPPED HERE, AND THIS IS THE
        # CLAUSE `settlements._owed` GAVE UP.** That query used to hide every
        # order a live item claimed, which meant this list could never contain a
        # duplicate — and which also hid the payable from the Settler ledger
        # forever on a deployment where nothing releases. The exclusion moved to
        # "money has actually moved" and the double-queue guard moved HERE,
        # where a second batch for one order would otherwise hit
        # `uq_live_payout_per_order` as an IntegrityError mid-tick rather than
        # as a clean skip.
        claimed = await _live_claims(db, [o.id for o in orders])
        orders = [o for o in orders if o.id not in claimed]
        if not orders:
            # Everything owed is already inside a batch waiting for a human.
            # Not an error and not a gap — the proposal exists, and the ledger
            # shows the orders because nobody has paid them yet.
            continue

        payout = Payout(
            restaurant_id=restaurant.id,
            status=PayoutStatus.queued,
            # ⚠️ SUMMED FROM THE ORDERS THIS BATCH ACTUALLY CLAIMS, not from the
            # aggregate above. The two are computed from the same query, but a
            # batch whose total does not equal its own items is a reconciliation
            # nobody can finish.
            amount_paise=sum(_share(o) for o in orders),
            order_count=len(orders),
            transfer_id=transfer_id_for(restaurant.id),
            beneficiary_id=restaurant.cashfree_beneficiary_id,
        )
        payout.items = [
            PayoutItem(order_id=o.id, share_paise=_share(o), live=True)
            for o in orders
        ]
        db.add(payout)
        built.append(payout)

    if built:
        await db.commit()
    return built


async def _live_claims(db: AsyncSession, order_ids: list[int]) -> set[int]:
    """Which of these orders a live payout item already claims.

    Any live claim counts, not just a queued one: a `released` batch's orders
    are excluded by `_owed` anyway, and re-deriving that rule here is how the
    two would eventually disagree.
    """
    if not order_ids:
        return set()
    return set(
        (
            await db.execute(
                select(PayoutItem.order_id).where(
                    PayoutItem.order_id.in_(order_ids),
                    PayoutItem.live.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )


def _share(order: Order) -> int:
    """What the restaurant earned on one order: everything except NOKVO's fee.

    ⚠️ THE SAME SUBTRACTION `settlements._SHARE` AND
    `payments.restaurant_share_paise` MAKE. Three places computing a share is
    already one too many; a fourth definition here would be the one that pays
    the wrong number.
    """
    return int(order.total_paise) - int(order.service_paise or 0)


async def mark_released(
    db: AsyncSession, payout: Payout, *, reference: str | None = None
) -> None:
    """The gateway has accepted it. No longer ours to cancel."""
    payout.status = PayoutStatus.released
    payout.released_at = _now()
    payout.gateway_reference = reference or payout.gateway_reference
    payout.last_error = None
    await db.commit()


async def mark_paid(db: AsyncSession, payout: Payout) -> int:
    """The money landed. Stamp the orders it covered as settled.

    ⚠️ **THIS IS THE ONLY PLACE A PAYOUT STAMPS `split_at`**, and it runs on
    confirmation rather than on release: a transfer the gateway accepted and the
    bank later rejected must not have marked anything settled.

    Returns how many orders were stamped. Already-stamped orders are left alone,
    so a redelivered confirmation settles nothing twice.
    """
    if payout.status is PayoutStatus.paid:
        return 0

    stamped = 0
    when = _now()
    for item in payout.items:
        order = await db.get(Order, item.order_id)
        if order is None or order.split_at is not None:
            continue
        order.split_at = when
        stamped += 1

    payout.status = PayoutStatus.paid
    payout.paid_at = when
    payout.last_error = None
    await db.commit()
    log.info(
        "payout %s paid: %s orders, %s paise", payout.id, stamped, payout.amount_paise
    )
    return stamped


async def mark_failed(db: AsyncSession, payout: Payout, error: str) -> None:
    """The transfer did not happen. Give the orders back.

    ⚠️ **CLEARING `live` IS WHAT RETURNS THE MONEY TO THE OWED REPORT.** Without
    it the orders stay invisible to `settlements._owed` forever: not settled,
    not payable, not shown to anybody — the worst of the three states, because
    nothing would ever raise it again.
    """
    payout.status = PayoutStatus.failed
    payout.last_error = error[:500]
    for item in payout.items:
        item.live = False
    await db.commit()
    log.error(
        "payout %s failed and its %s orders are owed again: %s",
        payout.id, len(payout.items), error[:200],
    )


async def queued_for(db: AsyncSession, restaurant_id: int) -> list[Payout]:
    return list(
        (
            await db.execute(
                select(Payout).where(
                    Payout.restaurant_id == restaurant_id,
                    Payout.status == PayoutStatus.queued,
                )
            )
        ).scalars().all()
    )


async def refunded_after_payout(db: AsyncSession) -> dict:
    """Money paid to a restaurant for an order the diner later got back.

    ⚠️ **THE COST OF "ABSORB IT", MADE COUNTABLE.** The decision was that NOKVO
    eats a refund on an already-settled order rather than netting it off the
    next batch. That is defensible and it is also uncapped, so the one thing it
    must not be is invisible — an unwatched loss is the failure
    `settlements.py` names about the payable it replaced.
    """
    total, count = (
        await db.execute(
            select(func.coalesce(func.sum(PayoutItem.share_paise), 0), func.count())
            .select_from(PayoutItem)
            .join(Payout, Payout.id == PayoutItem.payout_id)
            .join(Order, Order.id == PayoutItem.order_id)
            .where(
                Payout.status == PayoutStatus.paid,
                Order.refunded_at.is_not(None),
            )
        )
    ).one()
    return {"orders": int(count or 0), "paise": int(total or 0)}


__all__ = [
    "LIVE_PAYOUT",
    "build_batches",
    "mark_failed",
    "mark_paid",
    "mark_released",
    "payable",
    "queued_for",
    "refunded_after_payout",
    "transfer_id_for",
]


# ------------------------------------------------------------- the gateway
#
# ⚠️ EVERYTHING ABOVE THIS LINE IS DATABASE-ONLY AND TESTABLE WITH NO NETWORK.
# Everything below reaches Cashfree Payouts, whose contract is unverified — see
# `app/payouts/cashfree.py`. The split is deliberate: the ledger's correctness
# must not depend on a gateway nobody has called yet.


def beneficiary_id_for(restaurant_id: int) -> str:
    """Our id for a restaurant at Payouts. Derived, never random.

    Stable across retries so a re-registration after a dropped response asks
    for the beneficiary that already exists rather than a second one — the same
    reasoning `payments.vendor_id_for` uses on the Payments side.
    """
    return f"nokvo_rest_{restaurant_id}"


async def ensure_beneficiary(db: AsyncSession, restaurant: Restaurant) -> str:
    """Register this restaurant's bank account, once. Returns the id.

    ⚠️ **THE STORED ID WINS, AND THAT IS NOT AN OPTIMISATION.** A beneficiary's
    account cannot be edited at Cashfree — changing bank details means a new
    beneficiary — so re-deriving the id from the restaurant every time would
    silently keep paying the OLD account after support replaced it. What was
    stored is where the money goes.
    """
    from app.payouts import cashfree

    if restaurant.cashfree_beneficiary_id:
        return restaurant.cashfree_beneficiary_id

    if not payable(restaurant):
        raise cashfree.CashfreeError(
            "This restaurant has no bank account on file, so there is nowhere "
            "to send a payout."
        )

    beneficiary = await cashfree.upsert_beneficiary(
        beneficiary_id=beneficiary_id_for(restaurant.id),
        name=restaurant.bank_account_holder or restaurant.name,
        account_number=restaurant.bank_account_number or "",
        ifsc=restaurant.bank_ifsc or "",
    )
    restaurant.cashfree_beneficiary_id = beneficiary
    await db.commit()
    log.info("registered payout beneficiary %s for restaurant %s",
             beneficiary, restaurant.id)
    return beneficiary


async def release(db: AsyncSession, payout: Payout) -> Payout:
    """Send a queued batch. THE IRREVERSIBLE ACT.

    ⚠️ **THE ONLY FUNCTION IN THIS SYSTEM THAT MOVES MONEY TO A THIRD PARTY**,
    and the only one a loop is not allowed to call — the decision on this
    feature was that everything is automated except this moment.

    ⚠️ AND AN UNREACHABLE GATEWAY IS NOT A FAILED PAYOUT. `CashfreeError`
    carries a status only when Cashfree actually answered; without one the call
    never landed, the batch stays `queued`, and the same `transfer_id` can be
    sent again. Marking it failed there would return its orders to the owed pool
    while a transfer may yet be in flight — which is how an order gets paid
    twice.
    """
    from app.payouts import cashfree

    if payout.status is not PayoutStatus.queued:
        raise cashfree.CashfreeError(
            f"This payout is {payout.status.value}, not queued."
        )
    if not settings.payouts_enabled:
        raise cashfree.CashfreeError(
            "PAYOUTS_ENABLED is off on this deployment, so nothing can be sent."
        )

    restaurant = await db.get(Restaurant, payout.restaurant_id)
    if restaurant is None:  # pragma: no cover — the FK holds
        raise cashfree.CashfreeError("That restaurant no longer exists.")

    beneficiary = await ensure_beneficiary(db, restaurant)
    payout.beneficiary_id = beneficiary

    try:
        body = await cashfree.transfer(
            transfer_id=payout.transfer_id,
            beneficiary_id=beneficiary,
            amount_paise=payout.amount_paise,
            remarks=f"NOKVO orders x{payout.order_count}",
        )
    except cashfree.CashfreeError as exc:
        if exc.status_code is None:
            payout.last_error = str(exc)[:500]
            await db.commit()
            log.warning(
                "payout %s could not be sent and stays queued: %s", payout.id, exc
            )
            raise
        await mark_failed(db, payout, str(exc))
        raise

    await mark_released(
        db,
        payout,
        reference=str(
            body.get("cf_transfer_id")
            or (body.get("data") or {}).get("cf_transfer_id")
            or ""
        )
        or None,
    )
    return payout


async def confirm(db: AsyncSession, payout: Payout) -> PayoutStatus:
    """Ask the gateway what happened to a released batch.

    ⚠️ **"STILL MOVING" IS THE SAFE ANSWER AND THE DEFAULT.** `cashfree.settled`
    returns None for anything it does not recognise, and this leaves the batch
    released — an in-flight transfer read as failed would put its orders back in
    the owed pool for a second batch to pay.
    """
    from app.payouts import cashfree

    if payout.status is not PayoutStatus.released:
        return payout.status

    try:
        body = await cashfree.transfer_status(payout.transfer_id)
    except cashfree.CashfreeError as exc:
        log.info("could not read payout %s status: %s", payout.id, exc)
        return payout.status

    verdict = cashfree.settled(body)
    if verdict is True:
        await mark_paid(db, payout)
    elif verdict is False:
        await mark_failed(
            db, payout, str(body.get("status_description") or body.get("status") or "")
            or "the gateway reported the transfer failed",
        )
    return payout.status
