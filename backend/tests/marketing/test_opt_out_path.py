"""STOP, through the real inbound handler.

⚠️ THE UNIT TEST IS NOT ENOUGH HERE. `consent.opt_out` being correct says
nothing about whether a diner typing "stop" ever reaches it — and that is
exactly the bug §99 found for FORGET ME, where the module was right, the
comment claimed the check was "checked first", and it sat below the address
gate the whole time. These tests drive `handle_inbound`.
"""

from __future__ import annotations

import pytest

from app.chat import navigation
from app.marketing import consent
from app.models.marketing_consent import ConsentSource
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat, send  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _await_address(db, restaurant_id):
    """Put the diner where the address gate is armed and eats every message."""
    from app.models.messaging import DinerSession

    db.add(
        DinerSession(
            restaurant_id=restaurant_id,
            diner_wa_id=DINER,
            stage=navigation.ADDRESS_STAGE,
        )
    )
    await db.commit()


async def test_stop_reaches_the_handler_and_revokes(chat, db):
    await consent.grant(
        db, chat.account.restaurant_id, DINER, source=ConsentSource.checkout
    )

    await send("STOP", wamid="wamid.STOP1")

    row = await consent.status(db, chat.account.restaurant_id, DINER)
    assert row.opted_out_at is not None
    assert row.may_be_marketed_to is False


async def test_the_diner_is_told_it_worked(chat, db):
    """Silence after STOP reads as the opt-out having failed."""
    await consent.grant(
        db, chat.account.restaurant_id, DINER, source=ConsentSource.checkout
    )

    await send("stop", wamid="wamid.STOP2")

    body = str(chat.recorder.sent[-1]).lower()
    assert "stop" in body or "promotional" in body


async def test_stop_works_mid_checkout(chat, db, monkeypatch):
    """⚠️ THE §99 BUG, ONE FEATURE LATER.

    While `stage == await_address` the gate consumes every typed message.
    "stop" is four characters — far under `MIN_ADDRESS` — so below the gate it
    comes back as "that doesn't look like an address" while the promotions carry
    on. Every marketing template's footer promises otherwise.
    """
    await _await_address(db, chat.account.restaurant_id)
    await consent.grant(
        db, chat.account.restaurant_id, DINER, source=ConsentSource.checkout
    )

    async def suggest(self, restaurant, typed, **kwargs):
        pytest.fail(f"STOP must never be geocoded, got {typed!r}")

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    await send("stop", wamid="wamid.STOP3")

    row = await consent.status(db, chat.account.restaurant_id, DINER)
    assert row.opted_out_at is not None


async def test_stop_does_not_erase_the_taste_profile(chat, db, monkeypatch):
    """⚠️ STOP AND FORGET ME ARE DIFFERENT REQUESTS.

    One ends promotions; the other erases what we learned. Routing STOP into
    erasure would delete data the diner never asked us to delete.
    """
    erased: list[str] = []

    from app.taste import consent as taste_consent

    async def forget(db_, wa_id):
        erased.append(wa_id)
        return 0

    monkeypatch.setattr(taste_consent, "forget", forget)

    await send("unsubscribe", wamid="wamid.STOP4")

    assert erased == []


async def test_a_cart_edit_that_starts_with_stop_still_reaches_the_pipeline(
    chat, db
):
    """⚠️ WHOLE-PHRASE, NOT PREFIX. "stop adding naans" is a line edit."""
    assert navigation.looks_like_opt_out("stop adding naans") is False
    assert navigation.looks_like_opt_out("stop") is True


# ------------------------------------------------- the one-time opt-in question


async def test_tapping_yes_consents(chat, db):
    from app.marketing.consent import OPT_IN_YES

    await send("Yes, send offers", button=OPT_IN_YES, wamid="wamid.OPTIN1")

    row = await consent.status(db, chat.account.restaurant_id, DINER)
    assert row.may_be_marketed_to is True
    assert row.source is ConsentSource.asked


async def test_tapping_no_is_recorded_and_never_re_asked(chat, db):
    from app.marketing.consent import OPT_IN_NO

    await send("No thanks", button=OPT_IN_NO, wamid="wamid.OPTIN2")

    row = await consent.status(db, chat.account.restaurant_id, DINER)
    assert row.may_be_marketed_to is False
    assert row.may_be_asked is False


async def test_the_question_is_not_put_to_somebody_who_said_stop(
    chat, db, other_restaurant
):
    """⚠️ `may_be_asked` READS ONE ROW AND CANNOT SEE A STOP ELSEWHERE.

    A diner who typed STOP in another restaurant's chat has no row here at all,
    so the per-row check reads "never asked" — and would put the question to
    somebody who has already answered it for every restaurant at once. This is
    why `ask_payload` asks the cross-restaurant question before rendering.

    ⚠️ THE STOP IS RECORDED AGAINST THE CONVERSATION IT ARRIVED IN, which is
    how `handle_inbound` calls it. An `opt_out` with no restaurant and no
    existing rows has nothing to update and writes nothing — real, and the
    reason the webhook always passes one.
    """
    await consent.opt_out(db, DINER, restaurant_id=other_restaurant.id)

    payload = await consent.ask_payload(
        db, chat.account.restaurant_id, DINER, "Nihar's Biriyani"
    )

    assert payload is None


async def test_the_question_names_the_restaurant(chat, db):
    """"We" is not a party anybody can give specific consent to."""
    payload = await consent.ask_payload(
        db, chat.account.restaurant_id, DINER, "Nihar's Biriyani"
    )

    assert "Nihar's Biriyani" in payload["interactive"]["body"]["text"]


async def test_somebody_shown_the_checkout_box_is_not_asked_again(chat, db):
    """⚠️ AN UNTICKED BOX IS AN ANSWER TO HAVING BEEN ASKED.

    The chat question exists for diners who ordered before the box existed. A
    diner who saw it and left it alone has made up their mind, and a prompt in
    the chat afterwards is nagging.
    """
    await consent.mark_asked(db, chat.account.restaurant_id, DINER)

    payload = await consent.ask_payload(
        db, chat.account.restaurant_id, DINER, "Nihar's Biriyani"
    )

    assert payload is None
