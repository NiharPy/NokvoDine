"""What NOKVO owes each restaurant, while Cashfree is not doing the splitting.

⚠️ **THIS EXISTS BECAUSE EASY SPLIT IS NOT ENABLED ON THE PRODUCTION MERCHANT
ACCOUNT.** Cashfree refuses vendor creation with "Merchant not enabled with easy
splits", and activation is an account-manager conversation with no timeline. So
NOKVO collects the whole order total and owes the restaurant its share, and
somebody pays that by bank transfer.

⚠️ **THE DEBT IS `orders.split_at IS NULL`, AND THAT IS NOT A NEW IDEA.** The
column already means "the restaurant's share has been dealt with" — Cashfree
stamped it when Easy Split allocated the money. A human transfer stamps the same
column for the same reason, so there is ONE definition of settled whoever did
it, and nothing has to be unpicked the day Easy Split is switched on.

⚠️ **A REPORT NOBODY OPENS IS THE SAME AS NO REPORT.** This is a payable, not a
dashboard: an order that is paid, cooked and never transferred is invisible
unless somebody looks. That is the weakest part of the whole arrangement, and
the reason `owed_total_paise` belongs somewhere a person sees without asking.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import case, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import NOT_PLACED, Order, OrderStatus
from app.models.payout import Payout, PayoutItem, PayoutStatus, claim_is_binding
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.orders.settlements")


def _owed(query):
    """The clauses that define an unpaid debt. One definition, three callers.

    ⚠️ **`accepted_at IS NOT NULL` IS THE LOAD-BEARING ONE.** A paid order the
    kitchen never accepted is not money the restaurant has earned — it is money
    on its way back to the diner, and the SLA sweeper will cancel and refund it.
    Paying a restaurant for an order they refused, or never looked at, is the
    mistake this arrangement makes easy and Easy Split made impossible.
    """
    return query.where(
        Order.paid_at.is_not(None),
        Order.split_at.is_(None),
        Order.refunded_at.is_(None),
        Order.accepted_at.is_not(None),
        Order.status != OrderStatus.cancelled,
        Order.status.not_in(tuple(NOT_PLACED)),
        Order.is_demo.is_(False),
        # ⚠️ **AND NOT INSIDE A BATCH WHOSE MONEY HAS ALREADY MOVED.** `split_at`
        # is stamped when a transfer SUCCEEDS, never when one is queued, so an
        # order can be `split_at IS NULL` and simultaneously inside a batch that
        # is in flight. Showing that as owed invites a second transfer for money
        # that has already left — the one mistake here that cannot be undone by
        # editing a row.
        #
        # ⚠️ **`queued` IS DELIBERATELY NOT IN `SENT_PAYOUT`, AND THIS CLAUSE USED
        # TO EXCLUDE IT.** The original read `PayoutItem.live IS TRUE`, which is
        # true for a queued batch too, on the reasoning that otherwise "the
        # Settler tab would offer it and the next build would queue it twice".
        # That reasoning assumed somebody would eventually RELEASE. On a
        # deployment not using Cashfree Payouts nobody ever does, and the
        # consequence was found by measurement, not argument:
        #
        #     ledger before the builder ran     1 order, ₹459 owed
        #     PayoutBuilder queues a batch      every 900s, unconditionally
        #     ledger after                      []
        #     manual settle of that order       refused as "skipped"
        #
        # Fifteen minutes after an order became owed it was invisible to the only
        # screen that shows the payable AND unreachable by `mark_settled` — not
        # settled, not payable, not shown to anybody, which is the exact state
        # `mark_failed` calls "the worst of the three". A proposal nobody has
        # acted on must not hide a debt.
        #
        # The double-queue it was guarding against is handled where it belongs:
        # `build_batches` skips orders a live item already claims, and
        # `mark_settled` cancels a queued batch whose orders it takes.
        ~exists(
            select(PayoutItem.id)
            .join(Payout, Payout.id == PayoutItem.payout_id)
            .where(
                PayoutItem.order_id == Order.id,
                PayoutItem.live.is_(True),
                claim_is_binding(),
            )
        ),
    )


#: What the restaurant earned on one order: everything except NOKVO's fee.
#:
#: ⚠️ THE SAME SUBTRACTION `payments.restaurant_share_paise` DOES, and it must
#: stay the same. If the report and the split ever disagree about what a share
#: is, one of them pays the wrong number — and the report is the one a human
#: acts on.
_SHARE = Order.total_paise - func.coalesce(Order.service_paise, 0)

#: NOKVO's cut of one order — the flat platform fee, read off the order.
#:
#: ⚠️ **THE ORDER'S OWN FEE, NEVER A CONSTANT.** `payments.py` makes this point
#: for the refund rule and it holds harder for a ledger somebody reads before
#: typing a number into a bank: a constant is what a cart costs TODAY, and
#: since §187 there is not even one of them — ₹7.50 on a delivery, ₹5 on a
#: collection. An order placed when the charge was different, one in the other
#: mode, or one carrying no charge at all must show the deduction it actually
#: took — a ledger whose subtraction column is a constant is a ledger whose
#: rows do not add up.
_FEE = func.coalesce(Order.service_paise, 0)

#: NOKVO's fee on orders where the KITCHEN absorbed it, and on orders where the
#: DINER paid it. They sum to `_FEE`, which is what makes the split checkable.
#:
#: ⚠️ **READ OFF THE ORDER, NEVER OFF `restaurants.fee_borne_by_restaurant`.**
#: The restaurant's switch is today's answer; `orders.fee_borne_by_restaurant`
#: is what was true when the money changed hands, and the column exists frozen
#: for exactly that reason. An owner who flips it mid-week leaves ONE settlement
#: batch containing both kinds, and a ledger that asked the restaurant would
#: relabel every earlier order in it — restating a bill somebody has already
#: been paid for. Same argument `_FEE` makes about constants, one column along.
#:
#: ⚠️ AND THE DISTINCTION IS NOT COSMETIC, BECAUSE IT CHANGES WHOSE MONEY THE
#: DEDUCTION IS. The subtraction is identical either way — `service_paise` holds
#: NOKVO's revenue on both (see `app/orders/service.py`, which writes
#: `platform_fee_paise` into it precisely so a borne fee is not silently zero) —
#: but what it MEANS differs:
#:
#:     diner paid it      `gross` includes the fee; NOKVO keeps what it
#:                        collected on NOKVO's behalf. The kitchen's own
#:                        revenue is untouched.
#:     kitchen bore it    `gross` never included it; the deduction comes out of
#:                        the kitchen's own takings, which is a cost they agreed
#:                        to and the one they ring up about.
_FEE_BORNE = case((Order.fee_borne_by_restaurant.is_(True), _FEE), else_=0)
_FEE_FROM_DINER = case((Order.fee_borne_by_restaurant.is_(True), 0), else_=_FEE)


async def owed_by_restaurant(db: AsyncSession) -> list[dict]:
    """Every restaurant NOKVO owes money to, and how much. Newest debt last.

    ⚠️ **THE ARITHMETIC IS RETURNED, NOT JUST ITS ANSWER.** `owed_paise` alone
    is a number a person has to trust; gross and fee beside it are a number
    they can check against the orders below and against their own records,
    which is the whole job of a payable nobody else is auditing.
    """
    rows = (
        await db.execute(
            _owed(
                select(
                    Order.restaurant_id,
                    Restaurant.name,
                    func.count(Order.id),
                    func.sum(Order.total_paise),
                    func.sum(_FEE),
                    func.sum(_SHARE),
                    func.min(Order.paid_at),
                    func.sum(_FEE_BORNE),
                    func.sum(_FEE_FROM_DINER),
                    # ⚠️ **THE ACCOUNT TRAVELS WITH THE AMOUNT, AND THAT IS THE
                    # WHOLE POINT OF THIS REPORT (§218).** Whoever reads this is
                    # about to type a number into a bank; an amount without the
                    # account it belongs to means opening a second screen per
                    # restaurant and matching them by name — which is how money
                    # reaches the wrong kitchen. Same reasoning
                    # `SettlementOrderRow` gives for carrying all three figures:
                    # a payable is checked, not trusted.
                    Restaurant.bank_account_holder,
                    Restaurant.bank_account_number,
                    Restaurant.bank_ifsc,
                ).join(Restaurant, Restaurant.id == Order.restaurant_id)
            )
            .group_by(
                Order.restaurant_id,
                Restaurant.name,
                Restaurant.bank_account_holder,
                Restaurant.bank_account_number,
                Restaurant.bank_ifsc,
            )
            .order_by(func.min(Order.paid_at))
        )
    ).all()
    # ⚠️ **ONE MORE GROUPED QUERY FOR EVERY RESTAURANT, NOT ONE PER ROW
    # (§212).** The same discipline `api/tables._occupancy` states: a ledger
    # with thirty restaurants on it must not cost thirty round trips to show a
    # breakdown. Grouped by mode as well as by tenant and folded in below.
    by_mode: dict[int, list[dict]] = {}
    mode_rows = (
        await db.execute(
            _owed(
                select(
                    Order.restaurant_id,
                    Order.fulfilment_mode,
                    func.count(Order.id),
                    func.sum(Order.total_paise),
                    func.sum(_FEE),
                    func.sum(_SHARE),
                )
            )
            .group_by(Order.restaurant_id, Order.fulfilment_mode)
            .order_by(Order.restaurant_id, Order.fulfilment_mode)
        )
    ).all()
    for restaurant_id, mode, count, gross, fee, share in mode_rows:
        by_mode.setdefault(int(restaurant_id), []).append(
            {
                # ⚠️ THE ENUM'S OWN VALUE, and `delivery` for a row written
                # before the column existed — `place_order` has stamped it since
                # §169, but the back catalogue predates that and a None here
                # would render as an empty column rather than as a mode.
                "mode": mode.value if mode is not None else "delivery",
                "orders": int(count or 0),
                "gross_paise": int(gross or 0),
                "fee_paise": int(fee or 0),
                "owed_paise": int(share or 0),
            }
        )

    return [
        {
            "restaurant_id": restaurant_id,
            "restaurant_name": name,
            "orders": int(count or 0),
            "gross_paise": int(gross or 0),
            "fee_paise": int(fee or 0),
            "owed_paise": int(total or 0),
            "oldest_paid_at": oldest,
            "fee_borne_paise": int(borne or 0),
            "fee_from_diner_paise": int(from_diner or 0),
            "bank_account_holder": holder,
            "bank_account_number": account,
            "bank_ifsc": ifsc,
            "by_mode": by_mode.get(int(restaurant_id), []),
        }
        for (
            restaurant_id,
            name,
            count,
            gross,
            fee,
            total,
            oldest,
            borne,
            from_diner,
            holder,
            account,
            ifsc,
        ) in rows
    ]


async def owed_orders(db: AsyncSession, restaurant_id: int) -> list[Order]:
    """The individual orders behind one restaurant's balance.

    What a person checks against their own records before transferring money,
    and what the marking step below stamps.
    """
    return list(
        (
            await db.execute(
                _owed(select(Order).where(Order.restaurant_id == restaurant_id))
                .order_by(Order.paid_at)
            )
        )
        .scalars()
        .all()
    )


async def _cancel_queued_claims(db: AsyncSession, order_ids: list[int]) -> None:
    """Void every queued batch that claims one of these orders.

    ⚠️ **WHOLE BATCHES, EVEN WHEN ONLY ONE OF THEIR ORDERS WAS SETTLED.**
    `payouts.amount_paise` is FROZEN at queue time and deliberately never
    recomputed — §140's rule, so that what was sent keeps meaning what it meant.
    A batch that loses one order to a hand transfer therefore cannot be trimmed:
    its own total no longer equals its own items, and `build_batches` says a
    batch like that "is a reconciliation nobody can finish". So the proposal is
    thrown away whole and the orders it still held go back on the ledger, where
    the next build re-queues them at a total that is correct.

    ⚠️ **AND `live` IS CLEARED HERE, WHICH IS A SECOND WRITER TO A FLAG THAT SAID
    IT HAD ONE.** `payout_items.live` documents itself as "written in exactly one
    place — `payouts.service.mark_failed`". That is now false and the alternative
    was worse: leaving `live` set would keep the partial unique index refusing a
    future batch for an order that is long settled, forever. The invariant the
    flag protects is "at most one live claim per order"; both writers only ever
    RELEASE a claim, so neither can break it.

    Never cancels a batch whose claim is binding — released, paid, or queued with
    a `last_error` from a release that may yet have landed. See
    `payout.claim_is_binding`.
    """
    if not order_ids:
        return

    batches = (
        (
            await db.execute(
                select(Payout)
                .join(PayoutItem, PayoutItem.payout_id == Payout.id)
                .where(
                    PayoutItem.order_id.in_(order_ids),
                    PayoutItem.live.is_(True),
                    Payout.status == PayoutStatus.queued,
                    # ⚠️ NEVER A BATCH SOMEBODY ALREADY TRIED TO SEND. Belt and
                    # braces: `_owed` does not offer those orders, so this
                    # should match nothing — but the two queries are the only
                    # things standing between a timed-out transfer and a second
                    # payment, and they must not be able to disagree.
                    ~claim_is_binding(),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )

    for payout in batches:
        payout.status = PayoutStatus.cancelled
        for item in payout.items:
            item.live = False
        log.info(
            "cancelled queued payout %s (%d order(s), %d paise): its orders were "
            "settled by hand",
            payout.id, payout.order_count, payout.amount_paise,
        )


async def mark_settled(
    db: AsyncSession, restaurant_id: int, codes: list[str]
) -> dict:
    """Record that these orders were paid to the restaurant by bank transfer.

    ⚠️ **NAMED ORDERS, NEVER "EVERYTHING OWED".** A transfer covers the orders
    somebody actually looked at and totalled; settling by "whatever is
    outstanding right now" would silently absorb an order that was paid between
    the report being read and the button being pressed — money marked paid that
    nobody sent.

    ⚠️ AND IT ONLY EVER STAMPS ORDERS THAT ARE GENUINELY OWED. A code that has
    already been settled, refunded, or never accepted is skipped and reported
    back rather than stamped, so a double-paste cannot pay twice.

    ⚠️ **A QUEUED BATCH HOLDING ONE OF THESE ORDERS IS CANCELLED, NOT WORKED
    AROUND.** The hand transfer and the batch are two claims on the same money
    and only one of them happened. Leaving the batch `queued` would leave a
    proposal to pay for orders that have just been paid for, sitting on the
    Payouts list behind a Release button — the double payment this function
    exists to prevent, one click away.
    """
    if not codes:
        return {"settled": 0, "settled_paise": 0, "skipped": []}

    wanted = set(codes)
    owed = {o.code: o for o in await owed_orders(db, restaurant_id)}

    now = datetime.now(UTC)
    settled, total = [], 0
    for code in wanted:
        order = owed.get(code)
        if order is None:
            continue
        order.split_at = now
        settled.append(code)
        total += int(order.total_paise) - int(order.service_paise or 0)

    if settled:
        await _cancel_queued_claims(
            db, [owed[code].id for code in settled]
        )

    await db.commit()
    skipped = sorted(wanted - set(settled))
    log.info(
        "settled %d order(s) worth %d paise to restaurant %s (skipped %s)",
        len(settled), total, restaurant_id, skipped or "none",
    )
    return {
        "settled": len(settled),
        "settled_paise": total,
        "skipped": skipped,
    }
