"""A diner's money: taking it, splitting it, and giving it back.

    place_order -> pending_payment -> checkout() -> [Cashfree] -> webhook
                                                                    |
                                          apply_payment -> status = new
                                                                    |
                                            kitchen accepts -> split_on_accept
                                            kitchen rejects -> refund_for

⚠️ **NOTHING HERE IS THE AUTHORITY ON AN AMOUNT.** Every number comes from the
order row, which `CartService.calculate_totals` wrote and which is a snapshot of
what the diner was shown on WhatsApp. This module never adds, never re-prices,
and never accepts an amount as an argument — the one thing that could make the
charge disagree with the bill.

⚠️ **AND THE SPLIT WAITS FOR THE KITCHEN.** Cashfree: *"If the refund is
initiated before the vendor split is shared, Cashfree Payments directly refunds
the money to the customer payment instrument."* Splitting at capture would mean
that rejecting an order requires clawing money back out of a restaurant's
settlement — a reconciliation nobody would run. Splitting on ACCEPTANCE makes a
rejection a plain full refund, which is the whole reason the sequence is this
way round and not the obvious way round.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import cashfree
from app.core.config import settings
from app.core.db import as_utc
from app.models.order import CancelledBy, Order, OrderStatus
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.orders.payments")


def enabled(restaurant: Restaurant) -> bool:
    """Does this kitchen take a diner's money before cooking?

    ⚠️ **OFF BY DEFAULT, AND THREE THINGS MUST AGREE.** Turning this on changes
    what `place_order` produces: an order nobody can see until it is paid for.
    A restaurant with no settlement account would therefore stop receiving
    orders entirely — every one of them would sit in `pending_payment` forever,
    invisible to the kitchen and uncollectable, and the first symptom would be
    a quiet day.

    So: the deployment switch, the pilot list, AND a vendor id on the row. The
    same shape `voice_ordering_enabled` and `ordering_batch_enabled` use, for
    the same reason — a feature that changes the ordering path ships to a named
    list of restaurants, not to everyone at once.

    ⚠️ THE VENDOR ID IS CHECKED HERE, ITS STATUS IS NOT. Readiness is a network
    question and this is called on the hot path; `checkout` asks Cashfree for
    the live status at the moment money is about to move, which is the moment
    that matters.
    """
    if not settings.diner_payments_enabled:
        return False
    # ⚠️ ONLY WHEN CASHFREE IS DOING THE SPLITTING. While it is not, a kitchen
    # without a settlement account is still perfectly able to take orders and
    # be paid — by bank transfer, against the ledger.
    if settings.diner_payments_split_enabled and not restaurant.cashfree_vendor_id:
        return False
    # ⚠️ **§227: NO COHORT, AND `diner_payments_enabled` IS NOW THE WHOLE
    # ANSWER — WHICH IS WHY IT WAS SET FALSE IN THE SAME CHANGE.** Payments
    # were off for the live tenant only because a stale cohort list excluded
    # it; removing the list without flipping the switch would have turned
    # them ON, which is the opposite of what was intended. The guards above
    # are the real ones: a deployment switch, and a settlement account where
    # Cashfree is doing the splitting.
    return True


def txnid_for(order_id: int, on: date | None = None) -> str:
    """Our id for this payment. `dk<id>-<yymm>-<8 hex>`.

    ⚠️ **THE `dk` PREFIX IS LOAD-BEARING**, exactly as `nk` and `mk` are.
    `billing/service.apply_response` routes an incoming Cashfree webhook by it:
    `nk…` is a subscription, `mk…` a marketing campaign, `dk…` a diner's order.
    Three products share one webhook endpoint, and the prefix is what stops an
    unknown id being unknown for three different reasons at once.

    ⚠️ AND THE RANDOM SUFFIX IS NOT DECORATION, for the reason both siblings
    give: the id must be unique at the merchant forever, including across a
    dropped development database, and a gateway's refusal for a duplicate does
    not say that is what happened.
    """
    when = on or datetime.now(UTC).date()
    return f"dk{order_id}-{when:%y%m}-{secrets.token_hex(4)}"


def is_order_txnid(txnid: str | None) -> bool:
    return bool(txnid) and txnid.startswith("dk")


def refund_id_for(order: Order) -> str:
    """Our id for the refund. Derived, never random.

    ⚠️ **THIS IS THE ONLY THING STOPPING A DOUBLE REFUND.** Cashfree treats
    `refund_id` as the idempotency key, and there are three independent callers
    on the rejection path — the console, the SLA sweeper and a diner
    cancellation — any of which can fire twice on a redelivery or a double tap.
    A random id would make each of those a second payment out.
    """
    return f"rf{order.code}"


#: When v3 of the customer terms takes effect, and with it the retained fee.
#:
#: ⚠️ **§15 IS A PROMISE AND THIS IS HOW IT IS KEPT.** "The version in force when
#: you placed an order is the version that governs it" — and under v2 the ₹7.50
#: came back on every pre-delivery cancellation. An order placed under v2 and
#: cancelled next week is still a v2 order, so the date is compared against
#: `created_at` (when the diner agreed) and never against "now" (when they
#: happened to cancel).
#:
#: IST, because the effective date in the document is a date a person in
#: Hyderabad reads, and midnight UTC would retain the fee for five and a half
#: hours on the 27th — on orders the published terms still cover.
SERVICE_FEE_RETAINED_FROM = datetime(
    2026, 9, 28, tzinfo=timezone(timedelta(hours=5, minutes=30))
)


def refundable_paise(order: Order) -> int:
    """How much of a cancelled order goes back, in paise.

    ⚠️ **ONE HOME FOR THIS RULE, AND `refund_for` ALREADY SAYS WHY.** Three
    independent callers cancel an order — the console, the SLA sweeper and a
    diner — and a refund rule written at a call site is a rule the other two
    do not follow. The same argument that made `refund_for` serve every path
    applies to the amount it asks for.

    THE RULE: the platform fee is retained ONLY when the DINER changed their
    mind. It is a charge for work already done — the order was taken, priced
    and put in front of a kitchen — and retaining it is what stops a free
    place-and-cancel loop.

    ⚠️ **AND IT IS NOT RETAINED WHEN NOKVO OR THE RESTAURANT FAILED.** A diner
    whose order was refused, or whose order nobody looked at until the sweeper
    killed it, did nothing wrong, and billing them for our supply-side failure
    is a chargeback with a customer-service call attached. `CancelledBy` exists
    precisely because "the three cases need very different responses"; this is
    one of those responses.

    ⚠️ **THE ORDER'S OWN FEE, NEVER A CONSTANT.** A constant is what a cart
    costs TODAY, and since §187 there are two of them — ₹7.50 on a delivery, ₹5
    on a collection. What this diner was charged is on the row, and an order
    placed when the fee was different, or placed in the other mode, must retain
    what it actually paid. This arithmetic needed no change for §187 for exactly
    that reason.

    Floored at zero, because a total that is somehow below the fee must not
    turn a refund into a charge.
    """
    if order.cancelled_by is not CancelledBy.diner:
        return int(order.total_paise or 0)
    return refundable_if_diner_cancels(order)


def refundable_if_diner_cancels(order: Order) -> int:
    """What would come back if THIS diner cancelled, in paise.

    ⚠️ **SPLIT OUT SO THE PROMISE CAN READ THE SAME FUNCTION AS THE PAYOUT.**
    `notify.payment_received` tells the diner what they get back *before* they
    press anything, and until §188 it could only name the fee it would keep —
    the amount coming back it had no way to state without doing the subtraction
    itself. A second subtraction is the one thing this module exists to prevent:
    the day either copy changes, the product promises a figure the refund does
    not pay.

    ⚠️ **IT ASKS A HYPOTHETICAL, WHICH IS WHY `cancelled_by` IS NOT CONSULTED
    HERE.** `refundable_paise` above answers "this order WAS cancelled, by
    whom"; this answers "if the diner cancelled now". On an order already
    cancelled by the restaurant the two differ on purpose, and only the caller
    knows which question it is asking.

    ⚠️ **NOTHING TO RETAIN WHEN THE RESTAURANT PAID THE FEE.** `service_paise`
    is NOKVO's revenue on every order, including one whose diner was never
    billed for it — so subtracting it here would dock the fee from a refund of
    money this diner did pay, for a charge they did not. The v3 terms say the
    diner forfeits "the ₹7.50 service charge" — THE CONTRACT'S WORDING, which
    is deliberately left as it stands here even though the product now calls
    this a platform fee (§186): a comment that paraphrases a clause into the
    UI's vocabulary is one a reader cannot find in the document. A charge they
    never paid cannot be forfeited, so the honest reading of the same clause is
    a full refund.

    `diner_fee_paise` rather than a second branch, so this and the confirmation
    message in `app/orders/notify.py` cannot disagree about what this person was
    charged.
    """
    total = int(order.total_paise or 0)
    if not governed_by_v3(order):
        # A v2 order. Section 15 says v2 governs it, and v2 refunded the charge.
        return total
    return max(0, total - order.diner_fee_paise)


def governed_by_v3(order: Order) -> bool:
    """Whether the v3 terms — and so the retained fee — apply to this order.

    ⚠️ **SHARED WITH THE COPY, ON PURPOSE.** The confirmation message tells the
    diner the fee is not refunded if they cancel. For an order placed under v2
    that sentence is false, and a product that tells somebody their money is
    gone when the published terms say otherwise is worse than one that simply
    keeps it. One predicate means the sentence and the arithmetic cannot
    disagree about which contract this order was placed under.
    """
    placed = as_utc(order.created_at) if order.created_at else None
    return placed is None or placed >= SERVICE_FEE_RETAINED_FROM


def vendor_id_for(restaurant_id: int) -> str:
    """This restaurant's Easy Split identity. Stable for the life of the row."""
    return f"rest{restaurant_id}"


#: What Cashfree accepts in a vendor name besides letters and digits. Their
#: refusal names the set explicitly, so it is copied rather than guessed at.
_VENDOR_NAME_OK = set(" ./-&")


def _vendor_name(raw: str) -> str:
    """A restaurant's name, in the characters Cashfree will take.

    Falls back to a generic label rather than an empty string: a name of pure
    punctuation leaves nothing, and an empty name is refused outright.
    """
    kept = "".join(c for c in (raw or "") if c.isalnum() or c in _VENDOR_NAME_OK)
    return " ".join(kept.split())[:100] or "NOKVO Dine restaurant"


def restaurant_share_paise(order: Order) -> int:
    """What the kitchen is owed: everything except NOKVO's fee.

    ⚠️ SUBTRACTION, NOT ADDITION, AND THAT IS DELIBERATE. `total - service` is
    arithmetic that cannot disagree with the total the diner actually paid.
    Re-adding `subtotal + tax + delivery` would be a second expression of the
    same number, and the day rounding or a discount makes them differ, the
    restaurant is paid an amount nobody was charged.
    """
    return int(order.total_paise) - int(order.service_paise or 0)


async def ensure_vendor(db: AsyncSession, restaurant: Restaurant) -> str | None:
    """Register this restaurant at Cashfree, if it has what that needs.

    Returns the vendor id, or None when there is nothing to register yet.

    Existing registrations are left alone. First registration uses a stable
    idempotency key; a lost response is recovered by matching the remote bank.

    ⚠️ AND IT RETURNS RATHER THAN RAISES ON MISSING DETAILS. Bank details are
    collected in the same form as everything else and a rep may save a
    half-finished restaurant; the absence of an account is a state, not an
    error. What must NOT happen quietly is a restaurant going live unable to be
    paid — checkout refuses a missing or unverified settlement destination.
    """
    if restaurant.cashfree_vendor_id:
        return restaurant.cashfree_vendor_id
    if not (
        restaurant.bank_account_number
        and restaurant.bank_ifsc
        and restaurant.bank_account_holder
    ):
        return None

    # ⚠️ **CASHFREE REFUSES A NAME WITH ANYTHING BUT `. / - &`, AND REAL
    # RESTAURANTS ARE FULL OF APOSTROPHES.** "Domino's", "Kumar's (Jubilee
    # Hills)" — both rejected outright, with a message naming the field that
    # until 2026-09-15 reached the operator as "try again in a moment", forever.
    #
    # Stripped rather than refused: this name is a label in Cashfree's own
    # dashboard, not something a diner sees and not something money is matched
    # on, so losing an apostrophe costs nothing. Refusing onboarding over
    # punctuation would cost a restaurant.
    name = _vendor_name(restaurant.legal_name or restaurant.name)

    # ⚠️ AND A MISSING PHONE IS CAUGHT HERE RATHER THAN BY THE GATEWAY. `[-10:]`
    # of an empty string is an empty string, which Cashfree rejects as
    # `phone_missing` — a network round trip to learn something the row already
    # knew, reported as an outage.
    digits = "".join(
        c for c in (restaurant.owner_phone or restaurant.whatsapp_phone or "")
        if c.isdigit()
    )[-10:]
    if len(digits) != 10:
        raise cashfree.CashfreeError(
            "This restaurant has no usable phone number, and Cashfree needs one "
            "to register a settlement account. Set the owner's phone first.",
            status_code=400,
        )

    vendor_id = vendor_id_for(restaurant.id)
    try:
        await cashfree.create_vendor(
            vendor_id=vendor_id,
            name=name,
            email=restaurant.support_email or "support@nokvo.org",
            phone=digits,
            account_number=restaurant.bank_account_number,
            ifsc=restaurant.bank_ifsc,
            account_holder=restaurant.bank_account_holder,
            pan=restaurant.business_pan,
            gstin=restaurant.gstin,
        )
    except cashfree.NotConfigured:
        raise
    except cashfree.CashfreeError as original:
        # A timeout can follow a successful creation. Recover only the same
        # settlement destination; a duplicate id is not proof of ownership.
        try:
            existing = await cashfree.get_vendor(vendor_id)
        except cashfree.CashfreeError:
            raise original
        bank = existing.get("bank") or {}
        if (
            not isinstance(bank, dict)
            or existing.get("vendor_id") != vendor_id
            or str(bank.get("account_number")) != restaurant.bank_account_number
            or bank.get("ifsc") != restaurant.bank_ifsc
            or bank.get("account_holder") != restaurant.bank_account_holder
        ):
            raise cashfree.CashfreeError(
                "The existing settlement account could not be matched. "
                "Contact support before taking payments."
            ) from original
    restaurant.cashfree_vendor_id = vendor_id
    await db.commit()
    log.info("registered restaurant %s as Cashfree vendor %s", restaurant.id, vendor_id)
    return vendor_id


async def checkout(db: AsyncSession, order: Order, restaurant: Restaurant) -> dict:
    """Mint a gateway order for one placed-but-unpaid order.

    Returns Cashfree's payment session, for the diner's browser.

    ⚠️ **REFUSES IF THE RESTAURANT CANNOT BE PAID.** A vendor that is missing,
    or still `IN_BANK_VALIDATION`, means there is nowhere to send the kitchen's
    share — and collecting a diner's money first and discovering that at
    settlement is the expensive order of those two events. Fails closed.
    """
    if order.status is not OrderStatus.pending_payment:
        raise cashfree.CashfreeError(
            f"order {order.code} is {order.status.value}, not awaiting payment"
        )
    from app.orders.sla import PAYMENT_WINDOW_MINUTES

    expires = as_utc(order.created_at) + timedelta(minutes=PAYMENT_WINDOW_MINUTES)
    if datetime.now(UTC) >= expires:
        raise cashfree.CashfreeError("The payment window has closed. Start a fresh order.")
    # ⚠️ **A VENDOR IS ONLY NEEDED IF CASHFREE IS GOING TO PAY THEM.** With
    # `DINER_PAYMENTS_SPLIT_ENABLED` false there is no share to route, so
    # demanding a settlement account would refuse every order for a state the
    # order does not depend on. What replaces the guard is the ledger: the
    # money is owed, recorded, and reported until somebody transfers it.
    if settings.diner_payments_split_enabled:
        if not restaurant.cashfree_vendor_id:
            raise cashfree.CashfreeError(
                "this restaurant has no settlement account configured"
            )
        if not await cashfree.vendor_ready(restaurant.cashfree_vendor_id):
            raise cashfree.CashfreeError(
                "this restaurant's bank account is still being verified"
            )

    if not order.payment_txnid:
        order.payment_txnid = txnid_for(order.id)
        await db.commit()

    body = await cashfree.create_order(
        order_id=order.payment_txnid,
        amount_paise=int(order.total_paise),
        customer_id=f"diner-{order.diner_wa_id}",
        customer_phone=order.diner_wa_id,
        customer_name=order.diner_name or None,
        note=f"NOKVO Dine order {order.code}",
        expires_at=expires.isoformat(),
    )
    session = str(body.get("payment_session_id") or "")
    if not session:
        raise cashfree.CashfreeError(
            "Cashfree returned no payment session; nothing has been charged"
        )
    return {
        "order_code": order.code,
        "txnid": order.payment_txnid,
        "session_id": session,
        "amount_paise": int(order.total_paise),
        "mode": settings.cashfree_mode,
        "link": pay_link(order.payment_txnid),
    }


def pay_link(txnid: str) -> str:
    """Where a diner taps to pay, from inside WhatsApp.

    ⚠️ **OURS, NOT CASHFREE'S, AND THAT IS NOT AN ARBITRARY CHOICE.**
    `POST /orders` returns a `payment_session_id` and no URL — the session is
    meant for a browser SDK. Cashfree's Payment Links API *does* return a
    shareable `link_url`, and it was measured working; it was rejected because
    a link mints its OWN order when it is paid, and the id that order carries
    is not the `dk…` id the webhook routes on. Using it would have meant
    guessing at a routing key that could only be confirmed by taking a real
    payment.

    This page holds the `dk…` id end to end — the same id `create_order` was
    given, the same one the webhook echoes back, and the same routing that is
    already proven in production.
    """
    base = (settings.public_base_url or "").rstrip("/")
    return f"{base}/api/pay/{txnid}"


async def apply_payment(db: AsyncSession, txnid: str, fields) -> Order | None:
    """A verified Cashfree verdict for a diner's order.

    ⚠️ **THE TRANSITION TO `new` IS WHAT SENDS THE ORDER TO THE KITCHEN.** Until
    it happens no console has seen this order, which is the entire point of
    `pending_payment` — a kitchen must never be handed food nobody paid for.

    ⚠️ AND A SECOND SUCCESS IS NOT A SECOND ORDER. Cashfree redelivers, and the
    browser return can arrive alongside the webhook. Cancelled orders record
    late payment and refund it; other completed transitions are left alone.
    `uq_order_gateway_payment` is the backstop for a conflicting payment id.
    """
    from app.billing.service import verdict
    from app.orders.service import OrderService

    order = await db.scalar(
        select(Order).where(Order.payment_txnid == txnid)
        .execution_options(populate_existing=True)
    )
    if order is None:
        log.info("payments: ignoring a verdict for unknown txnid %s", txnid)
        return None

    outcome = verdict(fields.get("status"))
    if outcome != "success":
        # ⚠️ NOT A CANCELLATION. A failed attempt leaves the order where it is
        # so the diner can simply try again; only an expiry sweep ends it. A
        # diner whose UPI app timed out has not changed their mind.
        log.info("payments: order %s payment %s", order.code, outcome)
        return order

    # Share the conditional-write boundary with expiry. Keep this claim and
    # the transition/event in one transaction: a process crash cannot leave
    # a paid pending row invisible to both the kitchen and the sweeper.
    claimed = await db.execute(
        update(Order).where(
            Order.id == order.id,
            Order.paid_at.is_(None),
            Order.status.in_((OrderStatus.pending_payment, OrderStatus.cancelled)),
        ).values(
            gateway_payment_id=str(fields.get("payment_id") or "") or None,
            paid_at=datetime.now(UTC),
        ).execution_options(synchronize_session=False)
    )
    await db.refresh(order)
    if order.status is OrderStatus.cancelled:
        await db.commit()
        await refund_for(db, order, reason="payment received for a cancelled order")
        return order
    if not claimed.rowcount:
        return order
    await OrderService(db).set_status(order.restaurant_id, order.code, OrderStatus.new)
    log.info("payments: order %s is paid and with the kitchen", order.code)
    return order


async def split_on_accept(db: AsyncSession, order: Order) -> None:
    """Send the kitchen its share. Called when the restaurant accepts.

    ⚠️ **A FAILURE HERE MUST NOT UN-ACCEPT THE ORDER.** The food is being
    cooked; the money is a separate problem and a recoverable one — the share
    is still sitting in NOKVO's Cashfree balance and can be split later. Same
    rule `_issue_invoice` follows on completion.
    """
    if not settings.diner_payments_split_enabled:
        # ⚠️ NOT AN ERROR, AND `split_at` STAYS NULL ON PURPOSE. That NULL is
        # what puts this order on the settlement report — it is the record that
        # the restaurant is owed. Stamping it here would mark the debt paid.
        return
    if order.split_at or not order.paid_at or not order.payment_txnid:
        return
    restaurant = await db.get(Restaurant, order.restaurant_id)
    if restaurant is None or not restaurant.cashfree_vendor_id:
        log.error("order %s accepted with no vendor to settle to", order.code)
        return
    try:
        await cashfree.split_order(
            order.payment_txnid,
            vendor_id=restaurant.cashfree_vendor_id,
            vendor_paise=restaurant_share_paise(order),
        )
    except cashfree.CashfreeError as exc:
        log.error("could not split order %s: %s", order.code, str(exc)[:200])
        return
    order.split_at = datetime.now(UTC)
    await db.commit()


async def refund_for(db: AsyncSession, order: Order, *, reason: str = "") -> None:
    """Give the diner their money back. Called on every cancellation path.

    ⚠️ **EVERY PATH, NOT JUST THE CONSOLE.** An order can end three ways —
    the restaurant rejects it, the SLA sweeper cancels it because nobody looked,
    or the diner cancels it — and a refund wired to one of them is worse than no
    refund at all, because the other two fail silently and nobody is watching.

    ⚠️ AND A FAILED REFUND IS RECORDED, NOT RAISED. Money owed to a person must
    not disappear into a log line, and raising here would roll back the
    cancellation the diner has already been told about.

    ⚠️ **ACCEPTED IS NOT REFUNDED, AND CONFLATING THEM LOSES SOMEBODY'S MONEY
    SILENTLY.** Cashfree refunds are asynchronous: this call commonly returns
    `PENDING`, and the terminal answer arrives later on the refund webhook. An
    earlier version stamped `refunded_at` the moment the request was accepted,
    so a refund that was accepted and then FAILED read as settled forever — the
    diner never got their money and no row said otherwise. Only `SUCCESS` here
    settles it; anything else leaves `refund_id` set and `refunded_at` NULL,
    which reads as "asked for, not yet given back". `apply_refund` closes it.
    """
    if not order.paid_at or order.refunded_at or not order.payment_txnid:
        return
    if order.refund_id and not order.refund_error:
        # Already in flight. Asking again is harmless — `refund_id` is
        # deterministic and Cashfree is idempotent on it — but it is also
        # pointless, and the webhook is what will finish this.
        return

    # ⚠️ FIXED ON THE FIRST ATTEMPT, THEN SPENT. A retry must ask for the same
    # figure: Cashfree is idempotent on `refund_id`, so a second, different
    # amount under the same id is not a correction — it is ignored, and the
    # difference is money a diner never sees. Recomputing here would also read
    # `cancelled_by` as it is now rather than as it was when the refund was
    # decided.
    if order.refund_amount_paise is None:
        order.refund_amount_paise = refundable_paise(order)
    amount = int(order.refund_amount_paise)

    if amount <= 0:
        # Nothing is owed — the whole payment was the retained fee. Settled
        # rather than left open, because an unsettled row is one the reconciler
        # retries forever against a gateway that will refuse a zero refund.
        order.refunded_at = datetime.now(UTC)
        await db.commit()
        log.info("order %s cancelled with nothing refundable", order.code)
        return

    try:
        body = await cashfree.refund(
            order.payment_txnid,
            refund_id_for(order),
            amount,
            note=reason or f"order {order.code} cancelled",
        )
    except cashfree.CashfreeError as exc:
        # Kept verbatim, and kept on the row. The reconciler can retry it; a
        # human can see it. `refund_id` is deterministic, so a retry asks for
        # the same refund rather than a second one.
        order.refund_error = str(exc)[:500]
        await db.commit()
        log.error("refund failed for order %s: %s", order.code, str(exc)[:200])
        return

    status = str(body.get("refund_status") or "").upper()
    order.refund_id = refund_id_for(order)
    order.refund_error = None
    if status in REFUND_SETTLED:
        order.refunded_at = datetime.now(UTC)
    await db.commit()
    log.info("refund requested for order %s: %s", order.code, status or "accepted")


#: Cashfree refund states that mean the money is genuinely on its way back.
#: Everything else — `PENDING`, `ONHOLD`, `PENDING_APPROVAL` — is in flight, and
#: `CANCELLED` / `REJECTED` are failures that must not read as success.
REFUND_SETTLED = frozenset({"SUCCESS"})
REFUND_FAILED = frozenset({"CANCELLED", "REJECTED", "FAILED"})


async def apply_refund(db: AsyncSession, txnid: str, fields) -> None:
    """Cashfree's terminal word on a refund. Never raises.

    ⚠️ **THIS IS WHAT MAKES A REFUND TRUE RATHER THAN REQUESTED.** Without it
    `refunded_at` is set on acceptance and a failed refund is invisible: the
    order says the diner was paid back, the diner's bank disagrees, and nothing
    reconciles the two. The refund webhook must be subscribed for this to fire
    — if it is not, refunds silently stay pending forever, which is at least an
    honest state rather than a false one.
    """
    order = await db.scalar(select(Order).where(Order.payment_txnid == txnid))
    if order is None:
        log.info("payments: refund verdict for unknown txnid %s", txnid)
        return

    status = str(fields.get("status") or "").upper()
    if status in REFUND_SETTLED:
        order.refunded_at = order.refunded_at or datetime.now(UTC)
        order.refund_error = None
        log.info("refund settled for order %s", order.code)
    elif status in REFUND_FAILED:
        # ⚠️ CLEARED, SO THE MONEY IS OWED AGAIN. Leaving `refunded_at` set
        # would mean nobody ever looks at this order again.
        order.refunded_at = None
        order.refund_error = f"refund {status.lower()}: {fields.get('reason') or ''}"[:500]
        log.error("REFUND %s for order %s — the diner has not been paid back",
                  status, order.code)
    else:
        # Still in flight. Nothing to record but the fact it moved.
        log.info("refund for order %s is %s", order.code, status or "pending")
        return
    await db.commit()
