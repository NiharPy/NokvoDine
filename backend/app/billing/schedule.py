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

#: ⚠️ PayU'S FLOOR IS 48 HOURS AND THIS IS A FLOOR, NOT A TARGET. A notice sent
#: at exactly 48 hours leaves no room for the notice itself to fail and be
#: retried, and an under-notified debit is refused by the bank with the
#: rejection counting against the mandate. So the runner aims at 72 and asserts
#: against 48.
PRE_DEBIT_MIN = timedelta(hours=48)
PRE_DEBIT_LEAD = timedelta(days=3)

#: PayU will not accept a notification more than 30 days out. ⚠️ A HARD SKIP,
#: NOT A CLAMP — a row further away than this is left alone rather than
#: notified early, because notifying early then debiting late is the same
#: under-notified failure from the other direction.
PRE_DEBIT_MAX = timedelta(days=30)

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


def may_debit(notified_at: datetime, *, now: datetime | None = None) -> bool:
    """Whether 48 hours have passed since we actually sent the notification.

    ⚠️ MEASURED FROM OUR OWN `notified_at`, NEVER FROM THE SCHEDULE. A notice
    that went out late must delay the debit rather than let it run on time: the
    bank counts the gap from the notice it received, not from the date we
    intended to send one.

    ⚠️ AND `notified_at` IS COERCED THROUGH `as_utc`, BECAUSE IT COMES OUT OF
    THE DATABASE. `DateTime(timezone=True)` describes the COLUMN, not what the
    driver returns: asyncpg hands back aware datetimes and SQLite naive ones, so
    subtracting one from an aware `now` raises `TypeError`. `app/core/db.py`
    says this bug had already landed three times; this was the fourth, and its
    shape here was the worst of them — `_debit_due` would have thrown on EVERY
    tick the moment any charge reached `notified`, so no recurring debit would
    ever have been collected and the only symptom would have been a loop
    logging an exception every fifteen minutes.
    """
    from app.core.db import as_utc

    stamped = as_utc(notified_at)
    if stamped is None:
        # No notice recorded means no notice was sent. Refuse rather than
        # treat a missing timestamp as an old one.
        return False
    return (now or datetime.now(UTC)) - stamped >= PRE_DEBIT_MIN


def should_notify(debit_on: date, *, now: datetime | None = None) -> bool:
    """Whether a scheduled cycle may be notified right now.

    True from `PRE_DEBIT_MAX` before the debit until `PRE_DEBIT_MIN` before it.

    ⚠️ FALSE ONCE THE DEBIT IS LESS THAN 48 HOURS AWAY, WHICH IS NOT A REFUSAL.
    It means the notice can no longer make THIS date legal, so the runner
    notifies and moves the debit to `earliest_debit_after` instead of sending a
    notice that would authorise nothing. A loop that was down for a day is the
    ordinary way a cycle arrives here.
    """
    ahead = _due_at(debit_on) - (now or datetime.now(UTC))
    return PRE_DEBIT_MIN <= ahead <= PRE_DEBIT_MAX


def too_late_to_notify(debit_on: date, *, now: datetime | None = None) -> bool:
    """Whether the 48-hour floor has already eaten this debit date."""
    return _due_at(debit_on) - (now or datetime.now(UTC)) < PRE_DEBIT_MIN


def earliest_debit_after(notified_at: datetime) -> date:
    """The first day a debit is legal, given when the notice actually went out.

    ⚠️ ROUNDS UP TO A WHOLE DAY. `debit_on` is a date, so a notice sent at
    14:00 on Monday makes Wednesday the first legal date only if the debit runs
    after 14:00 — and the runner has no such guarantee. Taking the following day
    costs at most 24 hours and cannot produce an under-notified debit.
    """
    return (notified_at + PRE_DEBIT_MIN).date() + timedelta(days=1)


def _due_at(debit_on: date) -> datetime:
    """A debit date as an instant, for comparing against a clock.

    Midnight UTC rather than midnight IST: it is the earlier of the two, so
    every window this feeds is measured conservatively and no arithmetic here
    can make a debit look more legal than it is.
    """
    return datetime.combine(debit_on, time(0, 0), tzinfo=UTC)


def notify_window_opens(debit_on: date) -> datetime:
    """The moment the runner would like to send the notification."""
    return _due_at(debit_on) - PRE_DEBIT_LEAD


def backoff_for(attempts: int) -> timedelta:
    """How long to wait before asking PayU again. Capped, not unbounded."""
    if attempts <= 0:
        return BACKOFF[0]
    return BACKOFF[min(attempts, len(BACKOFF)) - 1]


def settle_after(instrument: str | None) -> timedelta:
    return SETTLE_AFTER.get(instrument or "", SETTLE_DEFAULT)


# ------------------------------------------------------------- identifiers


def txnid_for(subscription_id: int, on: date) -> str:
    """Our id for one attempt. ⚠️ At most 25 characters at PayU's end.

    `nk<sub>-<yymm>-<8 hex>` — about 20 characters for a four-digit id.

    ⚠️ THE RANDOM SUFFIX IS NOT DECORATION. A txnid must be unique per merchant
    FOREVER, including across a dropped development database: a purely
    deterministic scheme collides the first time somebody recreates `nokvo_dev`
    and re-runs a subscription through the same month, and PayU's refusal for a
    duplicate txnid does not say that is what happened. The deterministic
    prefix is what makes the row findable in PayU's dashboard.
    """
    return f"nk{subscription_id}-{on:%y%m}-{secrets.token_hex(4)}"


def request_id_for(txnid: str) -> str:
    """The pre-debit notification's own id. Derived, so it is reconstructible."""
    return f"pd{txnid}"[:64]


def invoice_for(subscription_id: int, on: date, attempt_no: int) -> str:
    """`invoiceDisplayNumber` — mandatory for card mandates.

    Alphanumeric only: this reaches a bank statement and separators are not
    reliably carried.

    ⚠️ NOT A TAX INVOICE NUMBER, AND MUST NEVER BE SHOWN TO A RESTAURANT AS ONE.
    NOKVO has no GSTIN, so no invoice is issued for a subscription at all (§124).
    This is a PayU and bank reference. The day a GSTIN arrives, whoever adds
    subscription invoicing will reach for this column; `app/invoicing/numbering.py`
    is what they want instead, and it has a gap-free series for the purpose.

    ⚠️ A FRESH VALUE PER ATTEMPT. Reusing an invoice number across a retry is
    the kind of thing a PSP rejects on the day it matters, and §124 records it
    as unconfirmed with PayU support.
    """
    return f"NOKVO{subscription_id}{on:%y%m}A{attempt_no}"


def needs_predebit(instrument: str | None) -> bool:
    """Whether this instrument requires a pre-debit notification at all.

    ⚠️ NET BANKING DOES NOT, AND SENDING ONE ANYWAY IS NOT HARMLESS. PayU
    documents the notification as required for cards and UPI; a net-banking
    mandate that waits 48 hours for a notice nothing is expecting simply debits
    two days late, every month, for the length of the term.
    """
    return instrument != "netbanking"


def quiet_hours_apply(instrument: str | None) -> bool:
    """Whether NPCI's peak-hour request covers this instrument.

    ⚠️ UPI AUTOPAY ONLY. The guidance is NPCI's and concerns the UPI rails;
    deferring a card debit for it would delay money for a rule that was never
    addressed to cards.
    """
    return instrument == "upi"
