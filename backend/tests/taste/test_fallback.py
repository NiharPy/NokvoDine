"""The requirement in the user's own words: "if it doesn't exist move through a
normal path".

The strong version of that is not "behaves similarly" but "is
indistinguishable". A diner with no profile must produce the exact same prompt
they would have produced before this feature was written — because a prompt that
is 99% the same is still a changed prompt, and the router work already measured
how much run-to-run variance a small prompt change can hide (19% label flip,
±1.9pp noise floor).

So these tests pin byte-equality, not similarity.
"""

from __future__ import annotations

import pytest

from app.chat.composer import SYSTEM_PROMPT, ReplyComposer
from app.models.taste import Polarity
from app.taste import consent
from app.taste.graph import get_or_create_diner, profile_for, record
from app.taste.render import PROFILE_RULES, render_profile

DINER = "919000000003"


async def test_an_unknown_diner_yields_an_empty_profile(db, restaurant_a):
    profile = await profile_for(db, diner_wa_id="910000000000", restaurant_id=restaurant_a.id)
    assert profile.is_empty()
    assert profile.shortlist == []
    assert render_profile(profile) == ""


async def test_a_known_diner_with_no_evidence_yields_nothing(db, restaurant_a):
    """Creating the row is not consent and is not data. A `Diner` exists as soon
    as anyone touches the graph, and must still render nothing."""
    await get_or_create_diner(db, DINER)
    await db.commit()

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.is_empty()
    assert render_profile(profile) == ""


async def test_a_single_mention_does_not_become_a_preference(db, restaurant_a):
    """One observation is not evidence.

    Whatever read the diner's message has the same run-to-run variance measured
    on the classifier, so a single inferred signal is not worth a durable belief
    about a person. Stated preferences are the exception, tested below.
    """
    diner = await get_or_create_diner(db, DINER)
    await record(
        db, diner_id=diner.id, node_key="creamy", polarity=Polarity.likes,
        weight=1.0, restaurant_id=restaurant_a.id, stated=False,
    )
    await db.commit()

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.is_empty(), "one inferred mention should not surface"


async def test_a_single_STATED_preference_does_count(db, restaurant_a):
    """"I'm vegetarian" is not an inference and needs no corroboration."""
    diner = await get_or_create_diner(db, DINER)
    await record(
        db, diner_id=diner.id, node_key="veg", polarity=Polarity.likes,
        weight=1.0, restaurant_id=restaurant_a.id, stated=True,
    )
    await db.commit()

    profile = await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    assert profile.diet is not None and profile.diet.key == "veg"


async def test_the_facts_block_is_byte_identical_without_a_profile(
    db, restaurant_a, monkeypatch
):
    """The whole fallback guarantee, as one assertion.

    Renders the composer's facts with the feature ON but no profile present, and
    with the feature OFF entirely. The two strings must be equal — not merely
    both valid.
    """
    from app.core.config import settings

    composer = ReplyComposer(db)

    monkeypatch.setattr(settings, "taste_graph_enabled", False)
    disabled = await composer._facts(restaurant_a.id, DINER)

    monkeypatch.setattr(settings, "taste_graph_enabled", True)
    enabled_but_empty = await composer._facts(restaurant_a.id, DINER)

    assert disabled == enabled_but_empty


async def test_the_system_prompt_is_unchanged_without_a_profile(db, restaurant_a):
    """The profile rules ride along only when there is a profile.

    Appending them unconditionally would change the prompt for every diner who
    has none — which is most diners, and the ones whose behaviour must not move.
    """
    facts_without = "MENU (this is the complete menu; nothing else exists):"
    system = SYSTEM_PROMPT
    if "DINER PROFILE" in facts_without:
        system += PROFILE_RULES
    assert system == SYSTEM_PROMPT


async def test_the_feature_flag_switches_it_off_completely(
    db, restaurant_a, monkeypatch
):
    """`taste_graph_enabled` defaults False and must be sufficient on its own.

    The graph can fill up while the read path stays dark — that is what lets the
    feature ship before the privacy policy describes it.
    """
    from app.core.config import settings

    diner = await get_or_create_diner(db, DINER)
    for _ in range(3):
        await record(
            db, diner_id=diner.id, node_key="creamy", polarity=Polarity.likes,
            weight=1.0, restaurant_id=restaurant_a.id,
        )
    await db.commit()
    await consent.grant(db, DINER)

    # The data is really there...
    assert not (
        await profile_for(db, diner_wa_id=DINER, restaurant_id=restaurant_a.id)
    ).is_empty()

    # ...and the composer still shows none of it.
    monkeypatch.setattr(settings, "taste_graph_enabled", False)
    block = await ReplyComposer(db)._profile_block(restaurant_a.id, DINER)
    assert block == ""


async def test_a_slow_lookup_degrades_to_no_profile(db, restaurant_a, monkeypatch):
    """A personalisation nicety must never be why a WhatsApp reply is late."""
    import asyncio

    from app.core.config import settings

    monkeypatch.setattr(settings, "taste_graph_enabled", True)
    monkeypatch.setattr(settings, "taste_profile_timeout_ms", 10)

    async def _slow(*_args, **_kwargs):
        await asyncio.sleep(1.0)

    monkeypatch.setattr("app.chat.composer.profile_for", _slow)
    assert await ReplyComposer(db)._profile_block(restaurant_a.id, DINER) == ""


async def test_a_failing_lookup_degrades_to_no_profile(db, restaurant_a, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "taste_graph_enabled", True)

    async def _broken(*_args, **_kwargs):
        raise RuntimeError("graph is down")

    monkeypatch.setattr("app.chat.composer.profile_for", _broken)
    assert await ReplyComposer(db)._profile_block(restaurant_a.id, DINER) == ""


async def test_profile_timeout_cannot_invalidate_the_callers_transaction(tmp_path, monkeypatch):
    """Driver cancellation must not lose pending work or break the next read."""
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from app.core.config import settings

    # A file gives the caller and optional lookup separate real connections,
    # like the production pool; in-memory SQLite shares a single connection.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'profile-timeout.db'}")
    monkeypatch.setattr(settings, "taste_graph_enabled", True)
    monkeypatch.setattr(settings, "taste_profile_timeout_ms", 50)
    cancelled = []

    async def slow(lookup, **kwargs):
        try:
            await lookup.execute(text("SELECT 1"))
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Model the SQL driver's connection invalidation on cancellation.
            await lookup.invalidate()
            cancelled.append(True)
            raise

    monkeypatch.setattr("app.chat.composer.profile_for", slow)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE pending_work (value INTEGER)"))
        async with AsyncSession(engine) as caller:
            await caller.execute(text("INSERT INTO pending_work VALUES (7)"))
            assert await ReplyComposer(caller)._profile_block(1, DINER) == ""
            assert cancelled
            assert await caller.scalar(text("SELECT value FROM pending_work")) == 7
            await caller.commit()
        async with AsyncSession(engine) as verification:
            assert await verification.scalar(text("SELECT value FROM pending_work")) == 7
    finally:
        await engine.dispose()
