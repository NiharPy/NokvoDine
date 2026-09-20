"""Every date, window and identifier the billing runner needs. No database.

⚠️ PURE ON PURPOSE, BECAUSE EVERY BUG IN THIS SUBSYSTEM IS ARITHMETIC. "Is the
debit legal yet", "is this inside NPCI's quiet hours", "which day does cycle 7
fall on" are all answerable from a clock and a start date, and answering them in
a module with no session means each one can be tested at the boundary instead of
inferred from a passing integration test. Same instinct as
`app/orders/admission.py:check`, which is why the opening-hours rules live apart
from the order they refuse.

THE BILLING ANCHOR IS THE CONSENT DATE (§124)

The pricing sheet used to say "billed monthly on the 1st", and `terms/v1.md`
said it too. Anchoring on a calendar date forces a choice between prorating the
first month — which would make ₹7,500 stop being the only number in the system,
against pricing copy that leans hard on "all plans are ₹7,500" — and charging a
part-month or a double month to whoever joined on the 28th. Anchoring on the
consent date costs a copy change and buys one invariant:

    cycle n debits on   consent_date + n months

`terms/v2.md` says that, and `CURRENT_VERSION` was bumped so nobody is held to a
sentence we stopped honouring.

⚠️ MONTH ARITHMETIC CLAMPS TO THE END OF THE MONTH, AND THE CLAMP IS NOT
REVERSIBLE. A mandate consented on 31 January debits on 28 February, and then
on 28 March — not 31 March. Carrying the original day forward would mean a
restaurant charged on the 28th one month and the 31st the next, and PayU's
`si_details` describes a single recurrence rather than a list of dates, so the
schedule has to be something one rule can produce. Losing the last three days
of a month once is the cheaper half of that trade.
"""

from __future__ import annotations

import calendar
import secrets
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

#: NPCI's clock, not ours. Every window below is expressed in it.
IST = ZoneInfo("Asia/Kolkata")

#: ⚠️ NPCI ASKS MERCHANTS OFF THE PEAK FOR UPI AUTOPAY EXECUTIONS. It is a
#: request rather than a rejection, so a debit inside these hours is DEFERRED,
#: never failed — see `app/billing/reconciler.py`. Fabricating a refusal would
#: put a `failed` row and a `past_due` subscription behind a rule that never
#: refused anything.
QUIET_WINDOWS: tuple[tuple[time, time], ...] = (
    (time(10, 0), time(13, 0)),
    (time(17, 0), time(21, 30)),
)

#: ⚠️ CASHFREE'S FLOOR IS 25 HOURS AND THIS IS A FLOOR, NOT A TARGET.
#:
#: The notice itself is no longer ours to send — §131 — but the GAP is still
#: ours to respect, because Cashfree needs the notification to land before the
#: date we hand them. Handing over a charge 25 hours out would sit exactly on
#: their floor with no room for their notice to be retried, which is the same
#: argument the 48-hour PayU floor made against submitting at exactly 48. So
#: the runner aims at three days and asserts against 25 hours.
NOTICE_MIN = timedelta(hours=25)
# PayU requires the pre-debit notification to precede cards/UPI debits by at
# least 48 hours; Cashfree legacy rows continue using NOTICE_MIN above.
PAYU_NOTICE_MIN = timedelta(hours=48)
SUBMIT_LEAD = timedelta(days=3)

#: How far ahead a charge may be handed over. ⚠️ A HARD SKIP, NOT A CLAMP — a
#: row further away than this is left alone rather than submitted early,
#: because a charge sitting at the provider for a month is a month in which the
#: subscription can be cancelled, the plan changed or the mandate revoked, and
#: none of those would move a debit already scheduled with them.
SUBMIT_MAX = timedelta(days=30)

#: How long to wait before believing a `pending` verdict is final. UPI resolves
#: in minutes; net banking can take until T+2.
SETTLE_AFTER = {
    "upi": timedelta(minutes=10),
    "card": timedelta(minutes=30),
    "netbanking": timedelta(days=2),
}
SETTLE_DEFAULT = timedelta(minutes=30)

#: Retry spacing for a charge PayU refused for a reason that might pass later.
BACKOFF = (
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=12),
    timedelta(days=1),
)
MAX_ATTEMPTS = 5

#: A mandate left unapproved this long is chased with `verify_payment`.
MANDATE_CHASE_AFTER = timedelta(minutes=30)


def add_months(anchor: date, months: int) -> date:
    """`anchor` plus whole months, clamped to the end of the target month.

    31 Jan + 1 month is 28 Feb (29 in a leap year), not 3 March. See the module
    docstring on why the clamp is not reversed afterwards.
    """
    total = anchor.month - 1 + months
    year = anchor.year + total // 12
    month = total % 12 + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def next_debit_date(anchor: date, cycles_collected: int) -> date:
    """When the next cycle debits, given how many have already landed.

    Cycle 1 is collected by the consent transaction itself, so a subscription
    with one charge behind it is waiting on cycle 2, one month after consent.
    """
    return add_months(anchor, max(cycles_collected, 1))


def term_end(anchor: date, term_months: int) -> date:
    """The last day the mandate may debit. Bounds `si_details.paymentEndDate`.

    ⚠️ THE TERM IS WHAT MAKES THE COMMITMENT BOUNDED, AND AN OPEN-ENDED MANDATE
    WOULD KEEP COLLECTING PAST A TERM THE OWNER AGREED WOULD END. This is the
    same reasoning the Razorpay client applied with `total_count`.
    """
    return add_months(anchor, term_months)


def mandate_expiry_date(anchor: date, term_months: int) -> date:
    """Return an expiry strictly after the first recurring charge.

    For a one-month term, both dates otherwise land on ``anchor + 1 month``.
    Gateways reject an expiry equal to the first charge even though the
    contract's final billing date is otherwise correct, so leave the mandate
    open through the following calendar day.
    """
    return term_end(anchor, term_months) + timedelta(days=1)


def payment_start_date(anchor: date) -> date:
    """`si_details.paymentStartDate` — the first RECURRING debit.

    One month after consent, because the consent transaction collects cycle 1
    in real time. ⚠️ ISOLATED IN ITS OWN FUNCTION so that if PayU turns out to
    treat a consent transaction as a zero-value authorisation on some
    instrument, moving the whole schedule back a cycle is one line here rather
    than a hunt through the runner. See §124's open question.
    """
    return add_months(anchor, 1)


def in_quiet_window(now: datetime | None = None) -> bool:
    """Whether NPCI would rather we did not execute a UPI debit right now.

    ⚠️ CONVERTS TO IST BEFORE COMPARING, AND THAT IS THE WHOLE POINT OF THE
    FUNCTION. The windows are Indian local times; comparing them against a UTC
    clock is wrong by five and a half hours and — worse — is accidentally
    correct for part of the day, so it passes a casual test and fails in
    production twice a day.
    """
    moment = (now or datetime.now(UTC)).astimezone(IST).time()
    return any(start <= moment < end for start, end in QUIET_WINDOWS)


def quiet_windows_leave_room() -> bool:
    """That the quiet windows cannot starve a debit due today.

    ⚠️ A GUARD ON THE CONSTANTS THEMSELVES. Widening `QUIET_WINDOWS` until they
    covered a whole day would mean a debit due today is never attempted, and the
    symptom would be an unpaid subscription rather than an error. Asserted by
    `tests/billing/test_schedule.py` so the constants cannot quietly grow.
    """
    covered = sum(
        (
            datetime.combine(date(2026, 1, 1), end)
            - datetime.combine(date(2026, 1, 1), start)
        ).total_seconds()
        for start, end in QUIET_WINDOWS
    )
    return covered < 24 * 3600


def should_submit(debit_on: date, *, now: datetime | None = None) -> bool:
    """Whether a scheduled cycle may be handed to Cashfree right now.

    True from `SUBMIT_MAX` before the debit until `NOTICE_MIN` before it.

    ⚠️ FALSE ONCE THE DEBIT IS LESS THAN 25 HOURS AWAY, WHICH IS NOT A REFUSAL.
    It means Cashfree's notice can no longer land before THIS date, so the
    runner moves the debit to `earliest_debit_after` rather than submitting a
    charge that would be under-notified. A loop that was down for a day is the
    ordinary way a cycle arrives here.
    """
    ahead = _due_at(debit_on) - (now or datetime.now(UTC))
    return NOTICE_MIN <= ahead <= SUBMIT_MAX


def too_late_to_submit(debit_on: date, *, now: datetime | None = None) -> bool:
    """Whether the 25-hour floor has already eaten this debit date."""
    return _due_at(debit_on) - (now or datetime.now(UTC)) < NOTICE_MIN


def earliest_debit_after(submitted_at: datetime) -> date:
    """The first day a debit is legal, given when the charge was handed over.

    ⚠️ ROUNDS UP TO A WHOLE DAY. `debit_on` is a date, so a charge submitted at
    14:00 on Monday makes Tuesday legal only if the debit runs after 15:00 —
    and the runner has no such guarantee. Taking the following day costs at most
    24 hours and cannot produce an under-notified debit.
    """
    return (submitted_at + NOTICE_MIN).date() + timedelta(days=1)


def _due_at(debit_on: date) -> datetime:
    """A debit date as an instant, for comparing against a clock.

    Midnight UTC rather than midnight IST: it is the earlier of the two, so
    every window this feeds is measured conservatively and no arithmetic here
    can make a debit look more legal than it is.
    """
    return datetime.combine(debit_on, time(0, 0), tzinfo=UTC)


def submit_window_opens(debit_on: date) -> datetime:
    """The moment the runner would like to hand the charge over."""
    return _due_at(debit_on) - SUBMIT_LEAD


def backoff_for(attempts: int) -> timedelta:
    """How long to wait before asking Cashfree again. Capped, not unbounded."""
    if attempts <= 0:
        return BACKOFF[0]
    return BACKOFF[min(attempts, len(BACKOFF)) - 1]


def settle_after(instrument: str | None) -> timedelta:
    return SETTLE_AFTER.get(instrument or "", SETTLE_DEFAULT)


def request_id_for(txnid: str) -> str:
    return f"pre-{txnid}"[:64]


# ------------------------------------------------------------- identifiers


def txnid_for(subscription_id: int, on: date) -> str:
    """Our id for one attempt — Cashfree's `payment_id`.

    `nk<sub>-<yymm>-<8 hex>` — about 20 characters for a four-digit id.

    ⚠️ THE RANDOM SUFFIX IS NOT DECORATION. The id must be unique per merchant
    FOREVER, including across a dropped development database: a purely
    deterministic scheme collides the first time somebody recreates `nokvo_dev`
    and re-runs a subscription through the same month, and a gateway's refusal
    for a duplicate does not say that is what happened. The deterministic prefix
    is what makes the row findable in Cashfree's dashboard.

    ⚠️ AND THE `nk` PREFIX IS LOAD-BEARING BEYOND THAT. `billing/service.py`
    routes an incoming webhook by it to tell a subscription from a marketing
    campaign (`mk…`) — §130 records why: the subscription path is the one that
    registers a mandate.
    """
    return f"nk{subscription_id}-{on:%y%m}-{secrets.token_hex(4)}"


def schedule_at(debit_on: date, instrument: str | None) -> str:
    """The ISO 8601 instant handed to Cashfree as `payment_schedule_date`.

    ⚠️ **THIS IS WHERE NPCI'S QUIET WINDOWS SURVIVED THE GATEWAY CHANGE.** Under
    PayU the runner executed the debit itself, so honouring the off-peak request
    meant DEFERRING our own call. Cashfree executes on a date we hand over — so
    if we handed over a bare date we would have no say in the hour at all, and a
    rule NPCI addressed to merchants would quietly stop being honoured by this
    one. Sending an instant keeps it ours to respect.

    ⚠️ UPI ONLY, because the guidance is. A card debit nudged out of a UPI peak
    window is money delayed for a rule that was never addressed to cards —
    `quiet_hours_apply` is the same judgement it always was.

    09:30 IST: past the early window, well clear of the evening one, and inside
    banking hours in every Indian time zone there is (which is one).
    """
    when = datetime.combine(debit_on, time(4, 0), tzinfo=UTC)  # 09:30 IST
    if quiet_hours_apply(instrument) and in_quiet_window(when):
        # Defensive: the constant above is outside both windows today, and this
        # is what stops a future edit to QUIET_WINDOWS silently scheduling into
        # one. `quiet_windows_leave_room` guards the other direction.
        when += timedelta(hours=1)
    return when.isoformat().replace("+00:00", "Z")


def quiet_hours_apply(instrument: str | None) -> bool:
    """Whether NPCI's peak-hour request covers this instrument.

    ⚠️ UPI AUTOPAY ONLY. The guidance is NPCI's and concerns the UPI rails;
    deferring a card debit for it would delay money for a rule that was never
    addressed to cards.
    """
    return instrument == "upi"
