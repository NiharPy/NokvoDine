"""Choosing a courier: the arithmetic, and the two ways it went wrong first.

Both bugs below were in the first version of this code and both were found by
writing these tests, which is why each has a test named after it.

**The ratio formulation was unstable.** Scoring as a weighted sum of ratios
against the best candidate meant adding a third courier could reorder the first
two — a ranking that changes because somebody else joined is one nobody can
reason about. Everything is expected cost in paise now, and
`test_adding_a_candidate_never_reorders_the_others` is what keeps it that way.

**The prior could not carry the cold start.** A prior of 8/10 was meant to put a
brand-new courier at ≈0.8; Wilson puts it at 0.49, because Wilson is *supposed*
to be unconfident with ten observations. That is a lockout dressed as a
decision: never chosen, so never earns a record, so never chosen.
`probability_of_failure` now applies an explicit exploration rule and
`test_a_courier_with_no_record_is_tried_on_price_and_speed` holds it.

Everything here is pure — no database, no network, no clock.
"""

from __future__ import annotations

import pytest

from app.delivery.base import Quote
from app.delivery.reliability import (
    MIN_SAMPLE,
    UNPROVEN_P_FAIL,
    Record,
    probability_of_failure,
    reliability,
    wilson_lower_bound,
)
from app.delivery.router import Costs, choose, rank, score


def q(provider: str, fee_paise: int, eta_minutes: float) -> Quote:
    return Quote(
        provider=provider,
        external_id=f"{provider}-q",
        fee_paise=fee_paise,
        pickup_eta_minutes=eta_minutes,
    )


# ------------------------------------------------------------- reliability


def test_a_perfect_record_of_one_is_not_a_reliability():
    """THE REASON THIS IS NOT A RATIO.

    One delivery, delivered, is 100% — and ranking on that hands every order to
    whichever courier happened to go first and got lucky.
    """
    lucky = wilson_lower_bound(1, 1)
    proven = wilson_lower_bound(970, 1000)

    assert lucky < proven


def test_reliability_rises_with_evidence():
    scores = [
        reliability(Record(booked=n, delivered=n)) for n in (10, 50, 200, 1000)
    ]

    assert scores == sorted(scores)
    assert scores[-1] > 0.95


def test_no_trials_is_zero_rather_than_an_error():
    """"We have never asked" is a state, not an exception."""
    assert wilson_lower_bound(0, 0) == 0.0


@pytest.mark.parametrize(
    "record,expected",
    [
        (Record(), UNPROVEN_P_FAIL),
        (Record(booked=5, delivered=5), UNPROVEN_P_FAIL),
        (Record(booked=MIN_SAMPLE - 1, delivered=0), UNPROVEN_P_FAIL),
    ],
)
def test_below_the_threshold_everyone_is_an_unknown(record, expected):
    """Including a courier that has failed everything so far.

    Twenty failures is a bad week, not a reliability. Condemning on it would
    make a courier's first bad night permanent.
    """
    assert probability_of_failure(record) == expected


def test_the_ordering_is_monotone_in_evidence():
    """THE PROPERTY THAT PINS `UNPROVEN_P_FAIL` TO `MIN_SAMPLE`.

    A courier that has proved itself must score better than an unknown, and one
    that has proved itself bad must score worse. Any other value for the
    unproven constant breaks one of those, and the failure mode is a courier
    being punished for having a record at all.
    """
    unknown = probability_of_failure(Record())
    good = probability_of_failure(Record(booked=MIN_SAMPLE, delivered=MIN_SAMPLE))
    poor = probability_of_failure(
        Record(booked=MIN_SAMPLE, delivered=MIN_SAMPLE - 2)
    )

    assert good < unknown < poor


# ------------------------------------------------------------------ scoring


def test_a_dearer_reliable_courier_beats_a_cheap_unreliable_one():
    """The whole point of scoring on more than price."""
    winner, _ = choose(
        [q("cheap", 4000, 12), q("reliable", 6400, 11)],
        {
            "cheap": Record(booked=40, delivered=28),
            "reliable": Record(booked=200, delivered=196),
        },
    )

    assert winner.provider == "reliable"


def test_price_still_wins_when_reliability_is_equal():
    winner, _ = choose(
        [q("dear", 9000, 10), q("cheap", 4000, 10)],
        {
            "dear": Record(booked=200, delivered=196),
            "cheap": Record(booked=200, delivered=196),
        },
    )

    assert winner.provider == "cheap"


def test_a_closer_driver_wins_when_price_is_equal():
    """Driver proximity, which is what `pickup_eta_minutes` actually is."""
    winner, _ = choose(
        [q("far", 5000, 25), q("near", 5000, 5)],
        {
            "far": Record(booked=200, delivered=196),
            "near": Record(booked=200, delivered=196),
        },
    )

    assert winner.provider == "near"


def test_adding_a_candidate_never_reorders_the_others():
    """THE BUG THE RATIO FORMULATION HAD.

    Scoring against the best candidate meant a new courier rescaled everyone,
    so two couriers whose own numbers had not moved could swap places. Expected
    cost in paise is absolute — a candidate's score does not depend on who else
    turned up.
    """
    records = {
        name: Record(booked=200, delivered=190) for name in ("a", "b", "newcomer")
    }
    pair = [q("a", 5000, 10), q("b", 6000, 8)]

    before = [c.provider for c in rank(pair, records)]
    after = [
        c.provider
        for c in rank(pair + [q("newcomer", 100, 1)], records)
        if c.provider in {"a", "b"}
    ]

    assert before == after


def test_a_courier_with_no_record_is_tried_on_price_and_speed():
    """THE COLD-START LOCKOUT, ASSERTED.

    A new provider must be able to win on being cheap and close. If it could
    not, it would never be chosen, never earn a record, and never become
    choosable — a lockout that looks exactly like a reasoned decision.
    """
    winner, _ = choose(
        [q("incumbent", 9000, 20), q("newcomer", 3000, 6)],
        {"incumbent": Record(booked=500, delivered=495)},
    )

    assert winner.provider == "newcomer"


def test_a_newcomer_does_not_beat_a_proven_courier_on_nothing():
    """The other half: unproven is tried, not preferred.

    At the same fee and the same ETA, a record beats no record.
    """
    winner, _ = choose(
        [q("incumbent", 5000, 10), q("newcomer", 5000, 10)],
        {"incumbent": Record(booked=500, delivered=495)},
    )

    assert winner.provider == "incumbent"


def test_the_reason_reads_as_a_sentence():
    """A float nobody can read is not an explanation.

    "Why this courier?" is asked weeks later by somebody who was not here.
    """
    candidate = score(q("uber_direct", 6400, 11), Record(booked=200, delivered=196))

    assert "uber_direct" in candidate.reason
    assert "₹" in candidate.reason
    assert "min to pickup" in candidate.reason


def test_the_decision_records_the_losers_too():
    """Knowing Uber won by ₹4 is worth more later than knowing only that it won."""
    _, decision = choose(
        [q("a", 5000, 10), q("b", 5400, 10)],
        {n: Record(booked=200, delivered=196) for n in ("a", "b")},
    )

    assert decision["chosen"] == "a"
    assert [c["provider"] for c in decision["considered"]] == ["a", "b"]
    assert all("reason" in c for c in decision["considered"])


def test_no_candidates_is_an_empty_answer_not_an_error():
    """Every courier being busy is a normal Tuesday evening. The caller falls
    back to the flat fee rather than refusing the order."""
    winner, decision = choose([], {})

    assert winner is None
    assert decision["chosen"] is None


def test_ties_break_deterministically():
    """A router that shuffles equal candidates makes its own decisions
    unreproducible, and reproducing one is the first thing anybody does with a
    surprising choice."""
    quotes = [q("z", 5000, 10), q("a", 5000, 10)]
    records = {n: Record(booked=200, delivered=196) for n in ("a", "z")}

    assert [c.provider for c in rank(quotes, records)] == ["a", "z"]
    assert [c.provider for c in rank(list(reversed(quotes)), records)] == ["a", "z"]


def test_the_costs_are_what_make_the_tradeoff_movable():
    """Two numbers in rupees, not three weights nobody can set.

    A restaurant that cares about speed raises the lateness cost, and the
    ranking follows — which is the test of whether the constants mean anything.
    """
    quotes = [q("cheap_slow", 3000, 30), q("dear_fast", 6000, 5)]
    records = {n: Record(booked=200, delivered=196) for n in ("cheap_slow", "dear_fast")}

    patient, _ = choose(quotes, records, costs=Costs(lateness_paise_per_minute=50))
    hurried, _ = choose(quotes, records, costs=Costs(lateness_paise_per_minute=300))

    assert patient.provider == "cheap_slow"
    assert hurried.provider == "dear_fast"
