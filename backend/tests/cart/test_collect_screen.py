"""The COLLECT screen: checkout for an order nobody is delivering.

⚠️ **THE POINT OF A SCREEN RATHER THAN A SKIP.** Routing CART straight to
CONFIRM would have been fewer moving parts and would have dropped `terms` on
the floor for every collection — the one tick that is legally required and that
`v2.submitted` refuses without. The consent block is the reason this screen
exists; the absent address fields are merely what is left over.
"""

from __future__ import annotations

import pytest

from app.chat import order_flow_v3 as v3

pytestmark = pytest.mark.asyncio


def _form(screen: dict) -> list[dict]:
    return screen["layout"]["children"][0]["children"]


def _screen(name: str) -> dict:
    return next(s for s in v3.flow_json()["screens"] if s["id"] == name)


# -------------------------------------------------------------- the JSON


def test_collect_is_reachable_from_both_screens_that_precede_it():
    """⚠️ META VALIDATES NAVIGATION AGAINST THE ROUTING MODEL, and v2's note on
    the same structure says an undeclared edge "fails at UPLOAD rather than on a
    phone". A takeaway cart may or may not ask a question about a dish, so both
    CART and OPTIONS have to be able to reach it."""
    routing = v3.flow_json()["routing_model"]

    assert v3.COLLECT in routing[v3.CART]
    assert v3.COLLECT in routing[v3.OPTIONS]
    assert routing[v3.COLLECT] == [v3.CONFIRM]


def test_collect_asks_nothing_about_an_address():
    """The whole difference from ADDRESS, asserted as an absence."""
    names = {c.get("name") for c in _form(_screen(v3.COLLECT))}

    for field in ("choice", "new_address", "house", "landmark"):
        assert field not in names, f"{field} has no meaning on a collection"


def test_saving_an_address_is_not_offered_where_there_is_none():
    """⚠️ ABSENT, NOT OPTIONAL. "Save this address for next time" with no
    address is a required tick a diner could honestly refuse on the grounds
    that it means nothing."""
    names = {c.get("name") for c in _form(_screen(v3.COLLECT))}

    assert "save" not in names


def test_the_consent_block_survives_intact():
    """⚠️ THIS IS WHY THE SCREEN EXISTS. `terms` is required and refused again
    server-side; `taste` is required as of 2026-09-27."""
    optins = {
        c["name"]: c for c in _form(_screen(v3.COLLECT)) if c["type"] == "OptIn"
    }

    assert optins["terms"].get("required") is True
    assert optins["taste"].get("required") is True


def test_marketing_stays_optional_on_this_screen_too():
    """⚠️ **THE GUARD, REPEATED ON THE NEW SCREEN BECAUSE A NEW SCREEN IS
    EXACTLY WHERE IT WOULD BE LOST.** Marketing consent required to place an
    order is not consent — DPDP s6 calls it not-free, Meta treats a coerced
    opt-in as none, and block reports land on the WhatsApp integration the
    product runs on. Collection changes where food is handed over, not what may
    be demanded in exchange.

    If this fails because somebody added `required` to `promos`, remove it
    rather than updating the assertion.
    """
    optins = {
        c["name"]: c for c in _form(_screen(v3.COLLECT)) if c["type"] == "OptIn"
    }

    assert "promos" in optins, "the offer must still be MADE, just not forced"
    assert optins["promos"].get("required") is not True


def test_collect_hands_off_to_the_endpoint_and_is_not_terminal():
    """CONFIRM stays the only screen that completes — a collection pays for its
    food the same way a delivery does."""
    screen = _screen(v3.COLLECT)
    footer = _form(screen)[-1]

    assert screen.get("terminal") is not True
    assert footer["on-click-action"]["name"] == "data_exchange"
    assert footer["on-click-action"]["payload"]["step"] == "collect"


def test_the_name_was_bumped_for_this():
    """⚠️ META CANNOT UPDATE A PUBLISHED FLOW. Changed JSON needs a NEW OBJECT,
    and `_provision_order_flow_v3` decides it needs one by noticing the stored
    id carries the previous name. Editing the JSON without bumping this ships a
    change that can never reach a diner.

    ⚠️ **v3.4 WAS THE MENU SCREEN**, the larger of the bumps this pin has
    caught: the screen graph gained a ROOT, so every tenant needed a new object
    and the old one could never be corrected into it. ⚠️ **v3.5 SPLITS THAT ONE
    SCREEN IN TWO** — SECTIONS, then ITEMS — which moves the root again.

    ⚠️ **v3.6 IS THE FIRST BUMP MADE FOR DRIFT RATHER THAN FOR A CHANGE**, and
    it is the case this pin exists to prevent happening unnoticed. `diagnose
    flow-published` measured restaurant 15's live object against this definition
    and reported that they disagree — so an earlier edit shipped without a bump,
    exactly as the paragraph above warns, and the published object has been
    unable to reach a diner ever since. §225 refuses to adopt a drifted flow, so
    the column went null and the tenant lost the rung; this bump mints the
    replacement and §229 publishes it.
    """
    assert v3.NAME == "NOKVO Dine order v3.6"


# ----------------------------------------------------------------- the data


def test_the_total_is_named_without_hedging_it():
    """⚠️ THE ONE PLACE A COLLECTION READS BETTER THAN A DELIVERY. `address_data`
    has to say "delivery is added once you choose an address" because a per-km
    fee is unknowable until there is a door. There is no door and no fee here,
    so the number on the screen is the number on the bill."""
    from types import SimpleNamespace

    totals = SimpleNamespace(total_paise=42_750, service_paise=750)
    data = v3.collect_data(
        totals, "https://x/legal", restaurant_name="Bawarchi",
        taste_consented=False,
    )

    assert "Bawarchi" in data["heading"]
    assert "₹427.50" in data["total_line"]
    for hedge in ("estimate", "once you", "/km"):
        assert hedge not in data["total_line"].lower()


def test_every_declared_key_is_supplied():
    """⚠️ A MISSING KEY IS A BLANK SCREEN, not a graceful degradation — the rule
    `tracking_flow` states and the reason `EMPTY` exists."""
    from types import SimpleNamespace

    declared = set(_screen(v3.COLLECT)["data"])
    supplied = set(
        v3.collect_data(
            SimpleNamespace(total_paise=1, service_paise=0),
            "https://x/legal",
            restaurant_name="",
            taste_consented=True,
        )
    )

    assert declared == supplied


# ------------------------------------------------------------ end to end


async def _takeaway_cart(db, restaurant, menu):
    """A one-dish takeaway cart at a kitchen offering both."""
    from app.cart.service import CartService
    from app.models.order import FulfilmentMode
    from app.models.restaurant import FulfilmentModes
    from tests.cart.conftest import DINER

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    cart = await carts.get_cart(restaurant.id, DINER)
    cart.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()
    return carts


async def test_a_takeaway_cart_is_routed_to_collect_not_address(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE FORK THAT MAKES THE SCREEN REACHABLE. Both CART and OPTIONS hand
    off through `_to_address`, so the branch lives there — in either one alone,
    half of all takeaway carts would still be asked for a street."""
    from types import SimpleNamespace

    from app.core.config import settings
    from tests.cart.conftest import DINER

    monkeypatch.setattr(settings, "ordering_flow_v3_enabled", True, raising=False)
    await _takeaway_cart(db, restaurant, menu)

    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id
    )
    session = SimpleNamespace(diner_wa_id=DINER, pending_flow={})
    from app.chat.navigation import _session as _get_session

    session = await _get_session(db, restaurant.id, DINER)

    reply = await v3.exchange(
        db,
        account,
        session,
        SimpleNamespace(screen=v3.CART, data={}, action="data_exchange"),
    )

    assert reply["screen"] == v3.COLLECT
    assert "Collect" in reply["data"]["heading"]


async def test_a_delivery_cart_at_the_same_kitchen_still_gets_address(
    db, restaurant, menu, monkeypatch
):
    """The half that stops the fork going too far."""
    from types import SimpleNamespace

    from app.cart.service import CartService
    from app.core.config import settings
    from app.models.restaurant import FulfilmentModes
    from tests.cart.conftest import DINER

    monkeypatch.setattr(settings, "ordering_flow_v3_enabled", True, raising=False)
    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()
    await CartService(db).add_item(
        restaurant.id, DINER, menu["butter_naan"].id, 2
    )

    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id
    )
    from app.chat.navigation import _session as _get_session

    session = await _get_session(db, restaurant.id, DINER)

    reply = await v3.exchange(
        db,
        account,
        session,
        SimpleNamespace(screen=v3.CART, data={}, action="data_exchange"),
    )

    assert reply["screen"] == v3.ADDRESS


async def test_collect_leads_to_confirm_naming_the_collection(
    db, restaurant, menu, monkeypatch
):
    """⚠️ CONFIRM IS STILL WHERE MONEY IS TAKEN. A collection pays for its food
    the same way a delivery does — what changes is the line above the button."""
    from types import SimpleNamespace

    from app.core.config import settings
    from tests.cart.conftest import DINER

    monkeypatch.setattr(settings, "ordering_flow_v3_enabled", True, raising=False)
    await _takeaway_cart(db, restaurant, menu)

    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id
    )
    from app.chat.navigation import _session as _get_session

    session = await _get_session(db, restaurant.id, DINER)
    await v3.exchange(
        db, account, session,
        SimpleNamespace(screen=v3.CART, data={}, action="data_exchange"),
    )

    reply = await v3.exchange(
        db,
        account,
        session,
        SimpleNamespace(
            screen=v3.COLLECT,
            data={"terms": True, "taste": True, "promos": False},
            action="data_exchange",
        ),
    )

    assert reply["screen"] == v3.CONFIRM
    assert "Collect from" in reply["data"]["resolved"]
    assert reply["data"]["delivery_line"] == "Collect from the restaurant"
    # ⚠️ NO CANDIDATE PICKER ON A COLLECTION — there is no address to resolve.
    assert reply["data"]["has_candidates"] is False
