"""The fulfilment-mode CLI. Small, because it is one column — but it writes to
production, and a tool that writes to production gets tests."""

from __future__ import annotations

import pytest

from app.fulfilment import set_modes, status
from app.models.restaurant import FulfilmentModes

pytestmark = pytest.mark.asyncio


async def test_status_changes_nothing(db, restaurant, capsys):
    assert await status(db) == 0
    out = capsys.readouterr().out
    assert restaurant.name[:40] in out
    # ⚠️ `both` SINCE §179 — a new kitchen is created asking. The fixture sets
    # no mode, so what it holds IS the default, which makes this the test that
    # notices if the default moves again.
    assert "both" in out
    # ⚠️ THE DEFAULT IS NAMED AS ONE. "nobody has chosen yet" and "somebody
    # chose this" are different facts and the list has to show which.
    assert "default" in out
    await db.refresh(restaurant)
    assert restaurant.fulfilment_modes is FulfilmentModes.both


async def test_status_does_not_call_delivery_only_the_default(
    db, restaurant, capsys
):
    """⚠️ THE NOTE HAS TO FOLLOW THE DEFAULT, OR IT IS A LIE THAT GETS BELIEVED.

    Before §179 `delivery_only` was the value every row was migrated to and the
    listing said so. It is now a deliberate choice, or a kitchen onboarded
    before §179 — and the column records no way to tell those apart, so the
    listing must not claim one.
    """
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    assert await status(db) == 0

    out = capsys.readouterr().out
    assert "delivery_only" in out
    assert "nobody has changed it" not in out
    assert "§179" in out


async def test_setting_both_turns_takeaway_on(db, restaurant, capsys):
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    assert await set_modes(db, restaurant.id, "both") == 0

    await db.refresh(restaurant)
    assert restaurant.fulfilment_modes is FulfilmentModes.both
    assert "Deliver to me" in capsys.readouterr().out


async def test_a_misspelt_mode_is_refused_rather_than_written(
    db, restaurant, capsys
):
    """⚠️ THE WHOLE REASON THIS IS A CLI AND NOT AN UPDATE STATEMENT. A typed
    string going straight into an UPDATE is how a column ends up holding a
    value no branch in the application matches."""
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    assert await set_modes(db, restaurant.id, "takeaway") == 1

    await db.refresh(restaurant)
    assert restaurant.fulfilment_modes is FulfilmentModes.delivery_only


async def test_an_unknown_restaurant_is_refused(db, restaurant):
    assert await set_modes(db, 9999, "both") == 1


async def test_setting_what_is_already_set_is_not_an_error(db, restaurant, capsys):
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    assert await set_modes(db, restaurant.id, "delivery_only") == 0
    assert "Nothing to do" in capsys.readouterr().out
