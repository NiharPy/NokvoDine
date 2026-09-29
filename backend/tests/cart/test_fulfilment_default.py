"""The default a new kitchen is created with, and the rows it must not touch.

README §179 reverses §169: a kitchen created today offers `both`, so its first
diner is asked "delivery or takeaway?" and a kitchen that does not do collection
is set to `delivery_only` during onboarding instead of being assumed into it.

⚠️ **§169'S ARGUMENT STILL GOVERNS EVERY ROW THAT ALREADY EXISTS**, and it is
the thing these tests guard:

    "A default of `both` would silently start asking every diner on the
     platform a question their restaurant never agreed to answer."

A column default applies to an INSERT that omits the column and to nothing else.
`a1c7f4e93b26` alters the default and runs no UPDATE, so a kitchen already on
the platform keeps what it has — which is what `a94f1c7d3e28` promised when it
said "nothing changes for anybody until somebody sets a value".
"""

from __future__ import annotations

import pytest

from app.models.restaurant import FulfilmentModes, Restaurant

pytestmark = pytest.mark.asyncio


async def test_a_new_kitchen_offers_both(db):
    """The whole of §179. The wizard sends no mode, so this IS the answer."""
    r = Restaurant(slug="brand_new", name="Brand New Biryani")
    db.add(r)
    await db.commit()
    await db.refresh(r)

    assert r.fulfilment_modes is FulfilmentModes.both
    assert r.fulfilment_modes.asks(), "its first diner is asked"


async def test_the_onboarding_wizard_still_sends_no_mode(db):
    """⚠️ THE REASON THE DEFAULT IS THE WHOLE ANSWER AND NOT ONE INPUT.

    `RestaurantCreate` carries no `fulfilment_modes`, so every kitchen created
    through the console takes the default. The day a rep can answer it on the
    form, that stops being true — and this test is what says so out loud.
    """
    from app.schemas.admin import RestaurantCreate

    assert "fulfilment_modes" not in RestaurantCreate.model_fields


async def test_an_existing_kitchen_is_not_moved_by_the_new_default(db):
    """⚠️ §169'S ARGUMENT, WHICH DID NOT STOP BEING TRUE.

    A row that already says `delivery_only` keeps saying it. Nothing in §179
    reinterprets a kitchen that never agreed to offer collection.
    """
    r = Restaurant(
        slug="already_here",
        name="Already Here Biryani",
        fulfilment_modes=FulfilmentModes.delivery_only,
    )
    db.add(r)
    await db.commit()
    await db.refresh(r)

    assert r.fulfilment_modes is FulfilmentModes.delivery_only
    assert not r.fulfilment_modes.asks(), "and its diners are still not asked"


async def test_the_migration_changes_a_default_and_never_a_row():
    """⚠️ THE ONE PROPERTY THAT MAKES THIS SAFE, ASSERTED ON THE FILE ITSELF.

    `a94f1c7d3e28` refused to default anybody to `both` because it would be "a
    product change smuggled in as a migration default". The mirror of that is a
    data migration here, which would be the same change smuggled the same way —
    so this asserts there is no UPDATE and no execute() in it at all. If every
    existing kitchen should offer collection, that is somebody deciding it per
    kitchen with the CLI, one approval at a time.
    """
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2]
        / "alembic/versions/a1c7f4e93b26_fulfilment_default_both.py"
    )
    body = source.read_text().split('"""', 2)[2]

    assert "op.execute" not in body
    assert "UPDATE" not in body.upper()
    assert 'server_default="both"' in body
