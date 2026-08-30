"""Choosing a courier: the whole decision, in one unit, with no I/O.

⚠️ EVERYTHING IS PAISE, AND THAT IS THE DESIGN.

The obvious formulation is a weighted sum of normalised signals —
`w_cost * (fee/best_fee) + w_eta * (eta/best_eta) + w_rel * (1/reliability)`.
It was the first version of this file and it is worse in three specific ways:

  * **It is not stable.** Every term is a ratio against the best candidate, so
    adding a cheap courier rescales everyone's score and can reorder two
    couriers whose own numbers did not move. A ranking that changes because a
    third party joined is a ranking nobody can reason about.
  * **`1/reliability` explodes.** As reliability approaches zero the term
    approaches infinity, so one bad night makes a courier not merely last but
    unrankable against another equally bad one.
  * **Three weights is three numbers nobody will ever set correctly.** "Is cost
    0.5 and ETA 0.3 right for this restaurant?" has no answer anyone can reach
    by thinking about their business.

So instead every signal is converted to **expected cost in paise**:

    expected = fee                                  what they charge
             + P(fail) * FAILURE_COST_PAISE         what a failed delivery costs
             + eta_minutes * LATENESS_PAISE_PER_MIN what waiting costs

One unit, no weights, and the two constants are questions a restaurant can
actually answer: "what does a delivery that falls through cost us?" and "what is
a minute of a diner waiting worth?" Both are in rupees, which is the language
the business already uses.

AVAILABILITY IS NOT A TERM. A courier that returned no usable quote is not in
the candidate set at all — there is nothing to score.

PURE. No database, no network, no clock beyond what is passed in. The fan-out
that gathers quotes lives in `dispatch.py`; this ranks what it brings back, so
the interesting logic is testable without either.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.money import rupees
from app.delivery.base import Quote
from app.delivery.reliability import Record, probability_of_failure


@dataclass(frozen=True, slots=True)
class Costs:
    """What the two non-fee signals are worth, in paise.

    Defaults are deliberately round numbers a human chose, not tuned ones:

    `failure_paise` — a delivery that falls through means a re-dispatch, a
    delayed diner, and sometimes a refund. ₹200 is a starting guess that says
    "a courier 6% likely to fail must be ₹12 cheaper to be worth it".

    `lateness_paise_per_minute` — ₹3 a minute says a courier ten minutes further
    away needs to be ₹30 cheaper. That is roughly the trade a person makes
    without thinking about it, which is the test of whether the number is sane.
    """

    failure_paise: int = 20_000
    lateness_paise_per_minute: int = 300


#: What a courier that will not say how far away its driver is gets scored as.
#:
#: ⚠️ NOT ZERO, AND THAT IS THE WHOLE POINT. Pidge's shadowfax network returns
#: a null `pickup_min`; treating it as zero handed it a ₹0 lateness cost while
#: Uber, which answered honestly with 25 minutes, was charged ₹75 for the
#: candour. Measured on a live fan-out — pidge ₹147.37 against uber ₹287.29 —
#: and the gap was mostly this.
#:
#: Same principle as `reliability.UNPROVEN_P_FAIL`: an unknown is scored
#: pessimistically, so that saying nothing is never the winning move. Twenty
#: minutes is a plausible city pickup, chosen to be neither a free pass nor a
#: disqualification.
UNKNOWN_PICKUP_MINUTES = 20.0


def _eta(quote: Quote) -> float:
    """Minutes to the kitchen, or what an unreported one is worth."""
    return (
        UNKNOWN_PICKUP_MINUTES
        if quote.pickup_eta_minutes is None
        else quote.pickup_eta_minutes
    )


@dataclass(frozen=True, slots=True)
class Candidate:
    """One courier's quote, scored."""

    quote: Quote
    expected_cost_paise: int
    probability_of_failure: float
    #: Plain English, written to `deliveries.decision`. A float nobody can read
    #: is not an explanation, and "why this courier?" is asked weeks later by
    #: someone who was not here.
    reason: str

    @property
    def provider(self) -> str:
        return self.quote.provider


def score(
    quote: Quote, record: Record, *, costs: Costs | None = None
) -> Candidate:
    """One quote plus one history, as an expected cost."""
    costs = costs or Costs()

    p_fail = probability_of_failure(record)
    failure_cost = round(p_fail * costs.failure_paise)
    lateness_cost = round(
        _eta(quote) * costs.lateness_paise_per_minute
    )
    total = quote.fee_paise + failure_cost + lateness_cost

    reason = (
        f"{quote.provider}: {rupees(quote.fee_paise)} fee "
        f"+ {p_fail:.0%} risk ({rupees(failure_cost)}) "
        f"+ {_eta(quote):.0f} min to pickup "
        f"({rupees(lateness_cost)}) = {rupees(total)}"
    )

    return Candidate(
        quote=quote,
        expected_cost_paise=total,
        probability_of_failure=p_fail,
        reason=reason,
    )


def rank(
    quotes: list[Quote],
    records: dict[str, Record],
    *,
    costs: Costs | None = None,
) -> list[Candidate]:
    """Every candidate, cheapest expected cost first.

    Ties break on the raw fee and then on the provider name, so the same inputs
    always produce the same order. A router that shuffles equal candidates makes
    its own decisions unreproducible, and the first thing anybody does with a
    surprising choice is try to reproduce it.
    """
    costs = costs or Costs()
    scored = [
        score(quote, records.get(quote.provider, Record()), costs=costs)
        for quote in quotes
    ]
    return sorted(
        scored,
        key=lambda c: (c.expected_cost_paise, c.quote.fee_paise, c.provider),
    )


def choose(
    quotes: list[Quote],
    records: dict[str, Record],
    *,
    costs: Costs | None = None,
) -> tuple[Candidate | None, dict]:
    """The winner, and the record of how it was chosen.

    Returns `(None, decision)` when there are no candidates — which is not an
    error. Every courier being busy is a normal Tuesday evening, and the caller
    falls back to the flat fee rather than refusing the order.

    The decision dict is written verbatim to `deliveries.decision`. It carries
    the LOSERS too: knowing that Uber was picked over one alternative at ₹4
    difference is worth more later than knowing only that Uber was picked.
    """
    ranked = rank(quotes, records, costs=costs)
    decision = {
        "considered": [
            {
                "provider": c.provider,
                "fee_paise": c.quote.fee_paise,
                "pickup_eta_minutes": (
                    None if c.quote.pickup_eta_minutes is None
                    else round(c.quote.pickup_eta_minutes, 1)
                ),
                "expected_cost_paise": c.expected_cost_paise,
                "reason": c.reason,
            }
            for c in ranked
        ],
        "chosen": ranked[0].provider if ranked else None,
    }
    return (ranked[0] if ranked else None), decision
