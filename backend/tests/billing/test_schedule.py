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


def test_mandate_expiry_is_after_first_charge_even_for_one_month():
    consent = date(2026, 9, 18)
    assert s.mandate_expiry_date(consent, 1) == date(2026, 10, 19)
    assert s.mandate_expiry_date(consent, 1) > s.payment_start_date(consent)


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


def test_a_charge_is_illegal_inside_the_notice_floor():
    """⚠️ 25 HOURS IS CASHFREE'S FLOOR, replacing PayU's 48. The call that
    enforced it moved — `may_debit` measured the gap since OUR notice went out,
    and the notice is now theirs — but the gap itself did not go anywhere.
    """
    debit = date(2026, 9, 19)
    assert s.too_late_to_submit(debit, now=datetime(2026, 9, 18, 12, tzinfo=UTC))


def test_a_charge_is_legal_at_exactly_the_floor():
    debit = date(2026, 9, 19)
    now = datetime.combine(debit, time(0, 0), tzinfo=UTC) - s.NOTICE_MIN
    assert s.too_late_to_submit(debit, now=now) is False
    assert s.should_submit(debit, now=now) is True


def test_earliest_debit_after_a_late_submission_clears_the_floor():
    """⚠️ ROUNDS UP TO A WHOLE DAY. `debit_on` is a date, so a charge handed
    over at 14:00 makes the next day legal only if the debit runs after 15:00,
    and the runner has no such guarantee."""
    submitted = datetime(2026, 9, 19, 14, 0, tzinfo=UTC)
    got = s.earliest_debit_after(submitted)
    # 25h later is the 20th at 15:00; rounding up to a whole day gives the 21st.
    assert got == date(2026, 9, 21)
    assert not s.too_late_to_submit(
        got, now=submitted
    ), "the date it moved to must itself be submittable"


# ------------------------------------------------------- the submit window


def test_submit_is_false_too_far_out():
    """⚠️ A HARD SKIP, NOT A CLAMP. A charge sitting at the provider for a month
    is a month in which the mandate can be revoked."""
    debit = date(2026, 12, 1)
    assert s.should_submit(debit, now=datetime(2026, 9, 18, tzinfo=UTC)) is False


def test_submit_is_true_inside_the_window():
    debit = date(2026, 9, 21)
    assert s.should_submit(debit, now=datetime(2026, 9, 18, tzinfo=UTC)) is True


def test_submit_is_false_once_the_floor_has_eaten_the_date():
    """⚠️ 25 HOURS, NOT 48. Cashfree sends the notice now — but it still has to
    land before the date we name, so the gap survived the gateway."""
    debit = date(2026, 9, 19)
    now = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)
    assert s.should_submit(debit, now=now) is False
    assert s.too_late_to_submit(debit, now=now) is True


def test_submit_at_exactly_thirty_days_is_allowed():
    now = datetime(2026, 9, 18, 0, 0, tzinfo=UTC)
    debit = (now + s.SUBMIT_MAX).date()
    assert s.should_submit(debit, now=now) is True


def test_the_lead_is_longer_than_the_floor():
    """⚠️ So Cashfree's notice has room to be retried before the date it is
    meant to authorise — the same argument the 48-hour PayU floor made against
    submitting at exactly 48."""
    assert s.SUBMIT_LEAD > s.NOTICE_MIN


def test_the_submit_window_opens_before_the_debit():
    debit = date(2026, 10, 18)
    assert s.submit_window_opens(debit) < datetime(2026, 10, 18, tzinfo=UTC)


def test_a_scheduled_instant_is_on_the_debit_date():
    """The date we name is the date we meant, not the day either side of it."""
    on = date(2026, 10, 18)
    assert s.schedule_at(on, "upi").startswith("2026-10-18")


def test_a_scheduled_instant_avoids_the_quiet_windows():
    """⚠️ WHERE NPCI'S OFF-PEAK REQUEST LIVES NOW. Cashfree executes on the
    instant we hand over, so a bare date would have stopped honouring it."""
    when = datetime.fromisoformat(
        s.schedule_at(date(2026, 10, 18), "upi").replace("Z", "+00:00")
    )
    assert not s.in_quiet_window(when)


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


def test_a_payment_id_carries_the_subscription_prefix():
    """⚠️ THE `nk` PREFIX ROUTES THE SHARED PAYU/CASHFREE WEBHOOK ENDPOINT.

    `billing/service.py:apply_response` reads it to tell a subscription from a
    marketing campaign (`mk…`), and §130 records why that matters: the
    subscription path is the one that registers a mandate.
    """
    got = s.txnid_for(7, date(2026, 10, 18))
    assert got.startswith("nk7-")
    assert len(got) <= 25, "Cashfree caps the id, as PayU did"


def test_a_payment_id_is_unique_per_attempt():
    """⚠️ NOT PURELY DETERMINISTIC. An id must be unique per merchant forever,
    including across a dropped development database — and a duplicate is refused
    with a message that does not say that is what happened."""
    on = date(2026, 10, 18)
    assert s.txnid_for(1, on) != s.txnid_for(1, on)
