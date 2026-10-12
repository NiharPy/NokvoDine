"""The checkout Flow that verifies an address while the diner is looking at it.

⚠️ EVERY TEST HERE IS A SUBSTITUTE FOR AN UPLOAD. Flow JSON can only be
validated by handing it to Meta, and a flow that is PUBLISHED can never be
updated — Meta's own words. So a mistake in this file is permanent, and the
cheapest place to catch it is here, without a network.

The static flow (`app/chat/flow.py`) asserts the OPPOSITE of some of this on
purpose: it must never gain an endpoint. This one must have exactly one.
"""

from __future__ import annotations

from datetime import UTC, datetime

import re

import pytest

from app.chat import order_flow_v2 as v2

_REF = re.compile(r"\$\{(data|form)\.([A-Za-z0-9_]+)\}")


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


@pytest.fixture
def json_flow():
    return v2.flow_json()


@pytest.fixture
def screens(json_flow):
    return {screen["id"]: screen for screen in json_flow["screens"]}


def test_it_declares_exactly_one_endpoint_contract(json_flow):
    """⚠️ THE ONE THING THAT MAKES THIS FLOW DIFFERENT FROM EVERY OTHER.

    `data_api_version` is what turns `data_exchange` from a validation error
    into a call to `app/api/flows.py`. Without it the Continue button fails on
    the diner's phone with nothing on our side to see.
    """
    assert json_flow["data_api_version"] == v2.DATA_API_VERSION
    text = " ".join(_strings(json_flow))
    assert "data_exchange" in text


def test_the_address_screen_is_not_terminal_and_confirm_is(screens, json_flow):
    """A terminal first screen could be completed before an address exists."""
    terminal = [s["id"] for s in json_flow["screens"] if s.get("terminal")]

    assert terminal == [v2.CONFIRM]
    assert [s["id"] for s in json_flow["screens"]] == [v2.ADDRESS, v2.CONFIRM]


def test_the_routing_model_covers_every_screen_that_is_navigated_to(json_flow):
    """Meta validates navigation against `routing_model`, so a screen reachable
    in the layout but absent here fails at UPLOAD rather than on a phone."""
    declared = json_flow["routing_model"]

    assert set(declared) == {v2.ADDRESS, v2.CONFIRM}
    assert declared[v2.ADDRESS] == [v2.CONFIRM]
    assert declared[v2.CONFIRM] == [], "nothing follows the terminal screen"


def test_every_data_reference_resolves_on_its_own_screen(screens):
    """`INVALID_SCREEN_DYNAMIC_DATA`, caught without a network — the single
    most likely mistake in a file this shape, and invisible until upload."""
    for screen_id, screen in screens.items():
        declared = set(screen.get("data") or {})
        for text in _strings(screen):
            for kind, name in _REF.findall(text):
                if kind == "data":
                    assert name in declared, (
                        f"{screen_id} references ${{data.{name}}} "
                        f"which its data model does not declare"
                    )


def test_every_form_reference_names_a_component_on_that_screen(screens):
    """A `${form.x}` in a footer payload with no component `x` submits nothing,
    silently — the diner taps Continue and the endpoint sees an empty field."""
    for screen_id, screen in screens.items():
        names = {
            node.get("name")
            for node in _components(screen)
            if isinstance(node, dict) and node.get("name")
        }
        for text in _strings(screen):
            for kind, name in _REF.findall(text):
                if kind == "form":
                    assert name in names, (
                        f"{screen_id} submits ${{form.{name}}} with no such component"
                    )


def _components(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _components(value)
    elif isinstance(node, list):
        for value in node:
            yield from _components(value)


def test_no_If_and_no_comparison_condition(json_flow):
    """⚠️ THE CONSTRUCT §44 REFUSED, AND THE REASON STILL HOLDS.

    Meta's error catalogue says a condition's operand must be a boolean and
    gives no example of a comparison inside one. Every conditional here is
    `visible` bound to a plain boolean from `data`, which Meta has already
    accepted on this account. An unproven construct is a deployment that fails
    at the last step — and after publishing, permanently.
    """
    types = {node.get("type") for node in _components(json_flow) if isinstance(node, dict)}

    assert "If" not in types
    for node in _components(json_flow):
        if isinstance(node, dict) and "visible" in node:
            assert _REF.fullmatch(node["visible"]), (
                f"{node.get('name')}'s `visible` is not a plain data reference: "
                f"{node['visible']!r}"
            )


def test_no_empty_strings_anywhere(json_flow):
    """Invalid since Flow JSON 6.0, and `EMPTY` is the placeholder for it."""
    for text in _strings(json_flow):
        assert text != "", "an empty string is rejected at upload"


def test_a_data_source_is_never_empty_behind_a_visible_component():
    """⚠️ THE SAME CLASS OF UPLOAD FAILURE AS AN EMPTY STRING.

    A diner with nothing saved would otherwise be sent a visible radio bound to
    `[]`, so the builders substitute one placeholder row and set the boolean
    that hides it.
    """
    from app.cart.service import CartTotals

    # The real dataclass, not a namespace shaped like one: `address_data` reads
    # `unpriced_delivery` since README §146, and a stub cannot grow a property.
    totals = CartTotals(
        subtotal_paise=42000, tax_paise=0, delivery_paise=0, service_paise=750,
        total_paise=42000, tax_included=False, item_count=1, meets_minimum=True,
        minimum_paise=0,
    )
    data = v2.address_data(totals, [], "https://example/legal")

    assert data["saved"], "never an empty array"
    assert data["has_saved"] is False, "and hidden when it is only a placeholder"

    confirmed = v2.confirm_data(
        heading="h", resolved="r", total_line="t", candidates=[],
    )
    assert confirmed["candidates"]
    assert confirmed["has_candidates"] is False


def test_saving_the_address_is_required(screens):
    """⚠️ THIS ASSERTED THE OPPOSITE UNTIL 2026-09-27, and the reversal is a
    product decision rather than a bug fix.

    `save` used to fail open as "a convenience", on the same reasoning that
    kept every optional tick optional. Retaining the diner's own address for
    their own next order is a term of using the product, not permission to
    contact anybody — so it is now asked for and required, and the one tick
    that genuinely is permission-to-contact is the one left alone.
    """
    by_name = {
        node.get("name"): node
        for node in _components(screens[v2.ADDRESS])
        if isinstance(node, dict) and node.get("name")
    }

    assert by_name["terms"]["required"] is True
    assert by_name["save"]["required"] is True


# ============ the ladder, and what the callback is allowed to trust ============


@pytest.fixture(autouse=True)
def v2_on(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_flow_v2_enabled", True)


async def _account(db, restaurant, **kwargs):
    from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount

    row = WhatsAppAccount(
        # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.** Meta
        # encrypts the exchange with whatever key the SENDING NUMBER holds,
        # so `offer` declines when there is none rather than sending a form
        # nobody can open.
        flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
        restaurant_id=restaurant.id, provider=ChannelProvider.meta_cloud,
        status=ConnectionStatus.live, phone_number_id="pn-v2",
        cart_flow_id="static-flow", **kwargs,
    )
    # ⚠️ NO `row.restaurant = restaurant`. There is no such attribute on the
    # model, and inventing one here is what let `exchange` read it for weeks
    # while every diner who reached the address screen got a 500.
    db.add(row)
    await db.commit()
    return row


async def test_no_v2_id_means_no_v2_offer(db, restaurant, menu):
    """⚠️ THE FIRST RUNG OF THE LADDER. A tenant without the flow provisioned
    must fall through to the published static one, not be refused."""
    from app.cart.service import CartService
    from tests.cart.conftest import DINER

    account = await _account(db, restaurant)
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 8)
    await db.commit()

    assert await v2.offer(db, account, restaurant, DINER) is None


async def test_the_flag_off_means_no_v2_offer(db, restaurant, menu, monkeypatch):
    from app.cart.service import CartService
    from app.core.config import settings
    from tests.cart.conftest import DINER

    monkeypatch.setattr(settings, "ordering_flow_v2_enabled", False)
    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 8)
    await db.commit()

    assert await v2.offer(db, account, restaurant, DINER) is None


async def test_offering_records_the_token_where_the_callback_can_find_it(
    db, restaurant, menu
):
    """⚠️ THE CALLBACK NAMES NO DINER. Without this column the endpoint has
    nothing to resolve, and the form's Continue button answers nobody."""
    from app.cart.service import CartService
    from app.chat.navigation import _session
    from tests.cart.conftest import DINER

    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 8)
    await db.commit()

    offered = await v2.offer(db, account, restaurant, DINER)

    assert offered is not None
    token = offered["interactive"]["action"]["parameters"]["flow_token"]
    session = await _session(db, restaurant.id, DINER)
    assert session.flow_v2_token == token


async def test_an_empty_cart_is_not_offered_a_checkout_form(db, restaurant):
    from tests.cart.conftest import DINER

    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")

    assert await v2.offer(db, account, restaurant, DINER) is None


async def test_a_pick_we_never_offered_is_refused(db, restaurant, menu, monkeypatch):
    """⚠️ THE PICK ARRIVES FROM THE DINER'S CLIENT. An id we never sent is a
    claim, not a choice — and adopting it would spend a Google Details call on
    somebody else's place. The chat list is safe by indexing into the
    candidates it stored; this path has to check.
    """
    from app.chat import navigation
    from app.chat.navigation import _put_slot, _session
    from tests.cart.conftest import DINER

    adopted = []

    async def adopt(self, *args, **kwargs):
        adopted.append(args)
        return None

    monkeypatch.setattr(navigation.AddressResolver, "adopt", adopt)

    session = await _session(db, restaurant.id, DINER)
    session.flow_v2_token = "tok"
    _put_slot(session, v2.SLOT, {
        "flow_token": "tok", "typed": "somewhere", "terms": True,
        "candidates": ["place-we-offered"], "session_token": "s",
    })
    await db.commit()

    await v2.submitted(
        db, restaurant, DINER, {"pick": "place-we-never-offered"}, session
    )

    assert adopted == [], "an unoffered place id is never adopted"


async def test_the_token_is_cleared_before_anything_is_placed(
    db, restaurant, menu, monkeypatch
):
    """⚠️ WHAT STOPS A REDELIVERED SUBMISSION ORDERING TWICE — the same rule
    `CartFlow.submitted` follows with its own token."""
    from app.chat.navigation import _put_slot, _session
    from tests.cart.conftest import DINER

    session = await _session(db, restaurant.id, DINER)
    session.flow_v2_token = "tok"
    _put_slot(session, v2.SLOT, {"flow_token": "tok", "terms": True})
    await db.commit()

    await v2.submitted(db, restaurant, DINER, {}, session)

    assert session.flow_v2_token is None
    assert v2.SLOT not in (session.pending_flow or {})


async def test_a_submission_without_terms_is_refused(db, restaurant):
    """`terms` is `required` in the JSON, so an absent one is a client that did
    not honour it. A consent fails closed."""
    from app.chat.navigation import _put_slot, _session
    from tests.cart.conftest import DINER

    session = await _session(db, restaurant.id, DINER)
    session.flow_v2_token = "tok"
    _put_slot(session, v2.SLOT, {"flow_token": "tok", "typed": "x", "terms": False})
    await db.commit()

    replies = await v2.submitted(db, restaurant, DINER, {}, session)

    assert replies, "the diner is answered rather than silently ordered for"


async def test_submitting_the_address_screen_answers_rather_than_raising(
    db, restaurant, menu
):
    """⚠️ THE SCREEN NO TEST HAD EVER CALLED, AND IT RAISED ON EVERY DINER.

    `exchange` read `account.restaurant`, which is not an attribute of
    `WhatsAppAccount` — no column, no relationship. Every submission of the
    address screen was an `AttributeError`, a 500 out of the flow endpoint and
    "Something went wrong" on the handset, from the day it shipped.

    Nothing caught it because nothing ever ran it. This file exercised `offer`
    and the flow JSON and stopped there, its fixture handed the account a
    `restaurant` attribute the model does not have, and §120's
    `diagnose flow-exchange` did the same before declaring the screen healthy.

    So this drives `exchange` with an account row exactly as the endpoint
    loads it — a plain `WhatsAppAccount` from the database, nothing added.
    """
    from types import SimpleNamespace

    from app.cart.service import CartService
    from app.chat.navigation import _session
    from tests.cart.conftest import DINER

    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")
    session = await _session(db, restaurant.id, DINER)

    answer = await v2.exchange(
        db, account, session,
        SimpleNamespace(
            action="data_exchange",
            screen=v2.ADDRESS,
            data={"new_address": "12 MG Road", "terms": True},
            flow_token="tok",
        ),
    )

    # What it answers with is this screen's business; that it ANSWERS is what
    # the diner needs and what was broken.
    assert answer.get("screen")


# ----------------------------------------------------- the two optional ticks
#
# ⚠️ **THEY WERE MISSING FROM THIS FLOW ENTIRELY, AND THIS IS THE FLOW DINERS
# REACH.** `app/chat/flow.py`'s static form has collected taste and promos since
# §26; v2 and v3 shipped with neither, so `ConsentSource.checkout` named a
# source nothing could produce and nobody ordering through the live flow was
# ever asked about marketing.
#
# ⚠️ AND NEITHER IS `required`. Consent conditioned on getting dinner is not
# freely given — the pattern DPDP forbids, and a coerced opt-in is not an opt-in
# at Meta either, where a marketing complaint lands on the integration this
# product runs on. `terms` is required because that is the contract for the
# service itself; these two are not the same kind of thing.


def test_the_consent_ticks_exist_and_are_separate(screens):
    """One box meaning three things satisfies neither DPDP nor Meta."""
    form = screens[v2.ADDRESS]["layout"]["children"][0]["children"]
    opt_ins = {c["name"]: c for c in form if c["type"] == "OptIn"}

    assert {"terms", "taste", "promos", "save"} <= set(opt_ins)


def test_the_marketing_tick_is_the_only_optional_one(screens):
    """⚠️ **THE ONE THAT MATTERS LEGALLY, AND IT SURVIVED THE OTHERS BEING
    TIGHTENED.**

    `terms`, `taste` and `save` are all required as of 2026-09-27. `promos` is
    not, and must not become so: marketing consent required to place an order
    is not consent — DPDP s6 calls that not-free, and Meta treats a coerced
    opt-in as no opt-in, with block reports landing on the WhatsApp integration
    the whole product runs on.

    This test is the guard on that line. If it ever fails because somebody
    added `required` to `promos`, the fix is to remove it, not to update the
    assertion.
    """
    form = screens[v2.ADDRESS]["layout"]["children"][0]["children"]
    opt_ins = {c["name"]: c for c in form if c["type"] == "OptIn"}

    assert opt_ins["promos"].get("required") is not True

    # And everything else on the form IS required, so "optional" is a
    # deliberate, singular exception rather than a default nobody revisited.
    assert opt_ins["terms"].get("required") is True
    assert opt_ins["taste"].get("required") is True
    assert opt_ins["save"].get("required") is True


def test_the_marketing_tick_names_the_restaurant(screens):
    """⚠️ "WE" IS NOT A PARTY A DINER CAN CONSENT TO. The label IS the
    agreement — see `marketing/consent.py`."""
    form = screens[v2.ADDRESS]["layout"]["children"][0]["children"]
    promos = next(c for c in form if c.get("name") == "promos")

    assert "${data.restaurant_name}" in promos["label"]


def test_the_marketing_tick_is_never_pre_ticked(screens):
    """A pre-ticked box is a setting somebody has to notice to escape. `taste`
    may reflect a previous answer; `promos` asks again each time."""
    form = screens[v2.ADDRESS]["layout"]["children"][0]["children"]
    promos = next(c for c in form if c.get("name") == "promos")
    taste = next(c for c in form if c.get("name") == "taste")

    assert "init-value" not in promos
    assert "init-value" not in taste, (
        "⚠️ MEASURED: Meta refuses `init-value` on an OptIn — "
        "INVALID_PROPERTY_KEY. Seeding belongs on the Form."
    )

    form = next(
        c
        for c in screens[v2.ADDRESS]["layout"]["children"]
        if c["type"] == "Form"
    )
    assert form["init-values"] == {"taste": "${data.taste_default}"}, (
        "seeded, and only the continuous permission"
    )


def test_both_answers_travel_in_the_exchange_payload(screens):
    footer = next(
        c
        for c in screens[v2.ADDRESS]["layout"]["children"][0]["children"]
        if c["type"] == "Footer"
    )
    payload = footer["on-click-action"]["payload"]

    assert payload["taste"] == "${form.taste}"
    assert payload["promos"] == "${form.promos}"


async def test_a_ticked_promo_box_records_marketing_consent(
    db, restaurant, menu
):
    from types import SimpleNamespace

    from app.cart.service import CartService
    from app.chat.navigation import _session
    from app.marketing import consent as marketing
    from tests.cart.conftest import DINER

    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")
    session = await _session(db, restaurant.id, DINER)

    await v2.exchange(
        db, account, session,
        SimpleNamespace(
            action="data_exchange", screen=v2.ADDRESS,
            data={"new_address": "12 MG Road", "terms": True, "promos": True,
                  "taste": True},
            flow_token="tok",
        ),
    )
    await v2.submitted(db, restaurant, DINER, {"step": "confirm"}, session)

    row = await marketing.status(db, restaurant.id, DINER)
    assert row is not None and row.may_be_marketed_to is True


async def test_an_untouched_flow_message_consents_to_nothing(
    db, restaurant, menu
):
    """⚠️ MISSING MEANS NO. A message minted by the PREVIOUS flow object sends
    neither field, and failing open there would consent every diner still
    holding one."""
    from types import SimpleNamespace

    from app.cart.service import CartService
    from app.chat.navigation import _session
    from app.marketing import consent as marketing
    from tests.cart.conftest import DINER

    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    account = await _account(db, restaurant, cart_flow_v2_id="v2-flow")
    session = await _session(db, restaurant.id, DINER)

    await v2.exchange(
        db, account, session,
        SimpleNamespace(
            action="data_exchange", screen=v2.ADDRESS,
            data={"new_address": "12 MG Road", "terms": True},
            flow_token="tok",
        ),
    )
    await v2.submitted(db, restaurant, DINER, {"step": "confirm"}, session)

    row = await marketing.status(db, restaurant.id, DINER)
    assert row is None or row.may_be_marketed_to is False
