"""The billing arithmetic, at its boundaries.

Pure — no database, no network, no fixtures. Every one of these is a question
the runner asks on every tick, and every one of them has an off-by-one or a
timezone next to it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.billing import schedule as s

IST = s.IST


def _ist(y, m, d, hh, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=IST)


# ------------------------------------------------------------ month arithmetic


@pytest.mark.parametrize(
    ("anchor", "months", "expected"),
    [
        (date(2026, 9, 18), 1, date(2026, 10, 18)),
        (date(2026, 9, 18), 12, date(2027, 9, 18)),
        (date(2026, 12, 18), 1, date(2027, 1, 18)),
        (date(2026, 1, 1), 0, date(2026, 1, 1)),
    ],
)
def test_add_months_walks_the_calendar(anchor, months, expected):
    assert s.add_months(anchor, months) == expected


@pytest.mark.parametrize(
    ("anchor", "months", "expected"),
    [
        # ⚠️ THE CLAMP. 31 Jan + 1 month is the end of February, not 3 March.
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2028, 1, 31), 1, date(2028, 2, 29)),  # leap year
        (date(2026, 3, 31), 1, date(2026, 4, 30)),
        (date(2026, 5, 31), 1, date(2026, 6, 30)),
        (date(2026, 8, 31), 6, date(2027, 2, 28)),
    ],
)
def test_add_months_clamps_to_the_end_of_the_month(anchor, months, expected):
    assert s.add_months(anchor, months) == expected


def test_the_clamp_is_not_reversed_next_month():
    """⚠️ A restaurant charged on the 28th one month and the 31st the next is
    a schedule no single recurrence rule can describe, and `si_details` only
    carries one. So once clamped, it stays clamped."""
    consent = date(2026, 1, 31)
    february = s.add_months(consent, 1)
    assert february == date(2026, 2, 28)
    # The rule is always applied to the ORIGINAL anchor, so March is the 31st
    # again — which is what `next_debit_date` does, one anchor for the term.
    assert s.add_months(consent, 2) == date(2026, 3, 31)


def test_a_twelve_month_term_spans_exactly_twelve_months():
    consent = date(2026, 9, 18)
    assert s.term_end(consent, 12) == date(2027, 9, 18)


def test_every_term_length_lands_on_the_anchor_day():
    consent = date(2026, 9, 18)
    for months in (1, 3, 6, 9, 12):
        assert s.term_end(consent, months).day == 18


# -------------------------------------------------------------- the schedule


def test_cycle_one_is_the_consent_transaction_so_the_next_is_a_month_out():
    consent = date(2026, 9, 18)
    assert s.next_debit_date(consent, 1) == date(2026, 10, 18)


def test_the_schedule_advances_with_the_charges_collected():
    consent = date(2026, 9, 18)
    assert s.next_debit_date(consent, 2) == date(2026, 11, 18)
    assert s.next_debit_date(consent, 11) == date(2027, 8, 18)


def test_a_subscription_with_no_charges_still_looks_one_month_out():
    """Defensive: `max(cycles, 1)` means a zero never schedules a debit in the
    past, which would be attempted immediately."""
    consent = date(2026, 9, 18)
    assert s.next_debit_date(consent, 0) == date(2026, 10, 18)


def test_payment_start_date_is_one_cycle_after_consent():
    assert s.payment_start_date(date(2026, 9, 18)) == date(2026, 10, 18)


# ------------------------------------------------------- NPCI's quiet windows


@pytest.mark.parametrize(
    ("moment", "quiet"),
    [
        (_ist(2026, 9, 18, 9, 59), False),
        (_ist(2026, 9, 18, 10, 0), True),   # window opens, inclusive
        (_ist(2026, 9, 18, 12, 59), True),
        (_ist(2026, 9, 18, 13, 0), False),  # window closes, exclusive
        (_ist(2026, 9, 18, 16, 59), False),
        (_ist(2026, 9, 18, 17, 0), True),
        (_ist(2026, 9, 18, 21, 29), True),
        (_ist(2026, 9, 18, 21, 30), False),
        (_ist(2026, 9, 18, 3, 0), False),
        (_ist(2026, 9, 18, 23, 0), False),
    ],
)
def test_the_quiet_windows_at_their_edges(moment, quiet):
    assert s.in_quiet_window(moment) is quiet


@pytest.mark.parametrize(
    ("utc_hour", "utc_minute", "quiet"),
    [
        # ⚠️ THE FIVE-AND-A-HALF-HOUR BUG, ASSERTED FROM THE OTHER SIDE.
        # 04:30 UTC is 10:00 IST — quiet. A function comparing the windows
        # against a UTC clock would call this one open, and would be
        # accidentally right for part of the day, which is why a casual test
        # passes and production fails twice a day.
        (4, 30, True),    # 10:00 IST
        (4, 29, False),   # 09:59 IST
        (7, 29, True),    # 12:59 IST
        (7, 30, False),   # 13:00 IST
        (11, 30, True),   # 17:00 IST
        (16, 0, False),   # 21:30 IST
        (10, 0, False),   # 15:30 IST — open, though "10:00" looks quiet
    ],
)
def test_quiet_windows_are_evaluated_in_ist_not_utc(utc_hour, utc_minute, quiet):
    moment = datetime(2026, 9, 18, utc_hour, utc_minute, tzinfo=UTC)
    assert s.in_quiet_window(moment) is quiet


def test_a_naive_looking_utc_instant_is_not_read_as_ist():
    """10:00 UTC is 15:30 IST, which is open. If this ever returns True the
    conversion has been dropped."""
    assert s.in_quiet_window(datetime(2026, 9, 18, 10, 0, tzinfo=UTC)) is False


def test_the_quiet_windows_cannot_starve_a_debit():
    """⚠️ A GUARD ON THE CONSTANTS. Windows that covered a whole day would mean
    a debit due today is never attempted, and the symptom would be an unpaid
    subscription rather than an error."""
    assert s.quiet_windows_leave_room() is True


def test_the_quiet_windows_leave_most_of_the_day_open():
    covered = sum(
        (
            datetime.combine(date(2026, 1, 1), end)
            - datetime.combine(date(2026, 1, 1), start)
        ).total_seconds()
        for start, end in s.QUIET_WINDOWS
    )
    assert covered == (3 * 3600) + (4.5 * 3600)
    assert 24 * 3600 - covered > 12 * 3600


# --------------------------------------------------------- the 48-hour floor


def test_a_debit_is_illegal_before_forty_eight_hours_have_passed():
    notified = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    assert s.may_debit(notified, now=notified + timedelta(hours=47)) is False


def test_a_debit_is_legal_at_exactly_forty_eight_hours():
    notified = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    assert s.may_debit(notified, now=notified + s.PRE_DEBIT_MIN) is True


def test_the_floor_is_measured_from_when_the_notice_actually_went_out():
    """⚠️ NOT FROM THE SCHEDULE. A notice sent late must delay the debit.

    Here the debit was due on the 20th and the notice only went out on the
    19th — the schedule says "today", the notice says "not yet", and the notice
    wins because it is what the bank received.
    """
    notified = datetime(2026, 9, 19, 12, 0, tzinfo=UTC)
    on_the_due_date = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
    assert s.may_debit(notified, now=on_the_due_date) is False


def test_earliest_debit_after_a_late_notice_clears_the_floor():
    notified = datetime(2026, 9, 19, 14, 0, tzinfo=UTC)
    got = s.earliest_debit_after(notified)
    # 48h later is the 21st at 14:00; rounding up to a whole day gives the 22nd.
    assert got == date(2026, 9, 22)
    assert s.may_debit(notified, now=datetime.combine(got, time(0, 0), tzinfo=UTC))


# ------------------------------------------------------- the notify window


def test_notify_is_false_too_far_out():
    """⚠️ A HARD SKIP, NOT A CLAMP — PayU refuses a notice over 30 days ahead."""
    debit = date(2026, 12, 1)
    assert s.should_notify(debit, now=datetime(2026, 9, 18, tzinfo=UTC)) is False


def test_notify_is_true_inside_the_window():
    debit = date(2026, 9, 21)
    assert s.should_notify(debit, now=datetime(2026, 9, 18, tzinfo=UTC)) is True


def test_notify_is_false_once_the_floor_has_eaten_the_date():
    debit = date(2026, 9, 19)
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    assert s.should_notify(debit, now=now) is False
    assert s.too_late_to_notify(debit, now=now) is True


def test_notify_at_exactly_thirty_days_is_allowed():
    now = datetime(2026, 9, 18, 0, 0, tzinfo=UTC)
    debit = (now + s.PRE_DEBIT_MAX).date()
    assert s.should_notify(debit, now=now) is True


def test_the_lead_is_longer_than_the_floor():
    """⚠️ So a notice that fails has room to be retried before the date it was
    meant to authorise."""
    assert s.PRE_DEBIT_LEAD > s.PRE_DEBIT_MIN


def test_notify_window_opens_before_the_debit():
    debit = date(2026, 10, 18)
    assert s.notify_window_opens(debit) < datetime(2026, 10, 18, tzinfo=UTC)


# ----------------------------------------------------------------- retries


def test_backoff_grows_and_then_stops_growing():
    seen = [s.backoff_for(n) for n in range(1, 9)]
    assert seen[0] == timedelta(minutes=5)
    assert seen[-1] == s.BACKOFF[-1]
    # Monotonic, and capped rather than unbounded.
    assert all(a <= b for a, b in zip(seen, seen[1:]))


def test_backoff_handles_a_zero_attempt_count():
    assert s.backoff_for(0) == s.BACKOFF[0]


def test_settle_after_differs_by_instrument():
    """Net banking is slow enough that asking after ten minutes is noise."""
    assert s.settle_after("upi") < s.settle_after("netbanking")
    assert s.settle_after(None) == s.SETTLE_DEFAULT
    assert s.settle_after("nonsense") == s.SETTLE_DEFAULT


# -------------------------------------------------------------- identifiers


def test_a_txnid_fits_payus_twenty_five_character_limit():
    """⚠️ PayU TRUNCATES OR REFUSES PAST 25, and either is a failed charge."""
    for sub in (1, 99, 9999, 999999):
        got = s.txnid_for(sub, date(2026, 10, 18))
        assert len(got) <= 25, got


def test_two_txnids_for_the_same_cycle_differ():
    """⚠️ A txnid must be unique per merchant forever, including across a
    dropped development database — hence the random suffix."""
    a = s.txnid_for(1, date(2026, 10, 18))
    b = s.txnid_for(1, date(2026, 10, 18))
    assert a != b


def test_a_txnid_carries_a_readable_prefix():
    got = s.txnid_for(42, date(2026, 10, 18))
    assert got.startswith("nk42-2610-")


def test_a_request_id_is_derived_from_the_txnid():
    txnid = s.txnid_for(1, date(2026, 10, 18))
    assert s.request_id_for(txnid) == f"pd{txnid}"
    assert len(s.request_id_for(txnid)) <= 64


def test_an_invoice_number_is_alphanumeric_only():
    """It reaches a bank statement, where separators are not reliably carried."""
    got = s.invoice_for(42, date(2026, 10, 18), 1)
    assert got.isalnum(), got


def test_a_retry_gets_a_fresh_invoice_number():
    on = date(2026, 10, 18)
    assert s.invoice_for(1, on, 1) != s.invoice_for(1, on, 2)


def test_invoice_numbers_differ_across_cycles():
    assert s.invoice_for(1, date(2026, 10, 18), 1) != s.invoice_for(
        1, date(2026, 11, 18), 1
    )
