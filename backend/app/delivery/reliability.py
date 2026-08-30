"""How likely a courier is to actually deliver, from what it has done before.

⚠️ A RATIO IS NOT A RELIABILITY. One delivery, delivered, is 100% — and ranking
on that hands every order to whichever courier happened to go first. A hundred
deliveries at 97% is a far stronger claim than one at 100%, and the number the
router uses has to say so.

So this is the **Wilson score lower bound**: the pessimistic end of the
confidence interval around the observed rate. It rises as evidence accumulates
and stays low while there is none, which is exactly the behaviour wanted —
a courier earns its way up rather than starting at the top.

⚠️ THE PRIOR CANNOT CARRY THE COLD START, AND THE FIRST VERSION ASKED IT TO.
A prior of 8/10 was supposed to put a brand-new courier at ≈0.8. It puts it at
**0.49**, because Wilson is *supposed* to be unconfident with ten observations,
and no amount of tuning fixes that: a prior big enough to give 0.8 (≈71/80) also
drowns real evidence, so a courier that failed half of its next twenty
deliveries still scored 0.72.

"What we know" and "what we do about not knowing" are two different questions,
and one number cannot answer both. So the prior stays small and honest, and the
cold start is an explicit rule above it: below `MIN_SAMPLE` bookings a courier
is treated as `UNPROVEN_P_FAIL` and therefore ranked on price and ETA alone,
which is the correct thing to do about a courier we know nothing about.

`UNPROVEN_P_FAIL` is set where the ordering stays monotone: a courier that has
delivered 25 of 25 scores slightly BETTER than an unknown, and one that lost two
of 25 scores worse. Getting that backwards — as any higher value does — would
mean a courier is punished for having a record at all.

NO I/O IN THIS MODULE. It takes counters and returns a number, so the router
above it stays a pure function and both are testable without a database.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import sqrt

#: A small smoothing prior, and NOT the cold-start policy — that is
#: `UNPROVEN_P_FAIL` below. It exists only so the arithmetic is defined at zero
#: trials and so one early failure does not read as total collapse. Deliberately
#: small: a prior large enough to move the score meaningfully is a prior that
#: drowns the evidence it is supposed to be smoothing.
PRIOR_BOOKED = 10
PRIOR_DELIVERED = 8

#: How much evidence before the observed rate is allowed to speak. Below this a
#: courier is `UNPROVEN_P_FAIL` regardless of what it has done, because twenty
#: deliveries is not a reliability and pretending otherwise hands every order to
#: whichever courier happened to go first and get lucky.
MIN_SAMPLE = 25

#: What an unproven courier is assumed to be. Chosen against `MIN_SAMPLE`: at 25
#: bookings a perfect record scores 0.186 and two losses score 0.260, so 0.20
#: sits between them and the ranking is monotone in evidence.
UNPROVEN_P_FAIL = 0.20

#: 1.96 ≈ 95% confidence. Larger is more pessimistic about small samples, which
#: means slower to trust a new courier and slower to condemn one after a bad
#: night. 95% is the conventional choice and there is no reason here to be
#: cleverer than convention.
Z = 1.96

#: Floor on the returned score. Nothing reaches zero, because the router divides
#: nothing by it — but `p_fail` of exactly 1.0 would make a courier infinitely
#: expensive and unrankable against another equally broken one.
MIN_RELIABILITY = 0.01


@dataclass(frozen=True, slots=True)
class Record:
    """What a courier has done for one restaurant. Mirrors `CourierStat`."""

    booked: int = 0
    delivered: int = 0
    cancelled: int = 0
    failed: int = 0
    pickup_eta_minutes_total: float = 0.0
    pickup_eta_samples: int = 0

    @property
    def average_pickup_eta(self) -> float | None:
        if self.pickup_eta_samples <= 0:
            return None
        return self.pickup_eta_minutes_total / self.pickup_eta_samples


def wilson_lower_bound(successes: int, trials: int, *, z: float = Z) -> float:
    """The pessimistic end of the confidence interval around `successes/trials`.

    Standard form. Returns 0.0 for no trials rather than raising, because "we
    have never asked" is a legitimate state and the prior is what covers it.
    """
    if trials <= 0:
        return 0.0

    phat = successes / trials
    denominator = 1 + z * z / trials
    centre = phat + z * z / (2 * trials)
    margin = z * sqrt((phat * (1 - phat) + z * z / (4 * trials)) / trials)
    return max(0.0, (centre - margin) / denominator)


def reliability(record: Record) -> float:
    """P(this courier delivers what it agrees to carry), pessimistically.

    THE DENOMINATOR IS `booked`, NOT QUOTED. A courier that declined to quote
    never made a promise, and counting a refusal as a failure would punish the
    honest answer "I have nobody free" — which is the answer you want couriers
    to give quickly rather than by accepting and then cancelling.
    """
    booked = record.booked + PRIOR_BOOKED
    delivered = record.delivered + PRIOR_DELIVERED
    return max(MIN_RELIABILITY, wilson_lower_bound(delivered, booked))


def probability_of_failure(record: Record) -> float:
    """What the router multiplies by the cost of a failed delivery.

    THE EXPLORATION RULE LIVES HERE, not in `reliability`. A courier with fewer
    than `MIN_SAMPLE` bookings is assumed `UNPROVEN_P_FAIL` — so it is ranked on
    price and driver proximity, which are the only things actually known about
    it. Without this a new provider scores badly for having no record, is never
    chosen, and therefore never earns one: a lockout that looks exactly like a
    reasoned decision.
    """
    if record.booked < MIN_SAMPLE:
        return UNPROVEN_P_FAIL
    return 1.0 - reliability(record)
