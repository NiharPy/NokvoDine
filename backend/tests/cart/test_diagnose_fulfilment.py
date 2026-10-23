"""The diagnostic that answers "why are the buttons not there".

⚠️ **THIS IS TESTED BECAUSE IT IS THE THING THAT GETS BELIEVED.** It runs on the
droplet, against production, and its output is the only view anybody has of that
data — a report that said "every diner will be asked" while a cart quietly
suppressed the question would send somebody hunting through the greeting code
for a bug that is not there. Twice, so far, the answer has been guessed.
"""

from __future__ import annotations

import pytest

from app.cart.service import CartService
from app.diagnose import _fulfilment
from app.models.restaurant import FulfilmentModes

pytestmark = pytest.mark.asyncio

DINER = "919000000091"


@pytest.fixture(autouse=True)
def _point_at_the_test_database(monkeypatch, sessions):
    """`_fulfilment` opens its own session, as every diagnose task does."""
    import app.core.db as core_db

    monkeypatch.setattr(core_db, "SessionLocal", sessions)


async def test_it_names_delivery_only_as_the_reason_and_says_how_to_change_it(
    db, restaurant, capsys
):
    """The first cause — no longer the default, which is the point of §179.

    Pinned rather than inherited: this asserts what the report says about a
    kitchen that does NOT offer collection, and since §179 the fixture default
    is `both`.
    """
    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    code = await _fulfilment()

    out = capsys.readouterr().out
    assert code == 1, "not asking is a finding, not an all-clear"
    assert "delivery_only" in out
    assert "NO KITCHEN OFFERS BOTH" in out
    # ⚠️ AND IT MUST NOT STILL CALL THAT THE DEFAULT. The old wording sent
    # somebody away reassured by a fact §179 reversed.
    assert "THAT IS NO LONGER THE DEFAULT" in out
    # ⚠️ THE FIX IS IN THE OUTPUT, AND IT HAS TO BE ONE THAT CAN BE RUN. §178:
    # naming only `scripts/with-db.sh` is what brought the same report back a
    # third time, because it needs the caller on the production allow-list.
    assert "Repair -> fulfilment" in out
    assert "app.fulfilment set" in out


async def test_it_clears_a_kitchen_that_offers_both_and_has_no_stale_carts(
    db, restaurant, capsys
):
    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()

    code = await _fulfilment()

    out = capsys.readouterr().out
    assert code == 0
    assert "the greeting ASKS here" in out
    assert "every diner at a `both` kitchen will be asked" in out


async def test_it_finds_the_cart_that_silently_suppresses_the_question(
    db, restaurant, menu, capsys
):
    """⚠️ **THE CAUSE NOBODY WOULD THINK OF, AND THE REASON THIS COMMAND EXISTS
    RATHER THAN A ONE-LINE SQL.** Before §173 a plain "Place order" tap on a
    delivery-only kitchen recorded an ANSWER to a question nobody had asked. The
    code stopped writing that flag; the rows it already wrote are still there,
    and each one suppresses the buttons for the life of that cart."""
    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()

    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    cart = await svc.get_cart(restaurant.id, DINER)
    cart.fulfilment_chosen = True  # the shape a pre-§173 checkout left behind
    await db.commit()

    code = await _fulfilment()

    out = capsys.readouterr().out
    assert code == 1
    assert "already claim an answer" in out
    assert DINER[-4:] in out, "the diner is identifiable without printing them"
    # ⚠️ AND THE WAY OUT IS STATED. Emptying the cart clears the flag.
    assert "Refresh order" in out


async def test_it_prints_only_the_last_four_digits_of_a_number(
    db, restaurant, menu, capsys
):
    """Same rule `login` follows: a workflow log is not a place for a phone
    number."""
    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    svc = CartService(db)
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    cart = await svc.get_cart(restaurant.id, DINER)
    cart.fulfilment_chosen = True
    await db.commit()

    await _fulfilment()

    assert DINER not in capsys.readouterr().out


async def test_it_says_no_link_is_sent_when_diner_payments_are_off(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **THE SECOND QUESTION THIS REPORT IS ASKED, AND IT USED TO ANSWER
    ONLY THE FIRST.** "Why is there no payment link after ordering" was raised
    twice and read out of the code both times, because `payments.enabled`
    returns False on its FIRST line when the deployment switch is off — a
    behaviour indistinguishable, from a diner's phone, from a broken Cashfree.
    """
    monkeypatch.setattr("app.core.config.settings.diner_payments_enabled", False)

    await _fulfilment()

    out = capsys.readouterr().out
    assert "WHAT HAPPENS TO THE MONEY" in out
    assert "DINER_PAYMENTS_ENABLED is false" in out
    assert "straight to the kitchen" in out


async def test_it_says_the_link_is_sent_when_diner_payments_are_on(
    db, restaurant, capsys, monkeypatch
):
    """And that the kitchen is blind until it is paid — the half that makes an
    unpaid order look like a quiet day rather than an error."""
    monkeypatch.setattr("app.core.config.settings.diner_payments_enabled", True)

    await _fulfilment()

    out = capsys.readouterr().out
    assert "link sent on placing" in out
    assert "nothing until it is paid" in out


async def test_a_row_with_no_vendor_under_splitting_is_unpaid_not_unordered(
    db, restaurant, capsys, monkeypatch
):
    """⚠️ **THE WORDING IS THE TEST.** `payments.enabled` returning False
    because a row has no `cashfree_vendor_id` is the GUARD WORKING: the order
    is born `new` and the kitchen cooks it. The docstring on `payments.enabled`
    describes the disaster that guard prevents — every order parked in
    `pending_payment`, invisible — and a report that borrowed that sentence
    would send somebody hunting for missing orders that were never missing.
    """
    monkeypatch.setattr("app.core.config.settings.diner_payments_enabled", True)
    monkeypatch.setattr(
        "app.core.config.settings.diner_payments_split_enabled", True
    )
    restaurant.cashfree_vendor_id = None
    await db.commit()

    await _fulfilment()

    out = capsys.readouterr().out
    assert "no cashfree_vendor_id" in out
    assert "reaches the kitchen unpaid" in out
    assert "no orders" not in out.lower(), "the guard works; orders still flow"
