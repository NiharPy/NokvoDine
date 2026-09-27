"""Consent, taken at checkout beside the terms and privacy policy.

⚠️ BEFORE THIS, THE CROSS-RESTAURANT FEATURE WAS ON PAPER ONLY. `CONSENT_PROMPT`
and its two button ids existed in `consent.py` and were referenced nowhere else
in the application — nothing sent the prompt, nothing handled the buttons,
nothing handled `FORGET ME`. So `shares_across_restaurants` was False for every
diner, the widening clause in `profile_for` never fired, and §26's actual goal —
a taste formed at one restaurant reaching another — produced nothing even with
the flag on.

⚠️ AND IT MOVED THE ASK. §26 said "after a first completed order, never on first
contact", on the reasoning that asking a stranger for a data permission before
they have received anything converts badly. Checkout reverses that: they are
already accepting terms, so it is one consent moment instead of an extra
interruption later. The trade is deliberate and recorded in §62.
"""

from __future__ import annotations

import pytest

from app.chat import flow as flowmod
from app.taste import consent


# ------------------------------------------------------------- the two ticks


def test_the_terms_and_the_sharing_are_separate_ticks():
    """⚠️ TWO TICKS, DELIBERATELY NOT ONE. Agreeing to the terms of this order
    and letting other businesses see your tastes are different permissions, and
    DPDP requires consent to be specific and unbundled — a single box meaning
    both is the exact pattern it forbids.

    ⚠️ **THIS TEST USED TO ALSO ASSERT `taste` WAS OPTIONAL, AND THAT HALF WAS
    REVERSED ON 2026-09-27.** Both are required now. Unbundling survives the
    change and is what this test is actually about: two boxes, named
    separately, each stating what it covers. What must NOT be folded in is
    `promos` — see `test_the_marketing_tick_is_the_only_optional_one` in
    `tests/cart/test_order_flow_v2.py`, which guards the one tick a diner may
    still refuse and eat.
    """
    address = next(
        s for s in flowmod.flow_json()["screens"] if s["id"] == flowmod.ADDRESS
    )
    form = address["layout"]["children"][0]
    optins = {c["name"]: c for c in form["children"] if c["type"] == "OptIn"}

    assert "terms" in optins and "taste" in optins
    assert optins["terms"] is not optins["taste"], "one box cannot mean both"
    assert optins["terms"].get("required") is True
    assert optins["taste"].get("required") is True


def test_the_policy_link_comes_before_the_box():
    """A checkbox above the thing it refers to is one nobody has had the chance
    to read."""
    address = next(
        s for s in flowmod.flow_json()["screens"] if s["id"] == flowmod.ADDRESS
    )
    children = address["layout"]["children"][0]["children"]
    kinds = [(c["type"], c.get("name")) for c in children]

    link = next(i for i, (t, _) in enumerate(kinds) if t == "EmbeddedLink")
    terms = next(i for i, (_, n) in enumerate(kinds) if n == "terms")
    assert link < terms


# ------------------------------------------------------------ reading it back


def test_an_absent_taste_box_is_a_no():
    """⚠️ FAILS CLOSED, WHICH IS THE OPPOSITE OF `save` BESIDE IT. A missing
    `save` means yes — an older flow without the checkbox must not stop us
    remembering an address. A missing `taste` must never grant a permission to
    share somebody's preferences with other businesses."""
    assert flowmod.read_address({})["taste"] is False
    assert flowmod.read_address({"taste": False})["taste"] is False
    assert flowmod.read_address({"taste": "yes"})["taste"] is False
    assert flowmod.read_address({"taste": True})["taste"] is True

    # The contrast, asserted so the asymmetry is deliberate rather than noticed.
    assert flowmod.read_address({})["save"] is True


# ---------------------------------------------------------------- recording it


async def test_ticking_it_grants_and_unticking_it_withdraws(db, restaurant_a):
    """⚠️ A PERMISSION THAT COULD ONLY EVER BE GRANTED WOULD NOT BE CONSENT.
    The box shows their current answer, so unticking it on a later order is how
    somebody takes it back without having to know a magic word.
    ⚠️ ASKED OF `record_checkout_consent`, WHICH IS NOW THE ONLY IMPLEMENTATION.
    It used to be a method on `CartFlow`, reachable from the static flow alone —
    and v2/v3, the forms diners actually use, had no consent ticks at all. One
    rule, one function, both flows.
    """
    from app.chat.navigation import record_checkout_consent

    await record_checkout_consent(
        db, restaurant_a, "919000000001", taste=True, promos=False
    )
    assert (await consent.status(db, "919000000001"))["shares"] is True

    await record_checkout_consent(
        db, restaurant_a, "919000000001", taste=False, promos=False
    )
    assert (await consent.status(db, "919000000001"))["shares"] is False


async def test_a_failed_consent_write_never_costs_somebody_their_dinner(
    db, restaurant_a, monkeypatch
):
    """The order is the thing the diner came for. The permission can be asked
    again on the next one; the meal cannot."""
    from app.chat.navigation import record_checkout_consent

    async def _boom(*args, **kwargs):
        raise RuntimeError("database on fire")

    monkeypatch.setattr(consent, "grant", _boom)

    # Must not raise.
    await record_checkout_consent(
        db, restaurant_a, "919000000002", taste=True, promos=False
    )


def test_the_box_is_seeded_from_what_they_answered_before():
    """⚠️ WITHOUT THIS THE PERMISSION EVAPORATES. The screen is their current
    answer, so a box that always rendered empty would silently revoke on the
    next order from anybody who simply did not notice it."""
    from types import SimpleNamespace

    totals = SimpleNamespace(
        subtotal_paise=50_000, total_paise=54_500, tax_paise=2_500,
        service_paise=750,
        delivery_paise=2_000, meets_minimum=True, minimum_paise=20_000,
    )

    # `screen_data` returns `{data, slots}` — the slot map is what ties a
    # submitted `qN` back to a cart line.
    off = flowmod.screen_data([], totals, [], taste_consented=False)["data"]
    on = flowmod.screen_data([], totals, [], taste_consented=True)["data"]

    assert off["taste_default"] is False
    assert on["taste_default"] is True
    assert on["policy_url"].startswith("http")

    address = next(
        s for s in flowmod.flow_json()["screens"] if s["id"] == flowmod.ADDRESS
    )
    init = address["layout"]["children"][0]["init-values"]
    assert init["taste"] == "${data.taste_default}"
    # ⚠️ `terms` IS NOT SEEDED. It is required, so every order is a fresh
    # acceptance rather than one made once in March and inherited.
    assert "terms" not in init


# -------------------------------------------------------------- FORGET ME


@pytest.mark.parametrize(
    "typed,expected",
    [
        ("FORGET ME", True),
        ("forget me", True),
        ("  Forget Me.  ", True),
        ("forget my data", True),
        ("delete my data", True),
        ("forget", False),
        ("I forgot my keys", False),
        ("", False),
        (None, False),
    ],
)
def test_forget_me_is_matched_the_way_people_type_it(typed, expected):
    """⚠️ PROMISED IN THE CONSENT TEXT, SO IT HAS TO WORK. A command that only
    fires on an exact string fails for the person who most wants it to."""
    from app.chat.navigation import looks_like_forget_me

    assert looks_like_forget_me(typed) is expected


async def test_forget_me_erases_the_edges_and_the_signal_log(db, restaurant_a):
    """A hard delete, not a flag — §26: "a `deleted_at` column that still holds
    someone's dietary history is not erasure"."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.models.taste import DinerTasteEdge, Polarity
    from app.taste.graph import get_or_create_diner

    diner = await get_or_create_diner(db, "919000000003")
    now = datetime.now(UTC)
    db.add(
        DinerTasteEdge(
            diner_id=diner.id, node_key="paneer", polarity=Polarity.likes,
            source_restaurant_id=restaurant_a.id, weight=1.0, evidence_count=1,
            first_observed_at=now, last_observed_at=now,
        )
    )
    await db.commit()

    erased = await consent.forget(db, "919000000003")
    await db.commit()

    assert erased >= 1
    left = (
        await db.execute(
            select(DinerTasteEdge).where(DinerTasteEdge.diner_id == diner.id)
        )
    ).scalars().all()
    assert left == []


# ----------------------------------------------------------------- the flag


def test_the_cross_restaurant_read_path_is_on():
    """⚠️ THE POINT OF ALL OF THE ABOVE. With the flag off, `profile_for` was
    never called; with it on but nobody consenting, it only ever scoped to the
    calling restaurant. Both had to change for §26's goal to happen at all."""
    from app.core.config import settings

    assert settings.taste_graph_enabled is True
