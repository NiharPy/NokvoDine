"""Applying what PayU says to what we hold.

⚠️ A VERIFIED RESPONSE IS THE AUTHORITY ON MONEY, NEVER THE BROWSER AND NEVER
THE CREATE CALL. Everything here is driven by a payload that
`cashfree.verify_webhook`
has already accepted, for the same reason the wallet works this way: a client
saying "payment succeeded" is a client claiming something only Cashfree can attest
to. The checkout return POST and the server-to-server webhook both arrive
carrying the same signed field set, so both converge here and neither is
privileged over the other.

⚠️ AND A FAILED CHARGE DOES NOT SWITCH A KITCHEN OFF. `past_due` is a marker and
a warning, not a shutdown. A charge fails for reasons that have nothing to do
with willingness to pay — a bank outage, a daily limit, a mandate that lapsed
when a card was reissued — and a kitchen discovering mid-dinner that its bot has
stopped answering diners is a far worse outcome than a week of unpaid service.
It is the DINERS who notice first, and they did nothing wrong. §71.6, intact.

What §124 changed is the OTHER direction: nothing opens until a charge has
landed. `app/billing/golive.py` holds that gate and explains why the two rules
are not in tension.

IDEMPOTENCE IS STRUCTURAL, NOT CLEVER

Every money fact is written against a `subscription_charges` row, and that table
carries `uq_charge_txnid`, `uq_charge_payment` and the partial `uq_charge_live`.
So a webhook redelivered a day later, a return POST that overtook its own
webhook, and a reconciler tick racing both of them cannot between them collect
one cycle twice. The application lookup below handles the ordinary redelivery;
the constraints win the race. `app/api/wallet.py:apply_capture` says the same
thing about the wallet ledger.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import cashfree, golive, payu, schedule
from app.core.config import settings
from app.models import (
    ChargeStatus,
    MandateInstrument,
    Restaurant,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)
from app.models.plan import BY_CODE, monthly_within_bounds

log = logging.getLogger("nokvo.billing")

#: PayU's verdicts, as they appear in `status` on a checkout response and in
#: `status` on an `si_transaction` reply. Anything unlisted leaves the row
#: alone rather than guessing — `pending` exists precisely so that "we do not
#: know yet" is a state rather than an assumption.
#: ⚠️ CASHFREE'S WORDS AND PayU'S BOTH, AND THE OVERLAP IS NOT AN ACCIDENT.
#: Cashfree answers SUCCESS / PENDING / FAILED / USER_DROPPED / CANCELLED /
#: ACTIVE / INITIALIZED depending on whether the subject is a payment, an order
#: or a subscription. The PayU spellings are kept because they cost nothing and
#: because a verdict vocabulary that silently stops recognising a word answers
#: `pending` forever — see the warning in `verdict`.
_SUCCESS = ("success", "captured", "paid", "active")
_PENDING = (
    "pending", "in progress", "initiated", "bounced", "initialized", "on_hold",
)
_FAILURE = (
    "failure", "failed", "cancelled", "usercancelled", "error", "user_dropped",
    "expired", "terminated",
)

#: How a gateway names the instrument, mapped onto ours. Arrives as
#: `instrument` on a normalised verdict.
#:
#: ⚠️ PayU'S TWO-LETTER CODES ARE STILL HERE AND THAT IS DELIBERATE. An
#: unrecognised instrument is not an error — it reads as None, which turns off
#: the UPI-only quiet-hours courtesy in `schedule.quiet_hours_apply`. Dropping
#: the old spellings would cost nothing today and would silently change that
#: behaviour for any row written before §131.
_INSTRUMENTS = {
    "CC": MandateInstrument.card,
    "DC": MandateInstrument.card,
    "CARD": MandateInstrument.card,
    "UPI": MandateInstrument.upi,
    "NB": MandateInstrument.netbanking,
    "TPV": MandateInstrument.netbanking,
    "NET_BANKING": MandateInstrument.netbanking,
    "NETBANKING": MandateInstrument.netbanking,
    "ENACH": MandateInstrument.netbanking,
}


def verdict(status: str | None) -> str:
    """`"success"`, `"pending"` or `"failure"` from PayU's own word.

    Lower-cased and whitespace-stripped before comparison, because PayU is not
    consistent about either and a casing difference is not a failed payment.
    An unrecognised word reads as `pending`: the honest answer, and the one that
    leaves the reconciler to ask again rather than recording a verdict nobody
    checked.
    """
    word = (status or "").strip().lower()
    if word in _SUCCESS:
        return "success"
    if word in _FAILURE:
        return "failure"
    if word not in _PENDING:
        log.warning("billing: the gateway said %r, which nothing here recognises", status)
    return "pending"


def instrument_of(fields: Mapping[str, str]) -> MandateInstrument | None:
    raw = (fields.get("instrument") or "").strip().upper()
    return _INSTRUMENTS.get(raw)


async def _apply_campaign(
    db: AsyncSession, txnid: str, fields: Mapping[str, str]
) -> None:
    """A verified PayU response for a marketing campaign.

    ⚠️ ONLY `success` MARKS IT PAID. PayU reports `failure` and `pending` on
    the same endpoint, and a campaign that went out on a pending payment is a
    campaign NOKVO funded. Anything that is not success is recorded on the row
    and left `awaiting_payment`, which is a state the owner can retry from.

    ⚠️ AND IT NEVER RAISES. `payu_webhook` answers 200 for a transaction it
    ignores, because PayU retries anything it is told failed — see that route.
    """
    from app.marketing.campaigns import mark_paid
    from app.models.campaign import Campaign, CampaignStatus

    campaign = await db.scalar(select(Campaign).where(Campaign.txnid == txnid))
    if campaign is None:
        log.info("marketing: ignoring a PayU response for unknown txnid %s", txnid)
        return

    status_word = (fields.get("status") or "").strip().lower()

    # ⚠️ **A SUCCESS FOR A CANCELLED CAMPAIGN IS MONEY WE HAVE TAKEN.** An owner
    # can reach the PayU page, go back, cancel — and then complete the payment
    # anyway. `mark_paid` refuses anything that is not `awaiting_payment`, which
    # is right for idempotency and would have silently swallowed this: NOKVO
    # keeps the money, the restaurant gets nothing, and no row says so.
    #
    # It cannot be un-cancelled — `cancel()` deletes the frozen recipients, so
    # there is no audience left to send to. Credit is the mechanism that already
    # exists for money paid and not spent, and it comes off the next campaign.
    if status_word == "success" and campaign.status is CampaignStatus.cancelled:
        campaign.credited_paise += campaign.amount_paise
        campaign.gateway_payment_id = fields.get("payment_id") or None
        campaign.last_error = (
            "paid after it was cancelled; the amount is credited to your next "
            "campaign"
        )
        await db.commit()
        log.warning(
            "campaign %s was paid AFTER cancellation; %d paise credited",
            campaign.id, campaign.amount_paise,
        )
        return

    if status_word != "success":
        campaign.last_error = (
            f"payment {status_word or 'unknown'}: "
            f"{(fields.get('reason') or '')[:200]}"
        )
        await db.commit()
        log.info("campaign %s payment %s", campaign.id, status_word or "unknown")
        return

    await mark_paid(db, campaign, payment_id=(fields.get("payment_id") or None))


async def apply_response(
    db: AsyncSession, fields: Mapping[str, str]
) -> Subscription | None:
    """Move one subscription according to one VERIFIED PayU response.

    Returns the row it touched, or None when the response names a transaction
    this deployment does not know about — which is normal when a test and a live
    key point at the same endpoint, and is not an error.

    ⚠️ THE CALLER MUST HAVE VERIFIED THE HASH ALREADY. This function trusts its
    input completely, and the two routes that call it both run
    `cashfree.verify_webhook` first. Nothing else may call it.
    """
    txnid = (fields.get("txnid") or "").strip()
    if not txnid:
        log.warning("billing: a verified PayU response carried no txnid")
        return None

    # ⚠️ TWO PRODUCTS SHARE THIS ENDPOINT, AND THE PREFIX IS HOW THEY ARE TOLD
    # APART. `nk…` is a subscription (its consent transaction or a recurring
    # debit); `mk…` is a one-off marketing campaign. Routing by prefix rather
    # than by "query both tables and hope only one matched" means an unknown
    # txnid is unknown for one reason instead of two, and a campaign can never
    # be mistaken for a mandate — which is the direction that would matter,
    # because `_apply_consent` REGISTERS A TWELVE-MONTH STANDING INSTRUCTION.
    from app.marketing.campaigns import is_campaign_txnid
    from app.orders.payments import apply_payment, is_order_txnid

    # ⚠️ THREE PRODUCTS SHARE THIS ENDPOINT NOW, NOT TWO. `dk…` is a diner
    # paying for food, and it is checked FIRST because it is the one that will
    # carry the volume — a restaurant subscribes once and runs a campaign
    # occasionally, while diners order all day.
    #
    # ⚠️ AND IT RETURNS None LIKE THE CAMPAIGN BRANCH DOES. This function's
    # return value is the SUBSCRIPTION the verdict applied to, read by the
    # billing callers; an order payment has no subscription and must not be
    # mistaken for one.
    if is_order_txnid(txnid):
        # ⚠️ A REFUND AND A PAYMENT ARRIVE ON THE SAME ENDPOINT, FOR THE SAME
        # ORDER ID, WITH OVERLAPPING STATUS WORDS. `kind` is set by
        # `_verdict_from` from the payload's SHAPE rather than its wording,
        # because "SUCCESS" means opposite things in the two.
        from app.orders.payments import apply_refund

        if fields.get("kind") == "refund":
            await apply_refund(db, txnid, fields)
        else:
            await apply_payment(db, txnid, fields)
        return None

    if is_campaign_txnid(txnid):
        await _apply_campaign(db, txnid, fields)
        return None

    # ⚠️ FOUR PRODUCTS NOW, AND THIS ONE MUST BE CHECKED BEFORE THE
    # `mandate_txnid` LOOKUP BELOW. `xk…` is a restaurant settling the rest of
    # its term on the way out (README §182). Without this branch the id falls
    # through to the mandate and charge lookups, matches neither, and is logged
    # as "unknown" — so the money would arrive, the owner would see it leave
    # their account, and the cancellation they paid for would never be
    # recorded.
    #
    # ⚠️ AND IT RETURNS None LIKE THE TWO BRANCHES ABOVE. This function's
    # return value is the subscription a CONSENT OR DEBIT verdict applied to,
    # and the billing callers act on it; a cancellation has already done its
    # own work and must not be mistaken for a charge that landed.
    from app.billing.cancellation import apply_payment as apply_cancellation
    from app.billing.cancellation import is_cancellation_txnid

    if is_cancellation_txnid(txnid):
        await apply_cancellation(db, txnid, dict(fields))
        return None

    # ⚠️ **FIVE PRODUCTS NOW. `tk…` IS A TABLE SETTLING ITS WHOLE VISIT
    # (README §205), AND IT IS THE FIRST ID HERE THAT COVERS MORE THAN ONE
    # ORDER.** `dk…` names one order and the capture moves that row; this names
    # a SITTING and the capture stamps every round behind it. Routing it as an
    # order would find no `payment_txnid` match and log it as unknown — so the
    # money would arrive, a table of four would have paid, and every one of
    # their rounds would still read as owed.
    #
    # ⚠️ AND IT RETURNS None LIKE THE THREE BRANCHES ABOVE: a table's bill is
    # not a subscription, and this function's return value is read as one.
    from app.dine_in.settle import apply_payment as apply_settlement
    from app.dine_in.settle import is_settlement_txnid

    if is_settlement_txnid(txnid):
        await apply_settlement(db, txnid, fields)
        return None

    # The consent transaction is recorded on the subscription itself; a
    # recurring debit is recorded on its charge row. One lookup each, in the
    # order that makes the common case one query.
    subscription = await db.scalar(
        select(Subscription).where(Subscription.mandate_txnid == txnid)
    )
    if subscription is not None:
        return await _apply_consent(db, subscription, fields)

    charge = await db.scalar(
        select(SubscriptionCharge).where(SubscriptionCharge.txnid == txnid)
    )
    if charge is None:
        # ⚠️ NOT AN ERROR AND NOT A 4xx. PayU retries anything it is told
        # failed, so answering an error for a txnid we simply do not have would
        # produce a permanent retry loop over somebody else's transaction.
        log.info("billing: ignoring a PayU response for unknown txnid %s", txnid)
        return None

    subscription = await db.get(Subscription, charge.subscription_id)
    if subscription is None:
        log.warning("billing: charge %s has no subscription", charge.id)
        return None
    return await _apply_debit(db, subscription, charge, fields)


async def _apply_consent(
    db: AsyncSession, row: Subscription, fields: Mapping[str, str]
) -> Subscription:
    """The consent transaction: the mandate, and cycle 1's money, together."""
    outcome = verdict(fields.get("status"))
    payment_id = (fields.get("payment_id") or "").strip() or None
    row.last_checked_at = datetime.now(UTC)

    if outcome == "pending":
        # A UPI mandate awaiting approval on the owner's phone. Left in
        # `pending_mandate`; the reconciler chases it with `verify_payment`.
        log.info(
            "billing: consent for restaurant %s is still pending", row.restaurant_id
        )
        await db.commit()
        return row

    if outcome == "failure":
        # ⚠️ NOT `halted`, AND NOT A DEAD END. The owner can try again with
        # another card or another app; `halted` is for a mandate PayU itself has
        # given up on. The restaurant stays shut because it never opened.
        log.warning(
            "billing: consent failed for restaurant %s: %s",
            row.restaurant_id,
            (fields.get("reason") or "no reason given"),
        )
        await db.commit()
        return row

    if row.status in (SubscriptionStatus.cancelled, SubscriptionStatus.halted):
        # ⚠️ A LATE SUCCESS DOES NOT REVIVE AN ENDED SUBSCRIPTION. PayU can
        # deliver a webhook long after the fact, and a stale consent arriving
        # after a cancellation must not put a restaurant back on a plan somebody
        # ended.
        log.warning(
            "billing: ignoring a late consent success for restaurant %s, which "
            "is %s",
            row.restaurant_id,
            row.status.value,
        )
        await db.commit()
        return row

    if row.mandate_id and row.charges_collected >= 1:
        # Already recorded. The ordinary redelivery — answered without writing.
        log.info(
            "billing: consent for restaurant %s was already recorded",
            row.restaurant_id,
        )
        await db.commit()
        return row

    today = datetime.now(UTC).date()
    row.mandate_id = payment_id or row.mandate_id
    row.mandate_instrument = instrument_of(fields) or row.mandate_instrument
    row.mandate_registered_at = datetime.now(UTC)
    row.status = SubscriptionStatus.active
    row.term_started_at = row.term_started_at or datetime.now(UTC)
    row.term_ends_at = datetime.combine(
        schedule.term_end(today, row.term_months), datetime.min.time(), tzinfo=UTC
    )

    await _record_cycle_one(db, row, fields, on=today)

    row.next_debit_on = schedule.next_debit_date(today, row.charges_collected)
    row.past_due_since = None

    restaurant = await db.get(Restaurant, row.restaurant_id)
    if restaurant is not None:
        # ⚠️ IN THIS TRANSACTION. Whichever of payment and acceptance lands
        # second opens the kitchen, and it must not be possible to observe a
        # paid subscription beside a shut restaurant.
        await golive.open_if_ready(db, restaurant, subscription=row)

    await db.commit()
    log.warning(
        "billing: restaurant %s mandate registered on %s, term ends %s",
        row.restaurant_id,
        row.mandate_instrument.value if row.mandate_instrument else "?",
        row.term_ends_at.date() if row.term_ends_at else "?",
    )
    return row


async def _record_cycle_one(
    db: AsyncSession, row: Subscription, fields: Mapping[str, str], *, on: date
) -> None:
    """Cycle 1's charge row, which the consent transaction collected in person.

    ⚠️ IT GETS A LEDGER ROW LIKE EVERY OTHER CYCLE. The money moved, so there
    has to be a row with the gateway's payment id on it — otherwise `charges_collected`
    would be a number with nothing behind it, and `uq_charge_live` would happily
    let the reconciler schedule cycle 1 all over again.
    """
    existing = await db.scalar(
        select(SubscriptionCharge).where(
            SubscriptionCharge.subscription_id == row.id,
            SubscriptionCharge.cycle_index == 1,
        )
    )
    if existing is not None and existing.status is ChargeStatus.captured:
        return

    amount = _amount_paise(fields) or _plan_paise(row)
    charge = existing or SubscriptionCharge(
        subscription_id=row.id,
        cycle_index=1,
        attempt_no=1,
        txnid=row.mandate_txnid or schedule.txnid_for(row.id, on),
        debit_on=on,
        amount_paise=amount,
    )
    charge.period_start = on
    charge.period_end = schedule.add_months(on, 1)
    charge.amount_paise = amount
    charge.status = ChargeStatus.captured
    charge.gateway_payment_id = (fields.get("payment_id") or "").strip() or None
    if existing is None:
        db.add(charge)

    row.charges_collected += 1
    row.last_charge_at = datetime.now(UTC)
    row.last_charge_paise = amount


async def _apply_debit(
    db: AsyncSession,
    row: Subscription,
    charge: SubscriptionCharge,
    fields: Mapping[str, str],
) -> Subscription:
    """A recurring debit's verdict."""
    outcome = verdict(fields.get("status"))
    row.last_checked_at = datetime.now(UTC)
    charge.attempts += 1

    if charge.status is ChargeStatus.captured:
        # ⚠️ THE ORDINARY REDELIVERY, ANSWERED WITHOUT WRITING. Incrementing
        # `charges_collected` here is how a restaurant's term silently shortens
        # by however many times PayU felt like resending.
        log.info("billing: charge %s was already captured", charge.txnid)
        await db.commit()
        return row

    if outcome == "pending":
        charge.status = ChargeStatus.pending
        await db.commit()
        return row

    if outcome == "failure":
        charge.status = ChargeStatus.failed
        charge.last_error = (
            fields.get("reason")
            or "the gateway refused without a reason"
        )[:500]
        # ⚠️ `past_due`, NEVER `halted`, AND NEVER `accepts_orders = False`.
        if row.status is SubscriptionStatus.active:
            row.status = SubscriptionStatus.past_due
        if row.past_due_since is None:
            row.past_due_since = datetime.now(UTC)
        await db.commit()
        log.warning(
            "billing: charge %s failed for restaurant %s: %s",
            charge.txnid,
            row.restaurant_id,
            charge.last_error,
        )
        return row

    charge.status = ChargeStatus.captured
    charge.gateway_payment_id = (fields.get("payment_id") or "").strip() or None
    amount = _amount_paise(fields) or charge.amount_paise

    # ⚠️ THE ONLY PLACE A RECURRING CHARGE IS RECORDED AS COLLECTED.
    row.charges_collected += 1
    row.last_charge_at = datetime.now(UTC)
    row.last_charge_paise = amount
    # A success clears the marker, so `past_due_since` means "currently behind"
    # rather than "was ever behind".
    row.past_due_since = None
    if row.status is SubscriptionStatus.past_due:
        row.status = SubscriptionStatus.active

    anchor = (row.term_started_at or datetime.now(UTC)).date()
    if row.charges_collected >= row.term_months:
        # ⚠️ THE TERM IS DONE, SO THERE IS NO NEXT DEBIT. What happens next —
        # renew, re-sign, lapse — is undecided (§124), and inventing a debit
        # date here would quietly auto-renew a commitment that ended.
        row.next_debit_on = None
        log.warning(
            "billing: restaurant %s has completed its %d-month term",
            row.restaurant_id,
            row.term_months,
        )
    else:
        row.next_debit_on = schedule.next_debit_date(anchor, row.charges_collected)

    await db.commit()
    log.warning(
        "billing: charge %s captured for restaurant %s (%d/%d)",
        charge.txnid,
        row.restaurant_id,
        row.charges_collected,
        row.term_months,
    )
    return row


#: What PayU calls the amount, in the order we trust it.
#:
#: ⚠️ IT HAS A DIFFERENT NAME ON EACH SURFACE, AND THAT COST A BUG. The checkout
#: response and the webhook send `amount`; `verify_payment` sends `amt` and
#: `transaction_amount` and NO `amount` at all. A reader that knew only
#: `amount` therefore returned None for every reconciler settlement, and the
#: caller fell back to the amount we EXPECTED — so a debit PayU had varied would
#: have been recorded at our own figure. Confirmed against PayU's sandbox on
#: 2026-09-13; the real reply is pinned in `tests/billing/test_payu_hash.py`.
#:
#: ⚠️ `net_amount_debit` IS DELIBERATELY NOT ON THIS LIST. It is what actually
#: moved after discounts, which sounds better and is wrong here: it reads
#: `"0.00"` on a FAILED transaction, so trusting it first would record a
#: successful-looking ₹0 charge the moment the two ever disagreed.
_AMOUNT_FIELDS = ("amount", "amt", "transaction_amount", "payment_amount")


def _amount_paise(fields: Mapping[str, str]) -> int | None:
    """PayU's rupee-decimal amount, back to integer paise, or None.

    ⚠️ VIA `Decimal`, NEVER `float(x) * 100`. The float path loses a paisa on
    values that were exact as text: `int(float("0.29") * 100)` is 28, and so are
    `"0.57"`, `"1.13"` and a long tail of others. It is right for ₹7,500.00, so
    a casual check passes and the error only appears on the amounts nobody
    tested. README §5's rule, at the one boundary where money arrives as text.
    """
    from decimal import Decimal, InvalidOperation

    for key in _AMOUNT_FIELDS:
        raw = (fields.get(key) or "").strip()
        if not raw:
            continue
        try:
            return int(Decimal(raw) * 100)
        except (InvalidOperation, ValueError):
            log.warning("billing: the gateway sent an unreadable %s %r", key, raw)
            return None
    return None


def _plan_paise(row: Subscription) -> int:
    """This subscription's monthly price, for a response that did not quote one.

    ⚠️ **THE ROW, NOT THE PLAN.** It read `plan.monthly_paise` — the catalogue's
    list price — which was the same number for everybody until a rep could agree
    one. A restaurant on ₹2,500 whose gateway response omitted the amount would
    otherwise have been recorded as having paid ₹7,500.
    """
    return row.monthly_paise


#: Statuses a FIRST mandate may still be registered from.
#:
#: ⚠️ **`trialing` IS IN HERE SINCE §215, AND WITHOUT IT A TRIAL COULD ONLY
#: CONVERT AFTER IT HAD ALREADY LAPSED.** The check used to be
#: `is not pending_mandate`, which refused a restaurant in the middle of its
#: trial — so a rep who agreed a plan on day three had to wait for the window to
#: close and the kitchen to shut before they could take the payment.
#: `SubscriptionOut.trial_days_left` exists precisely so they chase it BEFORE
#: then: "a rep chasing a conversion needs three days left".
#:
#: ⚠️ AND IT IS SAFE FOR THE REASON THE ORIGINAL CHECK WAS WRITTEN. What that
#: check protects against is re-registering over a LIVE mandate — "a second
#: month's payment and two mandates, where cancelling one would cancel
#: nothing". A trialling subscription has no mandate at all: `start_trial`
#: refuses a row with any charge collected, and nothing registers one while a
#: trial runs. Registering here is the first one, which is the whole intent.
#:
#: ⚠️ DO NOT ADD `active`, `past_due` OR `cancelled`. Each of those has a
#: mandate behind it, and that is exactly the case the refusal is for.
_MANDATE_READY = frozenset(
    {SubscriptionStatus.pending_mandate, SubscriptionStatus.trialing}
)


def price_is_agreed(row) -> bool:
    """Whether this subscription's monthly price is one a rep actually agreed.

    ⚠️ **0 MEANS "NEVER AGREED", AND IT IS THE TRIAL'S PLACEHOLDER (§215).** A
    trial is sold with no plan and no price; `monthly_paise` is not nullable, so
    `api/admin.py` seeds it with 0 — a figure `monthly_within_bounds` refuses,
    which is exactly what makes it unmistakable for a deal.

    The check belongs here because this module is where the number stops being
    editable: `consent_form` freezes it onto a mandate as `plan_amount`,
    `plan_max_amount` and `authorization_amount`, which the bank honours for the
    whole term. A placeholder that reached that call would debit a real account
    forever on a price nobody said out loud.
    """
    return monthly_within_bounds(row.monthly_paise)


async def consent_form(
    db: AsyncSession,
    row: Subscription,
    restaurant: Restaurant,
    *,
    surl: str,
    furl: str,
) -> dict[str, str]:
    """Register the mandate with Cashfree and return the session for checkout.

    ⚠️ **THIS NOW MAKES A NETWORK CALL, AND THAT IS A REGRESSION WORTH NAMING.**
    PayU's hosted checkout let us sign a form with no round trip, so a PayU
    outage was a payment the owner retried rather than an onboarding that could
    not proceed — and that was strictly better than the Razorpay design before
    it, which needed a call to mint a `short_url`. Cashfree is back to needing
    one: the `subscription_session_id` is minted server-side.

    So a Cashfree outage CAN fail this step. `app/api/billing.py` presents it as
    a retryable payment rather than a broken page, which is the most that can be
    done about it — but the trade is real and it is the one thing this migration
    gives back.

    ⚠️ THE SUBSCRIPTION ID IS MINTED ONCE AND THEN REUSED, WHICH IS THE WHOLE
    REASON THIS IS NOT A PURE FUNCTION. The pay step can be rendered many times
    — a refresh, a back button, a rep who clicked away — and a fresh id each
    time would leave a trail of in-flight registrations, any of which could
    later complete and none of which the others know about. One subscription has
    ONE mandate until that one fails; `mandate_txnid` is unique, so the database
    agrees.
    """
    # A pending row may have been created during the PayU cutover and never
    # reached PayU (no mandate_id). Re-route that safe-to-retry state to the
    # current production gateway before creating a second mandate.
    if (
        settings.is_production
        and row.gateway == "payu"
        and row.status is SubscriptionStatus.pending_mandate
        and not row.mandate_id
    ):
        row.gateway = "cashfree"
        await db.commit()

    if row.gateway == "cashfree":
        if not cashfree.configured():
            raise cashfree.NotConfigured("CASHFREE_APP_ID / CASHFREE_SECRET_KEY are unset")
        plan = BY_CODE.get(row.plan_code)
        if plan is None:
            raise cashfree.CashfreeError(f"{row.plan_code!r} is not a known plan")
        # ⚠️ BEFORE THE NETWORK CALL AND BEFORE `mandate_txnid` IS MINTED.
        # See `price_is_agreed` — a trial's placeholder must never be frozen
        # onto a mandate.
        if not price_is_agreed(row):
            raise cashfree.CashfreeError(
                "this restaurant's monthly price has never been agreed, so "
                "there is nothing to register a mandate for. Agree a plan and "
                "a price on this restaurant first."
            )
        if row.status not in _MANDATE_READY:
            raise cashfree.CashfreeError(f"this subscription is {row.status.value}, not awaiting a mandate")
        today = datetime.now(UTC).date()
        if not row.mandate_txnid:
            row.mandate_txnid = schedule.txnid_for(row.id, today)
            await db.commit()
        body = await cashfree.create_subscription(
            subscription_id=row.mandate_txnid,
            plan_name=f"NOKVO Dine {plan.label} — {plan.unlock}",
            # ⚠️ THE NEGOTIATED FIGURE, AND THIS IS THE MOMENT IT IS FROZEN.
            # It becomes `plan_amount`, `plan_max_amount` and
            # `authorization_amount` on a mandate the bank will honour for the
            # whole term — so the row is read here and nothing may change it
            # afterwards without registering a new mandate.
            amount_paise=row.monthly_paise,
            cycles=row.term_months,
            customer_id=f"restaurant-{row.restaurant_id}",
            customer_phone=restaurant.owner_phone or restaurant.whatsapp_phone or "",
            customer_email=restaurant.support_email or "billing@nokvo.in",
            customer_name=restaurant.name,
            first_charge_time=_iso(schedule.payment_start_date(today)),
            expiry_time=_iso(schedule.mandate_expiry_date(today, row.term_months)),
            return_url=surl,
        )
        session = str(body.get("subscription_session_id") or "")
        if not session:
            raise cashfree.CashfreeError("Cashfree returned no subscription session")
        if body.get("cf_subscription_id"):
            row.mandate_id = str(body["cf_subscription_id"])
            await db.commit()
        return {"subscription_id": row.mandate_txnid, "session_id": session, "mode": settings.cashfree_mode}

    # ⚠️ CHECKED BEFORE ANYTHING IS MINTED OR SENT. PayU got this for free —
    # `checkout_params` signed locally and raised `NotConfigured` with no
    # network call — and it would be easy to lose here, because an unconfigured
    # deployment would otherwise fail somewhere inside an HTTP client instead of
    # saying the one thing an operator needs to read.
    if not payu.configured():
        raise payu.NotConfigured("PAYU_KEY / PAYU_SALT are unset")

    plan = BY_CODE.get(row.plan_code)
    if plan is None:
        raise payu.PayUError(f"{row.plan_code!r} is not a known plan")
    if not price_is_agreed(row):
        # Same refusal as the Cashfree branch above, and for the same reason.
        raise payu.PayUError(
            "this restaurant's monthly price has never been agreed, so there "
            "is nothing to register a mandate for. Agree a plan and a price on "
            "this restaurant first."
        )
    if row.status not in _MANDATE_READY:
        # Re-registering would take a second month's payment and leave two
        # mandates, where cancelling one would cancel nothing.
        raise payu.PayUError(
            f"this subscription is {row.status.value}, not awaiting a mandate"
        )

    today = datetime.now(UTC).date()
    if not row.mandate_txnid:
        row.mandate_txnid = schedule.txnid_for(row.id, today)
        await db.commit()

    details = payu.si_details(
        amount_paise=row.monthly_paise,
        start=schedule.payment_start_date(today),
        end=schedule.mandate_expiry_date(today, row.term_months),
    )
    return payu.checkout_params(
        txnid=row.mandate_txnid,
        amount_paise=row.monthly_paise,
        productinfo=f"NOKVO Dine {plan.label} — {plan.unlock}",
        firstname=restaurant.name,
        email=restaurant.support_email or "billing@nokvo.in",
        phone=restaurant.owner_phone or restaurant.whatsapp_phone or "",
        surl=surl,
        furl=furl,
        details=details,
    )


def _iso(on) -> str:
    """A billing date as the instant Cashfree wants, at 09:30 IST."""
    from datetime import time

    return (
        datetime.combine(on, time(4, 0), tzinfo=UTC).isoformat().replace("+00:00", "Z")
    )
