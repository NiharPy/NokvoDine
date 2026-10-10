"""Settling a table's whole visit in one payment.

README §205. A dine-in round reaches the kitchen unpaid — see
`app/orders/service.py` — and the money is collected once, at the end, when
staff hit Settle. This module is that act: it freezes the bill, mints one
gateway id for the lot, and queues the two messages a diner gets.

⚠️ **ONE GATEWAY ORDER OVER MANY KITCHEN ORDERS, WHICH IS NEW IN THIS
CODEBASE.** Every other payment here is per-`Order`: `payments.txnid_for` mints
`dk<order_id>-…` and the webhook comes back to that one row. A table's visit is
three rounds and one bill, so the id names the SITTING — `tk<sitting_id>-…` —
and the capture stamps every round behind it.

⚠️ **AND `tk` JOINS FOUR PREFIXES THAT ALREADY SHARE ONE WEBHOOK.**
`billing/service.apply_response` routes on them: `nk` a subscription, `mk` a
campaign, `dk` a diner's order, `xk` a cancellation. The prefix is what stops an
unknown id being unknown for five different reasons at once, and a settlement
being mistaken for any of the others.

⚠️ **THE BILL GOES OUT BEFORE THE LINK, AND IT IS TWO MESSAGES ON PURPOSE.**
What a diner needs to check is not what they need to tap: an itemised bill is
something to read against what arrived at the table, and a payment link is one
button. One message carrying both gets skimmed past the itemisation to the link,
which is the half somebody disputes afterwards.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.money import rupees
from app.models.notification import Notification, NotificationKind
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.table import TableSitting

log = logging.getLogger("nokvo.dine_in.settle")

#: The prefix that tells this apart from the four products already on the
#: webhook. `t` for table.
PREFIX = "tk"


class NothingToSettle(Exception):
    """Asked to bill a table that owes nothing. Not an error — a no-op."""


class AlreadySettled(Exception):
    """A bill is already out for this sitting.

    ⚠️ **RAISED RATHER THAN RE-MINTED, BECAUSE A SECOND ID IS A SECOND BILL.**
    Two live `tk…` ids for one sitting means two payment links in a diner's
    chat, either of which could be paid — and the one that is not paid is
    indistinguishable from an unpaid table. `app/api/terms.py` makes the same
    call about acceptance links: "two live links would mean revoking one revoked
    nothing".
    """

    def __init__(self, txnid: str) -> None:
        self.txnid = txnid
        super().__init__(f"this table has already been billed ({txnid})")


@dataclass(frozen=True)
class Bill:
    """What was billed, and what to do about it."""

    sitting_id: int
    txnid: str
    total_paise: int
    rounds: list[Order]
    #: Every phone at the table. All of them are told, and the first to pay
    #: settles it — §205's decision.
    members: list[str]


def txnid_for(sitting_id: int, on: date | None = None) -> str:
    """Our id for this settlement. `tk<sitting>-<yymm>-<8 hex>`.

    ⚠️ **THE SHAPE IS `payments.txnid_for`'S, DELIBERATELY**, down to the random
    suffix: "the id must be unique at the merchant forever, including across a
    dropped development database, and a gateway's refusal for a duplicate does
    not say that is what happened." A sitting id alone would collide the first
    time a database was restored.
    """
    when = on or datetime.now(UTC).date()
    return f"{PREFIX}{sitting_id}-{when:%y%m}-{secrets.token_hex(4)}"


def is_settlement_txnid(txnid: str | None) -> bool:
    return bool(txnid) and txnid.startswith(PREFIX)


def _bill_body(restaurant: Restaurant, bill: Bill, labels: dict[str, str]) -> str:
    """The itemised bill, as a message.

    ⚠️ **TEMPLATED, NEVER MODEL-GENERATED.** §24 settled that: "a message about
    someone's food and money is a receipt". Rendered when the row is written, so
    the notification log shows exactly what was sent.

    ⚠️ **AND IT NAMES WHO ORDERED WHAT, BECAUSE A SHARED CART ALREADY KNOWS.**
    `added_by_wa_id` attributes every line and `sittings.labels` turns a phone
    into the first word of a profile name. Four people splitting nothing still
    want to see whose biryani is on the bill — it is the only way to check it
    against what arrived at the table.
    """
    lines: list[str] = [f"🧾 *{restaurant.name}* — your table's bill", ""]
    for order in bill.rounds:
        lines.append(f"*Round {order.code}*")
        for item in order.items:
            # ⚠️ `ordered_by_name` IS PREFERRED OVER THE LABEL LOOKUP, because
            # `place_order` already froze it onto the line. A name read from the
            # sitting now would change if somebody updated their WhatsApp
            # profile between the round and the bill — and a receipt should say
            # who ordered it at the time.
            who = item.ordered_by_name or labels.get(item.ordered_by_wa_id or "", "")
            suffix = f" · {who}" if who else ""
            lines.append(
                f"  {item.qty} × {item.name}{suffix} — "
                f"{rupees(item.line_total_paise)}"
            )
        lines.append("")
    lines.append(f"*Total {rupees(bill.total_paise)}*")
    # ⚠️ NO FEE LINE, AND §190 IS WHY. The ₹5 is the restaurant's cost on a
    # dine-in sitting — "a diner eating in is never charged a platform fee and
    # never shown one" — and it is already inside the round totals above.
    lines.append("")
    lines.append("A payment link follows. Anyone at the table can pay it once.")
    return "\n".join(lines)


def _link_body(restaurant: Restaurant, bill: Bill, link: str) -> str:
    """The one-button message that follows the bill."""
    return (
        f"💳 *{rupees(bill.total_paise)}* for your table at {restaurant.name}.\n\n"
        f"{link}\n\n"
        "Whoever pays first settles the whole table — you do not each need to."
    )


def notifications(
    restaurant: Restaurant, bill: Bill, labels: dict[str, str], link: str
) -> list[Notification]:
    """The bill and then the link, for every phone at the table.

    ⚠️ **EVERY MEMBER, AND THE FIRST TO PAY SETTLES IT (§205's DECISION).** A
    table is several people and the one who scanned the sticker is not reliably
    the one holding a card. There is no splitting: one `tk…` id, one amount, and
    whoever opens it first.

    ⚠️ **`event_key` CARRIES THE TXNID, NOT JUST THE SITTING.** It is the
    duplicate suppression — "the insert failing IS the duplicate-suppression" —
    and keying on the sitting alone would silently swallow the bill for a second
    settlement of a re-opened table. Keying on the txnid means one bill per
    actual billing.

    ⚠️ **AND `order_code` IS THE LAST ROUND'S, WHICH IS A REAL CODE.** The column
    is not nullable and a settlement has no code of its own; inventing one would
    put a string in `ix_notifications_order` that matches no order. The newest
    round is the honest answer to "which order is this message traceable to".
    """
    traceable = bill.rounds[-1].code
    queued: list[Notification] = []
    for member in bill.members:
        queued.append(
            Notification(
                event_key=f"{bill.txnid}:bill:{member}"[:80],
                diner_wa_id=member,
                restaurant_id=restaurant.id,
                order_code=traceable,
                kind=NotificationKind.table_bill,
                body=_bill_body(restaurant, bill, labels),
            )
        )
        queued.append(
            Notification(
                event_key=f"{bill.txnid}:link:{member}"[:80],
                diner_wa_id=member,
                restaurant_id=restaurant.id,
                order_code=traceable,
                kind=NotificationKind.table_payment_link,
                body=_link_body(restaurant, bill, link),
            )
        )
    return queued


def settled_notifications(
    restaurant: Restaurant,
    txnid: str,
    members: list[str],
    paid_paise: int,
    order_code: str,
) -> list[Notification]:
    """"Your table's bill is settled", to every phone at the table (§211).

    ⚠️ **TO EVERYONE, INCLUDING THE PHONES THAT DID NOT PAY.** §205 settled that
    any member may pay and the first one does — which leaves the others holding
    a payment link that will now refuse them. Without this they find that out by
    tapping it, which reads as a broken link rather than as a bill somebody else
    has already dealt with.

    ⚠️ **AND IT CANNOT NAME WHO PAID, WHICH IS A CONSEQUENCE OF AN EARLIER
    DELIBERATE CHOICE.** `_open_checkout` sets `customer_id` to the SITTING —
    "a customer id naming the first phone would attribute a table of four to
    whoever happened to scan first" — so nothing in the capture tells us which
    member it was, and the webhook carries a payment id rather than a phone. The
    message therefore says "your table's", which is true, instead of a name it
    would have to guess at. Changing that means changing what is sent to
    Cashfree, not what is written here.

    ⚠️ **`event_key` CARRIES THE TXNID.** "The insert failing IS the
    duplicate-suppression" — and a redelivered capture must not thank a table
    twice. `apply_payment` also returns early on `settled_at`, so this is the
    belt rather than the only guard.
    """
    return [
        Notification(
            event_key=f"{txnid}:settled:{member}"[:80],
            diner_wa_id=member,
            restaurant_id=restaurant.id,
            order_code=order_code,
            kind=NotificationKind.table_bill_settled,
            body=(
                f"✅ Your table's bill is settled — {rupees(paid_paise)}.\n\n"
                f"Thanks for eating at *{restaurant.name}*. "
                "Message me any time to order again."
            ),
        )
        for member in members
    ]


async def settle(
    db: AsyncSession,
    sitting: TableSitting,
    restaurant: Restaurant,
    *,
    by_user_id: int | None = None,
) -> Bill:
    """Freeze this table's bill, open one payment for it, queue the messages.

    ⚠️ **LOCKED, FOR `close()`'S REASON EXACTLY: TWO STAFF WILL TAP IT.** The
    sitting is taken `FOR UPDATE` and an already-billed one raises rather than
    minting a second id — two live `tk…` ids for one table is two payment links
    in a diner's chat, and the unpaid one is indistinguishable from an unpaid
    table.

    ⚠️ **IT DOES NOT CLOSE THE TABLE, AND MUST NOT LEARN TO.** §190's rule is
    that nothing infers a table has emptied — "a group that has paid for their
    mains may still order dessert, so an automatic close on payment would split
    one meal into two bills". Settling is about money; closing is about
    furniture. Staff do both, in that order, and `close()` is what refuses until
    the first is done.

    ⚠️ **AND IT QUEUES RATHER THAN SENDS.** `Notifier` owns the 24-hour customer
    service window and the STOP list, and a console route that sent directly
    would be a second sender with neither — which README §5 names as exactly
    what App Review assesses. The cost is that an undeliverable bill is
    `skipped_window` in the log rather than an error on the staff member's
    screen, which is the right trade: they can read it off the table's card.
    """
    from sqlalchemy.orm import selectinload

    from app.dine_in import sittings
    from app.orders import payments

    locked = await db.scalar(
        select(TableSitting)
        .where(TableSitting.id == sitting.id)
        .with_for_update(of=TableSitting)
    )
    if locked is None:
        raise NothingToSettle("that sitting is gone")
    if locked.settlement_txnid and locked.settled_at is None:
        raise AlreadySettled(locked.settlement_txnid)
    if locked.settled_at is not None:
        raise AlreadySettled(locked.settlement_txnid or "")

    owed, rounds = await sittings.tab(db, locked.id)
    if not rounds:
        raise NothingToSettle("this table owes nothing")

    # Re-read with items, for the itemisation. One query, not one per round.
    rounds = list(
        (
            await db.execute(
                select(Order)
                .where(Order.id.in_([r.id for r in rounds]))
                .options(selectinload(Order.items))
                .order_by(Order.created_at, Order.id)
            )
        )
        .scalars()
        .all()
    )
    members = sorted(await sittings.labels(db, locked.id))
    if not members:
        # No phone scanned this table, so there is nobody to bill. Staff take
        # cash; the tab stays owed and `close()` keeps refusing until somebody
        # resolves it, which is the honest state rather than a silent write-off.
        raise NothingToSettle("no phone is seated at this table")

    txnid = txnid_for(locked.id)
    bill = Bill(
        sitting_id=locked.id,
        txnid=txnid,
        total_paise=owed,
        rounds=rounds,
        members=members,
    )

    # ⚠️ **THE ID IS WRITTEN BEFORE THE GATEWAY IS ASKED.** `payments.checkout`
    # does the same with `order.payment_txnid`: a session minted against an id
    # we have not stored is a capture we cannot match, and the money would
    # arrive for a table nobody could mark paid.
    locked.settlement_txnid = txnid
    locked.settled_paise = owed
    await db.commit()

    link = await _open_checkout(db, locked, restaurant, bill)
    labels = await sittings.labels(db, locked.id)
    for note in notifications(restaurant, bill, labels, link):
        db.add(note)
    await db.commit()
    log.info(
        "sitting %s billed %s across %s round(s) as %s by user %s",
        locked.id, owed, len(rounds), txnid, by_user_id,
    )
    return bill


async def _open_checkout(
    db: AsyncSession, sitting: TableSitting, restaurant: Restaurant, bill: Bill
) -> str:
    """Mint one gateway order for the whole table. Returns the link to tap.

    ⚠️ **OUR PAGE, NOT CASHFREE'S PAYMENT LINK**, for the reason
    `payments.pay_link` sets out at length: a Payment Link mints its own order
    when it is paid, carrying an id the webhook does not route on. `/api/pay/`
    holds the `tk…` id end to end.

    ⚠️ **NO EXPIRY, UNLIKE AN ORDER'S CHECKOUT.** `PAYMENT_WINDOW_MINUTES` exists
    because an unpaid delivery holds reserved portions the next diner wants —
    sixty minutes and the stock comes back. A table's food has been eaten; there
    is nothing to release and nothing to reclaim, so a bill that expired would
    just be a bill somebody has to re-issue.
    """
    from app.billing import cashfree
    from app.orders import payments

    payer = bill.members[0]
    await cashfree.create_order(
        order_id=bill.txnid,
        amount_paise=int(bill.total_paise),
        # ⚠️ KEYED ON THE SITTING, NOT ON ONE DINER. Any member may pay, so a
        # customer id naming the first phone would attribute a table of four to
        # whoever happened to scan first.
        customer_id=f"table-{sitting.id}",
        customer_phone=payer,
        note=f"{restaurant.name} — table bill",
    )
    return payments.pay_link(bill.txnid)


async def apply_payment(db: AsyncSession, txnid: str, fields) -> None:
    """A verified Cashfree verdict for a table's bill.

    ⚠️ **ONE CAPTURE, EVERY ROUND, ONE TRANSACTION.** The money covers the whole
    visit, so a partial application — some rounds stamped, some not — is a table
    that still owes according to `tab()` and has paid according to the bank. The
    stamp and the sitting's `settled_at` go in together or not at all.

    ⚠️ **AND A SECOND SUCCESS IS NOT A SECOND SETTLEMENT.** Cashfree redelivers,
    and the diner's browser return can arrive alongside the webhook —
    `payments.apply_payment` says the same about an order. A sitting already
    carrying `settled_at` is left exactly as it is.

    ⚠️ **A FAILED VERDICT WRITES NOTHING AT ALL, NOT EVEN A CLEARED TXNID.** The
    bill is still out and still payable: the diner can tap the same link again,
    which is the whole reason the id is stored rather than rotated per attempt.
    """
    from app.billing.service import verdict

    sitting = await db.scalar(
        select(TableSitting)
        .where(TableSitting.settlement_txnid == txnid)
        .with_for_update(of=TableSitting)
        .execution_options(populate_existing=True)
    )
    if sitting is None:
        # Normal when a test key and a live key point at one endpoint — the
        # reading `payments.apply_payment` takes of the same situation.
        log.info("settle: ignoring a verdict for unknown txnid %s", txnid)
        return

    # `verdict` takes the gateway's own word and normalises it — an
    # unrecognised one reads as `pending`, which leaves the bill standing rather
    # than recording an outcome nobody checked.
    outcome = verdict(fields.get("status"))
    if outcome != "success":
        # ⚠️ NOT A WRITE-OFF AND NOT A RE-BILL. `payments.apply_payment` says the
        # same of an order: "a diner whose UPI app timed out has not changed
        # their mind". The same link still works, which is why the txnid is
        # stored once rather than rotated per attempt.
        log.info(
            "settle: sitting %s not settled — payment %s; the bill stands",
            sitting.id, outcome,
        )
        return

    if sitting.settled_at is not None:
        log.info("settle: sitting %s was already settled; ignoring", sitting.id)
        return

    paid_at = datetime.now(UTC)
    paid_paise, rounds = await _owed_for_update(db, sitting.id)
    for order in rounds:
        order.paid_at = paid_at
    sitting.settled_at = paid_at

    # ⚠️ **THE THANK-YOU IS WRITTEN IN THE SAME TRANSACTION AS THE STAMP
    # (§211).** A table that has paid and been told nothing is one whose other
    # members still hold a live-looking payment link; enqueueing after a
    # separate commit would make that gap a crash away rather than impossible.
    # `Notifier` sends it, so the 24-hour window and the STOP list are honoured
    # — a settled bill is text, so unlike the Redo it can go through the queue.
    from app.dine_in import sittings as sittings_mod
    from app.models.restaurant import Restaurant as _Restaurant

    restaurant = await db.get(_Restaurant, sitting.restaurant_id)
    members = sorted(await sittings_mod.labels(db, sitting.id))
    if restaurant is not None and members and rounds:
        for note in settled_notifications(
            restaurant,
            txnid,
            members,
            # ⚠️ WHAT WAS BILLED, NOT WHAT THE ROUNDS NOW SUM TO. They are the
            # same number in the ordinary case and `settled_paise` is the one
            # that was ASKED for — a round voided between the bill and the
            # capture must not change the figure in somebody's receipt.
            int(sitting.settled_paise or paid_paise),
            rounds[-1].code,
        ):
            db.add(note)
    elif not rounds:
        # Settled with nothing owed: a capture arriving after every round was
        # already paid or cancelled. Recorded rather than thanked for a meal
        # the rounds no longer describe.
        log.warning(
            "sitting %s settled but no owed rounds remained; no receipt sent",
            sitting.id,
        )

    await db.commit()
    log.info(
        "sitting %s settled: %s rounds, %s, %s told",
        sitting.id, len(rounds), sitting.settled_paise, len(members),
    )


async def _owed_for_update(db: AsyncSession, sitting_id: int):
    """The sitting's owed rounds, locked, so a concurrent cancel cannot race."""
    from app.dine_in import sittings

    rounds = list(
        (
            await db.execute(
                select(Order)
                .where(
                    Order.table_sitting_id == sitting_id,
                    Order.status.in_(sittings.OWED),
                    Order.paid_at.is_(None),
                )
                .with_for_update(of=Order)
            )
        )
        .scalars()
        .all()
    )
    return sum(int(r.total_paise) for r in rounds), rounds
